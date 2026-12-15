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

    # Reject Web application OAuth JSON (e.g. n8n credentials) with a clear Desktop app guidance message
    web_json = json.dumps({"web": {"client_id": "x.apps.googleusercontent.com", "client_secret": "sec",
                                   "redirect_uris": ["http://localhost:5678/rest/oauth2-credential/callback"]}})
    bad_cfg = c.post("/api/youtube/config", json={"raw_json": web_json})
    assert bad_cfg.status_code == 400 and "Desktop app" in bad_cfg.json()["detail"]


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


def test_clip_count_limit_and_validation_message(monkeypatch, home, sample_video):
    from fastapi.testclient import TestClient
    from app import server
    from app.jobs import Job

    server.config.save_settings({"setup_done": True, "tier": "lite"})
    monkeypatch.setattr(server.manager, "submit", lambda source, opts, **kw: Job(source, opts))
    c = TestClient(server.app)

    ok = c.post("/api/jobs", json={"source": str(sample_video), "clips": 20, "min_len": 20, "max_len": 40})
    assert ok.status_code == 200

    too_many = c.post("/api/jobs", json={"source": str(sample_video), "clips": 21, "min_len": 20, "max_len": 40})
    assert too_many.status_code == 422
    detail = too_many.json()["detail"]
    assert isinstance(detail, list) and any("20" in str(item.get("msg", "")) for item in detail)

    too_many_batch = c.post("/api/jobs/batch", json={"sources": [str(sample_video)], "clips": 21})
    assert too_many_batch.status_code == 422


def test_subtitle_translation_hindi_spanish_and_english(monkeypatch, home, sample_video, tmp_path):
    from fastapi.testclient import TestClient
    from app import hardware, ollama_mgr, pipeline, render, server, translate
    from app.jobs import Job

    # 1) API validation for unsupported language
    server.config.save_settings({"setup_done": True, "tier": "lite"})
    c = TestClient(server.app)
    bad = c.post("/api/jobs", json={"source": str(sample_video), "translate_to": "Klingon"})
    assert bad.status_code == 400

    # 2) Unit + real ffmpeg render for Hindi (Noto Sans Devanagari) and Spanish (Montserrat)
    words = [
        {"word": "Hello", "start": 0.5, "end": 1.0},
        {"word": "world", "start": 1.0, "end": 1.6},
        {"word": "today", "start": 1.6, "end": 2.2},
    ]
    tier = hardware.TIERS["standard"]
    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda: None)
    monkeypatch.setattr(ollama_mgr, "unload", lambda m: None)
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: "qwen3:8b")

    seen_num_ctx = []

    def fake_chat_json(model, system, user, num_ctx, timeout=900, temperature=0.3, num_predict=700, format_schema=None):
        seen_num_ctx.append(num_ctx)
        if "Hinglish" in system:
            return {"lines": ["Namaste duniya aaj"]}
        if "Hindi" in system:
            return {"lines": ["नमस्ते दुनिया आज"]}
        return {"lines": ["Hola mundo hoy"]}

    monkeypatch.setattr(ollama_mgr, "chat_json", fake_chat_json)

    hi_words = translate.translate_clip_words(words, 0.0, 5.0, 3, "Hindi", tier)
    assert len(hi_words) == 1 and hi_words[0]["is_group"] is True
    assert hi_words[0]["start"] == 0.5 and hi_words[0]["end"] == 2.2
    assert seen_num_ctx and all(x == ollama_mgr.effective_num_ctx(tier) for x in seen_num_ctx)

    ass_hi = render.make_ass(hi_words, 1320, "नमस्ते", 300, 3, dur=6.0, sub_font=render.sub_font_for_text(hi_words, "नमस्ते", "Hindi"))
    assert "Style: Sub,Noto Sans Devanagari," in ass_hi
    assert "नमस्ते दुनिया आज" in ass_hi

    hl_words = translate.translate_clip_words(words, 0.0, 5.0, 3, "Hinglish", tier)
    ass_hl = render.make_ass(hl_words, 1320, "Check this", 300, 3, dur=6.0, sub_font=render.sub_font_for_text(hl_words, "Check this", "Hinglish"))
    assert "Style: Sub,Montserrat," in ass_hl
    assert "NAMASTE DUNIYA AAJ" in ass_hl

    es_words = translate.translate_clip_words(words, 0.0, 5.0, 3, "Spanish", tier)
    ass_es = render.make_ass(es_words, 1320, "Hola", 300, 3, dur=6.0, sub_font=render.sub_font_for_text(es_words, "Hola", "Spanish"))
    assert "Style: Sub,Montserrat," in ass_es
    assert "HOLA MUNDO HOY" in ass_es

    # Cross-clip batching translates multiple clips in a single Ollama call
    batch_calls = []

    def fake_multi_chat(model, system, user, num_ctx, timeout=900, temperature=0.3, num_predict=700, format_schema=None):
        batch_calls.append(user)
        return {"lines": ["Pehla clip line", "Doosra clip line"]}

    monkeypatch.setattr(ollama_mgr, "chat_json", fake_multi_chat)
    two_clips = [
        {"word": "First", "start": 0.5, "end": 1.0},
        {"word": "clip.", "start": 1.0, "end": 1.5},
        {"word": "Second", "start": 10.5, "end": 11.0},
        {"word": "clip.", "start": 11.0, "end": 11.6},
    ]
    batched = translate.translate_all_clips_words(two_clips, [(1, 0.0, 3.0), (2, 10.0, 13.0)], 3, "Hinglish", tier)
    assert len(batch_calls) == 1
    assert batched[1][0]["word"] == "Pehla clip line" and batched[1][0]["start"] == 0.5
    assert batched[2][0]["word"] == "Doosra clip line" and batched[2][0]["start"] == 10.5

    # Real ffmpeg render with Hindi & Spanish subtitles
    work = tmp_path / "tr_work"
    work.mkdir()
    out_hi = tmp_path / "hi.mp4"
    render.render_clip(str(sample_video), str(out_hi), 0.0, 4.0, hi_words, "नमस्ते",
                       {"layout": "fit", "subs": True, "translate_to": "Hindi", "trim_silence": False, "has_audio": True},
                       tier, work, Job(str(sample_video), {}))
    assert out_hi.exists() and out_hi.stat().st_size > 1000

    # 3) English translation uses Whisper's built-in translate task
    seen_tasks = []

    def fake_transcribe(job, src, t, hw, glossary="", task="transcribe"):
        seen_tasks.append(task)
        return ([{"start": 0.5, "end": 22.0, "text": "Translated to English"}],
                [{"word": "Translated", "start": 0.5, "end": 1.2}, {"word": "English", "start": 1.2, "end": 2.0}],
                30.0)

    monkeypatch.setattr(pipeline, "transcribe", fake_transcribe)
    monkeypatch.setattr(pipeline, "loudness", lambda job, src: [0.5] * 30)
    monkeypatch.setattr(pipeline, "scene_changes", lambda job, src: [])
    monkeypatch.setattr(pipeline.picker, "pick_clips", lambda *a, **kw: [{"start": 0.5, "end": 22.0, "score": 8.0}])
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: None)
    job_en = Job(str(sample_video), {"clips": 1, "min_len": 15, "max_len": 30, "translate_to": "English", "subs": True})
    pipeline.run_job(job_en)
    assert job_en.status == "done" and seen_tasks == ["translate"]


def test_split2_layout_side_by_side_alternating_and_one_person(monkeypatch, sample_video, tmp_path):
    from app import hardware, render, server
    from app.jobs import Job

    # Off by default in JobIn
    assert server.JobIn(source="https://youtu.be/x").layout == "fit"

    # build_layout("split2") produces 1080x1920 vstack graph
    g_default, hy = render.build_layout({"layout": "split2"})
    assert "vstack" in g_default and "1080:960" in g_default and hy == 960

    tier = hardware.TIERS["lite"]

    # 1) Side-by-side two faces (left ~0.25, right ~0.75) -> split mode + real ffmpeg render
    class FakeDet:
        def setInputSize(self, sz):
            pass

        def detect(self, img):
            # Two faces in YuNet format [x, y, w, h] on 480x270 frame
            import numpy as np
            return 1, np.array([[80, 50, 80, 80], [320, 50, 80, 80]], dtype=np.float32)

    monkeypatch.setattr(render, "_load_face_detector", lambda cv2: ("yunet", FakeDet()))
    plan_2p = render.split2_plan(str(sample_video), 0.0, 4.0, [(0.0, 4.0)])
    assert plan_2p["fallback"] is None and plan_2p["scenes"][0]["mode"] == "split"

    work = tmp_path / "sp_work"
    work.mkdir()
    out_2p = tmp_path / "split2_2p.mp4"
    render.render_clip(str(sample_video), str(out_2p), 0.0, 4.0, [], "Two Speakers",
                       {"layout": "split2", "subs": False, "trim_silence": False, "has_audio": True},
                       tier, work, Job(str(sample_video), {}))
    assert out_2p.exists() and out_2p.stat().st_size > 1000

    # 2) Alternating cameras (1 face per scene across a scene cut) -> falls back cleanly to center
    calls = {"n": 0}

    class AltDet:
        def setInputSize(self, sz):
            pass

        def detect(self, img):
            import numpy as np
            calls["n"] += 1
            x = 70 if calls["n"] <= 4 else 330
            return 1, np.array([[x, 50, 80, 80]], dtype=np.float32)

    monkeypatch.setattr(render, "_load_face_detector", lambda cv2: ("yunet", AltDet()))
    plan_alt = render.split2_plan(str(sample_video), 0.0, 5.0, [(0.0, 5.0)], scenes=[2.5])
    assert plan_alt["fallback"] == "center"

    out_alt = tmp_path / "split2_alt.mp4"
    render.render_clip(str(sample_video), str(out_alt), 0.0, 4.0, [], "Alt Cam",
                       {"layout": "split2", "subs": False, "trim_silence": False, "has_audio": True, "scenes": [2.0]},
                       tier, work, Job(str(sample_video), {}))
    assert out_alt.exists() and out_alt.stat().st_size > 1000

    # 3) One-person / no-face footage -> falls back cleanly to zoom when no face detected
    class NoFaceDet:
        def setInputSize(self, sz):
            pass

        def detect(self, img):
            return 0, None

    monkeypatch.setattr(render, "_load_face_detector", lambda cv2: ("yunet", NoFaceDet()))
    plan_none = render.split2_plan(str(sample_video), 0.0, 4.0, [(0.0, 4.0)])
    assert plan_none["fallback"] == "zoom"

    out_none = tmp_path / "split2_none.mp4"
    render.render_clip(str(sample_video), str(out_none), 0.0, 4.0, [], "One Person",
                       {"layout": "split2", "subs": False, "trim_silence": False, "has_audio": True},
                       tier, work, Job(str(sample_video), {}))
    assert out_none.exists() and out_none.stat().st_size > 1000


def test_face_tracker_hooks_ducking_and_diagnostics(monkeypatch, home, sample_video, tmp_path):
    import subprocess
    from fastapi.testclient import TestClient
    from app import config, hardware, metadata, ollama_mgr, render, server, tools
    from app.jobs import Job

    # 1) Pure track_face_centers: dead-zone (0.10), 2-sample move confirmation, speaker continuity, and scene-cut jump
    samples = [
        (0.5, [(0.25, 100.0), (0.78, 90.0)]),
        (1.0, [(0.31, 100.0), (0.78, 90.0)]),       # inside 0.10 dead-zone -> holds 0.25
        (1.5, [(0.26, 100.0), (0.78, 190.0)]),      # 1st >1.6x dominant detection -> holds 0.25
        (2.0, [(0.26, 100.0), (0.78, 190.0)]),      # speaker switch -> 1st move sample
        (2.5, [(0.26, 100.0), (0.78, 190.0)]),      # 2nd out-of-zone sample -> moves to 0.78
        (5.2, [(0.22, 120.0)]),                     # after scene cut at 5.0
    ]
    kfs = render.track_face_centers(samples, cuts=[5.0])
    assert kfs[0] == (0.5, 0.25)
    assert (2.5, 0.78) in kfs
    assert (1.5, 0.25) in kfs or (2.0, 0.25) in kfs  # hold keyframe before pan
    # Scene jump emitted right before post-cut keyframe
    jump_idx = [i for i, (t, _) in enumerate(kfs) if abs(t - 5.2) < 0.01][0]
    assert kfs[jump_idx - 1][1] == 0.78 and abs(kfs[jump_idx - 1][0] - 5.0) < 0.02

    # 2) Metadata 4B prompt + schema + finalize guardrails
    p_txt = metadata.build_prompt("Teams break at scale. Adding people slows shipping.", title="Team Size")
    assert "OPENING LINE" in p_txt
    seen_calls = []
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: "qwen3.5:4b")

    def fake_chat(model, sys_p, user_p, num_ctx, timeout=900, temperature=0.3, num_predict=700, format_schema=None):
        seen_calls.append({"temperature": temperature, "format_schema": format_schema})
        return {"title": "Small teams ship faster", "hook": "More people, slower team?",
                "description": "Line 1.\nLine 2.", "hashtags": ["teams"], "tags": ["teams"]}

    monkeypatch.setattr(ollama_mgr, "chat_json", fake_chat)
    res_ex = metadata.write(hardware.TIERS["standard"], "Teams break at scale. Adding people slows everything.")
    assert seen_calls and seen_calls[0].get("format_schema") is metadata._SCHEMA and seen_calls[0].get("temperature") == 0.4
    assert res_ex["hook"] != "More people, slower team?"  # copied example rejected -> fallback clause

    res_filler = metadata.finalize({"title": "Why code reviews stall", "hook": "Here is why this matters"},
                                   "Big PRs block releases. Keep changes tiny.")
    assert res_filler["hook"] == "Big PRs block releases"

    res_hi = metadata.finalize({"title": "तेज़ वीडियो एडिटिंग", "hook": "यह तरीका काम करता है"},
                               "यह तरीका हर वीडियो में काम करता है।")
    assert res_hi["hook"] == "यह तरीका काम करता है"

    # 3) Music sidechain ducking + unducked whoosh SFX real ffmpeg render
    music_wav = tmp_path / "bed.wav"
    subprocess.run([tools.find_ffmpeg(), "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=3", str(music_wav)],
                   check=True, capture_output=True)
    monkeypatch.setattr(render, "pick_music", lambda name: str(music_wav) if name else "")
    work = tmp_path / "duck_work"
    work.mkdir()
    out_duck = tmp_path / "ducked.mp4"
    render.render_clip(
        str(sample_video), str(out_duck), 0.0, 4.0, [], "Duck Test",
        {"layout": "fit", "subs": False, "trim_silence": False, "music": "bed.wav", "music_vol": 0.12,
         "punch_in": True, "sfx": True, "has_audio": True},
        hardware.TIERS["lite"], work, Job(str(sample_video), {}),
    )
    assert out_duck.exists() and out_duck.stat().st_size > 1000

    # 4) Redacted diagnostics & local-host check
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOG_DIR / "app.log").write_text(
        "File C:\\Users\\AliceSecret\\Videos\\in.mp4\n"
        "URL https://youtu.be/unlisted1?si=PRIVATE_QUERY_99\n"
        "client_secret=GOCSPX-TOPSECRET\n"
        "Authorization: Bearer ya29.SECRET_TOKEN\n",
        encoding="utf-8",
    )
    c = TestClient(server.app)
    r = c.get("/api/diagnostics")
    assert r.status_code == 200
    txt = r.json()["text"]
    assert "AliceSecret" not in txt and "PRIVATE_QUERY_99" not in txt
    assert "GOCSPX-TOPSECRET" not in txt and "ya29.SECRET_TOKEN" not in txt
    assert "ClipApp Version:" in txt and "https://youtu.be/unlisted1?<redacted>" in txt
    assert c.get("/api/diagnostics", headers={"host": "evil.example"}).status_code == 403


def test_session_recovery_meta_patch_preview_frame_and_open_logs(monkeypatch, home, sample_video, tmp_path):
    from fastapi.testclient import TestClient
    from app import config, server
    from app.jobs import JobManager

    setup_ready()
    out_dir = Path(config.load_settings()["output_dir"])
    folder = out_dir / "Recovered Podcast"
    folder.mkdir(parents=True, exist_ok=True)
    clip_mp4 = folder / "01_demo.mp4"
    clip_mp4.write_bytes(b"fake-mp4")
    clips_data = [{
        "file": "Recovered Podcast/01_demo.mp4",
        "path": str(clip_mp4),
        "title": "Original Title",
        "hook": "Original Hook",
        "description": "Original desc",
        "tags": "ai, coding",
        "start": 1.0,
        "end": 12.0,
        "layout": "fit",
        "style": "hormozi",
        "color": "auto",
        "translate_to": "Spanish",
        "src_path": str(sample_video),
    }]
    (folder / "clips.json").write_text(json.dumps(clips_data), encoding="utf-8")

    # 1) Restart recovery via fresh JobManager / GET /api/jobs
    fresh_mgr = JobManager(lambda j: None)
    monkeypatch.setattr(server, "manager", fresh_mgr)
    c = TestClient(server.app)
    jobs = c.get("/api/jobs").json()
    assert len(jobs) == 1 and jobs[0]["title"] == "Recovered Podcast"
    jid = jobs[0]["id"]
    assert jobs[0]["clips"][0]["translate_to"] == "Spanish"

    # 2) PATCH /api/jobs/{id}/clips/{idx} persists edits to clips.json & upload_info.txt
    pr = c.patch(f"/api/jobs/{jid}/clips/0", json={"title": "Edited Title", "tags": "python, shorts"})
    assert pr.status_code == 200 and pr.json()["clip"]["title"] == "Edited Title"
    disk_clips = json.loads((folder / "clips.json").read_text(encoding="utf-8"))
    assert disk_clips[0]["title"] == "Edited Title" and disk_clips[0]["tags"] == "python, shorts"
    assert "Edited Title" in (folder / "upload_info.txt").read_text(encoding="utf-8")

    # 3) Preview frame extraction + job source streaming + open-logs
    pf = c.get("/api/preview-frame", params={"source": str(sample_video)})
    assert pf.status_code == 200 and pf.headers["content-type"].startswith("image/jpeg") and len(pf.content) > 500
    assert c.get("/api/preview-frame", params={"source": str(tmp_path / "missing.mp4")}).status_code == 404

    src_r = c.get(f"/api/jobs/{jid}/source")
    assert src_r.status_code == 200 and len(src_r.content) > 1000

    opened = []
    monkeypatch.setattr(server, "_open_path", lambda p: opened.append(p))
    assert c.post("/api/open-logs").status_code == 200
    assert opened == [str(config.LOG_DIR)]

    # 4) Verify main.tools is imported (no NameError in desktop launch) & test output stays isolated
    from app import main, tools
    assert (main.tools.bundle_dir() / "assets" / "logo.ico").is_file()
    assert str(tmp_path) in config.load_settings()["output_dir"]

    # 5) Verify ytdlp_js_args returns valid --js-runtimes flag when deno/node is present
    js_args = tools.ytdlp_js_args()
    assert js_args == [] or (len(js_args) == 2 and js_args[0] == "--js-runtimes")


def test_fast_youtube_custom_whisper_cuda_and_sentence_translation(monkeypatch, home, sample_video, tmp_path):
    import shutil
    from fastapi.testclient import TestClient
    from app import config, cuda_mgr, hardware, models, ollama_mgr, pipeline, server, translate
    from app.jobs import Job

    setup_ready("lite")
    c = TestClient(server.app)

    # 1) Custom Whisper model + large-v3-turbo + fast_youtube_mode + CUDA endpoints
    assert "large-v3-turbo" in models.REPOS
    assert c.post("/api/settings", json={"whisper_model": "bad-model"}).status_code == 400
    assert c.post("/api/settings", json={"whisper_model": "large-v3-turbo", "fast_youtube_mode": True}).status_code == 200
    assert models.effective_whisper(hardware.TIERS["lite"]) == "large-v3-turbo"
    ws = c.get("/api/whisper/status").json()
    assert any(m["key"] == "large-v3-turbo" for m in ws["models"])
    assert "installed" in c.get("/api/cuda/status").json()
    # Reset whisper_model back to Tier Default for fast mode test
    assert c.post("/api/settings", json={"whisper_model": ""}).status_code == 200

    # 2) Sentence-level translation groups full sentences and distributes across caption groups
    sent_calls = []

    def fake_sent_chat(model, system, user, num_ctx, timeout=900, temperature=0.3, num_predict=700, format_schema=None):
        sent_calls.append(user)
        return {"lines": ["Yeh poora sentence ek saath translate hua"]}

    monkeypatch.setattr(ollama_mgr, "ensure_running", lambda: None)
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: "qwen3.5:4b")
    monkeypatch.setattr(ollama_mgr, "chat_json", fake_sent_chat)
    six_words = [
        {"word": "This", "start": 0.5, "end": 0.9},
        {"word": "whole", "start": 0.9, "end": 1.3},
        {"word": "sentence", "start": 1.3, "end": 1.8},
        {"word": "translates", "start": 1.8, "end": 2.3},
        {"word": "with", "start": 2.3, "end": 2.7},
        {"word": "context.", "start": 2.7, "end": 3.2},
    ]
    tr_groups = translate.translate_clip_words(six_words, 0.0, 4.0, 3, "Hinglish", hardware.TIERS["standard"])
    assert len(sent_calls) == 1 and len(tr_groups) == 2
    assert tr_groups[0]["start"] == 0.5 and tr_groups[1]["end"] == 3.2

    # 3) parse_json3_captions + Fast YouTube captions-first skips full download()
    j3 = tmp_path / "demo.en.json3"
    j3.write_text(json.dumps({
        "events": [
            {"tStartMs": 1000, "dDurationMs": 8000, "segs": [{"utf8": "First point here."}]},
            {"tStartMs": 9000, "dDurationMs": 8000, "segs": [{"utf8": "Second point here."}]},
            {"tStartMs": 17000, "dDurationMs": 8000, "segs": [{"utf8": "Third point here."}]},
            {"tStartMs": 25000, "dDurationMs": 8000, "segs": [{"utf8": "Fourth point here."}]},
            {"tStartMs": 33000, "dDurationMs": 8000, "segs": [{"utf8": "Fifth point here."}]},
        ]
    }), encoding="utf-8")
    p_segs, p_words, p_dur = pipeline.parse_json3_captions(j3)
    assert len(p_segs) == 5 and len(p_words) >= 10 and p_dur >= 41.0

    monkeypatch.setattr(pipeline, "download", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Full download should not run!")))
    monkeypatch.setattr(pipeline, "_fetch_youtube_subs", lambda job, url, wd: (p_segs, p_words, p_dur))
    monkeypatch.setattr(pipeline.picker, "pick_clips", lambda *a, **kw: [{"start": 5.0, "end": 28.0, "score": 8.5}])
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: None)

    def fake_dl_section(job, url, start, end, out_path, tier):
        shutil.copy2(sample_video, out_path)
        return out_path

    monkeypatch.setattr(pipeline, "download_section", fake_dl_section)
    monkeypatch.setattr(pipeline, "transcribe", lambda job, src, tier, hw, g="", **kw: (
        [{"start": 3.5, "end": 20.0, "text": "Aligned words."}],
        [{"word": "Aligned", "start": 3.5, "end": 4.0}, {"word": "words.", "start": 4.0, "end": 4.6}],
        25.0,
    ))
    j_fast = Job("https://www.youtube.com/watch?v=fast123", {"clips": 1, "min_len": 15, "max_len": 40, "subs": True})
    j_fast.title = "Fast YT Test"
    pipeline.run_job(j_fast)
    assert j_fast.status == "done" and len(j_fast.clips) == 1
    assert j_fast.clips[0]["src_offset"] == 2.0 and Path(j_fast.clips[0]["path"]).exists()
    assert Path(j_fast.clips[0]["path"]).with_suffix(".srt").is_file()
    assert "Fast YouTube" in j_fast.runtime_flags


def test_srt_sync_on_trim_silence(sample_video, tmp_path):
    from app import hardware, render

    out = tmp_path / "trimmed.mp4"
    # Words span [0.5, 17.5] with a 3.0s silence gap between 1.5s and 4.5s
    words = [
        {"word": "Before", "start": 0.5, "end": 1.0},
        {"word": "gap.", "start": 1.0, "end": 1.5},
        {"word": "After", "start": 4.5, "end": 6.0},
        {"word": "silence", "start": 6.0, "end": 9.0},
        {"word": "trim", "start": 9.0, "end": 12.0},
        {"word": "keeps", "start": 12.0, "end": 14.5},
        {"word": "sync.", "start": 14.5, "end": 17.5},
    ]
    opts = {
        "style": "hormozi",
        "layout": "fit",
        "color": "auto",
        "subs": True,
        "bar": False,
        "trim_silence": True,
        "max_gap": 0.6,
        "words_per_line": 2,
        "has_audio": True,
        "force_cpu_encode": True,
    }
    render.render_clip(str(sample_video), str(out), 0.5, 18.0, words, "", opts, hardware.TIERS["lite"], tmp_path)
    srt = out.with_suffix(".srt")
    assert srt.is_file()
    txt = srt.read_text(encoding="utf-8")
    assert "Before gap." in txt and "After silence" in txt
    # Post-trim: 3.0s gap trimmed down; "After silence" starts well before 00:00:03
    after_block = [blk for blk in txt.strip().split("\n\n") if "After silence" in blk][0]
    start_ts = after_block.splitlines()[1].split(" --> ")[0]
    assert start_ts < "00:00:03,000"


def test_fast_youtube_custom_rerender_cache_reset_diag_and_cuda_retry(monkeypatch, home, sample_video, tmp_path):
    import shutil
    import sys
    import types
    from fastapi.testclient import TestClient
    from app import config, cuda_mgr, hardware, jobs, metadata, models, ollama_mgr, picker, pipeline, server
    from app.jobs import Job

    setup_ready("lite")
    c = TestClient(server.app)

    # 1) Fast YouTube job: custom clip creation, expanded rerender, protected cache paths, 409 on /source
    dl_calls = []

    def fake_dl_sec(job, url, start, end, out_path, tier):
        dl_calls.append((round(start, 2), round(end, 2), Path(out_path).name))
        shutil.copy2(sample_video, out_path)
        return out_path

    tr_file = config.CACHE_DIR / "fast_tr.json"
    tr_file.parent.mkdir(parents=True, exist_ok=True)
    tr_file.write_text(json.dumps({
        "segments": [
            {"start": 10.0, "end": 18.0, "text": "Segment one text."},
            {"start": 20.0, "end": 28.0, "text": "Segment two text."},
        ],
        "words": [
            {"word": "Segment", "start": 10.0, "end": 11.0},
            {"word": "one.", "start": 11.0, "end": 12.0},
            {"word": "Segment", "start": 20.0, "end": 21.0},
            {"word": "two.", "start": 21.0, "end": 22.0},
        ],
        "duration": 35.0,
        "fast_mode": True,
    }), encoding="utf-8")

    out_dir = Path(config.load_settings()["output_dir"]) / "FastJob"
    out_dir.mkdir(parents=True, exist_ok=True)
    clip1_mp4 = out_dir / "01_clip.mp4"
    sec1_mp4 = config.CACHE_DIR / "sec_fastj_1.mp4"
    shutil.copy2(sample_video, clip1_mp4)
    shutil.copy2(sample_video, sec1_mp4)

    jf = Job("https://www.youtube.com/watch?v=abc123", {"clips": 1, "subs": True, "layout": "fit"})
    jf.id = "fastj"
    jf.title = "FastJob"
    jf.status = "done"
    jf.fast_mode = True
    jf.folder = str(out_dir)
    jf.transcript_cache_path = str(tr_file)
    jf.add_flag("Fast YouTube")
    jf.clips = [{
        "file": "FastJob/01_clip.mp4",
        "path": str(clip1_mp4),
        "title": "Clip 1",
        "hook": "Hook 1",
        "description": "Desc",
        "tags": "a",
        "start": 10.0,
        "end": 18.0,
        "layout": "fit",
        "style": "hormozi",
        "color": "auto",
        "src_path": str(sec1_mp4),
        "src_offset": 7.0,
        "transcript_cache_path": str(tr_file),
    }]
    server.manager.jobs[jf.id] = jf

    # Protected cache paths must include clip's sec1_mp4 even though jf.src_path == ""
    prot = {Path(p).resolve() for p in server.manager.protected_cache_paths()}
    assert sec1_mp4.resolve() in prot and tr_file.resolve() in prot

    # Job API exposes source_available=True (section/re-edit works) & full_source_available=False (/source returns 409)
    jinfo = c.get(f"/api/jobs/{jf.id}").json()
    assert jinfo["source_available"] is True and jinfo["full_source_available"] is False
    assert "Fast YouTube" in jinfo["runtime_flags"]
    r_src = c.get(f"/api/jobs/{jf.id}/source")
    assert r_src.status_code == 409

    # Expanded rerender outside [7.0, 7.0 + ~12s] triggers section re-download
    monkeypatch.setattr(pipeline, "download_section", fake_dl_sec)
    monkeypatch.setattr(pipeline, "transcribe", lambda *a, **kw: ([], [], 0.0))
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda *a, **kw: None)
    r_re = c.post(f"/api/jobs/{jf.id}/clips/0/rerender", json={"start": 2.0, "end": 16.0})
    assert r_re.status_code == 200
    assert any(s == 0.0 and e == 19.0 for s, e, _ in dl_calls)
    assert jf.clips[0]["src_offset"] == 0.0
    assert clip1_mp4.with_suffix(".srt").is_file()

    # Custom clip from transcript works in Fast YouTube mode
    r_cust = c.post(f"/api/jobs/{jf.id}/clips/custom", json={"start": 20.0, "end": 28.0, "title": "Manual Cut"})
    assert r_cust.status_code == 200 and r_cust.json()["index"] == 1
    assert len(jf.clips) == 2 and jf.clips[1]["src_offset"] == 17.0
    assert Path(jf.clips[1]["path"]).with_suffix(".srt").is_file()

    # 2) Diagnostics includes redacted errors.log tail (e.g. C:\Users\Alice and URL query)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOG_DIR / "errors.log").write_text("line1 C:\\Users\\Alice\\secret https://youtu.be/abc?token=xyz\n", encoding="utf-8")
    diag = c.get("/api/diagnostics").json()["text"]
    assert "Recent errors.log (last 25 lines, redacted):" in diag
    assert "Alice" not in diag and "?token=xyz" not in diag

    # 3) Deduplicated AI fallback warning
    warns = []
    monkeypatch.setattr(ollama_mgr, "chat_json", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    translate_res = pipeline.translate.translate_all_clips_words(
        [{"word": "hi", "start": 0.0, "end": 0.5}],
        [(1, 0.0, 1.0), (2, 2.0, 3.0)],
        3, "Hindi", hardware.TIERS["standard"], model_override="qwen3.5:4b",
        on_warn=warns.append,
    )
    assert 1 in translate_res and len(warns) == 1

    # 4) Reset cleans CUDA_LIBS_DIR and manager.jobs
    cuda_dummy = config.CUDA_LIBS_DIR / "cublas64_12.dll"
    config.CUDA_LIBS_DIR.mkdir(parents=True, exist_ok=True)
    cuda_dummy.write_text("dll", encoding="utf-8")
    r_reset = c.post("/api/reset", json={"remove_ollama_models": False})
    assert r_reset.status_code == 200
    assert not cuda_dummy.exists() and not config.CUDA_LIBS_DIR.exists()
    assert server.manager.jobs == {}

    # 5) Transient CUDA error does not lock _cuda_failed permanently
    pipeline.reset_cuda_flag()
    attempts = []

    class FakeWhisper:
        def __init__(self, model_dir, device="cpu", compute_type="int8", cpu_threads=1):
            attempts.append((device, compute_type))
            if device == "cuda" and len([a for a in attempts if a[0] == "cuda"]) <= 2:
                raise RuntimeError("CUDA out of memory")

        def transcribe(self, arr, vad_filter=False):
            return [], None

    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 1))
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeWhisper))
    monkeypatch.setattr(cuda_mgr, "register_dll_dirs", lambda: [])
    j1 = Job("a.mp4", {})
    pipeline._load_whisper(tmp_path, hardware.detect(), j1)
    assert pipeline._cuda_failed is False and "CPU Whisper" in j1.runtime_flags

    # Now let CUDA succeed on next call instead of remaining permanently locked out
    class GoodCudaWhisper:
        def __init__(self, model_dir, device="cpu", compute_type="int8", cpu_threads=1):
            self.device = device

        def transcribe(self, arr, vad_filter=False):
            return [], None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=GoodCudaWhisper))
    j2 = Job("b.mp4", {})
    m2 = pipeline._load_whisper(tmp_path, hardware.detect(), j2)
    assert m2.device == "cuda" and "GPU CUDA" in j2.runtime_flags


def test_download_quality_and_fast_youtube_word_timing(monkeypatch, home, sample_video, tmp_path):
    import shutil
    import subprocess
    from fastapi.testclient import TestClient
    from app import config, hardware, ollama_mgr, pipeline, server
    from app.jobs import Job

    setup_ready("lite")
    c = TestClient(server.app)

    # 1) download_quality + fast_youtube_realign settings validation & persistence
    sys_info = c.get("/api/system").json()
    assert sys_info["download_quality"] == "1080" and sys_info["fast_youtube_realign"] is False
    assert c.post("/api/settings", json={"download_quality": "invalid"}).status_code == 400
    assert c.post("/api/settings", json={"download_quality": "1440", "fast_youtube_realign": True}).status_code == 200
    assert c.get("/api/system").json()["download_quality"] == "1440"
    assert "-S" in pipeline._download_format_args({"download_quality": "1440"}, hardware.TIERS["lite"])
    fmt_1440 = pipeline._download_format_args({"download_quality": "1440"}, hardware.TIERS["lite"])
    assert "bv*[height<=1440]+ba/b[height<=1440]/b" in fmt_1440 and "vcodec:h264" not in " ".join(fmt_1440)
    fmt_best = pipeline._download_format_args({"download_quality": "best"}, hardware.TIERS["lite"])
    assert "bv*+ba/b" in fmt_best
    assert c.post("/api/settings", json={"download_quality": "1080", "fast_youtube_realign": False}).status_code == 200

    # 2) parse_json3_captions with real tOffsetMs skips per-clip Whisper unless fast_youtube_realign=True
    j3_timed = tmp_path / "timed.en.json3"
    j3_timed.write_text(json.dumps({
        "events": [
            {"tStartMs": 1000, "dDurationMs": 4000, "segs": [
                {"utf8": "One", "tOffsetMs": 0},
                {"utf8": "two", "tOffsetMs": 600},
                {"utf8": "three", "tOffsetMs": 1200},
                {"utf8": "four.", "tOffsetMs": 1800},
            ]},
            {"tStartMs": 5000, "dDurationMs": 4000, "segs": [
                {"utf8": "Five", "tOffsetMs": 0},
                {"utf8": "six", "tOffsetMs": 700},
                {"utf8": "seven", "tOffsetMs": 1400},
                {"utf8": "eight.", "tOffsetMs": 2100},
            ]},
            {"tStartMs": 10000, "dDurationMs": 5000, "segs": [{"utf8": "More", "tOffsetMs": 0}, {"utf8": "words", "tOffsetMs": 800}]},
            {"tStartMs": 15000, "dDurationMs": 5000, "segs": [{"utf8": "Keep", "tOffsetMs": 0}, {"utf8": "talking", "tOffsetMs": 900}]},
            {"tStartMs": 20000, "dDurationMs": 5000, "segs": [{"utf8": "Almost", "tOffsetMs": 0}, {"utf8": "done.", "tOffsetMs": 900}]},
        ]
    }), encoding="utf-8")
    p_segs, p_words, p_dur = pipeline.parse_json3_captions(j3_timed)
    assert pipeline._words_have_timing(p_words, 0.0, 26.0) is True

    whisper_calls = []
    monkeypatch.setattr(pipeline, "download", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Full download ran unexpectedly")))
    monkeypatch.setattr(pipeline, "_fetch_youtube_subs", lambda job, url, wd: (p_segs, p_words, p_dur))
    monkeypatch.setattr(pipeline.picker, "pick_clips", lambda *a, **kw: [{"start": 1.0, "end": 18.0, "score": 8.0}])
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: None)
    monkeypatch.setattr(pipeline, "download_section", lambda job, url, s, e, out, t, **kw: shutil.copy2(sample_video, out) or out)
    monkeypatch.setattr(pipeline, "transcribe", lambda *a, **kw: (whisper_calls.append(True), ([], [], 0.0))[1])

    j_skip = Job("https://www.youtube.com/watch?v=timed123", {"clips": 1, "min_len": 10, "max_len": 30, "subs": True})
    j_skip.title = "Timed Skip Whisper"
    pipeline.run_job(j_skip)
    assert j_skip.status == "done" and len(whisper_calls) == 0

    # Enabling fast_youtube_realign forces per-clip Whisper even when tOffsetMs exists
    c.post("/api/settings", json={"fast_youtube_realign": True})
    j_force = Job("https://www.youtube.com/watch?v=timed123", {"clips": 1, "min_len": 10, "max_len": 30, "subs": True})
    j_force.title = "Timed Force Whisper"
    pipeline.run_job(j_force)
    assert len(whisper_calls) == 1

    # 3) _fetch_youtube_subs logs reason on timeout instead of failing silently
    monkeypatch.undo()
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("yt-dlp", 45)))
    j_to = Job("https://www.youtube.com/watch?v=slow123", {})
    assert pipeline._fetch_youtube_subs(j_to, j_to.source, tmp_path) is None
    assert any("timed out" in line.lower() for line in j_to.logs)


def test_scene_changes_ranged_progress_and_deferred_per_clip(monkeypatch, sample_video, tmp_path):
    import subprocess
    from app import ollama_mgr, pipeline, tools
    from app.jobs import Job

    # 1) Ranged scene_changes detects only cuts inside [start, end], offsets pts by start, and reports progress
    cut_vid = tmp_path / "cuts.mp4"
    ff = tools.find_ffmpeg()
    subprocess.run([
        ff, "-y",
        "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2:r=10",
        "-f", "lavfi", "-i", "color=c=white:s=320x240:d=4:r=10",
        "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=4:r=10",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cut_vid),
    ], check=True, capture_output=True)

    ticks = []
    job = Job(str(cut_vid), {})
    cuts = pipeline.scene_changes(job, cut_vid, start=4.0, end=8.0, duration=4.0, progress=ticks.append)
    assert any(5.4 <= t <= 6.6 for t in cuts), f"expected cut near 6.0s, got {cuts}"
    assert all(4.0 <= t <= 8.0 for t in cuts), f"expected cuts only inside [4.0, 8.0], got {cuts}"
    assert ticks and ticks[-1] == 1.0 and all(0.0 <= x <= 1.0 for x in ticks)

    # 2) run_job skips scene_changes for layout='fit' and scopes it per-clip for layout='center'
    setup_ready()
    monkeypatch.setattr(pipeline, "transcribe", lambda j, src, t, hw, g="": (
        [{"start": 1.0, "end": 18.0, "text": "Hello world clip"}],
        [{"word": "Hello", "start": 1.0, "end": 1.5}, {"word": "world", "start": 1.6, "end": 2.0}],
        30.0,
    ))
    monkeypatch.setattr(pipeline, "loudness", lambda j, src: [0.5] * 30)
    monkeypatch.setattr(pipeline.picker, "pick_clips", lambda *a, **kw: [{"start": 2.0, "end": 16.0, "score": 8.5}])
    monkeypatch.setattr(ollama_mgr, "effective_llm", lambda t, s=None: None)

    seen_calls = []

    def spy_scene_changes(j, src, start=None, end=None, duration=None, progress=None):
        seen_calls.append((start, end))
        return []

    monkeypatch.setattr(pipeline, "scene_changes", spy_scene_changes)

    j_fit = Job(str(sample_video), {"clips": 1, "min_len": 10, "max_len": 30, "layout": "fit", "subs": False})
    pipeline.run_job(j_fit)
    assert j_fit.status == "done" and seen_calls == []

    j_center = Job(str(sample_video), {"clips": 1, "min_len": 10, "max_len": 30, "layout": "center", "subs": False})
    pipeline.run_job(j_center)
    assert j_center.status == "done" and len(seen_calls) == 1
    assert seen_calls[0][0] is not None and seen_calls[0][1] is not None
    assert seen_calls[0][0] >= 0.0 and seen_calls[0][1] < 20.0


