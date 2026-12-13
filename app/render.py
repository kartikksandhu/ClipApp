"""Turn a time range of the source video into a finished vertical clip (ffmpeg + ASS subtitles)."""
import os
import random
import re
import subprocess
import threading
from pathlib import Path

from . import config, tools

LEAD_IN = 0.25   # seconds added before the chosen start (avoids cutting the first word)
TAIL = 0.45      # seconds added after the chosen end (avoids cutting the last word)


def ts(t):
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


STYLES = {
    "hormozi": {
        "label": "Bold Impact",
        "tag": "Viral Gold",
        "font_size": 86,
        "sub_primary": "&H00FFFFFF",
        "sub_active": "&H0000FFFF",
        "sub_outline_c": "&H00000000",
        "sub_back": "&H80000000",
        "sub_border": 1,
        "sub_outline": 9,
        "sub_shadow": 3,
        "uppercase": True,
        "hook_primary": "&H00000000",
        "hook_outline_c": "&H0000D4FF",
        "hook_border": 3,
        "hook_outline": 20,
        "bar_color": "0xFFD400",
        "vf": "eq=contrast=1.05:saturation=1.10",
        "word_pop": False,
    },
    "neon": {
        "label": "Neon Pill",
        "tag": "Stream & Gaming",
        "font_size": 80,
        "sub_primary": "&H00FFFFFF",
        "sub_active": "&H00FFF000",
        "sub_outline_c": "&HAA0D0E14",
        "sub_back": "&H00000000",
        "sub_border": 3,
        "sub_outline": 16,
        "sub_shadow": 0,
        "uppercase": True,
        "hook_primary": "&H00000000",
        "hook_outline_c": "&H00FFF000",
        "hook_border": 3,
        "hook_outline": 20,
        "bar_color": "0x00F0FF",
        "vf": "eq=contrast=1.06:saturation=1.16",
        "word_pop": True,
    },
    "fire": {
        "label": "Retention Red",
        "tag": "High Energy",
        "font_size": 88,
        "sub_primary": "&H00FFFFFF",
        "sub_active": "&H004BD732",
        "sub_outline_c": "&H00000000",
        "sub_back": "&H90000000",
        "sub_border": 1,
        "sub_outline": 10,
        "sub_shadow": 4,
        "uppercase": True,
        "hook_primary": "&H00FFFFFF",
        "hook_outline_c": "&H00303BFF",
        "hook_border": 3,
        "hook_outline": 20,
        "bar_color": "0xFF3B30",
        "vf": "eq=contrast=1.08:saturation=1.18",
        "word_pop": True,
    },
    "minimal": {
        "label": "Clean Editorial",
        "tag": "Podcast & Tech",
        "font_size": 72,
        "sub_primary": "&H00F8F8FA",
        "sub_active": "&H00F8BD38",
        "sub_outline_c": "&H00121216",
        "sub_back": "&H70000000",
        "sub_border": 1,
        "sub_outline": 5,
        "sub_shadow": 2,
        "uppercase": False,
        "hook_primary": "&H00FFFFFF",
        "hook_outline_c": "&HCC181A20",
        "hook_border": 3,
        "hook_outline": 18,
        "bar_color": "0x38BDF8",
        "vf": "eq=contrast=1.03:saturation=1.06",
        "word_pop": False,
    },
    "cinema": {
        "label": "Cinema Warm",
        "tag": "Storytelling",
        "font_size": 74,
        "sub_primary": "&H00E8F4FA",
        "sub_active": "&H0000B8FF",
        "sub_outline_c": "&H0008080A",
        "sub_back": "&H90000000",
        "sub_border": 1,
        "sub_outline": 6,
        "sub_shadow": 3,
        "uppercase": False,
        "hook_primary": "&H00FFFFFF",
        "hook_outline_c": "&HCC0A0A0D",
        "hook_border": 3,
        "hook_outline": 18,
        "bar_color": "0xFFB800",
        "vf": "eq=contrast=1.10:saturation=0.90:brightness=-0.02",
        "word_pop": False,
    },
    "boxed": {
        "label": "Podcast Box",
        "tag": "Clean Card",
        "font_size": 72,
        "sub_primary": "&H00FFFFFF",
        "sub_active": "&H0000D4FF",
        "sub_outline_c": "&H90000000",
        "sub_back": "&H90000000",
        "sub_border": 3,
        "sub_outline": 14,
        "sub_shadow": 0,
        "uppercase": False,
        "hook_primary": "&H00000000",
        "hook_outline_c": "&H0000D4FF",
        "hook_border": 3,
        "hook_outline": 18,
        "bar_color": "0x00D4FF",
        "vf": "eq=contrast=1.04:saturation=1.05",
        "word_pop": False,
    },
}

COLORS = {
    "none": "",
    "vivid": "eq=saturation=1.3:contrast=1.08",
    "cinematic": "eq=saturation=0.85:contrast=1.12,vignette",
    "bw": "hue=s=0,eq=contrast=1.1",
}

EMPH = {
    "never", "always", "secret", "mistake", "million", "billion", "free", "worst",
    "best", "stop", "truth", "money", "wrong", "crazy", "insane", "biggest", "nobody",
}


def is_emph(word: str, extra=()) -> bool:
    t = re.sub(r"[^\w']", "", word.lower())
    return bool(t) and (any(c.isdigit() for c in t) or t in EMPH or t in extra)


def clean(w, uppercase=True):
    w = w.strip()
    if uppercase:
        w = w.upper()
    w = w.replace("{", "").replace("}", "").replace("\\", "")
    return w.replace(",", "").replace(".", "").replace(";", "").replace(":", "")


def make_groups(words, n):
    """Group words into caption lines; also break at sentence ends."""
    n = max(int(n), 1)
    groups, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= n or w["word"].strip()[-1:] in ".?!":
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def make_ass(words, sub_y, hook, hook_y, n, cta="", dur=0.0, style="hormozi", emph=()):
    st = STYLES.get(style, STYLES["hormozi"])
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Montserrat,{st['font_size']},{st['sub_primary']},{st['sub_primary']},{st['sub_outline_c']},{st['sub_back']},-1,0,0,0,100,100,1,0,{st['sub_border']},{st['sub_outline']},{st['sub_shadow']},5,40,40,0,1
Style: Hook,Montserrat,56,{st['hook_primary']},{st['hook_primary']},{st['hook_outline_c']},&H00000000,-1,0,0,0,100,100,0,0,{st['hook_border']},{st['hook_outline']},0,5,90,90,0,1
Style: Cta,Montserrat,52,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,7,2,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if hook:
        h = hook.replace("{", "").replace("}", "").replace("\\", "")
        h = h.replace("\r", " ").replace("\n", " ").strip()
        if st["uppercase"]:
            h = h.upper()
        lines.append(
            f"Dialogue: 1,{ts(0.15)},{ts(3.2)},Hook,,0,0,0,,"
            f"{{\\an5\\pos(540,{hook_y})\\fad(200,300)\\fscx90\\fscy90\\t(0,200,\\fscx100\\fscy100)}}{h}"
        )
    for group in make_groups(words, n):
        for i, w in enumerate(group):
            start = w["start"]
            end = group[i + 1]["start"] if i + 1 < len(group) else w["end"]
            end = max(end, start + 0.08)
            parts = []
            for j, x in enumerate(group):
                txt = clean(x["word"], uppercase=st["uppercase"])
                if not txt:
                    continue
                if j == i:
                    parts.append(f"{{\\c{st['sub_active']}&}}" + txt + f"{{\\c{st['sub_primary']}&}}")
                elif is_emph(x["word"], emph):
                    parts.append(f"{{\\c&H00A5FF&\\fscx112\\fscy112}}" + txt + f"{{\\c{st['sub_primary']}&\\fscx100\\fscy100}}")
                else:
                    parts.append(txt)
            if not parts:
                continue
            if st["word_pop"]:
                pop = "\\fscx108\\fscy108\\t(0,85,\\fscx100\\fscy100)"
            else:
                pop = "\\fscx85\\fscy85\\t(0,90,\\fscx100\\fscy100)" if i == 0 else ""
            lines.append(
                f"Dialogue: 0,{ts(start)},{ts(end)},Sub,,0,0,0,,{{\\an5\\pos(540,{sub_y}){pop}}}"
                + " ".join(parts)
            )
    if cta and dur > 6:
        c = cta.replace("{", "").replace("}", "").replace("\\", "").replace("\n", " ").strip()
        lines.append(f"Dialogue: 1,{ts(dur - 2.3)},{ts(dur - 0.15)},Cta,,0,0,0,,"
                     f"{{\\an5\\pos(540,1465)\\fad(250,250)}}{c}")
    return head + "\n".join(lines) + "\n"


def ff_path(p) -> str:
    """Escape a file path for use inside an ffmpeg filter (works with Windows drive letters)."""
    return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def keep_intervals(words, dur, max_gap=0.6, pad=0.12):
    """Words (times relative to the clip start) -> pieces (a, b) to keep; long pauses are cut out."""
    cuts = []
    for x, y in zip(words, words[1:]):
        if y["start"] - x["end"] > max_gap:
            cuts.append((x["end"] + pad, y["start"] - pad))
    keep, t = [], 0.0
    for c0, c1 in cuts:
        keep.append((t, c0))
        t = c1
    keep.append((t, dur))
    return [(a, b) for a, b in keep if b - a > 0.05]


def remap(t, ivs):
    """Time in the original clip -> time in the trimmed clip."""
    acc = 0.0
    for a, b in ivs:
        if t < a:
            return acc
        if t <= b:
            return acc + (t - a)
        acc += b - a
    return acc


def pre_graph(ivs, audio):
    """Cut the kept pieces and join them. Produces [vc] (and [ac] when there is audio)."""
    n = len(ivs)
    if n == 1:
        return "[0:v]null[vc];" + ("[0:a]anull[ac];" if audio else "")
    g = f"[0:v]split={n}" + "".join(f"[sv{i}]" for i in range(n)) + ";"
    if audio:
        g += f"[0:a]asplit={n}" + "".join(f"[sa{i}]" for i in range(n)) + ";"
    for i, (a, b) in enumerate(ivs):
        g += f"[sv{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[tv{i}];"
        if audio:
            g += f"[sa{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[ta{i}];"
    g += "".join(f"[tv{i}]" + (f"[ta{i}]" if audio else "") for i in range(n))
    g += f"concat=n={n}:v=1:a={1 if audio else 0}[vc]" + ("[ac];" if audio else ";")
    return g


def has_audio(src: str) -> bool:
    import subprocess
    p = subprocess.run([tools.find_ffmpeg(), "-hide_banner", "-i", str(src)], capture_output=True, text=True,
                       errors="replace", **tools.popen_kwargs())
    return "Audio:" in (p.stderr or "")


def punch_times(ivs, total, extra=(), alt=True):
    """Zoom windows in output time: alternate at cuts (and every 7s), plus short zooms at `extra` times."""
    wins = []
    if alt:
        marks, t = [0.0], 0.0
        for a, b in ivs:
            t += b - a
            while t - marks[-1] > 7:
                marks.append(marks[-1] + 5)
            if t - marks[-1] >= 2:
                marks.append(t)
        marks.append(total)
        wins = [(marks[i], marks[i + 1]) for i in range(1, len(marks) - 1, 2)]
    wins += [(x, min(x + 0.9, total)) for x in extra]
    wins.sort()
    return "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in wins), [a for a, _ in wins]


def list_music(music_dir: Path | None = None) -> list[str]:
    d = Path(music_dir) if music_dir else config.MUSIC_DIR
    if not d.is_dir():
        return []
    return sorted(f.name for f in d.iterdir()
                  if f.is_file() and f.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg"))


def pick_music(name: str, music_dir: Path | None = None) -> str:
    d = Path(music_dir) if music_dir else config.MUSIC_DIR
    files = list_music(d)
    if not name or not files:
        return ""
    if name == "auto":
        return str(d / random.choice(files))
    n = os.path.basename(name)
    return str(d / n) if n in files else ""


def _yunet_path() -> str | None:
    p = tools.bundle_dir() / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
    return str(p) if p.is_file() else None


def _cascade_path() -> str | None:
    import cv2
    cand = Path(getattr(getattr(cv2, "data", None), "haarcascades", "") or "") / "haarcascade_frontalface_default.xml"
    if cand.is_file():
        return str(cand)
    for alt in (
        tools.bundle_dir() / "assets" / "models" / "haarcascade_frontalface_default.xml",
        tools.bundle_dir() / "cv2" / "data" / "haarcascade_frontalface_default.xml",
    ):
        if alt.is_file():
            return str(alt)
    return None


def _load_face_detector(cv2):
    """Prefer YuNet (FaceDetectorYN) for profile/glasses/low-light accuracy; fall back to Haar cascade."""
    yp = _yunet_path()
    if yp and hasattr(cv2, "FaceDetectorYN"):
        try:
            det = cv2.FaceDetectorYN.create(yp, "", (480, 270), 0.5, 0.3, 5)
            return "yunet", det
        except Exception:
            pass
    cp = _cascade_path()
    if cp:
        casc = cv2.CascadeClassifier(cp)
        if not casc.empty():
            return "haar", casc
    return None, None


def face_expr(path: str, s0: float, dur: float, ivs) -> str | None:
    """ffmpeg crop-x expression that follows the main face (times remapped to the trimmed clip)."""
    try:
        import cv2
        kind, det = _load_face_detector(cv2)
        if not det:
            return None
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return None
        pts, t, step = [], 0.0, max(0.5, min(1.0, dur / 50))
        try:
            while t < dur:
                cap.set(cv2.CAP_PROP_POS_MSEC, (s0 + t) * 1000)
                ok, fr = cap.read()
                if ok and fr is not None:
                    h, w = fr.shape[:2]
                    if w > 0 and h > 0:
                        th = max(1, int(h * 480 / w))
                        resized = cv2.resize(fr, (480, th))
                        if kind == "yunet":
                            det.setInputSize((480, th))
                            _, faces = det.detect(resized)
                            if faces is not None and len(faces):
                                best = max(faces, key=lambda r: float(r[2]) * float(r[3]))
                                if best[2] > 0:
                                    cx = (float(best[0]) + float(best[2]) / 2.0) / 480.0
                                    pts.append((t, max(0.0, min(1.0, cx))))
                        else:
                            g = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
                            faces = det.detectMultiScale(g, 1.2, 5, minSize=(30, 30))
                            if len(faces):
                                x, _, fw, _ = max(faces, key=lambda r: r[2] * r[3])
                                pts.append((t, max(0.0, min(1.0, (x + fw / 2) / 480.0))))
                t += step
        finally:
            cap.release()
    except Exception:
        return None
    if len(pts) < 3:
        return None
    cs = [c for _, c in pts]
    k = [(remap(pts[i][0], ivs), sum(cs[max(i - 2, 0):i + 3]) / len(cs[max(i - 2, 0):i + 3]))
         for i in range(len(pts))]
    expr = f"{k[-1][1]:.3f}"
    for (t0, c0), (t1, c1) in reversed(list(zip(k, k[1:]))):
        if t1 > t0:
            expr = f"if(lt(t,{t1:.2f}),{c0:.3f}+({c1 - c0:.3f})*(t-{t0:.2f})/{t1 - t0:.2f},{expr})"
    return f"min(max(({expr})*iw-ow/2,0),iw-ow)"


def build_layout(o: dict, src="[vc]", trackx=None):
    """Vertical 1080x1920 layout. Returns (graph ending in [s], y position of the hook title)."""
    layout = o.get("layout", "fit")
    if layout == "stack":
        cam = o.get("cam", "br")
        cw, ch = float(o.get("cam_w", 0.25)), float(o.get("cam_h", 0.25))
        fx = 1 - cw if cam[1] == "r" else 0
        fy = 1 - ch if cam[0] == "b" else 0
        return (
            f"{src}split=2[a][b];"
            f"[a]crop=iw*{cw}:ih*{ch}:iw*{fx}:ih*{fy},"
            "scale=1080:640:force_original_aspect_ratio=increase,crop=1080:640[cam];"
            "[b]crop=ih*1080/1280:ih,scale=1080:1280[game];"
            "[cam][game]vstack[s];"
        ), 640
    if layout == "zoom":
        if o.get("bg", "blur") == "black":
            return (
                f"{src}scale=-2:1350,crop='min(iw,1080)':1350,"
                "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black[s];"
            ), 220
        return (
            f"{src}split=2[bg][fg];"
            "[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
            "boxblur=6:2,scale=1080:1920,eq=brightness=-0.15[bgb];"
            "[fg]scale=-2:1350,crop='min(iw,1080)':1350[fgs];"
            "[bgb][fgs]overlay=(W-w)/2:(H-h)/2[s];"
        ), 220
    if layout == "fit":
        if o.get("bg", "blur") == "blur":
            return (
                f"{src}split=2[bg][fg];"
                "[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                "boxblur=6:2,scale=1080:1920,eq=brightness=-0.12[bgb];"
                "[fg]scale=1080:1920:force_original_aspect_ratio=decrease[fgs];"
                "[bgb][fgs]overlay=(W-w)/2:(H-h)/2[s];"
            ), 480
        return (f"{src}scale=1080:1920:force_original_aspect_ratio=decrease,"
                "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black[s];"), 480
    cx = float(o.get("cx", 0.5))
    x = f"'{trackx}'" if trackx else f"(iw-ih*9/16)*{cx}"
    return f"{src}crop=ih*9/16:ih:{x}:0,scale=1080:1920[s];", 300


_ENC_LOCK = threading.Lock()
_BEST_ENCODER: str | None = None


def _video_codec_args(enc: str, tier) -> list[str]:
    if enc == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(tier.crf + 2)]
    if enc == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", str(tier.crf + 3)]
    if enc == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "balanced", "-qp_i", str(tier.crf + 2), "-qp_p", str(tier.crf + 3)]
    return ["-c:v", "libx264", "-preset", tier.preset, "-crf", str(tier.crf)]


def _best_encoder() -> str:
    """Probe hardware H.264 encoders at 1080x1920 and cache the fastest working one."""
    global _BEST_ENCODER
    with _ENC_LOCK:
        if _BEST_ENCODER is not None:
            return _BEST_ENCODER
        ff = tools.find_ffmpeg()
        try:
            listed = subprocess.run(
                [ff, "-hide_banner", "-encoders"],
                capture_output=True, text=True, timeout=10, errors="replace", **tools.popen_kwargs(),
            ).stdout or ""
        except Exception:
            listed = ""
        for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
            if enc not in listed:
                continue
            vargs = {
                "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"],
                "h264_qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23"],
                "h264_amf": ["-c:v", "h264_amf", "-quality", "balanced", "-qp_i", "23", "-qp_p", "23"],
            }[enc]
            try:
                r = subprocess.run(
                    [ff, "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "lavfi", "-i", "color=c=black:s=1080x1920:r=30:d=0.1",
                     "-frames:v", "2", "-pix_fmt", "yuv420p"] + vargs + ["-f", "null", "-"],
                    capture_output=True, text=True, timeout=15, errors="replace", **tools.popen_kwargs(),
                )
                if r.returncode == 0:
                    _BEST_ENCODER = enc
                    return enc
            except Exception:
                pass
        _BEST_ENCODER = "libx264"
        return _BEST_ENCODER


def render_clip(src: str, out: str, start: float, end: float, words: list, hook: str,
                opts: dict, tier, work: Path, job=None, on_progress=lambda f: None):
    """words: [{word,start,end}] with times relative to the SOURCE video. Returns the output path."""
    s0 = max(start - LEAD_IN, 0.0)
    dur = (end + TAIL) - s0
    if dur <= 1:
        raise ValueError("Clip is too short")
    audio = opts["has_audio"] if "has_audio" in opts else has_audio(src)

    rel = []
    for w in words:
        if w["start"] >= s0 - 0.01 and w["end"] <= s0 + dur + 0.01:
            rel.append({"word": w["word"], "start": max(w["start"] - s0, 0.0), "end": max(w["end"] - s0, 0.05)})

    # cut dead air between sentences (never trims a clip down to almost nothing)
    ivs = [(0.0, dur)]
    if opts.get("trim_silence", True) and len(rel) > 5:
        gap = max(float(opts.get("max_gap", 0.6)), 0.3)
        for _ in range(3):
            ivs = keep_intervals(rel, dur, gap)
            if len(ivs) <= 40:
                break
            gap += 0.3
        if sum(b - a for a, b in ivs) < 12:
            ivs = [(0.0, dur)]
    dur_out = sum(b - a for a, b in ivs)
    if len(ivs) > 1:
        rel = [{"word": w["word"], "start": remap(w["start"], ivs), "end": remap(w["end"], ivs)} for w in rel]

    style_key = opts.get("style", "hormozi")
    st = STYLES.get(style_key, STYLES["hormozi"])
    emph = {k.strip().lower() for k in str(opts.get("keywords", "")).split(",") if k.strip()}
    trackx = face_expr(src, s0, dur, ivs) if (opts.get("track") and opts.get("layout", "fit") == "center") else None
    layout, hook_y = build_layout(opts, trackx=trackx)
    sub_y = int(opts.get("sub_y") or (1320 if opts.get("layout", "fit") == "fit" else 1360))

    switches = []
    punch_in = bool(opts.get("punch_in", False))
    emph_zoom = bool(opts.get("emph_zoom", False))
    if punch_in or emph_zoom:
        ex, last = [], -9.0
        for w in (rel if emph_zoom else ()):
            if is_emph(w["word"], emph) and w["start"] - last > 4.0:
                ex.append(w["start"])
                last = w["start"]
        times, switches = punch_times(ivs, dur_out, ex, punch_in)
        if times:
            layout += ("[s]split[p0][p1];[p1]scale=1166:2074,crop=1080:1920[pz];"
                       f"[p0][pz]overlay=enable='{times}'[sp];")

    ass = Path(work) / (Path(out).stem + ".ass")
    ass.write_text(make_ass(rel if opts.get("subs", True) else [], sub_y, hook, hook_y,
                            opts.get("words_per_line", 3), opts.get("cta", ""), dur_out,
                            style=style_key, emph=emph), encoding="utf-8")

    fade_out = max(dur_out - 0.3, 0)
    sub = f"subtitles='{ff_path(ass)}':fontsdir='{ff_path(tools.fonts_dir())}'"
    color_opt = opts.get("color", "auto")
    vf_raw = st.get("vf", "") if color_opt in ("auto", "", None) else COLORS.get(color_opt, "")
    vf = f",{vf_raw}" if vf_raw else ""
    post = f"setsar=1{vf},{sub},fade=t=in:d=0.3,fade=t=out:st={fade_out:.2f}:d=0.3"
    v_in = "[sp]" if "[sp]" in layout else "[s]"
    if opts.get("bar", True):
        tail = (f"{v_in}{post}[v0];color=c={st['bar_color']}:s=1080x12[bar];"
                f"[v0][bar]overlay=x='-w+w*t/{dur_out:.2f}':y=0:shortest=1[v]")
    else:
        tail = f"{v_in}{post}[v]"
    fc = pre_graph(ivs, audio) + layout + tail
    maps = ["-map", "[v]"]
    music_in = []
    if audio:   # voice clean-up, optional music & whoosh SFX, and dynamic loudness levelling
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        fc += f";[ac]highpass=f=70,acompressor=threshold=0.125:ratio=3:attack=5:release=80,{fmt}[va]"
        ins = "[va]"
        mp = pick_music(str(opts.get("music", "")).strip())
        if mp:
            mvol = max(0.0, min(float(opts.get("music_vol", 0.12)), 1.0))
            music_in = ["-stream_loop", "-1", "-i", mp]
            fc += (f";[1:a]{fmt},atrim=duration={dur_out:.2f},volume={mvol},"
                   f"afade=t=in:d=1,afade=t=out:st={max(dur_out - 1.5, 0):.2f}:d=1.2[mu]")
            ins += "[mu]"
        if opts.get("sfx") and switches:
            svol = max(0.0, min(float(opts.get("sfx_vol", 0.5)), 1.5))
            for k, t_sw in enumerate(switches[:12]):
                ms = max(0, int(t_sw * 1000))
                fc += (f";anoisesrc=d=0.4:c=pink:r=48000:a=0.6,bandpass=f=2000:w=1800,"
                       f"afade=t=in:d=0.2,afade=t=out:st=0.2:d=0.2,volume={svol},"
                       f"adelay={ms}:all=1,{fmt}[fx{k}]")
                ins += f"[fx{k}]"
        n_ins = ins.count("[")
        fc += f";{ins}amix=inputs={n_ins}:duration=first:normalize=0[mix]" if n_ins > 1 else ";[va]anull[mix]"
        fc += f";[mix]dynaudnorm=f=150:g=15:p=0.9:m=10,afade=t=in:d=0.3,afade=t=out:st={fade_out:.2f}:d=0.3[aout]"
        maps += ["-map", "[aout]"]

    force_cpu = bool(opts.get("force_cpu_encode", False))
    enc = "libx264" if force_cpu else _best_encoder()

    def build_cmd(codec_name: str) -> list[str]:
        c = [tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-y",
             "-ss", f"{s0:.2f}", "-t", f"{dur:.2f}", "-i", src] + music_in + ["-filter_complex", fc] + maps + [
             "-t", f"{dur_out:.2f}", "-r", "30", "-pix_fmt", "yuv420p"] + _video_codec_args(codec_name, tier)
        if audio:
            c += ["-c:a", "aac", "-b:a", "160k"]
        c += ["-movflags", "+faststart", out]
        return c

    def on_line(line):
        if line.startswith("out_time_ms="):
            try:
                on_progress(min(int(line.split("=")[1]) / 1e6 / dur_out, 1.0))
            except (ValueError, ZeroDivisionError):
                pass

    try:
        rc, tail_lines = tools.run_stream(build_cmd(enc), on_line, job)
        if (rc != 0 or not os.path.exists(out)) and enc != "libx264" and not (job and job.cancelled):
            if job is not None:
                job.log(f"Hardware encoder {enc} failed, falling back to CPU (libx264)...")
            rc, tail_lines = tools.run_stream(build_cmd("libx264"), on_line, job)
    finally:
        try:
            os.remove(ass)
        except OSError:
            pass
    if rc != 0 or not os.path.exists(out):
        msg = "\n".join(l for l in tail_lines if "=" not in l.split(" ")[0])[-600:]
        raise RuntimeError(f"Rendering failed: {msg}")
    return out
