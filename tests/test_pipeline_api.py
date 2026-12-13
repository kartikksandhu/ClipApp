import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


SEEN = {}


def fake_transcribe(job, src, tier, hw, glossary=""):
    SEEN['glossary'] = glossary
    segs, words, t = [], [], 0.0
    texts = ["So here is the thing nobody tells you about shipping fast.",
             "Most people think speed means cutting corners, but that is wrong.",
             "Why does this matter? Because ninety percent of projects never launch!"]
    for i in range(14):
        text = texts[i % 3]
        d = 7.0
        segs.append({"start": t, "end": t + d, "text": text})
        ws = text.split()
        for k, w in enumerate(ws):
            words.append({"word": w, "start": t + k * d / len(ws), "end": t + (k + .8) * d / len(ws)})
        t += d + .5
    return segs, words, t


def setup_ready(tier="lite"):
    from app import config, hardware, models
    d = models.model_dir(hardware.TIERS[tier].whisper)
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.bin").write_bytes(b"x")
    (d / ".complete").write_text("ok")
    config.save_settings({"tier": tier, "setup_done": True, "output_dir": str(config.APP_DIR / "out")})


def test_full_pipeline_local_file(sample_video):
    import app.pipeline as pipeline
    from app.jobs import Job
    setup_ready()
    pipeline.transcribe = fake_transcribe
    job = Job(str(sample_video), {"layout": "fit", "bg": "blur", "clips": 2, "min_len": 20, "max_len": 40, "subs": True})
    pipeline.run_job(job)
    assert job.status == "done" and len(job.clips) == 2
    for c in job.clips:
        assert Path(c["path"]).stat().st_size > 10_000
    folder = Path(job.folder)
    info = (folder / "upload_info.txt").read_text()
    assert info.count("Title:") == 2 and info.count("On-screen hook:") == 2 and "#Shorts" in info
    assert all(c["hook"] and c["description"] and "tags" in c for c in job.clips)
    assert json.loads((folder / "clips.json").read_text())[0]["title"]
    assert not (Path(job.folder).parent.parent / "work" / job.id).exists()   # temp files removed


def test_api_flow(monkeypatch, sample_video):
    import app.pipeline as pipeline
    from app import models, setup
    from app.server import app
    pipeline.transcribe = fake_transcribe
    from app import tools
    monkeypatch.setattr(tools, "ensure_ytdlp", lambda: "yt-dlp")
    monkeypatch.setattr(tools, "update_ytdlp", lambda: "ok")
    c = TestClient(app)

    s = c.get("/api/system").json()
    assert s["ready"] is False and s["recommended"] in ("lite", "basic", "standard", "high")
    assert c.post("/api/jobs", json={"source": "https://youtu.be/x"}).status_code == 409   # setup first

    monkeypatch.setattr(models, "download_whisper", lambda name, progress=None: (setup_ready(), progress and progress(1, "ok")))
    assert c.post("/api/setup", json={"tier": "nope"}).status_code == 400
    assert c.post("/api/setup", json={"tier": "lite"}).status_code == 200
    for _ in range(100):
        st = c.get("/api/setup").json()
        if st["done"] or st["error"]:
            break
        time.sleep(0.2)
    assert st["done"], st
    assert c.get("/api/system").json()["ready"] is True

    assert c.post("/api/jobs", json={"source": "https://youtu.be/x", "layout": "weird"}).status_code == 400
    assert c.post("/api/jobs", json={"source": "https://youtu.be/x", "style": "nope"}).status_code == 400
    assert c.post("/api/jobs", json={"source": "https://youtu.be/x", "min_len": 50, "max_len": 30}).status_code == 400
    r = c.post("/api/jobs", json={"source": str(sample_video), "clips": 1, "min_len": 20, "max_len": 40,
                                  "style": "neon", "focus": "tips", "glossary": "Ollama", "cta": "Follow for more", "trim_silence": True})
    assert r.status_code == 200
    jid = r.json()["id"]
    for _ in range(300):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    assert j["status"] == "done", j
    f = c.get("/files/" + j["clips"][0]["file"])
    assert f.status_code == 200 and len(f.content) > 10_000
    assert c.get("/files/../settings.json").status_code in (404, 400)
    assert c.get("/files/%2e%2e/settings.json").status_code == 404
    assert c.get("/").status_code == 200 and "ClipApp" in c.get("/").text

    # Reset deletes local models/settings and resets ready state
    from app import ollama_mgr
    monkeypatch.setattr(ollama_mgr, "delete_model", lambda tag: True)
    res = c.post("/api/reset", json={"remove_ollama_models": True})
    assert res.status_code == 200 and res.json()["ok"] is True
    assert c.get("/api/system").json()["ready"] is False


def test_bad_inputs_give_friendly_errors(sample_video):
    import app.pipeline as pipeline
    from app.jobs import Job
    setup_ready()
    job = Job("not a link", {"clips": 1})
    with pytest.raises(RuntimeError, match="link or a video file"):
        pipeline.run_job(job)


def test_transcribe_blocks_without_pyav(sample_video, monkeypatch):
    """Audio goes through our ffmpeg into Whisper as an array; block seams must not lose or duplicate speech."""
    import sys
    import types
    import app.pipeline as pipeline
    from app import hardware
    from app.jobs import Job
    setup_ready()
    SR = pipeline.SR

    class W:
        def __init__(self, start, end, word): self.start, self.end, self.word = start, end, word

    class Seg:
        def __init__(self, i, n):
            self.start, self.end, self.text = i * 5.0, min(i * 5.0 + 5.0, n), f"segment {i}"
            self.words = [W(self.start, self.end, f"w{i}")]

    class FakeModel:
        def __init__(self, *a, **k): pass

        def transcribe(self, audio, **kw):
            assert hasattr(audio, "dtype") and audio.dtype.name == "float32"      # an array, not a file path
            n = len(audio) / SR
            return iter([Seg(i, n) for i in range(int(n // 5) + (1 if n % 5 > 0.1 else 0))]), None

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(pipeline, "BLOCK_S", 30)
    monkeypatch.setattr(pipeline, "TAIL_S", 10)
    job = Job(str(sample_video), {})
    segs, words, total = pipeline.transcribe(job, sample_video, hardware.TIERS["lite"], hardware.detect())
    assert 99 <= total <= 101
    starts = [s["start"] for s in segs]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)          # no duplicates, in order
    assert starts[0] == 0.0 and abs(segs[-1]["end"] - 100) < 1.0                  # covers the whole video
    assert all(abs(b - a - 5.0) < 0.01 for a, b in zip(starts, starts[1:]))       # seams are gapless
    assert len(words) == len(segs)


def test_full_pipeline_with_ai_tier(sample_video, monkeypatch):
    """Standard tier: AI picks the clips, writes title/hook/description, and is unloaded before editing."""
    import app.pipeline as pipeline
    from app import ollama_mgr
    from app.jobs import Job
    setup_ready("standard")
    pipeline.transcribe = fake_transcribe
    events = []
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda *a, **k: events.append("start"))
    monkeypatch.setattr(ollama_mgr, "unload", lambda m: events.append("unload"))

    def fake_chat(model, system, user, num_ctx, timeout=0, temperature=0.3, **kw):
        if "first_line" in user:                                          # stage A: find the moments
            return {"clips": [{"first_line": 0, "last_line": 4, "hook": 9, "payoff": 9, "standalone": 8, "emotion": 8}]}
        events.append("metadata")                                         # stage B: titles etc.
        return {"title": "The mistake that cost three million", "hook": "Never ship on Friday", "description": "A costly lesson.\nLearn what to avoid.",
                "hashtags": ["startups", "lessons"], "tags": ["shipping", "mistakes"]}
    monkeypatch.setattr(ollama_mgr, "chat_json", fake_chat)
    job = Job("https://example.com/x.mp4".replace("https://example.com/x.mp4", str(sample_video)),
              {"layout": "fit", "clips": 2, "min_len": 20, "max_len": 40, "focus": "startups", "glossary": "Ollama, Qwen", "cta": "Follow"})
    pipeline.run_job(job)
    assert job.status == "done" and job.clips
    assert SEEN["glossary"] == "Ollama, Qwen"
    c = job.clips[0]
    assert c["title"] == "The mistake that cost three million" and c["hook"] == "Never ship on Friday" and c["source"] == "ai"
    assert "#startups #lessons #Shorts" in c["description"]
    assert events.index("metadata") < events.index("unload")             # model freed only after the AI work is done


def test_transcript_cache_reuse_and_clear(sample_video):
    import app.pipeline as pipeline
    from app import config
    from app.jobs import Job
    from app.server import app
    from fastapi.testclient import TestClient

    setup_ready("lite")
    calls = {"n": 0}

    def counted_transcribe(job, src, tier, hw, glossary=""):
        calls["n"] += 1
        return fake_transcribe(job, src, tier, hw, glossary)

    pipeline.transcribe = counted_transcribe
    pipeline.run_job(Job(str(sample_video), {"layout": "fit", "clips": 1, "min_len": 20, "max_len": 40}))
    assert calls["n"] == 1
    pipeline.run_job(Job(str(sample_video), {"layout": "zoom", "clips": 1, "min_len": 20, "max_len": 40}))
    assert calls["n"] == 1                                               # reused transcript cache
    assert any(config.CACHE_DIR.glob("tr_*.transcript.json"))

    c = TestClient(app)
    res = c.post("/api/cache/clear")
    assert res.status_code == 200 and not list(config.CACHE_DIR.iterdir())


def test_youtube_config_and_scheduled_upload(sample_video, monkeypatch):
    import app.pipeline as pipeline
    from app import youtube
    from app.server import app
    from fastapi.testclient import TestClient

    setup_ready("lite")
    pipeline.transcribe = fake_transcribe
    c = TestClient(app)

    assert c.get("/api/youtube/status").json()["configured"] is False
    assert c.post("/api/youtube/config", json={"client_id": "id-1", "client_secret": "sec-1"}).json()["configured"] is True

    monkeypatch.setattr(youtube, "get_credentials", lambda: object())
    uploaded = []

    def fake_start_upload(job, items, first_hrs=0.0, gap_hrs=0.0):
        uploaded.append((job.id, items, first_hrs, gap_hrs))
        return {"id": "up1", "job_id": job.id, "status": "done", "progress": 1.0, "message": "ok", "results": [], "error": ""}

    monkeypatch.setattr(youtube, "start_upload", fake_start_upload)
    r = c.post("/api/jobs", json={"source": str(sample_video), "clips": 1, "min_len": 20, "max_len": 40, "layout": "zoom", "style": "boxed", "color": "bw"})
    assert r.status_code == 200
    jid = r.json()["id"]
    for _ in range(200):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    assert j["status"] == "done"

    up = c.post(f"/api/jobs/{jid}/upload", json={
        "items": [{"index": 0, "title": "My Short", "privacy": "public"}],
        "first_publish_in_hours": 2.0,
        "schedule_gap_hours": 4.0,
    })
    assert up.status_code == 200 and uploaded and uploaded[0][2] == 2.0 and uploaded[0][3] == 4.0
    assert c.post("/api/youtube/disconnect").json()["connected"] is False
