"""The whole job: download -> transcribe -> find moments -> render clips."""
import gc
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from . import config, hardware, metadata, models, ollama_mgr, picker, render, tools
from .tools import Cancelled


def _seg_text(segs) -> str:
    return " ".join(x["text"].strip() for x in segs).strip()


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return (s[:limit].rstrip("-")) or "clip"


def safe_name(text: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .")
    return s[:80] or "video"


# ---------- stages ----------

def download(job, url: str, workdir: Path, tier) -> Path:
    h = tier.max_height
    ansi_re = re.compile(r"\x1b\[[0-9;]*m")

    def attempt():
        cmd = [tools.ensure_ytdlp(), "--no-playlist", "--newline", "--no-colors",
               "-f", f"bv*[height<={h}]+ba/b[height<={h}]/b", "-S", "vcodec:h264,acodec:aac",
               "--merge-output-format", "mp4", "--ffmpeg-location", str(Path(tools.find_ffmpeg()).parent),
               "--progress-template", "download:PCT %(progress._percent_str)s",
               "--print", "before_dl:TITLE %(title)s", "--print", "before_dl:UPLOADER %(uploader)s", "--no-simulate",
               "-o", str(workdir / "source.%(ext)s"), url]
        state = {"stream": 0, "last_pct": -1.0}

        def on_line(raw_line):
            line = ansi_re.sub("", raw_line).strip()
            if line.startswith("TITLE "):
                job.title = line[6:].strip()
                job.log(f"Found: {job.title}")
            elif line.startswith("UPLOADER "):
                up = line[9:].strip()
                job.uploader = "" if up in ("NA", "None") else up
            elif line.startswith("PCT "):
                try:
                    pct = float(line[4:].strip().rstrip("%"))
                except ValueError:
                    return
                if pct < state["last_pct"] - 20:
                    state["stream"] += 1
                state["last_pct"] = pct
                if state["stream"] == 0:
                    job.set("download", 0.02 + 0.09 * pct / 100, f"Downloading video... {pct:.0f}%")
                else:
                    job.set("download", 0.11 + 0.03 * pct / 100, f"Downloading audio... {pct:.0f}%")
            else:
                job.log(line)
                if line.startswith("[Merger]") or line.startswith("[Fixup"):
                    job.set("download", 0.145, "Merging video and audio...")
                elif line.startswith("[youtube]") or line.startswith("[info]"):
                    job.set("download", 0.02, "Fetching video info...")

        return tools.run_stream(cmd, on_line, job)

    rc, tail = attempt()
    if rc != 0:
        job.check()
        job.set("download", 0.02, "Updating the downloader and trying again...")
        job.log("First download attempt failed, updating yt-dlp...")
        tools.update_ytdlp()
        job.check()
        rc, tail = attempt()
    files = sorted(workdir.glob("source.*"), key=lambda p: p.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if rc != 0 or not files:
        hint = "\n".join(tail[-4:])
        raise RuntimeError("Could not download this video. Check the link (private or live videos can fail).\n" + hint)
    return files[0]


SR = 16000        # Whisper wants 16 kHz mono
BLOCK_S = 180     # transcribe in 3-min blocks (keeps memory low and gives faster progress updates)
TAIL_S = 10       # a block's last seconds are re-done in the next block so no sentence is cut in half


def media_duration(src: Path) -> float:
    import subprocess
    p = subprocess.run([tools.find_ffmpeg(), "-hide_banner", "-i", str(src)], capture_output=True, text=True,
                       errors="replace", **tools.popen_kwargs())
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", p.stderr or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0


_cuda_failed = False


def _load_whisper(model_dir: Path, hw, job):
    global _cuda_failed
    import numpy as np
    from faster_whisper import WhisperModel

    threads = min(max(1, (hw.cpu_cores or 2) - 1), 8)
    if not _cuda_failed:
        m = None
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                m = WhisperModel(str(model_dir), device="cuda", compute_type="float16")
                segs, _ = m.transcribe(np.zeros(1600, dtype=np.float32), vad_filter=False)
                list(segs)
                job.log("Speech model running on GPU (CUDA)")
                return m
        except Exception:
            _cuda_failed = True
            m = None
            gc.collect()
    job.log(f"Speech model running on CPU ({threads} threads)")
    return WhisperModel(str(model_dir), device="cpu", compute_type="int8", cpu_threads=threads)


def transcribe(job, src: Path, tier, hw, glossary: str = "") -> tuple:
    """Audio is decoded by our own ffmpeg and passed to Whisper as an array (no PyAV involved)."""
    import subprocess

    import numpy as np

    if not models.is_ready(tier.whisper):
        raise RuntimeError("The speech model is missing. Open Settings and run the setup again.")
    job.set("transcribe", 0.15, "Loading speech model...")
    model = None
    beam = 1 if tier.key in ("lite", "basic", "standard") else 2
    total = media_duration(src) or 1.0

    cmd = [tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
           "-ar", str(SR), "-f", "f32le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **tools.popen_kwargs())
    job.proc = p

    out, words, sec_rms = [], [], []
    pending = bytearray()
    rms_buf = np.zeros(0, dtype=np.float32)
    buf = np.zeros(0, dtype=np.float32)
    offset, eof = 0.0, False
    try:
        model = _load_whisper(models.model_dir(tier.whisper), hw, job)
        while True:
            while not eof and len(buf) < BLOCK_S * SR:
                data = p.stdout.read(SR * 4 * 20)
                if not data:
                    eof = True
                    break
                pending += data
                n = len(pending) // 4 * 4
                if n:
                    chunk_arr = np.frombuffer(bytes(pending[:n]), dtype=np.float32)
                    del pending[:n]
                    buf = np.concatenate([buf, chunk_arr])
                    rms_buf = np.concatenate([rms_buf, chunk_arr])
                    n_sec = len(rms_buf) // SR
                    if n_sec:
                        frames = rms_buf[:n_sec * SR].reshape(n_sec, SR)
                        sec_rms.extend(np.sqrt((frames ** 2).mean(axis=1)).tolist())
                        rms_buf = rms_buf[n_sec * SR:]
                job.check()
            if len(buf) == 0 or (eof and len(buf) < SR // 2):
                break

            job.set("transcribe", 0.15 + 0.40 * min(offset / total, 1.0),
                    f"Transcribing from {int(offset // 60)}:{int(offset % 60):02d} of {int(total // 60)}:{int(total % 60):02d}...")
            seg_iter, _ = model.transcribe(buf, vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
                                           beam_size=beam, word_timestamps=True, condition_on_previous_text=False,
                                           initial_prompt=(glossary.strip() or None))
            segs = []
            for s in seg_iter:
                job.check()
                segs.append(s)
                t = offset + s.end
                job.set("transcribe", 0.15 + 0.40 * min(t / total, 1.0),
                        f"Listening... {int(t // 60)}:{int(t % 60):02d} of {int(total // 60)}:{int(total % 60):02d}")

            length = len(buf) / SR
            if eof:
                use, advance = segs, length
            else:
                limit = length - TAIL_S
                use = [s for s in segs if s.end <= limit]
                advance = use[-1].end if use else limit
            for s in use:
                out.append({"start": round(offset + s.start, 2), "end": round(offset + s.end, 2),
                            "text": s.text.strip()})
                for w in (s.words or []):
                    if w.start is not None and w.end is not None and w.word.strip():
                        words.append({"word": w.word, "start": offset + float(w.start), "end": offset + float(w.end)})
            if eof:
                break
            buf = buf[int(advance * SR):]
            offset += advance
        job._energy = picker.normalise_energy(sec_rms)
    finally:
        job.proc = None
        if p.poll() is None:
            tools.kill_process_tree(p)
        if model is not None:
            del model
        gc.collect()  # give the memory back before the AI model loads (matters on small PCs)
    return out, words, total


def loudness(job, src: Path):
    """Per-second loudness of the audio as z-scores."""
    import subprocess

    import numpy as np

    cmd = [tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
           "-ar", "8000", "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **tools.popen_kwargs())
    job.proc = p
    rms, buf, sec = [], b"", 16000  # 8000 samples * 2 bytes
    try:
        while True:
            chunk = p.stdout.read(sec * 60)
            if not chunk:
                break
            buf += chunk
            n = len(buf) // sec
            if n:
                arr = np.frombuffer(buf[: n * sec], dtype=np.int16).astype(np.float32).reshape(n, -1)
                rms.extend(np.sqrt((arr ** 2).mean(axis=1)).tolist())
                buf = buf[n * sec:]
            job.check()
        p.wait()
    finally:
        job.proc = None
        if p.poll() is None:
            p.kill()
    return picker.normalise_energy(rms)


def scene_changes(job, src: Path) -> list[float]:
    """Detect visual scene cut timestamps (seconds) using ffmpeg."""
    pts = []
    cmd = [tools.find_ffmpeg(), "-hide_banner", "-an", "-i", str(src), "-vf",
           "fps=2,scale=160:-1,select='gt(scene,0.35)',showinfo", "-f", "null", "-"]

    def on_line(line):
        for m in re.findall(r"pts_time:([\d.]+)", line):
            try:
                pts.append(round(float(m), 1))
            except ValueError:
                pass

    try:
        tools.run_stream(cmd, on_line, job)
    except Cancelled:
        raise
    except Exception:
        return []
    return sorted(set(pts))


def _url_cache_paths(url: str) -> tuple[Path, Path]:
    h = hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:12]
    return config.CACHE_DIR / f"dl_{h}.mp4", config.CACHE_DIR / f"dl_{h}.info.json"


def _transcript_cache_path(source_key: str, whisper_model: str, glossary: str) -> Path:
    raw = json.dumps([source_key, whisper_model, glossary.strip(), "v1"])
    h = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return config.CACHE_DIR / f"tr_{h}.transcript.json"


# ---------- the job ----------

def run_job(job):
    settings = config.load_settings()
    tier = hardware.TIERS.get(settings.get("tier") or "")
    if not tier:
        raise RuntimeError("Setup is not finished yet.")
    hw = hardware.detect()
    o = job.opts
    cache_on = bool(settings.get("cache_enabled", True))
    work = config.WORK_DIR / job.id
    work.mkdir(parents=True, exist_ok=True)
    try:
        src_in = job.source.strip().strip('"')
        is_local = os.path.exists(src_in)
        if is_local:
            src = Path(src_in)
            job.title = src.stem
            job.set("download", 0.15, "Using your video file")
            st = src.stat()
            source_key = f"file:{src.resolve()}:{st.st_mtime_ns}:{st.st_size}"
        else:
            if not re.match(r"^https?://", src_in):
                raise RuntimeError("That does not look like a link or a video file.")
            source_key = f"url:{src_in}"
            if cache_on:
                config.cleanup_cache(settings.get("cache_keep_days", 7))
                cached_mp4, cached_info = _url_cache_paths(src_in)
                if cached_mp4.exists() and cached_mp4.stat().st_size > 0:
                    try:
                        os.utime(cached_mp4, None)
                    except OSError:
                        pass
                    if cached_info.exists():
                        try:
                            meta = json.loads(cached_info.read_text(encoding="utf-8"))
                            job.title = meta.get("title", "")
                            job.uploader = meta.get("uploader", "")
                        except Exception:
                            pass
                    src = cached_mp4
                    job.set("download", 0.15, "Using cached video download")
                    job.log("Reused cached download")
                else:
                    job.set("download", 0.02, "Downloading video...")
                    dl_path = download(job, src_in, work, tier)
                    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    tmp_cache = cached_mp4.with_suffix(".tmp.mp4")
                    shutil.move(str(dl_path), str(tmp_cache))
                    tmp_cache.replace(cached_mp4)
                    cached_info.write_text(
                        json.dumps({"title": job.title, "uploader": job.uploader, "url": src_in}),
                        encoding="utf-8",
                    )
                    src = cached_mp4
            else:
                job.set("download", 0.02, "Downloading video...")
                src = download(job, src_in, work, tier)
        job.check()

        glossary = str(o.get("glossary", ""))
        tr_path = _transcript_cache_path(source_key, tier.whisper, glossary)
        loaded_cache = False
        segs, words, duration, energy, scenes = [], [], 0.0, [], []
        if cache_on and tr_path.exists():
            try:
                saved = json.loads(tr_path.read_text(encoding="utf-8"))
                segs = saved["segments"]
                words = saved["words"]
                duration = float(saved["duration"])
                energy = saved.get("energy", [])
                scenes = saved.get("scenes", [])
                loaded_cache = bool(segs)
                if loaded_cache:
                    job.set("analyze", 0.58, "Using cached transcript & analysis")
                    job.log("Reused cached transcript")
            except Exception:
                loaded_cache = False

        if not loaded_cache:
            segs, words, duration = transcribe(job, src, tier, hw, glossary)
            if not segs:
                raise RuntimeError("No speech was found in this video.")
            job.check()

            job.set("analyze", 0.56, "Measuring loudness & scene cuts...")
            energy = getattr(job, "_energy", None)
            if not energy:
                try:
                    energy = loudness(job, src)
                except Cancelled:
                    raise
                except Exception:
                    energy = []
            job.check()
            scenes = scene_changes(job, src)
            job.check()
            if cache_on:
                try:
                    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    tr_path.write_text(
                        json.dumps({
                            "segments": segs,
                            "words": words,
                            "duration": duration,
                            "energy": energy,
                            "scenes": scenes,
                        }),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
        if not segs:
            raise RuntimeError("No speech was found in this video.")

        focus = str(o.get("focus", "")).strip()
        source_url = src_in if re.match(r"^https?://", src_in) else ""
        try:
            job.set("pick", 0.60, "Finding the best moments...")
            n = int(o.get("clips", 3))
            min_score = float(o.get("min_score", picker.MIN_SCORE))
            picks = picker.pick_clips(
                segs, energy, tier, n, int(o.get("min_len", 20)), int(o.get("max_len", 60)),
                focus=focus, video_title=job.title, uploader=job.uploader,
                progress=lambda f, m: job.set("pick", 0.60 + 0.08 * f, m),
                cancelled=lambda: job.cancelled, scenes=scenes, min_score=min_score)
            job.check()
            if not picks:
                raise RuntimeError("Could not find any good moments. Try a longer video or a shorter minimum clip length.")

            metas = []
            for k, c in enumerate(picks, 1):
                job.check()
                job.set("pick", 0.68 + 0.04 * (k - 1) / len(picks), f"Writing title and description {k} of {len(picks)}...")
                excerpt = _seg_text(segs[c["i"]:c["j"] + 1]) if "i" in c else ""
                metas.append(metadata.write(tier, excerpt, job.title, job.uploader, focus, source_url,
                                            cancelled=lambda: job.cancelled))
        finally:
            if tier.llm:
                ollama_mgr.unload(tier.llm)    # free the memory before the video editing starts

        out_root = Path(settings["output_dir"])
        folder = out_root / safe_name(job.title or "video")
        if folder.exists():
            folder = out_root / f"{safe_name(job.title or 'video')} {time.strftime('%Y-%m-%d %H%M')}"
        folder.mkdir(parents=True, exist_ok=True)

        render_opts = {**o, "has_audio": render.has_audio(str(src))}
        clips = []
        for i, (c, m) in enumerate(zip(picks, metas), 1):
            job.check()
            base = 0.72 + 0.28 * (i - 1) / len(picks)
            span = 0.28 / len(picks)
            job.set("render", base, f"Editing clip {i} of {len(picks)}...")
            out = folder / f"{i:02d}_{slug(m['title'])}.mp4"
            render.render_clip(str(src), str(out), c["start"], c["end"], words, m["hook"], render_opts, tier, work, job,
                               on_progress=lambda f, i=i, base=base, span=span:
                               job.set("render", base + span * f, f"Editing clip {i} of {len(picks)}... {int(f * 100)}%"))
            clips.append({"file": out.relative_to(out_root).as_posix(), "path": str(out), "title": m["title"],
                          "hook": m["hook"], "description": m["description"], "tags": ", ".join(m["tags"]),
                          "start": c["start"], "end": c["end"], "source": c.get("source", "auto"),
                          "score": c.get("score", 0)})
            job.clips = list(clips)

        (folder / "clips.json").write_text(json.dumps(clips, indent=2), encoding="utf-8")
        blocks = []
        for i, c in enumerate(clips, 1):
            blocks.append(f"Clip {i}: {c['file'].split('/')[-1]}\nTitle: {c['title']}\nOn-screen hook: {c['hook']}\n"
                          f"Tags: {c['tags']}\nDescription:\n{c['description']}\n")
        (folder / "upload_info.txt").write_text("\n----------------------------------------\n\n".join(blocks), encoding="utf-8")
        job.folder = str(folder)
        job.set("done", 1.0, f"Done! {len(clips)} clips are ready.")
    finally:
        shutil.rmtree(work, ignore_errors=True)
