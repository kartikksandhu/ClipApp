"""The whole job: download -> transcribe -> find moments -> render clips."""
import difflib
import gc
import hashlib
import inspect
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import config, cuda_mgr, hardware, metadata, models, ollama_mgr, picker, render, tools, translate
from .tools import Cancelled


def _seg_text(segs) -> str:
    return " ".join(x["text"].strip() for x in segs).strip()


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return (s[:limit].rstrip("-")) or "clip"


def safe_name(text: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .")
    return s[:80] or "video"


def _is_playlist_url(url: str) -> bool:
    return bool(re.match(r"^https?://", url) and re.search(r"([?&]list=|/playlist\b|/videos\b)", url, re.I))


def expand_sources(raw_sources: list[str], max_items: int = 10) -> dict:
    """Split multi-line sources and expand playlist URLs using yt-dlp --flat-playlist -J, capped at `max_items`."""
    import subprocess

    cap = max(1, min(int(max_items or 10), 25))
    lines = []
    for raw in raw_sources:
        for part in str(raw or "").splitlines():
            p = part.strip().strip('"')
            if p:
                lines.append(p)

    items: list[dict] = []
    total_found = 0
    for src in lines:
        if len(items) >= cap:
            total_found += 1
            continue
        if not os.path.exists(src) and _is_playlist_url(src):
            try:
                cmd = [
                    tools.ensure_ytdlp(), "--flat-playlist", "--no-warnings",
                    *tools.ytdlp_js_args(),
                    "--playlist-end", str(cap - len(items)), "-J", src,
                ]
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=45,
                                   errors="replace", **tools.popen_kwargs())
                if r.returncode == 0 and r.stdout.strip():
                    info = json.loads(r.stdout)
                    entries = info.get("entries") or []
                    if entries:
                        total_found += int(info.get("playlist_count") or len(entries))
                        for e in entries:
                            if len(items) >= cap:
                                break
                            u = e.get("webpage_url") or e.get("url") or ""
                            if u and not u.startswith("http") and e.get("id"):
                                u = f"https://www.youtube.com/watch?v={e['id']}"
                            if u:
                                items.append({"source": u, "title": str(e.get("title") or u)})
                        continue
            except Exception:
                pass
        items.append({"source": src, "title": Path(src).stem if os.path.exists(src) else src})
        total_found += 1

    return {
        "items": items[:cap],
        "count": min(len(items), cap),
        "total_found": max(total_found, len(items[:cap])),
        "truncated": total_found > cap or len(items) > cap,
        "max_items": cap,
    }


# ---------- stages ----------

def _fmt_hhmmss(t: float) -> str:
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def parse_json3_captions(path: Path) -> tuple[list[dict], list[dict], float]:
    """Parse YouTube json3 subtitle file into (segments, words, duration)."""
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    segs: list[dict] = []
    words: list[dict] = []
    max_t = 0.0
    for ev in data.get("events") or []:
        t0 = float(ev.get("tStartMs") or 0.0) / 1000.0
        dur = float(ev.get("dDurationMs") or 0.0) / 1000.0
        raw_segs = ev.get("segs") or []
        parts = []
        ev_words = []
        for s in raw_segs:
            txt = str(s.get("utf8") or "").replace("\n", " ").strip()
            if not txt:
                continue
            parts.append(txt)
            w_off = float(s.get("tOffsetMs") or 0.0) / 1000.0
            for tok in txt.split():
                ev_words.append((tok, t0 + w_off))
        line = " ".join(parts).strip()
        if not line:
            continue
        t1 = max(t0 + max(dur, 0.4), t0 + 0.4)
        max_t = max(max_t, t1)
        segs.append({"start": round(t0, 2), "end": round(t1, 2), "text": line})
        if ev_words:
            step = max(0.08, (t1 - t0) / max(len(ev_words), 1))
            for idx, (tok, ws) in enumerate(ev_words):
                we = ev_words[idx + 1][1] if idx + 1 < len(ev_words) else t1
                words.append({"word": tok, "start": round(ws, 3), "end": round(max(we, ws + min(0.25, step)), 3)})
    return segs, words, max_t


def _words_have_timing(words: list[dict], start: float, end: float) -> bool:
    """Return True when caption words in [start, end] carry distinct per-word timestamps (not flat line timestamps)."""
    win = [w for w in words if float(w.get("end", 0.0)) >= start and float(w.get("start", 0.0)) <= end]
    if len(win) < 4:
        return False
    step_pairs = sum(1 for a, b in zip(win, win[1:]) if float(b.get("start", 0.0)) > float(a.get("start", 0.0)) + 0.02)
    return step_pairs / max(len(win) - 1, 1) >= 0.5


def _download_format_args(settings: dict | None = None, tier=None) -> list[str]:
    """Build yt-dlp format + sort args respecting download_quality without forcing lower-bitrate H.264."""
    q = str((settings or config.load_settings()).get("download_quality") or "1080").strip().lower()
    if q == "best":
        return ["-f", "bv*+ba/b", "-S", "res,acodec:aac"]
    try:
        h = int(q)
    except ValueError:
        h = int(getattr(tier, "max_height", 1080) or 1080)
    return ["-f", f"bv*[height<={h}]+ba/b[height<={h}]/b", "-S", f"res:{h},acodec:aac"]


def _maybe_align_section_words(job, sec_mp4: Path, base_words: list[dict], start: float, end: float,
                               tier, hw, settings: dict, glossary: str, whisper_name: str) -> tuple[list[dict], bool]:
    """Skip Whisper alignment on a fast section slice when YouTube json3 already provides per-word timestamps."""
    realign = bool(settings.get("fast_youtube_realign", False))
    if not realign and _words_have_timing(base_words, start, end):
        if hasattr(job, "log"):
            job.log("Using YouTube word timing for clip (skipping Whisper alignment)")
        return base_words, False
    try:
        _, sec_words, _ = transcribe(job, sec_mp4, tier, hw, glossary, model_name=whisper_name)
        if sec_words:
            return sec_words, True
    except Cancelled:
        raise
    except Exception:
        pass
    return base_words, False


def _fetch_youtube_subs(job, url: str, workdir: Path) -> tuple[list[dict], list[dict], float] | None:
    """Quickly fetch existing/auto YouTube json3 captions without downloading the video."""
    import subprocess
    sub_tmpl = str(workdir / "yt_sub.%(ext)s")
    cmd = [
        tools.ensure_ytdlp(), "--skip-download", "--no-playlist", "--no-warnings",
        *tools.ytdlp_js_args(),
        "--write-sub", "--write-auto-sub", "--sub-format", "json3",
        "--sub-langs", "en.*,en,hi.*,hi,es.*,fr.*,pt.*,de.*,id.*,ar.*,ja.*,ko.*",
        "--print", "TITLE %(title)s", "--print", "UPLOADER %(uploader)s",
        "-o", sub_tmpl, url,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=45,
                           errors="replace", **tools.popen_kwargs())
        for line in (r.stdout or "").splitlines():
            if line.startswith("TITLE ") and not job.title:
                job.title = line[6:].strip()
            elif line.startswith("UPLOADER ") and not job.uploader:
                job.uploader = line[9:].strip()
        files = sorted(workdir.glob("*.json3"), key=lambda p: p.stat().st_size, reverse=True)
        for jf in files:
            segs, words, dur = parse_json3_captions(jf)
            if len(segs) >= 5 and dur >= 15.0:
                job.log(f"Fetched YouTube captions ({len(segs)} lines, skipping full download)")
                return segs, words, dur
        if files:
            job.log("YouTube captions were too short/incomplete; falling back to full download + Whisper")
        else:
            err_tail = " ".join((r.stderr or "").strip().splitlines()[-1:])[:140]
            why = f" ({err_tail})" if err_tail and r.returncode != 0 else ""
            job.log(f"No matching YouTube captions found{why}; falling back to full download + Whisper")
    except subprocess.TimeoutExpired:
        job.log("YouTube caption lookup timed out; falling back to full download + Whisper")
    except Exception as exc:
        job.log(f"YouTube caption lookup failed ({type(exc).__name__}); falling back to full download + Whisper")
    return None


def download_section(job, url: str, start: float, end: float, out_path: Path, tier,
                     settings: dict | None = None) -> Path:
    """Download only a [start, end] clip slice using yt-dlp --download-sections."""
    sec_arg = f"*{_fmt_hhmmss(start)}-{_fmt_hhmmss(end)}"
    tmp_tmpl = str(out_path.with_suffix(".%(ext)s"))
    cmd = [
        tools.ensure_ytdlp(), "--no-playlist", "--newline", "--no-colors",
        *tools.ytdlp_js_args(),
        "--download-sections", sec_arg,
        *_download_format_args(settings, tier),
        "--merge-output-format", "mp4", "--ffmpeg-location", str(Path(tools.find_ffmpeg()).parent),
        "-o", tmp_tmpl, url,
    ]
    rc, tail = tools.run_stream(cmd, lambda _: None, job)
    job.check()
    cands = sorted(out_path.parent.glob(out_path.stem + ".*"), key=lambda p: p.stat().st_size, reverse=True)
    cands = [f for f in cands if f.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if rc != 0 or not cands:
        raise RuntimeError("Section download failed: " + "\n".join(tail[-3:]))
    if cands[0] != out_path:
        cands[0].replace(out_path)
    return out_path


def download(job, url: str, workdir: Path, tier, settings: dict | None = None) -> Path:
    ansi_re = re.compile(r"\x1b\[[0-9;]*m")

    def attempt():
        cmd = [tools.ensure_ytdlp(), "--no-playlist", "--newline", "--no-colors",
               *tools.ytdlp_js_args(),
               *_download_format_args(settings, tier),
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


def reset_cuda_flag() -> None:
    global _cuda_failed
    _cuda_failed = False


def _load_whisper(model_dir: Path, hw, job):
    global _cuda_failed
    import numpy as np
    from faster_whisper import WhisperModel

    threads = min(max(1, (hw.cpu_cores or 2) - 1), 8)
    _PERMANENT_CUDA = ("is not found", "cannot be loaded", "no kernel image", "driver", "unsupported")
    if not _cuda_failed:
        cuda_mgr.register_dll_dirs()
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                for ctype in ("float16", "int8_float16"):
                    m = None
                    try:
                        m = WhisperModel(str(model_dir), device="cuda", compute_type=ctype)
                        segs, _ = m.transcribe(np.zeros(1600, dtype=np.float32), vad_filter=False)
                        list(segs)
                        job.log(f"Speech model running on GPU (CUDA, {ctype})")
                        if hasattr(job, "add_flag"):
                            job.add_flag("GPU CUDA")
                        return m
                    except Exception as exc:
                        m = None
                        gc.collect()
                        msg = str(exc).lower()
                        if any(tok in msg for tok in _PERMANENT_CUDA):
                            _cuda_failed = True
                            job.log(f"CUDA unavailable ({type(exc).__name__}); falling back to CPU")
                            break
                        job.log(f"GPU Whisper ({ctype}) failed transiently ({type(exc).__name__}); retrying fallback")
                else:
                    pass
            else:
                _cuda_failed = True
        except Exception as exc:
            msg = str(exc).lower()
            if any(tok in msg for tok in _PERMANENT_CUDA):
                _cuda_failed = True
            gc.collect()
    job.log(f"Speech model running on CPU ({threads} threads)")
    if hasattr(job, "add_flag"):
        job.add_flag("CPU Whisper")
    return WhisperModel(str(model_dir), device="cpu", compute_type="int8", cpu_threads=threads)


def transcribe(job, src: Path, tier, hw, glossary: str = "", task: str = "transcribe",
               model_name: str | None = None) -> tuple:
    """Audio is decoded by our own ffmpeg and passed to Whisper as an array (no PyAV involved)."""
    import subprocess

    import numpy as np

    w_name = model_name or models.effective_whisper(tier)
    if not models.is_ready(w_name):
        if w_name != tier.whisper:
            job.set("transcribe", 0.14, f"Downloading speech model ({w_name})...")
            models.download_whisper(w_name, progress=lambda f, m: job.set("transcribe", 0.14, m))
        else:
            raise RuntimeError("The speech model is missing. Open Settings and run the setup again.")
    job.set("transcribe", 0.15, f"Loading speech model ({w_name})...")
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
        model = _load_whisper(models.model_dir(w_name), hw, job)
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
            seg_iter, _ = model.transcribe(buf, task=task, vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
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


def _call_compat(fn, *args, **kwargs):
    """Pass only keyword arguments accepted by `fn`, preserving compatibility with 2-arg stubs."""
    try:
        sig = inspect.signature(fn)
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        filtered = kwargs if accepts_kw else {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        filtered = {}
    return fn(*args, **filtered)


def loudness(job, src: Path, duration: float = 0.0, progress=None):
    """Per-second loudness of the audio as z-scores."""
    import subprocess

    import numpy as np

    cmd = [tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
           "-ar", "8000", "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **tools.popen_kwargs())
    job.proc = p
    rms, buf, sec = [], b"", 16000  # 8000 samples * 2 bytes
    last_pct = -1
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
                if progress is not None and duration > 0:
                    frac = min(len(rms) / duration, 1.0)
                    pct = int(frac * 100)
                    if pct != last_pct:
                        last_pct = pct
                        progress(frac)
            job.check()
        p.wait()
    finally:
        job.proc = None
        if p.poll() is None:
            p.kill()
    return picker.normalise_energy(rms)


def scene_changes(
    job,
    src: Path,
    start: float | None = None,
    end: float | None = None,
    duration: float | None = None,
    progress=None,
) -> list[float]:
    """Detect visual scene cut timestamps (seconds) using ffmpeg, optionally over [start, end]."""
    s0 = max(float(start), 0.0) if start is not None else 0.0
    e0 = float(end) if end is not None else None
    if e0 is not None and e0 <= s0:
        return []

    span = (e0 - s0) if e0 is not None else max(float(duration or 0.0) - s0, 0.0)
    cmd = [tools.find_ffmpeg(), "-hide_banner", "-nostats", "-progress", "pipe:1"]
    if start is not None and s0 > 0:
        cmd += ["-ss", f"{s0:.2f}"]
    if e0 is not None:
        cmd += ["-t", f"{e0 - s0:.2f}"]
    cmd += [
        "-an", "-i", str(src),
        "-filter_complex", "fps=2,scale=160:-1,split[a][b];[a]select='gt(scene,0.35)',showinfo,nullsink",
        "-map", "[b]", "-f", "null", "-",
    ]

    pts = []
    last_pct = -1

    def on_line(line):
        nonlocal last_pct
        if progress is not None and span > 0 and line.startswith("out_time_ms="):
            try:
                frac = min(max(int(line.split("=", 1)[1]) / 1e6 / span, 0.0), 1.0)
                pct = int(frac * 100)
                if pct != last_pct:
                    last_pct = pct
                    progress(frac)
            except (ValueError, ZeroDivisionError):
                pass
            return
        for m in re.findall(r"pts_time:([\d.]+)", line):
            try:
                pts.append(round(s0 + float(m), 1))
            except ValueError:
                pass

    try:
        tools.run_stream(cmd, on_line, job)
    except Cancelled:
        raise
    except Exception:
        return []
    return sorted(set(pts))


def _scenes_for_clip(job, src: Path, layout: str, r_start: float, r_end: float,
                     cached_scenes=None, progress=None) -> list[float]:
    """Return scene cuts inside a clip's render window for face-tracked/split layouts."""
    if layout not in ("center", "split2"):
        return []
    if cached_scenes:
        return list(cached_scenes)
    s0 = max(float(r_start) - render.LEAD_IN, 0.0)
    e0 = max(s0 + 1.0, float(r_end) + render.TAIL)
    return _call_compat(scene_changes, job, src, start=s0, end=e0, duration=e0 - s0, progress=progress)


def _url_cache_paths(url: str) -> tuple[Path, Path]:
    h = hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:12]
    return config.CACHE_DIR / f"dl_{h}.mp4", config.CACHE_DIR / f"dl_{h}.info.json"


def _transcript_cache_path(source_key: str, whisper_model: str, glossary: str, task: str = "transcribe") -> Path:
    parts = [source_key, whisper_model, glossary.strip(), "v1"]
    if task != "transcribe":
        parts.append(task)
    raw = json.dumps(parts)
    h = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return config.CACHE_DIR / f"tr_{h}.transcript.json"


def _write_manifests(folder: Path, clips: list[dict]) -> None:
    (folder / "clips.json").write_text(json.dumps(clips, indent=2), encoding="utf-8")
    blocks = []
    for i, c in enumerate(clips, 1):
        blocks.append(
            f"Clip {i}: {c['file'].split('/')[-1]}\nTitle: {c['title']}\nOn-screen hook: {c['hook']}\n"
            f"Tags: {c['tags']}\nDescription:\n{c['description']}\n"
        )
    (folder / "upload_info.txt").write_text("\n----------------------------------------\n\n".join(blocks), encoding="utf-8")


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
        glossary = str(o.get("glossary", ""))
        translate_to = str(o.get("translate_to") or "").strip()
        whisper_task = "translate" if translate_to == "English" else "transcribe"
        whisper_name = models.effective_whisper(tier, settings)

        fast_mode = False
        segs, words, duration, energy, scenes = [], [], 0.0, [], []
        loaded_cache = False
        src = None
        if is_local:
            src = Path(src_in)
            job.title = src.stem
            job.set("download", 0.15, "Using your video file")
            st = src.stat()
            source_key = f"file:{src.resolve()}:{st.st_mtime_ns}:{st.st_size}"
            job.src_path = str(src)
        else:
            if not re.match(r"^https?://", src_in):
                raise RuntimeError("That does not look like a link or a video file.")
            source_key = f"url:{src_in}"
            cached_mp4, cached_info = _url_cache_paths(src_in)
            has_cached_vid = cache_on and cached_mp4.exists() and cached_mp4.stat().st_size > 0
            is_yt = bool(re.match(r"^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/", src_in, re.I))
            if bool(settings.get("fast_youtube_mode", True)) and is_yt and not has_cached_vid:
                if whisper_task != "transcribe":
                    job.log("Translate to English selected — downloading full video for Whisper translation")
                else:
                    job.set("download", 0.06, "Fetching YouTube captions (fast mode)...")
                    fast_subs = _fetch_youtube_subs(job, src_in, work)
                    if fast_subs is not None:
                        segs, words, duration = fast_subs
                        fast_mode = True
                        job.fast_mode = True
                        if hasattr(job, "add_flag"):
                            job.add_flag("Fast YouTube")
                        job.src_path = ""
                        job.set("analyze", 0.56, "Using YouTube captions (skipping full download)")

            if not fast_mode:
                if cache_on:
                    protect = getattr(job, "protected_paths", lambda: ())()
                    config.cleanup_cache(settings.get("cache_keep_days", 7), protect=protect)
                    if has_cached_vid:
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
                    job.src_path = str(src)
                else:
                    job.set("download", 0.02, "Downloading video...")
                    src = download(job, src_in, work, tier)
                    job.src_path = ""
        job.check()

        tr_path = _transcript_cache_path(source_key, whisper_name, glossary, task=whisper_task)
        if not fast_mode and cache_on and tr_path.exists():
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

        if not fast_mode and not loaded_cache:
            if whisper_task == "transcribe" and whisper_name == tier.whisper:
                segs, words, duration = transcribe(job, src, tier, hw, glossary)
            elif whisper_name == tier.whisper:
                segs, words, duration = transcribe(job, src, tier, hw, glossary, task=whisper_task)
            else:
                segs, words, duration = transcribe(job, src, tier, hw, glossary, task=whisper_task, model_name=whisper_name)
            if not segs:
                raise RuntimeError("No speech was found in this video.")
            job.check()

            energy = getattr(job, "_energy", None)
            if not energy:
                job.set("analyze", 0.56, "Measuring audio loudness...")
                try:
                    energy = _call_compat(
                        loudness, job, src, duration=duration,
                        progress=lambda f: job.set("analyze", 0.56 + 0.03 * f, f"Measuring audio loudness... {int(f * 100)}%"),
                    )
                except Cancelled:
                    raise
                except Exception:
                    energy = []
            job.check()
            scenes = []
        if not segs:
            raise RuntimeError("No speech was found in this video.")

        out_root = Path(settings["output_dir"])
        folder = out_root / safe_name(job.title or "video")
        if folder.exists():
            folder = out_root / f"{safe_name(job.title or 'video')} {time.strftime('%Y-%m-%d %H%M')}"
        folder.mkdir(parents=True, exist_ok=True)

        tr_payload = json.dumps({
            "segments": segs,
            "words": words,
            "duration": duration,
            "energy": energy,
            "scenes": scenes,
            "fast_mode": fast_mode,
        })
        if cache_on:
            try:
                config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
                if not loaded_cache or not tr_path.exists():
                    tr_path.write_text(tr_payload, encoding="utf-8")
                job.transcript_cache_path = str(tr_path)
            except Exception:
                local_tr = folder / ".transcript.json"
                local_tr.write_text(tr_payload, encoding="utf-8")
                job.transcript_cache_path = str(local_tr)
        else:
            local_tr = folder / ".transcript.json"
            local_tr.write_text(tr_payload, encoding="utf-8")
            job.transcript_cache_path = str(local_tr)

        focus = str(o.get("focus", "")).strip()
        source_url = src_in if re.match(r"^https?://", src_in) else ""
        llm_model = ollama_mgr.effective_llm(tier, settings)
        _warned_stages: set[str] = set()

        def _warn(stage_label: str, msg: str) -> None:
            if stage_label not in _warned_stages:
                _warned_stages.add(stage_label)
                job.log(msg)
                if hasattr(job, "add_flag"):
                    job.add_flag(stage_label)

        try:
            job.set("pick", 0.60, "Finding the best moments...")
            n = int(o.get("clips", 3))
            min_score = float(o.get("min_score", picker.MIN_SCORE))
            picks = picker.pick_clips(
                segs, energy, tier, n, int(o.get("min_len", 20)), int(o.get("max_len", 60)),
                focus=focus, video_title=job.title, uploader=job.uploader,
                progress=lambda f, m: job.set("pick", 0.60 + 0.08 * f, m),
                cancelled=lambda: job.cancelled, scenes=scenes, min_score=min_score,
                model_override=llm_model,
                on_warn=lambda m: _warn("AI Picker fallback", m))
            job.check()
            if not picks:
                raise RuntimeError("Could not find any good moments. Try a longer video or a shorter minimum clip length.")

            metas = []
            for k, c in enumerate(picks, 1):
                job.check()
                job.set("pick", 0.68 + 0.04 * (k - 1) / len(picks), f"Writing title and description {k} of {len(picks)}...")
                excerpt = _seg_text(segs[c["i"]:c["j"] + 1]) if "i" in c else ""
                metas.append(metadata.write(tier, excerpt, job.title, job.uploader, focus, source_url,
                                            cancelled=lambda: job.cancelled, model_override=llm_model,
                                            on_warn=lambda m: _warn("Metadata fallback", m)))

            translated_words = {}
            if translate_to and translate_to != "English" and o.get("subs", True) and llm_model:
                wpl = int(o.get("words_per_line", 3))
                job.check()
                job.set("pick", 0.71, f"Translating captions for {len(picks)} clip(s) ({translate_to})...")
                translated_words = translate.translate_all_clips_words(
                    words,
                    [(k, c["start"], c["end"]) for k, c in enumerate(picks, 1)],
                    wpl, translate_to, tier,
                    cancelled=lambda: job.cancelled, model_override=llm_model,
                    on_warn=lambda m: _warn("Translation fallback", m),
                )
        finally:
            if llm_model:
                ollama_mgr.unload(llm_model)    # free the memory before the video editing starts

        render_opts = {
            **o,
            "has_audio": True if fast_mode else render.has_audio(str(src)),
            "force_cpu_encode": bool(settings.get("force_cpu_encode", False)),
            "scenes": scenes,
        }
        clips = []
        for i, (c, m) in enumerate(zip(picks, metas), 1):
            job.check()
            base = 0.72 + 0.28 * (i - 1) / len(picks)
            span = 0.28 / len(picks)
            clip_render_words = translated_words.get(i, words)
            clip_src = src
            clip_offset = 0.0
            clip_render_opts = render_opts

            if fast_mode:
                sec_start = max(float(c["start"]) - 3.0, 0.0)
                sec_end = float(c["end"]) + 3.0
                sec_dir = config.CACHE_DIR if cache_on else work
                sec_dir.mkdir(parents=True, exist_ok=True)
                sec_mp4 = sec_dir / f"sec_{job.id}_{i}.mp4"
                job.set("render", base, f"Downloading clip {i} of {len(picks)}...")
                download_section(job, src_in, sec_start, sec_end, sec_mp4, tier)
                clip_src = sec_mp4
                clip_offset = sec_start
                sec_scenes = _scenes_for_clip(
                    job, sec_mp4, str(o.get("layout", "fit")),
                    max(0.0, float(c["start"]) - sec_start),
                    max(2.0, float(c["end"]) - sec_start),
                    progress=lambda f, i=i, base=base: job.set(
                        "render", base, f"Detecting scene cuts for clip {i} of {len(picks)}... {int(f * 100)}%"
                    ),
                )
                clip_render_opts = {
                    **render_opts,
                    "has_audio": render.has_audio(str(sec_mp4)),
                    "scenes": sec_scenes,
                }
                if not (translate_to and translate_to != "English") and o.get("subs", True):
                    clip_render_words, aligned = _maybe_align_section_words(
                        job, sec_mp4, clip_render_words, float(c["start"]), float(c["end"]),
                        tier, hw, settings, glossary, whisper_name,
                    )
                    clip_offset_words = not aligned
                else:
                    clip_offset_words = True
                if clip_offset_words:
                    clip_render_words = [
                        {**w, "start": max(0.0, w["start"] - sec_start), "end": max(0.05, w["end"] - sec_start)}
                        for w in clip_render_words
                    ]

            r_start = max(0.0, float(c["start"]) - clip_offset)
            r_end = max(r_start + 2.0, float(c["end"]) - clip_offset)
            if not fast_mode:
                clip_scenes = _scenes_for_clip(
                    job, clip_src, str(o.get("layout", "fit")), r_start, r_end,
                    cached_scenes=scenes,
                    progress=lambda f, i=i, base=base: job.set(
                        "render", base, f"Detecting scene cuts for clip {i} of {len(picks)}... {int(f * 100)}%"
                    ),
                )
                clip_render_opts = {**clip_render_opts, "scenes": clip_scenes}
            job.set("render", base, f"Editing clip {i} of {len(picks)}...")
            out = folder / f"{i:02d}_{slug(m['title'])}.mp4"
            render.render_clip(str(clip_src), str(out), r_start, r_end, clip_render_words, m["hook"], clip_render_opts, tier, work, job,
                               on_progress=lambda f, i=i, base=base, span=span:
                               job.set("render", base + span * f, f"Editing clip {i} of {len(picks)}... {int(f * 100)}%"))
            s0 = max(r_start - render.LEAD_IN, 0.0)
            e0 = r_end + render.TAIL
            clip_words = [w for w in clip_render_words if w["start"] >= s0 - 0.01 and w["end"] <= e0 + 0.01]
            clip_item = {
                "file": out.relative_to(out_root).as_posix(),
                "path": str(out),
                "title": m["title"],
                "hook": m["hook"],
                "description": m["description"],
                "tags": ", ".join(m["tags"]),
                "start": c["start"],
                "end": c["end"],
                "source": c.get("source", "auto"),
                "score": c.get("score", 0),
                "layout": o.get("layout", "fit"),
                "style": o.get("style", "hormozi"),
                "color": o.get("color", "auto"),
                "translate_to": translate_to,
                "caption_text": " ".join(w["word"].strip() for w in clip_words if w["word"].strip()),
                "src_path": str(clip_src) if (cache_on or is_local) else "",
                "src_offset": round(clip_offset, 3),
                "transcript_cache_path": job.transcript_cache_path,
            }
            if "ai_score" in c:
                clip_item["ai_score"] = c["ai_score"]
            if any(k in c for k in ("hook", "payoff", "standalone", "emotion")):
                clip_item["scores"] = {k: c[k] for k in ("hook", "payoff", "standalone", "emotion") if k in c}
            clips.append(clip_item)
            job.clips = list(clips)

        _write_manifests(folder, clips)
        job.folder = str(folder)
        job.set("done", 1.0, f"Done! {len(clips)} clips are ready.")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def load_job_transcript(job) -> dict:
    tr = Path(job.transcript_cache_path) if job.transcript_cache_path else None
    if not tr or not tr.is_file():
        raise FileNotFoundError("Transcript is no longer available. Re-run the job to generate it.")
    data = json.loads(tr.read_text(encoding="utf-8"))
    is_fast = bool(getattr(job, "fast_mode", False) or data.get("fast_mode")
                   or any(float(c.get("src_offset") or 0.0) > 0 for c in getattr(job, "clips", []) if isinstance(c, dict)))
    full_src_ok = bool(job.src_path and Path(job.src_path).is_file() and not is_fast)
    any_src_ok = bool(full_src_ok or (is_fast and getattr(job, "source", "")))
    return {
        "segments": data.get("segments", []),
        "words": data.get("words", []),
        "duration": float(data.get("duration", 0.0)),
        "source_available": any_src_ok,
        "full_source_available": full_src_ok,
        "fast_mode": is_fast,
        "transcript_available": True,
    }


def _merge_edited_words(all_words: list[dict], start: float, end: float, edited_text: str) -> list[dict]:
    """Map edited caption words back onto original word timestamps inside [start - LEAD_IN, end + TAIL]."""
    s0 = max(start - render.LEAD_IN, 0.0)
    e0 = end + render.TAIL
    orig = [w for w in all_words if w["start"] >= s0 - 0.01 and w["end"] <= e0 + 0.01]
    tokens = [t for t in re.split(r"\s+", edited_text.strip()) if t]
    if not tokens:
        return []
    if not orig:
        step = max((e0 - s0) / len(tokens), 0.1)
        return [{"word": t, "start": round(s0 + i * step, 3), "end": round(s0 + (i + 0.85) * step, 3)}
                for i, t in enumerate(tokens)]

    orig_norm = [re.sub(r"\W+", "", w["word"].lower()) for w in orig]
    new_norm = [re.sub(r"\W+", "", t.lower()) for t in tokens]
    sm = difflib.SequenceMatcher(None, orig_norm, new_norm)
    mapped: list[dict] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for oi, nj in zip(range(i1, i2), range(j1, j2)):
                mapped.append({"word": tokens[nj], "start": orig[oi]["start"], "end": orig[oi]["end"]})
        elif tag == "replace" and (i2 - i1) == (j2 - j1):
            for oi, nj in zip(range(i1, i2), range(j1, j2)):
                mapped.append({"word": tokens[nj], "start": orig[oi]["start"], "end": orig[oi]["end"]})
        elif tag in ("replace", "insert"):
            t_start = orig[i1]["start"] if i1 < len(orig) else (orig[-1]["end"] if orig else s0)
            t_end = orig[i2 - 1]["end"] if (i2 > i1 and i2 - 1 < len(orig)) else min(e0, t_start + 0.4 * (j2 - j1))
            if t_end <= t_start:
                t_end = t_start + 0.35 * max(1, j2 - j1)
            span = (t_end - t_start) / max(1, j2 - j1)
            for k, nj in enumerate(range(j1, j2)):
                mapped.append({"word": tokens[nj], "start": round(t_start + k * span, 3),
                               "end": round(t_start + (k + 0.85) * span, 3)})
    return mapped


def rerender_clip(job, idx: int, start: float, end: float, hook: str | None = None,
                  style: str | None = None, layout: str | None = None, color: str | None = None,
                  edited_text: str | None = None, words_override: list[dict] | None = None,
                  translate_to: str | None = None) -> dict:
    """Re-render one existing clip with updated trim/style/hook/captions, leaving other clips untouched."""
    if idx < 0 or idx >= len(job.clips):
        raise IndexError("Clip index out of range")
    clip = dict(job.clips[idx])
    tr = load_job_transcript(job)
    if end - start < 2.0:
        raise ValueError("Clip must be at least 2 seconds long.")

    src_file = str(clip.get("src_path") or job.src_path or "")
    src_off = float(clip.get("src_offset") or 0.0)
    is_fast = bool(tr.get("fast_mode") or src_off > 0.0)
    has_url = bool(re.match(r"^https?://", str(getattr(job, "source", "") or "")))

    need_sec = False
    if src_file and Path(src_file).is_file():
        if src_off > 0.0:
            cur_dur = media_duration(Path(src_file))
            if float(start) < src_off - 0.05 or (cur_dur > 0 and float(end) > src_off + cur_dur + 0.05):
                need_sec = True
    elif is_fast and has_url:
        need_sec = True
    else:
        raise FileNotFoundError("Source video was cleaned up. Re-download to edit.")

    if need_sec and not has_url:
        raise FileNotFoundError("Source video was cleaned up. Re-download to edit.")

    settings = config.load_settings()
    tier = hardware.TIERS.get(settings.get("tier") or "") or hardware.TIERS["lite"]
    cache_on = bool(settings.get("cache_enabled", True))
    new_hook = clip["hook"] if hook is None else hook.strip()
    new_style = style or clip.get("style") or job.opts.get("style", "hormozi")
    new_layout = layout or clip.get("layout") or job.opts.get("layout", "fit")
    new_color = color or clip.get("color") or job.opts.get("color", "auto")
    new_translate = str(clip.get("translate_to") or job.opts.get("translate_to") or ""
                        if translate_to is None else translate_to).strip()

    work = config.WORK_DIR / f"re_{job.id}_{uuid.uuid4().hex[:6]}"
    work.mkdir(parents=True, exist_ok=True)
    target = Path(clip["path"])
    tmp_out = work / target.name
    words = tr["words"]
    words_already_offset = False
    try:
        if need_sec:
            sec_s = max(float(start) - 3.0, 0.0)
            sec_e = float(end) + 3.0
            dl_target = (config.CACHE_DIR / f"sec_{job.id}_{idx + 1}.mp4") if cache_on else (work / f"sec_{job.id}_{idx + 1}.mp4")
            dl_target.parent.mkdir(parents=True, exist_ok=True)
            dl_tmp = work / f"sec_dl_{uuid.uuid4().hex[:6]}.mp4"
            download_section(job, job.source, sec_s, sec_e, dl_tmp, tier)
            if dl_tmp != dl_target:
                shutil.move(str(dl_tmp), str(dl_target))
            src_file = str(dl_target)
            src_off = sec_s
            clip["src_path"] = src_file if cache_on else ""
            clip["src_offset"] = round(src_off, 3)

        if words_override is not None:
            render_words = words_override
        elif edited_text is not None:
            render_words = _merge_edited_words(words, start, end, edited_text)
        elif new_translate and new_translate != "English":
            llm_model = ollama_mgr.effective_llm(tier, settings)
            if llm_model:
                wpl = int(job.opts.get("words_per_line", 3))
                render_words = translate.translate_clip_words(
                    words, start, end, wpl, new_translate, tier, model_override=llm_model,
                )
                ollama_mgr.unload(llm_model)
            else:
                render_words = words
        elif need_sec and job.opts.get("subs", True):
            render_words, words_already_offset = _maybe_align_section_words(
                job, Path(src_file), words, float(start), float(end),
                tier, hardware.detect(), settings, str(job.opts.get("glossary", "")),
                models.effective_whisper(tier, settings),
            )
        else:
            render_words = words

        if src_off > 0.0 and not words_already_offset:
            render_words = [
                {**w, "start": max(0.0, w["start"] - src_off), "end": max(0.05, w["end"] - src_off)}
                for w in render_words
            ]

        r_start = max(0.0, float(start) - src_off)
        r_end = max(r_start + 2.0, float(end) - src_off)
        clip_scenes = _scenes_for_clip(
            job, Path(src_file), new_layout, r_start, r_end,
            cached_scenes=(tr.get("scenes", []) if src_off == 0.0 else None),
        )
        render_opts = {
            **job.opts,
            "style": new_style,
            "layout": new_layout,
            "color": new_color,
            "translate_to": new_translate,
            "scenes": clip_scenes,
            "has_audio": render.has_audio(src_file),
            "force_cpu_encode": bool(settings.get("force_cpu_encode", False)),
        }
        render.render_clip(src_file, str(tmp_out), r_start, r_end, render_words, new_hook, render_opts, tier, work)
        os.replace(str(tmp_out), str(target))
        tmp_srt = tmp_out.with_suffix(".srt")
        if tmp_srt.is_file():
            os.replace(str(tmp_srt), str(target.with_suffix(".srt")))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    s0 = max(r_start - render.LEAD_IN, 0.0)
    e0 = r_end + render.TAIL
    used_words = [w for w in render_words if w["start"] >= s0 - 0.01 and w["end"] <= e0 + 0.01]
    clip.update({
        "start": round(float(start), 2),
        "end": round(float(end), 2),
        "hook": new_hook,
        "style": new_style,
        "layout": new_layout,
        "color": new_color,
        "translate_to": new_translate,
        "caption_text": edited_text.strip() if edited_text is not None else " ".join(
            w["word"].strip() for w in used_words if w["word"].strip()
        ),
    })
    job.clips[idx] = clip
    if job.folder:
        _write_manifests(Path(job.folder), job.clips)
    return clip


def update_clip_metadata(job, idx: int, title: str | None = None, hook: str | None = None,
                         description: str | None = None, tags: str | None = None) -> dict:
    """Persist user edits to title/hook/description/tags into job.clips, clips.json, and upload_info.txt."""
    if idx < 0 or idx >= len(job.clips):
        raise IndexError("Clip index out of range")
    clip = dict(job.clips[idx])
    if title is not None:
        clip["title"] = title.strip()
    if hook is not None:
        clip["hook"] = hook.strip()
    if description is not None:
        clip["description"] = description
    if tags is not None:
        clip["tags"] = tags.strip()
    job.clips[idx] = clip
    if job.folder:
        _write_manifests(Path(job.folder), job.clips)
    return clip


def create_custom_clip(job, start: float, end: float, title: str = "", hook: str = "") -> int:
    """Create and render a manual clip from [start, end] using cached full source or Fast YouTube section download."""
    tr = load_job_transcript(job)
    if end - start < 3.0 or end - start > 180.0:
        raise ValueError("Custom clip length must be between 3 and 180 seconds.")

    is_fast = bool(tr.get("fast_mode") or any(float(c.get("src_offset") or 0.0) > 0 for c in getattr(job, "clips", []) if isinstance(c, dict)))
    full_src = str(job.src_path or "")
    has_full = bool(full_src and Path(full_src).is_file() and not is_fast)
    has_url = bool(re.match(r"^https?://", str(getattr(job, "source", "") or "")))
    if not has_full and not (is_fast and has_url):
        raise FileNotFoundError("Source video was cleaned up. Re-download to edit.")

    settings = config.load_settings()
    tier = hardware.TIERS.get(settings.get("tier") or "") or hardware.TIERS["lite"]
    cache_on = bool(settings.get("cache_enabled", True))
    segs, words = tr["segments"], tr["words"]
    chosen = [s for s in segs if s["end"] >= start and s["start"] <= end]
    excerpt = _seg_text(chosen) or f"Clip from {start:.0f}s to {end:.0f}s"

    source_url = job.source if has_url else ""
    translate_to = str(job.opts.get("translate_to") or "").strip()
    llm_model = ollama_mgr.effective_llm(tier, settings)
    render_words = words
    words_already_offset = False
    try:
        if llm_model:
            ollama_mgr.ensure_running()
        meta = metadata.write(tier, excerpt, job.title, job.uploader, str(job.opts.get("focus", "")),
                              source_url, model_override=llm_model)
        if translate_to and translate_to != "English" and job.opts.get("subs", True) and llm_model:
            wpl = int(job.opts.get("words_per_line", 3))
            render_words = translate.translate_clip_words(words, start, end, wpl, translate_to, tier, model_override=llm_model)
    finally:
        if llm_model:
            ollama_mgr.unload(llm_model)

    if title and title.strip():
        meta["title"] = title.strip()[:100]
    if hook and hook.strip():
        meta["hook"] = hook.strip()[:80]

    out_root = Path(settings["output_dir"])
    folder = Path(job.folder) if job.folder else (out_root / safe_name(job.title or "video"))
    folder.mkdir(parents=True, exist_ok=True)
    idx = len(job.clips) + 1
    out = folder / f"{idx:02d}_{slug(meta['title'])}.mp4"
    while out.exists():
        idx += 1
        out = folder / f"{idx:02d}_{slug(meta['title'])}.mp4"

    work = config.WORK_DIR / f"custom_{job.id}_{uuid.uuid4().hex[:6]}"
    work.mkdir(parents=True, exist_ok=True)
    src_file = full_src if has_full else ""
    src_offset = 0.0
    try:
        cached_sc = tr.get("scenes", []) if has_full else None
        if not has_full:
            sec_s = max(float(start) - 3.0, 0.0)
            sec_e = float(end) + 3.0
            sec_dir = config.CACHE_DIR if cache_on else work
            sec_dir.mkdir(parents=True, exist_ok=True)
            sec_mp4 = sec_dir / f"sec_{job.id}_c{idx}.mp4"
            download_section(job, job.source, sec_s, sec_e, sec_mp4, tier)
            src_file = str(sec_mp4)
            src_offset = sec_s
            if not (translate_to and translate_to != "English") and job.opts.get("subs", True):
                render_words, words_already_offset = _maybe_align_section_words(
                    job, sec_mp4, render_words, float(start), float(end),
                    tier, hardware.detect(), settings, str(job.opts.get("glossary", "")),
                    models.effective_whisper(tier, settings),
                )

        if src_offset > 0.0 and not words_already_offset:
            render_words = [
                {**w, "start": max(0.0, w["start"] - src_offset), "end": max(0.05, w["end"] - src_offset)}
                for w in render_words
            ]

        r_start = max(0.0, float(start) - src_offset)
        r_end = max(r_start + 2.0, float(end) - src_offset)
        clip_scenes = _scenes_for_clip(
            job, Path(src_file), str(job.opts.get("layout", "fit")), r_start, r_end,
            cached_scenes=cached_sc,
        )
        render_opts = {
            **job.opts,
            "scenes": clip_scenes,
            "has_audio": render.has_audio(src_file),
            "force_cpu_encode": bool(settings.get("force_cpu_encode", False)),
        }
        render.render_clip(src_file, str(out), r_start, r_end, render_words, meta["hook"], render_opts, tier, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    s0 = max(r_start - render.LEAD_IN, 0.0)
    e0 = r_end + render.TAIL
    clip_words = [w for w in render_words if w["start"] >= s0 - 0.01 and w["end"] <= e0 + 0.01]
    stored_src = str(src_file) if (has_full or cache_on) else ""
    clip_item = {
        "file": out.relative_to(out_root).as_posix(),
        "path": str(out),
        "title": meta["title"],
        "hook": meta["hook"],
        "description": meta["description"],
        "tags": ", ".join(meta["tags"]),
        "start": round(float(start), 2),
        "end": round(float(end), 2),
        "source": "manual",
        "score": 0,
        "layout": job.opts.get("layout", "fit"),
        "style": job.opts.get("style", "hormozi"),
        "color": job.opts.get("color", "auto"),
        "translate_to": translate_to,
        "caption_text": " ".join(w["word"].strip() for w in clip_words if w["word"].strip()),
        "src_path": stored_src,
        "src_offset": round(src_offset, 3),
        "transcript_cache_path": job.transcript_cache_path,
    }
    job.clips.append(clip_item)
    job.folder = str(folder)
    _write_manifests(folder, job.clips)
    return len(job.clips) - 1
