"""Choose the best moments: local AI model when available, smart speech+loudness scoring otherwise."""
import re

from . import ollama_mgr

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


def prompt_a(win, per, min_len, max_len, focus="", video_title="", uploader=""):
    lines = "\n".join(f"[{s['start']:.1f}-{s['end']:.1f}] {s['text'].strip()}" for s in win)
    ctx = (f'\nVideo title: "{video_title}"' + (f" by {uploader}" if uploader else "") + ".") if video_title else ""
    prefer = f"PREFER moments about: {focus}.\n" if focus else ""
    return f'''You are choosing clips for YouTube Shorts from a transcript.{ctx}

Each transcript line looks like: [start-end] text   (times in seconds)

WHAT MAKES A GREAT CLIP
1. It opens with a hook in the first sentence: a bold claim, a surprising fact, a question, the start of a story, a strong opinion or a conflict. It never opens with a greeting, filler ("so", "um", "okay") or a reference to something the viewer has not heard ("as I said", "that's why", "this one").
2. It makes sense on its own, with no earlier context.
3. It has a payoff (a punchline, an answer, a lesson, a twist or a clear conclusion) and it ends right after it. Never end mid-thought.
4. The content is genuinely interesting: counter-intuitive ideas, concrete numbers or examples, mistakes and lessons, emotional or funny stories, strong opinions, practical tips, clear "why" and "how" explanations.
5. Length: {min_len} to {max_len} seconds. Use several consecutive lines to reach it.

SKIP: intros and outros, sponsor reads, housekeeping, "like and subscribe", small talk, long setup without payoff, lists of names, anything that needs earlier context.
{prefer}
SCORING (be strict): 10 = would go viral, 8-9 = very strong, 7 = good, below 7 = do not return it.
Return at most {per} clips. Return fewer, or an empty list, if there are no strong moments.

TIMES: "start" must be copied from the start of the first line you choose and "end" from the end of the last line you choose. Never invent times.

Return only JSON in this shape:
{{"clips":[{{"start":<seconds>,"end":<seconds>,"hook_line":"<first sentence of the clip, copied from the transcript>","why":"<one short sentence on why it works>","score":<7-10>}}]}}

TRANSCRIPT:
{lines}'''


def llm_pick(segs, energy, tier, min_len, max_len, focus="", video_title="", uploader="",
             progress=lambda f, m: None, cancelled=lambda: False, n: int = 3):
    overlap = max(30, tier.chunk_seconds // 7)
    windows = make_windows(segs, tier.chunk_seconds, overlap)
    # Only spend AI time on the most promising windows (big speed-up on weaker PCs)
    ranked = []
    for idx, w in enumerate(windows):
        best = max((c["score"] for c in heuristic_candidates(w, energy, min_len, max_len)), default=-99)
        ranked.append((best, idx))
    keep = sorted(idx for _, idx in sorted(ranked, reverse=True)[:tier.max_llm_chunks])
    per = 3 if tier.key == "basic" else 4
    ctx = min(tier.num_ctx, 4096) or 4096
    min_chunks = min(len(keep), max(2, n))
    found = []
    for k, idx in enumerate(keep):
        if cancelled():
            break
        progress(k / max(len(keep), 1), f"AI is reading part {k + 1} of {len(keep)}...")
        try:
            with ollama_mgr.cancellable(cancelled):
                data = ollama_mgr.chat_json(tier.llm, SYSTEM,
                                            prompt_a(windows[idx], per, min_len, max_len, focus, video_title, uploader),
                                            ctx)
        except ollama_mgr.Cancelled:
            raise
        except Exception:
            continue
        clips = data.get("clips", []) if isinstance(data, dict) else []
        for c in (clips if isinstance(clips, list) else []):
            if not isinstance(c, dict):
                continue
            try:
                ai = float(c.get("score", 0))
            except (TypeError, ValueError):
                continue
            if ai < 6:
                continue
            sn = snap(c, segs, min_len, max_len)
            if not sn:
                continue
            mean_e, _ = _energy_at(energy, sn["start"], sn["end"])
            score = ai + 0.5 * mean_e
            if BAD_OPEN.match(segs[sn["i"]]["text"].strip()):
                score -= 2.0
            if SENTENCE_END.search(segs[sn["j"]]["text"].strip()):
                score += 0.3
            sn.update(score=round(score, 3), source="ai")
            found.append(sn)
        # Early exit once we have inspected the top chunks and already have enough strong non-overlapping clips
        if k + 1 >= min_chunks:
            strong = _dedupe([c for c in found if c["score"] >= 8.0], n)
            if len(strong) >= n:
                break
    return found


def pick_clips(segs, energy, tier, n, min_len, max_len, focus="", video_title="", uploader="",
               progress=lambda f, m: None, cancelled=lambda: False):
    """Returns up to n clips sorted by start time. The AI is strict, so it may return fewer than n."""
    ai = []
    if tier.llm:
        try:
            ollama_mgr.ensure_running()
            ai = llm_pick(segs, energy, tier, min_len, max_len, focus, video_title, uploader, progress, cancelled, n=n)
        except ollama_mgr.Cancelled:
            raise
        except Exception:
            ai = []
    picked = _dedupe(ai, n)
    # safety net: no AI (Lite) or the AI found nothing -> score by speech patterns + loudness
    need = n - len(picked) if (not tier.llm or not picked) else min(n, 2) - len(picked)
    if need > 0:
        picked += _dedupe(heuristic_candidates(segs, energy, min_len, max_len), need, already=picked)
    return sorted(picked, key=lambda c: c["start"])
