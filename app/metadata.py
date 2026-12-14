"""Titles, on-screen hooks, descriptions and tags for each clip (AI when available, smart fallback otherwise)."""
import re
from collections import Counter

from . import ollama_mgr

SYSTEM_B = "You write YouTube Shorts titles and descriptions that earn clicks honestly. Respond with JSON only."

STOP = set("""the a an and or but if so to of in on at for with is are was were be been it this that these those i you he she
we they my your our their me him her us them as by from not no yes do does did have has had can could will would should just
about what when where who why how there here very really more most some any all than then also like get got going gonna out up
down over into because know think thing things people want need make say said say one two don't it's that's i'm you're we're
they're isn't can't won't let lets okay yeah right well actually basically kind sort lot""".split())

BLOCKED_TAGS = {"fyp", "viral", "shorts", "foryou", "foryoupage"}

_SCHEMA = {
    "type": "object",
    "required": ["title", "hook", "description", "hashtags", "tags"],
    "properties": {
        "title": {"type": "string"},
        "hook": {"type": "string"},
        "description": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
}

_EXAMPLE_HOOKS = {"more people slower team", "stop boiling it twice"}
_BAD_HOOK_RE = re.compile(
    r"^(here('?s| is) why|the truth about|you need to (hear|know)|wait until|great advice|"
    r"watch till the end|this changed everything|nobody talks about this)\b",
    re.I,
)


def _opening_line(excerpt: str, max_chars: int = 220) -> str:
    parts = re.split(r"(?<=[.?!])\s+", excerpt.strip())
    out = " ".join(parts[:2]).strip()
    if not out:
        out = excerpt.strip()
    return out[:max_chars].strip()


def build_prompt(excerpt: str, title: str = "", uploader: str = "", focus: str = "") -> str:
    ctx = f'\nVideo title: "{title}"' + (f" by {uploader}" if uploader else "") + "." if title else ""
    topics = f"\nChannel topics: {focus}." if focus else ""
    opening = _opening_line(excerpt)
    return f'''Write the title, on-screen hook and description for this YouTube Short.
Write in the same language as the transcript.{ctx}{topics}

OPENING LINE (first seconds):
"{opening}"

CLIP TRANSCRIPT:
"""
{excerpt}
"""

RULES
- title: max 60 characters. Specific and curiosity-driven: lead with the most interesting concrete idea and use a number, a contrast or a question where it fits. Plain sentence case, no hashtags, no quotation marks, at most one emoji. Must match the clip honestly.
- hook: on-screen text shown during the first 3 seconds. 3 to 6 punchy words anchored to the opening tension, contrast, or specific claim. Different wording from the title. No emoji.
- description: two short lines. Line 1 expands the title in one sentence. Line 2 says what the viewer will learn or feel. Max 250 characters in total. No hashtags here.
- hashtags: 3 or 4 topical one-word hashtags in lowercase, without the # sign.
- tags: 6 to 8 search keywords or short phrases people would type into YouTube.

EXAMPLES OF STRUCTURE (unrelated topics):
1) {{"title":"Why your 10-person team ships slower than 3","hook":"More people, slower team?","description":"Adding engineers made one team slower. Here is the maths behind it.\\nLearn why communication overhead grows faster than headcount.","hashtags":["engineering","startups","productivity"],"tags":["team size","brooks law","software teams","engineering management","productivity"]}}
2) {{"title":"The 30-second pan trick for crispier rice","hook":"Stop boiling it twice","description":"One temperature tweak keeps grains separate and crisp.\\nLearn why excess steam ruins texture before searing.","hashtags":["cooking","kitchen","food"],"tags":["crispy rice","cooking tips","pan sear","rice recipe"]}}

Return only JSON: {{"title":"","hook":"","description":"","hashtags":[],"tags":[]}}'''


def _tidy(s) -> str:
    return re.sub(r"\s+", " ", re.sub(r'["“”]', "", str(s or ""))).strip()


def _cut(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    t = re.sub(r"\s+\S*$", "", s[:n]) or s[:n]
    return re.sub(r"[,;:\- ]+$", "", t)


def _list(v):
    return [str(x or "") for x in v] if isinstance(v, list) else []


def keywords(text: str, n: int = 4, min_count: int = 2):
    """Words that repeat in the clip (a rough sign of its topic). Returns [] rather than junk."""
    words = [w for w in re.findall(r"[a-z][a-z']{4,}", text.lower()) if w not in STOP]
    return [w for w, c in Counter(words).most_common(n) if c >= min_count]


def finalize(r, excerpt: str, source: str = "", uploader: str = "") -> dict:
    """Clean up whatever the AI returned (or {}), and always give a usable result."""
    r = r if isinstance(r, dict) else {}
    m = re.match(r"^(.+?[.?!])(\s|$)", excerpt)
    first = m.group(1) if m else excerpt

    title = _cut(re.sub(r"[.!]+$", "", _tidy(r.get("title"))), 70) or _cut(_tidy(first), 60)
    title = title[:1].upper() + title[1:] if title else "Highlight"
    hook = re.sub(r"\s*\.+$", "", _tidy(r.get("hook")))
    hook_norm = re.sub(r"[^\w\s]", "", hook.lower()).strip()
    title_words = [w for w in re.sub(r"[^\w\s]", "", title.lower()).split() if len(w) > 2]
    hook_words = [w for w in hook_norm.split() if len(w) > 2]
    dup_title = bool(title_words and hook_words and (len(set(hook_words) & set(title_words)) / len(set(hook_words))) >= 0.8)
    bad_hook = (
        not hook
        or len(hook.split()) > 7
        or hook_norm in _EXAMPLE_HOOKS
        or bool(_BAD_HOOK_RE.match(hook_norm))
        or (dup_title and len(hook.split()) >= 4)
    )
    if bad_hook:
        clause = _cut(_tidy(re.split(r"[,;:.?!]", first)[0]), 40)
        clause_words = clause.split()[:6]
        hook = " ".join(clause_words) if len(clause_words) >= 2 else " ".join(title.split()[:5])

    tags_clean = [re.sub(r"[^a-z0-9]", "", h.lower()) for h in _list(r.get("hashtags"))]
    hashtags = []
    for h in tags_clean:
        if h and h not in BLOCKED_TAGS and h not in hashtags:
            hashtags.append(h)
    hashtags = hashtags[:4] or keywords(excerpt, 3)
    yt_tags = []
    for t in _list(r.get("tags")):
        t = _tidy(t).replace(",", "")
        if t and t not in yt_tags:
            yt_tags.append(t)
    yt_tags = yt_tags[:8] or keywords(excerpt, 6)

    desc_ai = _tidy(r.get("description"))
    if len(desc_ai) > 10 and isinstance(r.get("description"), str):
        lines = [_tidy(x) for x in re.split(r"\n+", r["description"]) if _tidy(x)]
        body = "\n".join(lines[:2])
    else:
        body = _cut(_tidy(excerpt), 200)
    credit = ""
    if source:
        credit = f"Full video: {source}" + (f" ({uploader})" if uploader else "")
    parts = [body] + ([credit] if credit else []) + [" ".join("#" + h for h in hashtags) + " #Shorts"]
    return {"title": title, "hook": hook, "description": "\n\n".join(parts), "hashtags": hashtags, "tags": yt_tags}


def write(tier, excerpt: str, title: str = "", uploader: str = "", focus: str = "", source: str = "",
          cancelled=None, model_override: str | None = None, on_warn=None) -> dict:
    """AI-written metadata for tiers that have a model; cleaned-up fallback otherwise or on any failure."""
    r = {}
    model = model_override or ollama_mgr.effective_llm(tier)
    if model:
        try:
            with ollama_mgr.cancellable(cancelled):
                r = ollama_mgr.chat_json(model, SYSTEM_B, build_prompt(excerpt[:6000], title, uploader, focus),
                                         ollama_mgr.effective_num_ctx(tier), temperature=0.4, format_schema=_SCHEMA) or {}
        except ollama_mgr.Cancelled:
            raise
        except Exception as exc:
            if on_warn:
                on_warn(f"AI metadata/hook generation failed ({exc}); using transcript fallback.")
            r = {}
    return finalize(r, excerpt, source, uploader)
