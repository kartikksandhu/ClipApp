import subprocess
from app import hardware, picker, render, ollama_mgr
from app.hardware import Hardware


def hw(r, c, v, d):
    return Hardware(r, c, None, v, d)


def test_tier_recommendation():
    assert hardware.recommend(hw(4, 2, 0, 50)) == "lite"
    assert hardware.recommend(hw(8, 4, 0, 50)) == "basic"
    assert hardware.recommend(hw(16, 8, 0, 50)) == "standard"
    assert hardware.recommend(hw(16, 8, 6, 50)) == "standard"
    assert hardware.recommend(hw(32, 12, 12, 100)) == "high"
    assert hardware.recommend(hw(32, 12, 12, 2)) == "lite"      # no disk space


def test_lite_needs_no_ai_model():
    assert hardware.TIERS["lite"].llm is None
    assert hardware.TIERS["basic"].llm == "qwen3.5:2b"


def make_segs(n=40):
    texts = ["So here is the thing nobody tells you about shipping fast.",
             "Most people think speed means cutting corners, but that is wrong.",
             "Why does this matter? Because 90 percent of projects never launch!",
             "We walked to the store and talked about lunch for a while.",
             "Never ever ship on a Friday, that is the one rule I learned the hard way."]
    segs, t = [], 0.0
    for i in range(n):
        d = 6 + i % 3
        segs.append({"start": round(t, 1), "end": round(t + d, 1), "text": texts[i % len(texts)]})
        t += d + 0.5
    return segs


def test_snap_and_limits():
    segs = make_segs()
    s = picker.snap({"start": 1, "end": 9}, segs, 20, 60)
    assert 20 * 0.6 <= s["end"] - s["start"] <= 66
    assert picker.snap({"start": 50, "end": 10}, segs, 20, 60) is None
    assert picker.snap({"start": "x"}, segs, 20, 60) is None


def test_heuristic_no_overlap_and_count():
    segs = make_segs()
    picks = picker.heuristic_pick(segs, [], 3, 20, 60)
    assert len(picks) == 3
    for a in picks:
        for b in picks:
            if a is not b:
                assert not picker._overlap(a, b)
        assert 14 <= a["end"] - a["start"] <= 60 and a["source"] == "auto" and "i" in a


def fake_llm_factory(calls):
    def fake(model, system, user, num_ctx, timeout=0, temperature=0.3):
        calls.append((model, user))
        return {"clips": [{"start": 2, "end": 9, "title": "AI title", "description": "d", "score": 9},
                          {"start": "bad"}, "junk", {"start": 40, "end": 70, "score": 4}]}
    return fake


def test_ai_path_with_fake_llm_and_limited_topup(monkeypatch):
    segs = make_segs()
    tier = hardware.TIERS["standard"]
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(ollama_mgr, "chat_json", fake_llm_factory(calls))
    picks = picker.pick_clips(segs, [], tier, 3, 20, 60, focus="shipping software", video_title="My talk", uploader="Dev")
    assert calls and calls[0][0] == "qwen3.5:4b"
    user = calls[0][1]
    assert "PREFER moments about: shipping software" in user and 'Video title: "My talk" by Dev.' in user and "[0.0-" in user
    assert sum(p["source"] == "ai" for p in picks) == 1          # weak (score 4), invalid and junk clips were rejected
    assert len(picks) == 2                                       # strict AI: topped up to 2, not padded to 3
    assert len(picker.pick_clips(segs, [], tier, 1, 20, 60)) == 1


def test_llm_failure_falls_back(monkeypatch):
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    picks = picker.pick_clips(make_segs(), [], hardware.TIERS["standard"], 2, 20, 60)
    assert len(picks) == 2 and all(p["source"] == "auto" for p in picks)


def test_lite_never_calls_the_ai(monkeypatch):
    monkeypatch.setattr(ollama_mgr, "chat_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("AI called")))
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Ollama started")))
    assert len(picker.pick_clips(make_segs(), [], hardware.TIERS["lite"], 3, 20, 60)) == 3


def test_windows_overlap_and_cover_everything():
    segs = make_segs(120)
    wins = picker.make_windows(segs, 240, 40)
    assert len(wins) >= 3
    assert wins[0][0] is segs[0] and wins[-1][-1] is segs[-1]
    for a, b in zip(wins, wins[1:]):
        assert b[0]["start"] > a[0]["start"]                      # moves forward
        assert b[0]["start"] < a[-1]["end"]                       # and overlaps the previous window
    assert all(w[-1]["end"] - w[0]["start"] <= 240 + 10 for w in wins)


def test_sentence_end_extension():
    segs = [{"start": 0, "end": 10, "text": "Here is a long story about the thing"},
            {"start": 10, "end": 22, "text": "that finally ends right here."},
            {"start": 22, "end": 30, "text": "Next topic starts."}]
    s = picker.snap({"start": 0, "end": 10}, segs, 20, 60)
    assert s["end"] == 22                                          # did not stop mid-sentence


def test_metadata_finalize_and_fallback(monkeypatch):
    from app import metadata
    r = {"title": '"Why your 10-person team ships slower than 3."', "hook": "More people, slower team?",
         "description": "Adding engineers slowed one team.\nHere is the maths.\nThird line is dropped.",
         "hashtags": ["Engineering", "#startups", "fyp", "viral", "productivity", "engineering"],
         "tags": ["team size", "brooks law, really", "software teams"]}
    m = metadata.finalize(r, "Some excerpt.", "https://youtu.be/abc", "Dev Channel")
    assert m["title"] == "Why your 10-person team ships slower than 3"
    assert m["hashtags"] == ["engineering", "startups", "productivity"]
    assert m["description"].startswith("Adding engineers slowed one team.\nHere is the maths.")
    assert "Third line" not in m["description"] and "Full video: https://youtu.be/abc (Dev Channel)" in m["description"]
    assert m["description"].endswith("#engineering #startups #productivity #Shorts")
    assert m["tags"] == ["team size", "brooks law really", "software teams"]
    bad = metadata.finalize("not a dict", "Here is the thing nobody tells you about shipping fast. " * 3, "")
    assert bad["title"] and len(bad["title"]) <= 70 and bad["hook"] and bad["description"].endswith("#Shorts")
    odd = metadata.finalize({"title": "x" * 200, "hook": "a b c d e f g h i j k", "description": "", "hashtags": "oops", "tags": None}, "Hello world text here.")
    assert len(odd["title"]) <= 70 and len(odd["hook"].split()) <= 9

    class T:  # a tier with a model: AI result is used; a failure falls back
        llm = "qwen3.5:4b"
    monkeypatch.setattr(ollama_mgr, "chat_json", lambda *a, **k: {"title": "AI made this", "hook": "Wow", "description": "One line here ok.", "hashtags": ["ai"], "tags": ["x"]})
    assert metadata.write(T, "excerpt text here", "T", "U", "", "")["title"] == "AI made this"
    monkeypatch.setattr(ollama_mgr, "chat_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert metadata.write(T, "A usable first sentence for the title.", "T", "U", "", "")["title"].startswith("A usable first sentence")
    assert metadata.write(hardware.TIERS["lite"], "Lite has no model so this is the title.", "", "", "", "")["title"]


def test_ass_and_path_escape():
    words = [{"word": w, "start": i * .4, "end": i * .4 + .3} for i, w in enumerate("So this is {it}, really. Wow".split())]
    ass = render.make_ass(words, 1320, "Hook {x} text", 480, 3, cta="Follow", dur=12.0)
    assert "HOOK  TEXT" in ass or "HOOK X TEXT" in ass.replace("  ", " ") or "HOOK" in ass
    assert "{it}" not in ass.replace("{\\", "")
    assert "pos(540,1465)" in ass
    assert render.ff_path(r"C:\Users\me\a b.ass") == "C\\:/Users/me/a b.ass"


def probe(path):
    import re
    from app import tools
    r = subprocess.run([tools.find_ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True, errors="replace")
    m = re.search(r"Video:.*?,\s*(\d+)x(\d+)", r.stderr or "")
    return f"{m.group(1)},{m.group(2)}" if m else ""


def test_render_all_layouts(sample_video, tmp_path):
    words = [{"word": w, "start": 10 + i * .4, "end": 10.3 + i * .4} for i, w in enumerate("hello there this is a test of captions".split())]
    for layout, bg in [("fit", "blur"), ("fit", "black"), ("stack", "blur"), ("center", "blur")]:
        out = tmp_path / f"{layout}_{bg}.mp4"
        render.render_clip(str(sample_video), str(out), 10, 18, words, "A hook title",
                           {"layout": layout, "bg": bg, "bar": True, "subs": True}, hardware.TIERS["lite"], tmp_path)
        assert probe(out) == "1080,1920", (layout, bg)


def test_render_trims_dead_air_and_adds_end_text(sample_video, tmp_path):
    def spans(parts):
        ws = []
        for st, n in parts:
            for i in range(n):
                ws.append({"word": f"w{len(ws)}", "start": st + i * 0.35, "end": st + i * 0.35 + 0.28})
        return ws
    words = spans([(10.2, 16), (20.5, 21), (31.2, 24)])        # speech with 2 long pauses
    a, b = tmp_path / "trim.mp4", tmp_path / "full.mp4"
    base = {"layout": "fit", "bg": "blur", "bar": True, "subs": True, "cta": "Follow for more"}
    render.render_clip(str(sample_video), str(a), 10, 40, words, "Hook", {**base, "trim_silence": True}, hardware.TIERS["lite"], tmp_path)
    render.render_clip(str(sample_video), str(b), 10, 40, words, "Hook", {**base, "trim_silence": False}, hardware.TIERS["lite"], tmp_path)

    def dur(p):
        from app import pipeline
        return pipeline.media_duration(p)
    assert dur(b) > 30 and dur(a) < dur(b) - 4                   # dead air really removed
    assert probe(a) == "1080,1920"


def test_render_video_without_audio(tmp_path):
    from app import tools
    src = tmp_path / "silent.mp4"
    subprocess.run([tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=20", "-c:v", "libx264", "-preset", "ultrafast", str(src)], check=True)
    out = tmp_path / "o.mp4"
    render.render_clip(str(src), str(out), 2, 14, [], "Hi", {"layout": "stack", "subs": False}, hardware.TIERS["lite"], tmp_path)
    assert probe(out) == "1080,1920" and not render.has_audio(str(out))


def test_render_editing_styles(sample_video, tmp_path):
    words = [{"word": w, "start": 10 + i * .4, "end": 10.3 + i * .4} for i, w in enumerate("hello there this is a test".split())]
    minimal_ass = render.make_ass(words, 1400, "Mixed Case Hook", 480, 3, style="minimal")
    assert "Mixed Case Hook" in minimal_ass and "hello" in minimal_ass
    for st_key in ("neon", "fire", "minimal", "cinema", "boxed"):
        out = tmp_path / f"style_{st_key}.mp4"
        render.render_clip(str(sample_video), str(out), 10, 16, words, "Hook title",
                           {"layout": "fit", "style": st_key, "bar": True, "subs": True}, hardware.TIERS["lite"], tmp_path)
        assert probe(out) == "1080,1920", st_key


def test_line_number_picker_schema_and_scene_bonus(monkeypatch):
    segs = make_segs(20)
    tier = hardware.TIERS["standard"]
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda *a, **k: None)
    seen = {}

    def fake_chat(model, system, user, num_ctx, temperature=0.3, format_schema=None):
        seen["schema"] = format_schema
        seen["user"] = user
        return {
            "clips": [
                {"first_line": 0, "last_line": 3, "hook": 9, "payoff": 8, "standalone": 8, "emotion": 7},
                {"first_line": 6, "last_line": 9, "hook": 4, "payoff": 5, "standalone": 5, "emotion": 4},  # below min_score
            ]
        }

    monkeypatch.setattr(ollama_mgr, "chat_json", fake_chat)
    picks = picker.pick_clips(segs, [], tier, 2, 20, 60, scenes=[0.2], min_score=6.5)
    assert seen["schema"] == picker.CLIP_SCHEMA
    assert "#0 [" in seen["user"]
    ai_picks = [p for p in picks if p["source"] == "ai"]
    assert len(ai_picks) == 1
    assert ai_picks[0]["i"] == 0 and ai_picks[0]["score"] > 8.0


def test_render_zoom_effects_music_sfx_and_face_track(sample_video, tmp_path):
    from app import config, tools
    words = [{"word": w, "start": 10 + i * .4, "end": 10.3 + i * .4}
             for i, w in enumerate("Never ship 90 percent on Friday test".split())]
    ass = render.make_ass(words, 1400, "Hook", 220, 3, emph={"friday"})
    assert "\\c&H00A5FF&" in ass

    config.MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    music_wav = config.MUSIC_DIR / "bg.wav"
    subprocess.run([tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "sine=f=220:d=12", str(music_wav)], check=True)
    assert render.list_music() == ["bg.wav"]

    out_zoom = tmp_path / "zoom_fx.mp4"
    render.render_clip(
        str(sample_video), str(out_zoom), 10, 18, words, "Zoom Hook",
        {"layout": "zoom", "bg": "blur", "style": "boxed", "color": "bw",
         "punch_in": True, "emph_zoom": True, "sfx": True, "keywords": "friday",
         "music": "bg.wav", "music_vol": 0.15, "bar": True, "subs": True},
        hardware.TIERS["lite"], tmp_path,
    )
    assert probe(out_zoom) == "1080,1920"

    out_track = tmp_path / "center_track.mp4"
    render.render_clip(
        str(sample_video), str(out_track), 10, 16, words, "Track Hook",
        {"layout": "center", "track": True, "cx": 0.5, "subs": True},
        hardware.TIERS["lite"], tmp_path,
    )
    assert probe(out_track) == "1080,1920"


def test_yunet_face_detector_and_haar_fallback(sample_video, monkeypatch):
    import cv2
    import numpy as np

    assert render._yunet_path() and render._yunet_path().endswith("face_detection_yunet_2023mar.onnx")
    kind, det = render._load_face_detector(cv2)
    assert kind == "yunet" and det is not None
    det.setInputSize((480, 270))
    # Verify inference handles dark/low-light and blank no-face frames without error
    _, none_dark = det.detect(np.full((270, 480, 3), 12, dtype=np.uint8))
    assert none_dark is None or len(none_dark) == 0

    # No-face video returns None cleanly
    assert render.face_expr(str(sample_video), 1.0, 5.0, [(0.0, 5.0)]) is None

    # Moving face detections yield smooth piecewise crop expression
    class FakeYuNet:
        def __init__(self): self.i = 0
        def setInputSize(self, sz): pass
        def detect(self, frame):
            x = 80 + (self.i * 35) % 240
            self.i += 1
            return 1, np.array([[x, 40, 90, 110, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.92]], dtype=np.float32)

    orig_loader = render._load_face_detector
    monkeypatch.setattr(render, "_load_face_detector", lambda _cv2: ("yunet", FakeYuNet()))
    expr = render.face_expr(str(sample_video), 1.0, 4.0, [(0.0, 4.0)])
    assert expr and expr.startswith("min(max((") and "if(lt(t," in expr

    # Fallback to Haar when YuNet path is missing
    monkeypatch.setattr(render, "_yunet_path", lambda: None)
    monkeypatch.setattr(render, "_load_face_detector", orig_loader)
    fb_kind, fb_det = render._load_face_detector(cv2)
    assert fb_kind == "haar" and fb_det is not None


def test_encoder_selection_and_runtime_fallback(sample_video, tmp_path, monkeypatch):
    import pytest
    from app import tools

    # 1) Probe caches and returns a known encoder
    monkeypatch.setattr(render, "_BEST_ENCODER", None)
    best = render._best_encoder()
    assert best in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264")
    assert render._video_codec_args("h264_nvenc", hardware.TIERS["standard"])[0:2] == ["-c:v", "h264_nvenc"]
    assert "-global_quality" in render._video_codec_args("h264_qsv", hardware.TIERS["standard"])
    assert "-qp_i" in render._video_codec_args("h264_amf", hardware.TIERS["standard"])

    # 2) Runtime failure of a hardware encoder falls back cleanly to libx264
    calls = []
    real_stream = tools.run_stream

    def fail_hw_once(cmd, on_line, job=None):
        calls.append(cmd)
        if "h264_nvenc" in cmd:
            return 1, ["mock nvenc error"]
        return real_stream(cmd, on_line, job)

    monkeypatch.setattr(render, "_BEST_ENCODER", "h264_nvenc")
    monkeypatch.setattr(tools, "run_stream", fail_hw_once)
    out = tmp_path / "fallback.mp4"
    render.render_clip(str(sample_video), str(out), 2, 10, [], "Fallback", {"layout": "fit", "subs": False},
                       hardware.TIERS["lite"], tmp_path)
    assert len(calls) == 2 and "h264_nvenc" in calls[0] and "libx264" in calls[1]
    assert probe(out) == "1080,1920"

    # 3) force_cpu_encode bypasses hardware encoder
    calls.clear()
    out_cpu = tmp_path / "cpu.mp4"
    render.render_clip(str(sample_video), str(out_cpu), 2, 10, [], "CPU",
                       {"layout": "fit", "subs": False, "force_cpu_encode": True},
                       hardware.TIERS["lite"], tmp_path)
    assert len(calls) == 1 and "libx264" in calls[0]
    assert probe(out_cpu) == "1080,1920"


def test_hardware_encoder_render(sample_video, tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(render, "_BEST_ENCODER", None)
    enc = render._best_encoder()
    if enc == "libx264":
        pytest.skip("No working hardware H.264 encoder available on this machine")
    out = tmp_path / f"hw_{enc}.mp4"
    render.render_clip(str(sample_video), str(out), 2, 10, [], "GPU",
                       {"layout": "fit", "subs": False}, hardware.TIERS["standard"], tmp_path)
    assert probe(out) == "1080,1920"
