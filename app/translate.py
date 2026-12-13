"""Local LLM subtitle translation for caption groups (preserving group timing spans)."""
from . import ollama_mgr, render

SUPPORTED_LANGUAGES = ("English", "Spanish", "Hindi", "Hinglish", "French", "Portuguese")

_SCHEMA = {
    "type": "object",
    "required": ["lines"],
    "properties": {
        "lines": {"type": "array", "items": {"type": "string"}},
    },
}


def translate_groups(tier, groups_text: list[str], target_lang: str,
                     cancelled=lambda: False, model_override: str | None = None) -> list[str]:
    """Translate caption group strings into target_lang using the local Ollama model only."""
    if not groups_text or not target_lang or target_lang not in SUPPORTED_LANGUAGES:
        return list(groups_text)
    model = model_override or ollama_mgr.effective_llm(tier)
    if not model:
        return list(groups_text)

    num_ctx = ollama_mgr.effective_num_ctx(tier)
    out: list[str] = []
    batch_size = 45
    for i in range(0, len(groups_text), batch_size):
        batch = groups_text[i:i + batch_size]
        numbered = "\n".join(f"{idx + 1}. {txt}" for idx, txt in enumerate(batch))
        if target_lang == "Hinglish":
            style_hint = (
                "Write natural Romanized Hinglish (Hindi mixed with common English words, "
                "strictly using the Latin A-Z alphabet — never Devanagari script, e.g. 'Yeh trick sach mein kaam karti hai')."
            )
        else:
            style_hint = f"Translate each numbered caption line into {target_lang}."
        system = (
            f"You are a concise subtitle translator. {style_hint} "
            "Keep each line short and natural for vertical video captions. "
            "Return JSON with a 'lines' array of the exact same length and order as the input."
        )
        user = f"Translate these {len(batch)} caption lines into {target_lang}:\n{numbered}"
        translated = None
        try:
            ollama_mgr.ensure_running()
            with ollama_mgr.cancellable(cancelled):
                data = ollama_mgr.chat_json(
                    model, system, user, num_ctx=num_ctx,
                    temperature=0.2, num_predict=2048,
                    format_schema=_SCHEMA,
                )
            lines = data.get("lines") if isinstance(data, dict) else None
            if isinstance(lines, list) and len(lines) == len(batch):
                translated = [str(x).strip() or orig for x, orig in zip(lines, batch)]
        except ollama_mgr.Cancelled:
            raise
        except Exception:
            translated = None
        out.extend(translated if translated is not None else batch)
    return out


def translate_all_clips_words(words: list[dict], clip_spans: list[tuple[int, float, float]],
                              words_per_line: int, target_lang: str, tier,
                              cancelled=lambda: False, model_override: str | None = None) -> dict[int, list[dict]]:
    """Batch caption groups from multiple clips into fewer Ollama calls while preserving each clip's timings."""
    slots: list[tuple[int, float, float]] = []
    texts: list[str] = []
    result: dict[int, list[dict]] = {key: [] for key, _, _ in clip_spans}
    for key, start, end in clip_spans:
        s0 = max(start - render.LEAD_IN, 0.0)
        e0 = end + render.TAIL
        clip_words = [w for w in words if w["start"] >= s0 - 0.01 and w["end"] <= e0 + 0.01]
        if not clip_words:
            continue
        for g in render.make_groups(clip_words, words_per_line):
            txt = " ".join(w["word"].strip() for w in g if w["word"].strip())
            if txt:
                g_start = float(g[0]["start"])
                g_end = max(float(g[-1]["end"]), g_start + 0.08)
                slots.append((key, g_start, g_end))
                texts.append(txt)
    if not texts:
        return result
    translated = translate_groups(tier, texts, target_lang, cancelled=cancelled, model_override=model_override)
    for (key, gs, ge), txt in zip(slots, translated):
        if txt.strip():
            result[key].append({"word": txt, "start": gs, "end": ge, "is_group": True})
    return result


def translate_clip_words(words: list[dict], start: float, end: float, words_per_line: int,
                         target_lang: str, tier, cancelled=lambda: False,
                         model_override: str | None = None) -> list[dict]:
    """Group a clip's words and translate each group, keeping its original [start, end] span."""
    return translate_all_clips_words(
        words, [(0, start, end)], words_per_line, target_lang, tier,
        cancelled=cancelled, model_override=model_override,
    ).get(0, [])
