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


def sub_font_for_text(words, hook: str = "", translate_to: str = "") -> str:
    """Pick a bundled font that covers the script in the clip's captions."""
    if translate_to == "Hindi":
        return "Noto Sans Devanagari"
    sample = hook + " " + " ".join(w.get("word", "") for w in words[:40])
    if any("\u0900" <= ch <= "\u097f" for ch in sample):
        return "Noto Sans Devanagari"
    return "Montserrat"


def make_groups(words, n):
    """Group words into caption lines; also break at sentence ends."""
    n = max(int(n), 1)
    groups, cur = [], []
    for w in words:
        if w.get("is_group"):
            if cur:
                groups.append(cur)
                cur = []
            groups.append([w])
            continue
        cur.append(w)
        if len(cur) >= n or w["word"].strip()[-1:] in ".?!":
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def _srt_ts(t: float) -> str:
    ms_total = int(round(max(float(t), 0.0) * 1000))
    h, rem = divmod(ms_total, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def make_srt(words, n: int) -> str:
    """Build a SubRip (.srt) transcript from caption word timings (post-remap)."""
    cues = []
    idx = 1
    for group in make_groups(words, n):
        if len(group) == 1 and group[0].get("is_group"):
            raw = str(group[0].get("word", ""))
            start = float(group[0]["start"])
            end = max(float(group[0]["end"]), start + 0.08)
        else:
            raw = " ".join(str(w.get("word", "")).strip() for w in group if str(w.get("word", "")).strip())
            start = float(group[0]["start"])
            end = max(float(group[-1]["end"]), start + 0.08)
        txt = " ".join(raw.replace("{", "").replace("}", "").replace("\\N", " ").split())
        if not txt:
            continue
        cues.append(f"{idx}\n{_srt_ts(start)} --> {_srt_ts(end)}\n{txt}")
        idx += 1
    return ("\n\n".join(cues) + "\n") if cues else ""


def make_ass(words, sub_y, hook, hook_y, n, cta="", dur=0.0, style="hormozi", emph=(), sub_font="Montserrat"):
    st = STYLES.get(style, STYLES["hormozi"])
    hook_font = sub_font if any("\u0900" <= ch <= "\u097f" for ch in (hook or "")) else "Montserrat"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{sub_font},{st['font_size']},{st['sub_primary']},{st['sub_primary']},{st['sub_outline_c']},{st['sub_back']},-1,0,0,0,100,100,1,0,{st['sub_border']},{st['sub_outline']},{st['sub_shadow']},5,40,40,0,1
Style: Hook,{hook_font},56,{st['hook_primary']},{st['hook_primary']},{st['hook_outline_c']},&H00000000,-1,0,0,0,100,100,0,0,{st['hook_border']},{st['hook_outline']},0,5,90,90,0,1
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
        if len(group) == 1 and group[0].get("is_group"):
            g0 = group[0]
            txt = clean(g0["word"], uppercase=st["uppercase"])
            if not txt:
                continue
            start = float(g0["start"])
            end = max(float(g0["end"]), start + 0.08)
            pop = "\\fscx104\\fscy104\\t(0,90,\\fscx100\\fscy100)"
            lines.append(
                f"Dialogue: 0,{ts(start)},{ts(end)},Sub,,0,0,0,,"
                f"{{\\an5\\pos(540,{sub_y}){pop}\\c{st['sub_active']}&}}{txt}"
            )
            continue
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
            det = cv2.FaceDetectorYN.create(yp, "", (480, 270), 0.65, 0.3, 5)
            return "yunet", det
        except Exception:
            pass
    cp = _cascade_path()
    if cp:
        casc = cv2.CascadeClassifier(cp)
        if not casc.empty():
            return "haar", casc
    return None, None


def track_face_centers(samples: list[tuple[float, list[tuple[float, float]]]],
                       cuts: list[float] | tuple[float, ...] = (),
                       dead_zone: float = 0.10) -> list[tuple[float, float]]:
    """Convert raw per-timestamp face detections [(t_out, [(cx, area), ...])] into crop keyframes.

    - Prefers speaker continuity (nearest to previous center unless a new face is >1.6x larger for 2 samples).
    - Holds still inside `dead_zone` and requires 2 consecutive out-of-zone samples before panning.
    - Emits hold keyframes before moves and step jumps at scene `cuts` instead of sliding.
    """
    if not samples:
        return []
    ordered_cuts = sorted(c for c in cuts if c > 0.0)
    buckets: list[tuple[float, list]] = []
    cur_start = 0.0
    cur_bucket: list = []
    cut_idx = 0
    for t_out, faces in sorted(samples, key=lambda x: x[0]):
        while cut_idx < len(ordered_cuts) and t_out >= ordered_cuts[cut_idx]:
            if cur_bucket:
                buckets.append((cur_start, cur_bucket))
                cur_bucket = []
            cur_start = ordered_cuts[cut_idx]
            cut_idx += 1
        cur_bucket.append((t_out, faces))
    if cur_bucket:
        buckets.append((cur_start, cur_bucket))

    keyframes: list[tuple[float, float]] = []
    for b_idx, (cut_t, bucket) in enumerate(buckets):
        prev_cx: float | None = None
        locked_cx: float | None = None
        last_hold_t: float | None = None
        switch_cand = 0
        move_cand = 0
        scene_kfs: list[tuple[float, float]] = []
        for t_out, faces in bucket:
            if not faces:
                continue
            if prev_cx is None or len(faces) == 1:
                cx = max(faces, key=lambda f: f[1])[0]
                switch_cand = 0
            else:
                nearest = min(faces, key=lambda f: abs(f[0] - prev_cx))
                largest = max(faces, key=lambda f: f[1])
                if largest[0] == nearest[0] or largest[1] <= nearest[1] * 1.6:
                    cx = nearest[0]
                    switch_cand = 0
                else:
                    switch_cand += 1
                    if switch_cand >= 2:
                        cx = largest[0]
                        switch_cand = 0
                    else:
                        cx = nearest[0]
            prev_cx = cx
            if locked_cx is None:
                locked_cx = cx
                scene_kfs.append((t_out, locked_cx))
            elif abs(cx - locked_cx) >= dead_zone:
                move_cand += 1
                if move_cand >= 2:
                    if last_hold_t is not None and last_hold_t > scene_kfs[-1][0] + 0.002 and t_out > last_hold_t + 0.002:
                        scene_kfs.append((last_hold_t, locked_cx))
                    locked_cx = cx
                    scene_kfs.append((t_out, locked_cx))
                    move_cand = 0
            else:
                move_cand = 0
            last_hold_t = t_out

        if not scene_kfs:
            continue
        if keyframes and b_idx > 0:
            # Snap cleanly at the scene cut instead of sliding from the previous speaker
            jump_t = max(keyframes[-1][0] + 0.001, min(cut_t, scene_kfs[0][0] - 0.001))
            if jump_t > keyframes[-1][0] and jump_t < scene_kfs[0][0]:
                keyframes.append((jump_t, keyframes[-1][1]))
                keyframes.append((scene_kfs[0][0], scene_kfs[0][1]))
                scene_kfs = scene_kfs[1:]
        keyframes.extend(scene_kfs)
    return keyframes


def face_expr(path: str, s0: float, dur: float, ivs, scenes=()) -> str | None:
    """ffmpeg crop-x expression that follows the active face (scene-aware, dead-zoned, remapped)."""
    try:
        import cv2
        kind, det = _load_face_detector(cv2)
        if not det:
            return None
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return None

        cuts_rel = sorted(float(sc) - s0 for sc in (scenes or ()) if s0 + 0.5 < float(sc) < s0 + dur - 0.5)
        base_step = max(0.5, min(1.0, dur / 50))
        times_set: set[float] = set()
        t = 0.0
        while t < dur:
            times_set.add(round(t, 3))
            t += base_step
        # Extra post-cut samples to handle ~0.5s fps=2 scene detection tolerance
        for sc in cuts_rel:
            for dt in (0.15, 0.40, 0.65):
                if 0.0 <= sc + dt < dur:
                    times_set.add(round(sc + dt, 3))
        pending = sorted(times_set)

        samples: list[tuple[float, list[tuple[float, float]]]] = []
        last_primary_cx: float | None = None
        seen_extra: set[float] = set()
        try:
            idx = 0
            while idx < len(pending):
                t = pending[idx]
                idx += 1
                cap.set(cv2.CAP_PROP_POS_MSEC, (s0 + t) * 1000)
                ok, fr = cap.read()
                if not ok or fr is None:
                    continue
                h, w = fr.shape[:2]
                if w <= 0 or h <= 0:
                    continue
                th = max(1, int(h * 480 / w))
                resized = cv2.resize(fr, (480, th))
                frame_area = 480.0 * th
                faces_out: list[tuple[float, float]] = []
                if kind == "yunet":
                    det.setInputSize((480, th))
                    _, faces = det.detect(resized)
                    if faces is not None:
                        for r in faces:
                            area = float(r[2]) * float(r[3])
                            if r[2] > 0 and area >= 0.002 * frame_area:
                                cx = max(0.0, min(1.0, (float(r[0]) + float(r[2]) / 2.0) / 480.0))
                                faces_out.append((cx, area))
                else:
                    g = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
                    faces = det.detectMultiScale(g, 1.2, 5, minSize=(30, 30))
                    for x, _, fw, fh_box in faces:
                        area = float(fw) * float(fh_box)
                        if area >= 0.002 * frame_area:
                            faces_out.append((max(0.0, min(1.0, (x + fw / 2) / 480.0)), area))

                samples.append((remap(t, ivs), faces_out))
                if faces_out:
                    top_cx = max(faces_out, key=lambda f: f[1])[0]
                    # Sample faster around abrupt position jumps so speaker switches settle quickly
                    if (last_primary_cx is not None and abs(top_cx - last_primary_cx) > 0.18
                            and round(t + 0.25, 3) not in seen_extra and t + 0.25 < dur):
                        extra_t = round(t + 0.25, 3)
                        seen_extra.add(extra_t)
                        pending.insert(idx, extra_t)
                    last_primary_cx = top_cx
        finally:
            cap.release()
    except Exception:
        return None

    cuts_out = [remap(sc, ivs) for sc in cuts_rel]
    k = track_face_centers(samples, cuts=cuts_out)
    if len(k) < 2:
        return None
    expr = f"{k[-1][1]:.3f}"
    for (t0, c0), (t1, c1) in reversed(list(zip(k, k[1:]))):
        if t1 > t0:
            expr = f"if(lt(t,{t1:.2f}),{c0:.3f}+({c1 - c0:.3f})*(t-{t0:.2f})/{t1 - t0:.2f},{expr})"
    return f"min(max(({expr})*iw-ow/2,0),iw-ow)"


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def _stdev(vals: list[float]) -> float:
    if len(vals) < 2:
        return 0.0
    mean = sum(vals) / len(vals)
    return (sum((x - mean) ** 2 for x in vals) / len(vals)) ** 0.5


def split2_plan(src: str, s0: float, dur: float, ivs, scenes=()) -> dict:
    """Detect stable left/right speaker positions per scene for split2; fall back to center/zoom if unstable."""
    import cv2

    cuts = sorted(float(sc) - s0 for sc in (scenes or ()) if s0 + 0.5 < float(sc) < s0 + dur - 0.5)
    raw_scenes = []
    prev = 0.0
    for c in cuts:
        raw_scenes.append((prev, c))
        prev = c
    raw_scenes.append((prev, dur))

    det_info = None
    scene_entries = []
    try:
        det_info = _load_face_detector(cv2)
        if not det_info:
            return {"fallback": "zoom"}
        kind, det = det_info
        cap = cv2.VideoCapture(str(src))
        if not cap.isOpened():
            return {"fallback": "zoom"}
        try:
            for sa, sb in raw_scenes:
                span = sb - sa
                if span < 0.2:
                    continue
                n_samples = min(8, max(3, int(span / 0.8)))
                step = span / (n_samples + 1)
                left_xs, right_xs, single_xs = [], [], []
                for k in range(1, n_samples + 1):
                    t = sa + k * step
                    cap.set(cv2.CAP_PROP_POS_MSEC, (s0 + t) * 1000.0)
                    ok, fr = cap.read()
                    if not ok or fr is None:
                        continue
                    fh, fw = fr.shape[:2]
                    th = max(2, int(round(fh * 480 / fw)))
                    resized = cv2.resize(fr, (480, th))
                    frame_area = 480.0 * th
                    boxes = []
                    if kind == "yunet":
                        det.setInputSize((480, th))
                        _, faces = det.detect(resized)
                        if faces is not None:
                            for r in faces:
                                area = float(r[2]) * float(r[3])
                                if r[2] > 0 and area >= 0.002 * frame_area:
                                    cx = max(0.0, min(1.0, (float(r[0]) + float(r[2]) / 2.0) / 480.0))
                                    boxes.append((area, cx))
                    else:
                        g = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
                        faces = det.detectMultiScale(g, 1.2, 5, minSize=(30, 30))
                        for x, _, w_box, h_box in faces:
                            area = float(w_box) * float(h_box)
                            if area >= 0.002 * frame_area:
                                cx = max(0.0, min(1.0, (x + w_box / 2.0) / 480.0))
                                boxes.append((area, cx))
                    if len(boxes) >= 2:
                        top2 = sorted(boxes, key=lambda b: b[0], reverse=True)[:2]
                        top2.sort(key=lambda b: b[1])
                        lx, rx = top2[0][1], top2[1][1]
                        if (rx - lx) >= 0.20 and lx < 0.55 and rx > 0.45:
                            left_xs.append(lx)
                            right_xs.append(rx)
                        single_xs.append(max(boxes, key=lambda b: b[0])[1])
                    elif len(boxes) == 1:
                        single_xs.append(boxes[0][1])

                out_a = remap(sa, ivs)
                out_b = remap(sb, ivs)
                if out_b - out_a < 0.05:
                    continue
                if (len(left_xs) >= max(2, n_samples // 2)
                        and _stdev(left_xs) <= 0.10 and _stdev(right_xs) <= 0.10):
                    scene_entries.append({
                        "start": out_a, "end": out_b, "mode": "split",
                        "lx": _median(left_xs), "rx": _median(right_xs),
                    })
                elif len(single_xs) >= 2 and _stdev(single_xs) <= 0.14:
                    scene_entries.append({
                        "start": out_a, "end": out_b, "mode": "single",
                        "cx": _median(single_xs),
                    })
                else:
                    scene_entries.append({"start": out_a, "end": out_b, "mode": "fallback", "cx": 0.5})
        finally:
            cap.release()
    except Exception:
        return {"fallback": "zoom"}

    if not scene_entries:
        return {"fallback": "zoom"}
    if not any(s["mode"] == "split" for s in scene_entries):
        singles = [s["cx"] for s in scene_entries if s["mode"] == "single"]
        if singles:
            return {"fallback": "center", "cx": _median(singles)}
        return {"fallback": "zoom"}
    return {"fallback": None, "scenes": scene_entries}


def _split2_pair(src: str, lx: float, rx: float, out_tag: str) -> str:
    return (
        f"{src}split=2[{out_tag}t][{out_tag}b];"
        f"[{out_tag}t]crop=ih*9/8:ih:'min(max(iw*{lx:.3f}-ow/2,0),iw-ow)':0,scale=1080:960[{out_tag}st];"
        f"[{out_tag}b]crop=ih*9/8:ih:'min(max(iw*{rx:.3f}-ow/2,0),iw-ow)':0,scale=1080:960[{out_tag}sb];"
        f"[{out_tag}st][{out_tag}sb]vstack[{out_tag}];"
    )


def build_layout(o: dict, src="[vc]", trackx=None, split_plan=None):
    """Vertical 1080x1920 layout. Returns (graph ending in [s], y position of the hook title)."""
    layout = o.get("layout", "fit")
    if layout == "split2":
        if split_plan and split_plan.get("fallback") == "center":
            o2 = {**o, "layout": "center", "cx": split_plan.get("cx", o.get("cx", 0.5))}
            return build_layout(o2, src=src, trackx=trackx)
        if split_plan and split_plan.get("fallback") == "zoom":
            return build_layout({**o, "layout": "zoom"}, src=src)
        sc_list = (split_plan or {}).get("scenes") or []
        if len(sc_list) <= 1:
            sc0 = sc_list[0] if sc_list else {"lx": 0.25, "rx": 0.75}
            return _split2_pair(src, sc0.get("lx", 0.25), sc0.get("rx", 0.75), "s"), 960
        n_sc = len(sc_list)
        g = f"{src}split={n_sc}" + "".join(f"[sc{i}]" for i in range(n_sc)) + ";"
        for i, sc in enumerate(sc_list):
            ta, tb = sc["start"], sc["end"]
            g += f"[sc{i}]trim=start={ta:.3f}:end={tb:.3f},setpts=PTS-STARTPTS[sct{i}];"
            if sc["mode"] == "split":
                g += _split2_pair(f"[sct{i}]", sc["lx"], sc["rx"], f"seg{i}")
            elif sc["mode"] == "single":
                cx = sc.get("cx", 0.5)
                g += f"[sct{i}]crop=ih*9/16:ih:(iw-ih*9/16)*{cx:.3f}:0,scale=1080:1920[seg{i}];"
            else:
                g += (
                    f"[sct{i}]split=2[zbg{i}][zfg{i}];"
                    f"[zbg{i}]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                    f"boxblur=6:2,scale=1080:1920,eq=brightness=-0.15[zbgb{i}];"
                    f"[zfg{i}]scale=-2:1350,crop='min(iw,1080)':1350[zfgs{i}];"
                    f"[zbgb{i}][zfgs{i}]overlay=(W-w)/2:(H-h)/2[seg{i}];"
                )
        g += "".join(f"[seg{i}]" for i in range(n_sc)) + f"concat=n={n_sc}:v=1:a=0[s];"
        return g, 960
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
            rel.append({**w, "start": max(w["start"] - s0, 0.0), "end": max(w["end"] - s0, 0.05)})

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
        rel = [{**w, "start": remap(w["start"], ivs), "end": remap(w["end"], ivs)} for w in rel]

    style_key = opts.get("style", "hormozi")
    st = STYLES.get(style_key, STYLES["hormozi"])
    emph = {k.strip().lower() for k in str(opts.get("keywords", "")).split(",") if k.strip()}
    split_plan = None
    trackx = None
    clip_scenes = opts.get("scenes") or ()
    if opts.get("layout", "fit") == "split2":
        split_plan = split2_plan(src, s0, dur, ivs, scenes=clip_scenes)
        if split_plan.get("fallback") == "center" and opts.get("track", True):
            trackx = face_expr(src, s0, dur, ivs, scenes=clip_scenes)
    elif opts.get("track") and opts.get("layout", "fit") == "center":
        trackx = face_expr(src, s0, dur, ivs, scenes=clip_scenes)
    layout, hook_y = build_layout(opts, trackx=trackx, split_plan=split_plan)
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
    sub_font = sub_font_for_text(rel, hook, str(opts.get("translate_to") or ""))
    ass.write_text(make_ass(rel if opts.get("subs", True) else [], sub_y, hook, hook_y,
                            opts.get("words_per_line", 3), opts.get("cta", ""), dur_out,
                            style=style_key, emph=emph, sub_font=sub_font), encoding="utf-8")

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
    if audio:   # voice clean-up, optional sidechain-ducked music & whoosh SFX, and dynamic loudness levelling
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        fc += f";[ac]highpass=f=70,acompressor=threshold=0.125:ratio=3:attack=5:release=80,{fmt}[va]"
        mp = pick_music(str(opts.get("music", "")).strip())
        if mp:
            mvol = max(0.0, min(float(opts.get("music_vol", 0.12)), 1.0))
            duck_vol = min(max(mvol * 1.4, mvol), 1.0)
            music_in = ["-stream_loop", "-1", "-i", mp]
            fc += (f";[va]asplit=2[va_mix][va_sc]"
                   f";[1:a]{fmt},atrim=duration={dur_out:.2f},volume={duck_vol:.3f},"
                   f"afade=t=in:d=1,afade=t=out:st={max(dur_out - 1.5, 0):.2f}:d=1.2[mu]"
                   f";[mu][va_sc]sidechaincompress=threshold=0.05:ratio=3.5:attack=25:release=350[mu_duck]")
            ins = "[va_mix][mu_duck]"
        else:
            ins = "[va]"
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
    if opts.get("subs", True) and rel:
        try:
            srt_text = make_srt(rel, opts.get("words_per_line", 3))
            if srt_text:
                Path(out).with_suffix(".srt").write_text(srt_text, encoding="utf-8")
        except OSError:
            pass
    return out
