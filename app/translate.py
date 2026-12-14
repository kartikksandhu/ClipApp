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
                     cancelled=lambda: False, model_override: str | None = None, on_warn=None) -> list[str]:
    """Translate caption group strings into target_lang using the local Ollama model only."""
    if not groups_text or not target_lang or target_lang not in SUPPORTED_LANGUAGES:
        return list(groups_text)
    model = model_override or ollama_mgr.effective_llm(tier)
    if not model:
        return list(groups_text)

    num_ctx = ollama_mgr.effective_num_ctx(tier)
    out: list[str] = []
    batch_size = 45
    warned = False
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
        except Exception as exc:
            if on_warn and not warned:
                warned = True
                on_warn(f"Subtitle translation failed ({exc}); keeping original captions.")
            translated = None
        out.extend(translated if translated is not None else batch)
    return out


def _split_proportionally(translated: str, counts: list[int]) -> list[str]:
    """Split a translated sentence across caption group slots proportionally to original word counts."""
    words = translated.split()
    n = len(counts)
    if n <= 1 or not words:
        return [translated.strip()] + [""] * max(0, n - 1)
    total_orig = max(sum(counts), n)
    out: list[str] = []
    pos = 0
    for idx, c in enumerate(counts):
        if idx == n - 1:
            part = words[pos:]
        else:
            remain_groups = n - idx - 1
            max_take = max(1, len(words) - pos - remain_groups)
            want = max(1, round(len(words) * (c / total_orig)))
            take = min(want, max_take) if pos < len(words) else 0
            part = words[pos:pos + take]
            pos += len(part)
        out.append(" ".join(part))
    return out


def translate_all_clips_words(words: list[dict], clip_spans: list[tuple[int, float, float]],
                              words_per_line: int, target_lang: str, tier,
                              cancelled=lambda: False, model_override: str | None = None, on_warn=None) -> dict[int, list[dict]]:
    """Translate full sentences for context across clips, then map back to caption group timings."""
    result: dict[int, list[dict]] = {key: [] for key, _, _ in clip_spans}
    # Build sentence batches: [(key, [(gs, ge, word_count, orig_txt), ...])]
    sentences: list[tuple[int, list[tuple[float, float, int, str]]]] = []
    for key, start, end in clip_spans:
        s0 = max(start - render.LEAD_IN, 0.0)
        e0 = end + render.TAIL
        clip_words = [w for w in words if w["start"] >= s0 - 0.01 and w["end"] <= e0 + 0.01]
        if not clip_words:
            continue
        cur_sent: list[tuple[float, float, int, str]] = []
        cur_words = 0
        prev_end: float | None = None
        for g in render.make_groups(clip_words, words_per_line):
            toks = [w["word"].strip() for w in g if w["word"].strip()]
            if not toks:
                continue
            txt = " ".join(toks)
            gs = float(g[0]["start"])
            ge = max(float(g[-1]["end"]), gs + 0.08)
            if cur_sent and ((prev_end is not None and gs - prev_end > 1.0) or cur_words >= 24):
                sentences.append((key, cur_sent))
                cur_sent = []
                cur_words = 0
            cur_sent.append((gs, ge, len(toks), txt))
            cur_words += len(toks)
            prev_end = ge
            if txt[-1:] in ".?!।":
                sentences.append((key, cur_sent))
                cur_sent = []
                cur_words = 0
        if cur_sent:
            sentences.append((key, cur_sent))

    if not sentences:
        return result
    sent_texts = [" ".join(item[3] for item in grp) for _, grp in sentences]
    translated_sents = translate_groups(tier, sent_texts, target_lang, cancelled=cancelled,
                                        model_override=model_override, on_warn=on_warn)
    for (key, grp), tr_sent in zip(sentences, translated_sents):
        pieces = _split_proportionally(tr_sent, [item[2] for item in grp])
        for (gs, ge, _, orig_txt), piece in zip(grp, pieces):
            final_txt = piece.strip() or orig_txt
            result[key].append({"word": final_txt, "start": gs, "end": ge, "is_group": True})
    return result


def translate_clip_words(words: list[dict], start: float, end: float, words_per_line: int,
                         target_lang: str, tier, cancelled=lambda: False,
                         model_override: str | None = None) -> list[dict]:
    """Group a clip's words and translate each group, keeping its original [start, end] span."""
    return translate_all_clips_words(
        words, [(0, start, end)], words_per_line, target_lang, tier,
        cancelled=cancelled, model_override=model_override,
    ).get(0, [])
