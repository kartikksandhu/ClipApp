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
    assert c["ai_score"] == 8.65
    assert c["scores"] == {"hook": 9, "payoff": 9, "standalone": 8, "emotion": 8}
    saved_clips = json.loads((Path(job.folder) / "clips.json").read_text(encoding="utf-8"))
    assert saved_clips[0]["ai_score"] == 8.65 and saved_clips[0]["scores"]["hook"] == 9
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


def test_studio_prefs_persistence_and_reset(sample_video):
    import app.pipeline as pipeline
    from app import config
    from app.server import app
    from fastapi.testclient import TestClient

    setup_ready("lite")
    pipeline.transcribe = fake_transcribe
    c = TestClient(app)

    assert c.get("/api/system").json()["version"] == config.VERSION
    r = c.post("/api/jobs", json={
        "source": str(sample_video), "clips": 1, "min_len": 20, "max_len": 40,
        "layout": "zoom", "style": "boxed", "color": "bw", "punch_in": True,
    })
    assert r.status_code == 200
    jid = r.json()["id"]
    for _ in range(200):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.2)

    prefs = c.get("/api/system").json()["studio_prefs"]
    assert prefs["layout"] == "zoom" and prefs["style"] == "boxed" and prefs["color"] == "bw" and prefs["punch_in"] is True

    c.post("/api/settings", json={"studio_prefs": {"layout": "fit", "style": "minimal"}})
    assert c.get("/api/system").json()["studio_prefs"]["style"] == "minimal"

    assert c.post("/api/reset", json={"remove_ollama_models": False}).status_code == 200
    assert c.get("/api/system").json()["studio_prefs"] == {}


def test_rerender_custom_clip_and_retention(sample_video, tmp_path):
    import os
    import shutil
    import app.pipeline as pipeline
    from app import config
    from app.server import app, manager
    from fastapi.testclient import TestClient

    setup_ready("lite")
    pipeline.transcribe = fake_transcribe
    c = TestClient(app)

    local_copy = tmp_path / "src_copy.mp4"
    shutil.copy2(sample_video, local_copy)

    r = c.post("/api/jobs", json={"source": str(local_copy), "clips": 2, "min_len": 20, "max_len": 40})
    assert r.status_code == 200
    jid = r.json()["id"]
    for _ in range(300):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    assert j["status"] == "done" and len(j["clips"]) == 2
    assert j["source_available"] is True and j["transcript_available"] is True
    assert j["clips"][0]["src_path"] == str(local_copy)
    assert Path(j["transcript_cache_path"]).is_file()

    # Protected transcript cache must not be deleted by cleanup_cache even if stale
    tr_file = Path(j["transcript_cache_path"])
    old_t = time.time() - 30 * 86400
    os.utime(tr_file, (old_t, old_t))
    config.cleanup_cache(keep_days=1, protect=manager.protected_cache_paths())
    assert tr_file.is_file()

    clip0_path = Path(j["clips"][0]["path"])
    clip1_path = Path(j["clips"][1]["path"])
    clip1_stat_before = (clip1_path.stat().st_mtime_ns, clip1_path.stat().st_size)

    # Re-render clip 0 only
    re_res = c.post(f"/api/jobs/{jid}/clips/0/rerender", json={
        "start": j["clips"][0]["start"] + 1.0,
        "end": j["clips"][0]["end"],
        "hook": "Edited Hook Title",
        "style": "minimal",
        "layout": "zoom",
        "color": "bw",
        "edited_text": "Corrected captions words for this clip",
    })
    assert re_res.status_code == 200
    assert re_res.json()["clip"]["hook"] == "Edited Hook Title"
    assert re_res.json()["clip"]["style"] == "minimal"
    assert (clip1_path.stat().st_mtime_ns, clip1_path.stat().st_size) == clip1_stat_before

    # Transcript endpoint + custom clip
    tr_res = c.get(f"/api/jobs/{jid}/transcript")
    assert tr_res.status_code == 200 and len(tr_res.json()["segments"]) > 0
    cu_res = c.post(f"/api/jobs/{jid}/clips/custom", json={"start": 15.0, "end": 36.0, "hook": "Custom Hook"})
    assert cu_res.status_code == 200 and cu_res.json()["index"] == 2
    j_after = cu_res.json()["job"]
    assert len(j_after["clips"]) == 3 and j_after["clips"][2]["source"] == "manual"
    assert Path(j_after["clips"][2]["path"]).parent == clip0_path.parent

    # Missing source fails gracefully with clear message
    local_copy.unlink()
    re_missing = c.post(f"/api/jobs/{jid}/clips/0/rerender", json={"start": 2.0, "end": 22.0})
    cu_missing = c.post(f"/api/jobs/{jid}/clips/custom", json={"start": 10.0, "end": 30.0})
    assert re_missing.status_code == 409 and "Source video was cleaned up" in re_missing.json()["detail"]
    assert cu_missing.status_code == 409 and "Source video was cleaned up" in cu_missing.json()["detail"]


def test_ollama_model_picker_and_unified_num_ctx(sample_video, monkeypatch):
    import requests
    import app.pipeline as pipeline
    from app import ollama_mgr
    from app.jobs import Job
    from app.server import app
    from fastapi.testclient import TestClient

    setup_ready("standard")
    pipeline.transcribe = fake_transcribe
    c = TestClient(app)

    # 1) Offline Ollama returns clear guidance
    def fail_get(*a, **k):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(ollama_mgr.requests, "get", fail_get)
    monkeypatch.setattr(ollama_mgr, "find_ollama", lambda: "C:\\Ollama\\ollama.exe")
    off = c.get("/api/ollama/models").json()
    assert off["running"] is False and "not running" in off["message"].lower()

    # 2) Online Ollama lists models
    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"models": [{"name": "llama3.2:latest"}, {"name": "qwen3.5:4b"}]}

    monkeypatch.setattr(ollama_mgr.requests, "get", lambda *a, **k: FakeResp())
    on = c.get("/api/ollama/models").json()
    assert on["running"] is True and on["models"] == ["llama3.2:latest", "qwen3.5:4b"]

    # 3) Switching model overrides both picker and metadata calls and uses the same num_ctx
    assert c.post("/api/settings", json={"ollama_model": "llama3.2:latest"}).status_code == 200
    seen_calls, unloaded = [], []
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda *a, **k: None)
    monkeypatch.setattr(ollama_mgr, "unload", lambda m: unloaded.append(m))

    def fake_chat(model, system, user, num_ctx, timeout=0, temperature=0.3, **kw):
        seen_calls.append((model, num_ctx))
        if "first_line" in user:
            return {"clips": [{"first_line": 0, "last_line": 4, "hook": 9, "payoff": 8, "standalone": 8, "emotion": 8}]}
        return {"title": "Model override works", "hook": "Custom model", "description": "Line 1.\nLine 2.",
                "hashtags": ["ai"], "tags": ["ollama"]}

    monkeypatch.setattr(ollama_mgr, "chat_json", fake_chat)
    job = Job(str(sample_video), {"layout": "fit", "clips": 1, "min_len": 20, "max_len": 40})
    pipeline.run_job(job)
    assert job.status == "done"
    assert len(seen_calls) >= 2
    assert all(m == "llama3.2:latest" for m, _ in seen_calls)
    assert len({ctx for _, ctx in seen_calls}) == 1
    assert unloaded == ["llama3.2:latest"]


def test_batch_playlist_preview_error_skip_and_cancel(sample_video, monkeypatch):
    import subprocess
    import app.pipeline as pipeline
    from app import tools
    from app.server import app
    from fastapi.testclient import TestClient

    setup_ready("lite")
    pipeline.transcribe = fake_transcribe
    c = TestClient(app)

    # 1) Playlist preview caps at max_items=10 via yt-dlp --flat-playlist -J
    real_run = subprocess.run
    monkeypatch.setattr(tools, "ensure_ytdlp", lambda: "yt-dlp")

    def fake_run(cmd, *a, **k):
        if "--flat-playlist" in cmd:
            entries = [{"id": f"v{i}", "title": f"Video {i}", "webpage_url": f"https://youtu.be/v{i}"} for i in range(10)]
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"playlist_count": 12, "entries": entries}), stderr=""
            )
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", fake_run)
    prev = c.post("/api/jobs/batch/preview", json={"sources": ["https://www.youtube.com/playlist?list=PL123"], "max_items": 10}).json()
    assert prev["count"] == 10 and prev["total_found"] == 12 and prev["truncated"] is True

    # 2) 3-video batch: valid, deliberately bad link, valid -> bad link fails without stopping video 3
    res = c.post("/api/jobs/batch", json={
        "sources": [str(sample_video), "not-a-valid-link", str(sample_video)],
        "auto_expand": False,
        "clips": 1,
        "min_len": 20,
        "max_len": 40,
    })
    assert res.status_code == 200
    bid = res.json()["batch_id"]
    for _ in range(300):
        b = c.get(f"/api/batches/{bid}").json()
        if all(j["status"] in ("done", "error", "cancelled") for j in b["jobs"]):
            break
        time.sleep(0.2)
    statuses = [j["status"] for j in b["jobs"]]
    assert statuses == ["done", "error", "done"]
    assert "link or a video file" in b["jobs"][1]["error"]

    # 3) Cancelling mid-queue cancels remaining queued jobs
    res2 = c.post("/api/jobs/batch", json={
        "sources": [str(sample_video), str(sample_video), str(sample_video)],
        "auto_expand": False,
        "clips": 1,
        "min_len": 20,
        "max_len": 40,
    })
    assert res2.status_code == 200
    bid2 = res2.json()["batch_id"]
    assert c.post(f"/api/batches/{bid2}/cancel").status_code == 200
    for _ in range(150):
        b2 = c.get(f"/api/batches/{bid2}").json()
        if all(j["status"] in ("done", "error", "cancelled") for j in b2["jobs"]):
            break
        time.sleep(0.2)
    assert any(j["status"] == "cancelled" for j in b2["jobs"])
