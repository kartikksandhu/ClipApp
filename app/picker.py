"""Choose the best moments: local AI model when available, smart speech+loudness scoring otherwise."""
import inspect
import re

from . import ollama_mgr

MIN_SCORE = 6.5

CLIP_SCHEMA = {
    "type": "object",
    "required": ["clips"],
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["first_line", "last_line", "hook", "payoff", "standalone", "emotion"],
                "properties": {
                    "first_line": {"type": "integer"},
                    "last_line": {"type": "integer"},
                    "hook": {"type": "integer"},
                    "payoff": {"type": "integer"},
                    "standalone": {"type": "integer"},
                    "emotion": {"type": "integer"},
                },
            },
        }
    },
}

HOOK_WORDS = {
    "secret", "never", "always", "biggest", "worst", "best", "crazy", "insane", "mistake", "mistakes",
    "truth", "nobody", "everyone", "actually", "wrong", "stop", "why", "how", "learn", "changed",
    "million", "billion", "free", "easy", "hard", "problem", "reason", "lesson", "wait", "wow",
    "unbelievable", "shocking", "honestly", "literally", "imagine", "fail", "failed", "win", "won",
}
BAD_OPEN = re.compile(
    r"^\W*(hi|hello|hey|welcome|good (morning|evening|afternoon)|so,? (today|in this)|in this video|thanks for|"
    r"thank you for|don't forget|like and|subscribe|um+|uh+)\b", re.I)
SENTENCE_END = re.compile(r"[.?!…][\"')\]]?\s*$")

SYSTEM = ("You are a senior short-form video editor who has cut hundreds of viral Shorts, Reels and TikToks from "
          "podcasts, interviews, streams and tutorials. You pick moments people watch to the end, share and comment "
          "on. You are strict: weak moments are never returned. Respond with JSON only.")


# ---------- helpers ----------

def _seg_text(segs):
    return " ".join(s["text"].strip() for s in segs).strip()


def _title_from(text, limit=70):
    text = re.sub(r"\s+", " ", text).strip()
    m = re.match(r"(.+?[.?!])(\s|$)", text)
    t = m.group(1) if m and len(m.group(1)) >= 12 else text
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(",;:- ") + "…"
    return t[:1].upper() + t[1:] if t else "Highlight"


def _overlap(a, b):
    return a["start"] < b["end"] and a["end"] > b["start"]


def _energy_at(energy, a, b):
    """Mean z-score and peak of per-second loudness between a and b."""
    if not energy:
        return 0.0, 0.0
    i, j = max(int(a), 0), min(int(b) + 1, len(energy))
    if j <= i:
        return 0.0, 0.0
    chunk = energy[i:j]
    return sum(chunk) / len(chunk), max(chunk)


def normalise_energy(rms):
    """Per-second RMS list -> z-scores (so 'loud for this video' is positive)."""
    if not rms:
        return []
    n = len(rms)
    mean = sum(rms) / n
    sd = (sum((x - mean) ** 2 for x in rms) / n) ** 0.5 or 1.0
    return [(x - mean) / sd for x in rms]


# ---------- snapping the AI's rough timestamps to real sentence boundaries ----------

def snap(c, segs, min_len, max_len):
    if not segs:
        return None
    if "first_line" in c and "last_line" in c:
        try:
            i = int(c["first_line"])
            j = int(c["last_line"])
        except (TypeError, ValueError):
            return None
        if i < 0 or j < i or j >= len(segs):
            return None
    else:
        try:
            s, e = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            return None
        if e <= s:
            return None
        i = min(range(len(segs)), key=lambda k: abs(segs[k]["start"] - s))
        j = min(range(len(segs)), key=lambda k: abs(segs[k]["end"] - e))
        j = max(i, j)
    start = segs[i]["start"]
    while segs[j]["end"] - start < min_len and j + 1 < len(segs):       # grow until long enough
        j += 1
    while segs[j]["end"] - start > max_len and j > i:                   # shrink until short enough
        j -= 1
    for _ in range(2):                                                  # finish the sentence if possible
        if SENTENCE_END.search(segs[j]["text"].strip()) or j + 1 >= len(segs) or segs[j + 1]["end"] - start > max_len:
            break
        j += 1
    end = segs[j]["end"]
    dur = end - start
    if dur < min_len * 0.7 or dur > max_len * 1.08:
        return None
    out = dict(c)
    out.update(start=round(start, 2), end=round(end, 2), i=i, j=j)
    return out


def _dedupe(cands, n, already=()):
    picked = []
    for c in sorted(cands, key=lambda c: c.get("score", 0), reverse=True):
        if not any(_overlap(c, p) for p in list(already) + picked):
            picked.append(c)
        if len(picked) >= n:
            break
    return picked


# ---------- heuristic picker (no AI model needed) ----------

def heuristic_candidates(segs, energy, min_len, max_len):
    target = (min_len + max_len) / 2
    cands = []
    for i, first in enumerate(segs):
        start, j = first["start"], i
        while j + 1 < len(segs) and segs[j]["end"] - start < target:
            j += 1
        end = segs[j]["end"]
        dur = end - start
        if dur < min_len * 0.7 or dur > max_len:
            continue
        window = segs[i:j + 1]
        text = _seg_text(window)
        words = re.findall(r"[A-Za-z']+", text.lower())
        if len(words) < 12:
            continue
        density = len(words) / dur
        hooks = sum(1 for w in words if w in HOOK_WORDS)
        punct = text.count("?") * 1.0 + text.count("!") * 1.2
        digits = len(re.findall(r"\d+", text))
        mean_e, peak_e = _energy_at(energy, start, end)
        score = (min(density, 4.0) * 0.8 + min(hooks, 6) * 0.7 + min(punct, 5) * 0.5 + min(digits, 3) * 0.3
                 + 1.2 * mean_e + max(peak_e, 0) * 0.3 - (2.0 if BAD_OPEN.match(first["text"].strip()) else 0.0))
        cands.append({"start": round(start, 2), "end": round(end, 2), "i": i, "j": j,
                      "score": round(score, 3), "source": "auto"})
    return cands


def heuristic_pick(segs, energy, n, min_len, max_len):
    return _dedupe(heuristic_candidates(segs, energy, min_len, max_len), n)


# ---------- AI picker ----------

def make_windows(segs, window, overlap):
    """Overlapping windows of consecutive segments, so a good moment is never cut by a window edge."""
    out, i = [], 0
    while i < len(segs):
        t0, j = segs[i]["start"], i
        while j + 1 < len(segs) and segs[j + 1]["end"] - t0 <= window:
            j += 1
        out.append(segs[i:j + 1])
        if j >= len(segs) - 1:
            break
        next_start = segs[j]["end"] - overlap
        k = i + 1
        while k < j and segs[k]["start"] < next_start:
            k += 1
        i = max(k, i + 1)
    return out


def prompt_a(win, per, min_len, max_len, focus="", video_title="", uploader="", base_idx=0):
    lines = "\n".join(
        f"#{s.get('_idx', base_idx + k)} [{s['start']:.1f}-{s['end']:.1f}] {s['text'].strip()}"
        for k, s in enumerate(win)
    )
    ctx = (f'\nVideo title: "{video_title}"' + (f" by {uploader}" if uploader else "") + ".") if video_title else ""
    prefer = f"PREFER moments about: {focus}.\n" if focus else ""
    return f'''You are choosing clips for YouTube Shorts from a transcript.{ctx}

Each line is: #number [start-end] text   (times in seconds)

LOOK FOR: a surprising or counter-intuitive claim, a story with tension and a turn, a confession or mistake, a heated opinion or disagreement, a genuinely funny exchange, or a concrete number or method people would save.
REJECT: greetings, intros and outros, sponsor reads, subscribe requests, small talk, setup with no payoff, and openings that point back ("that", "like I said", "and so", "as I said").

A clip is consecutive lines, {min_len} to {max_len} seconds long.
- first_line: the #number of the sentence that grabs attention (skip any warm-up before it).
- last_line: the #number where the payoff lands (never end mid-thought).
{prefer}
Rate each from 0 to 10, honestly and differently from each other:
- hook: would the first sentence stop a scroll?
- payoff: does it deliver a clear ending?
- standalone: understandable with zero context?
- emotion: surprise, humour, anger or inspiration?

Return at most {per} clips, or an empty list if there are no strong moments.

Return only JSON matching the schema:
{{"clips":[{{"first_line":<int>,"last_line":<int>,"hook":<0-10>,"payoff":<0-10>,"standalone":<0-10>,"emotion":<0-10>}}]}}

TRANSCRIPT:
{lines}'''


def _ai_score(c: dict) -> float | None:
    """Compute weighted 4-axis score (0-10), or fall back to single `score` field."""
    axes = ("hook", "payoff", "standalone", "emotion")
    if all(k in c for k in axes):
        try:
            vals = [max(0.0, min(10.0, float(c[k]))) for k in axes]
        except (TypeError, ValueError):
            return None
        return 0.40 * vals[0] + 0.25 * vals[1] + 0.20 * vals[2] + 0.15 * vals[3]
    try:
        return float(c["score"])
    except (KeyError, TypeError, ValueError):
        return None


def _near_scene(t: float, scenes) -> bool:
    return any(abs(s - t) <= 1.5 for s in (scenes or ()))


def _call_chat_json(model: str, system: str, user: str, num_ctx: int):
    fn = ollama_mgr.chat_json
    sig = inspect.signature(fn)
    if "format_schema" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    ):
        return fn(model, system, user, num_ctx, temperature=0.2, format_schema=CLIP_SCHEMA)
    return fn(model, system, user, num_ctx)


def llm_pick(segs, energy, tier, min_len, max_len, focus="", video_title="", uploader="",
             progress=lambda f, m: None, cancelled=lambda: False, n: int = 3,
             scenes=(), min_score: float = MIN_SCORE, model_override: str | None = None):
    model = model_override or ollama_mgr.effective_llm(tier)
    if not model:
        return []
    indexed = [{**s, "_idx": idx} for idx, s in enumerate(segs)]
    chunk_s = getattr(tier, "chunk_seconds", 0) or 240
    max_chunks = getattr(tier, "max_llm_chunks", 0) or 6
    overlap = max(30, chunk_s // 7)
    windows = make_windows(indexed, chunk_s, overlap)
    # Only spend AI time on the most promising windows (big speed-up on weaker PCs)
    ranked = []
    for idx, w in enumerate(windows):
        best = max((c["score"] for c in heuristic_candidates(w, energy, min_len, max_len)), default=-99)
        ranked.append((best, idx))
    keep = sorted(idx for _, idx in sorted(ranked, reverse=True)[:max_chunks])
    per = 3 if getattr(tier, "key", "") in ("lite", "basic") else 4
    ctx = ollama_mgr.effective_num_ctx(tier)
    min_chunks = min(len(keep), max(2, n))
    found = []
    for k, idx in enumerate(keep):
        if cancelled():
            break
        progress(k / max(len(keep), 1), f"AI is reading part {k + 1} of {len(keep)}...")
        try:
            with ollama_mgr.cancellable(cancelled):
                data = _call_chat_json(
                    model, SYSTEM,
                    prompt_a(windows[idx], per, min_len, max_len, focus, video_title, uploader),
                    ctx,
                )
        except ollama_mgr.Cancelled:
            raise
        except Exception:
            continue
        clips = data.get("clips", []) if isinstance(data, dict) else []
        for c in (clips if isinstance(clips, list) else []):
            if not isinstance(c, dict):
                continue
            ai = _ai_score(c)
            if ai is None or ai < min_score:
                continue
            sn = snap(c, segs, min_len, max_len)
            if not sn:
                continue
            sn.pop("_idx", None)
            mean_e, _ = _energy_at(energy, sn["start"], sn["end"])
            score = ai + 0.5 * mean_e
            if BAD_OPEN.match(segs[sn["i"]]["text"].strip()):
                score -= 2.0
            if SENTENCE_END.search(segs[sn["j"]]["text"].strip()):
                score += 0.3
            if _near_scene(sn["start"], scenes) or _near_scene(sn["end"], scenes):
                score += 0.3
            sn.update(score=round(score, 3), ai_score=round(ai, 2), source="ai")
            found.append(sn)
        # Early exit once we have inspected the top chunks and already have enough strong non-overlapping clips
        if k + 1 >= min_chunks:
            strong = _dedupe([c for c in found if c["score"] >= 8.0], n)
            if len(strong) >= n:
                break
    return found


def pick_clips(segs, energy, tier, n, min_len, max_len, focus="", video_title="", uploader="",
               progress=lambda f, m: None, cancelled=lambda: False, scenes=(), min_score: float = MIN_SCORE,
               model_override: str | None = None, on_warn=None):
    """Returns up to n clips sorted by start time. The AI is strict, so it may return fewer than n."""
    model = model_override or ollama_mgr.effective_llm(tier)
    ai = []
    if model:
        try:
            ollama_mgr.ensure_running()
            ai = llm_pick(segs, energy, tier, min_len, max_len, focus, video_title, uploader,
                          progress, cancelled, n=n, scenes=scenes, min_score=min_score, model_override=model)
        except ollama_mgr.Cancelled:
            raise
        except Exception as exc:
            if on_warn:
                on_warn(f"AI moment selection failed ({exc}); using Auto Pick fallback.")
            ai = []
    picked = _dedupe(ai, n)
    # safety net: no AI (Lite) or the AI found nothing -> score by speech patterns + loudness
    need = n - len(picked) if (not model or not picked) else min(n, 2) - len(picked)
    if need > 0:
        picked += _dedupe(heuristic_candidates(segs, energy, min_len, max_len), need, already=picked)
    return sorted(picked, key=lambda c: c["start"])
