"""Local web server: JSON API + the user interface (shown inside the app window)."""
import os
import platform
import re
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import config, cuda_mgr, hardware, models, ollama_mgr, pipeline, render, setup, tools, translate, youtube
from .jobs import JobManager

app = FastAPI(title="ClipApp")
manager = JobManager(pipeline.run_job)
UI_DIR = tools.bundle_dir() / "app" / "ui"
ASSETS_DIR = tools.bundle_dir() / "assets"


class JobIn(BaseModel):
    source: str = Field(min_length=3, max_length=2000)
    layout: str = "fit"                      # fit | stack | center | zoom
    style: str = "hormozi"                   # hormozi | neon | fire | minimal | cinema | boxed
    color: str = "auto"                      # auto | none | vivid | cinematic | bw
    bg: str = "blur"                         # blur | black (fit / zoom layout)
    clips: int = Field(3, ge=1, le=20)
    min_len: int = Field(20, ge=8, le=90)
    max_len: int = Field(60, ge=15, le=180)
    min_score: float = Field(6.5, ge=0.0, le=10.0)
    subs: bool = True
    words_per_line: int = Field(3, ge=1, le=6)
    translate_to: str = Field("", max_length=32)
    bar: bool = True
    trim_silence: bool = True
    punch_in: bool = False
    emph_zoom: bool = False
    track: bool = False
    sfx: bool = False
    sfx_vol: float = Field(0.5, ge=0.0, le=1.5)
    keywords: str = Field("", max_length=400)
    music: str = Field("", max_length=200)
    music_vol: float = Field(0.12, ge=0.0, le=1.0)
    cta: str = Field("", max_length=60)
    focus: str = Field("", max_length=200)
    glossary: str = Field("", max_length=400)
    cam: str = "br"
    cam_w: float = Field(0.25, ge=0.1, le=0.6)
    cam_h: float = Field(0.25, ge=0.1, le=0.6)
    cx: float = Field(0.5, ge=0.0, le=1.0)


class SetupIn(BaseModel):
    tier: str


class SettingsIn(BaseModel):
    output_dir: Optional[str] = None
    cache_enabled: Optional[bool] = None
    cache_keep_days: Optional[int] = Field(None, ge=1, le=90)
    ollama_model: Optional[str] = Field(None, max_length=120)
    whisper_model: Optional[str] = Field(None, max_length=64)
    fast_youtube_mode: Optional[bool] = None
    fast_youtube_realign: Optional[bool] = None
    download_quality: Optional[str] = None
    force_cpu_encode: Optional[bool] = None
    studio_prefs: Optional[dict] = None


class WhisperInstallIn(BaseModel):
    model: str = Field(..., max_length=64)


class ResetIn(BaseModel):
    remove_ollama_models: bool = True


class YouTubeConfigIn(BaseModel):
    client_id: str = ""
    client_secret: str = ""
    raw_json: str = ""


class UploadClipItem(BaseModel):
    index: int = Field(ge=0)
    title: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[str] = None
    privacy: str = "private"


class YouTubeUploadIn(BaseModel):
    items: list[UploadClipItem]
    first_publish_in_hours: float = Field(0.0, ge=0.0, le=720.0)
    schedule_gap_hours: float = Field(0.0, ge=0.0, le=168.0)


class RerenderIn(BaseModel):
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    hook: Optional[str] = Field(None, max_length=100)
    style: Optional[str] = None
    layout: Optional[str] = None
    color: Optional[str] = None
    translate_to: Optional[str] = Field(None, max_length=32)
    edited_text: Optional[str] = Field(None, max_length=4000)
    words: Optional[list[dict]] = None


class ClipMetaPatchIn(BaseModel):
    title: Optional[str] = Field(None, max_length=100)
    hook: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=2000)
    tags: Optional[str] = Field(None, max_length=500)


class CustomClipIn(BaseModel):
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    title: str = Field("", max_length=100)
    hook: str = Field("", max_length=100)


class BatchPreviewIn(BaseModel):
    sources: list[str] = Field(min_length=1, max_length=50)
    max_items: int = Field(10, ge=1, le=25)


class BatchIn(BaseModel):
    sources: list[str] = Field(min_length=1, max_length=25)
    max_items: int = Field(10, ge=1, le=25)
    auto_expand: bool = True
    auto_upload: bool = False                # RULE 4: default to no upload
    layout: str = "fit"
    style: str = "hormozi"
    color: str = "auto"
    bg: str = "blur"
    clips: int = Field(3, ge=1, le=20)
    min_len: int = Field(20, ge=8, le=90)
    max_len: int = Field(60, ge=15, le=180)
    min_score: float = Field(6.5, ge=0.0, le=10.0)
    subs: bool = True
    words_per_line: int = Field(3, ge=1, le=6)
    translate_to: str = Field("", max_length=32)
    bar: bool = True
    trim_silence: bool = True
    punch_in: bool = False
    emph_zoom: bool = False
    track: bool = False
    sfx: bool = False
    sfx_vol: float = Field(0.5, ge=0.0, le=1.5)
    keywords: str = Field("", max_length=400)
    music: str = Field("", max_length=200)
    music_vol: float = Field(0.12, ge=0.0, le=1.0)
    cta: str = Field("", max_length=60)
    focus: str = Field("", max_length=200)
    glossary: str = Field("", max_length=400)
    cam: str = "br"
    cam_w: float = Field(0.25, ge=0.1, le=0.6)
    cam_h: float = Field(0.25, ge=0.1, le=0.6)
    cx: float = Field(0.5, ge=0.0, le=1.0)


@app.get("/")
def index():
    return FileResponse(UI_DIR / "index.html")


@app.get("/logo.png")
def logo():
    p = ASSETS_DIR / "logo.png"
    if not p.exists():
        raise HTTPException(404, "Logo not found")
    return FileResponse(p, media_type="image/png")


def _dir_size_mb(path: Path) -> float:
    total = 0
    if not path.exists():
        return 0.0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 1)


@app.get("/api/system")
def system():
    s = config.load_settings()
    info = hardware.describe(hardware.detect())
    tier = s.get("tier")
    ready = bool(s.get("setup_done") and tier in hardware.TIERS and models.is_ready(hardware.TIERS[tier].whisper))
    info.update(
        ready=ready,
        tier=tier,
        output_dir=s["output_dir"],
        version=config.VERSION,
        storage_mb=_dir_size_mb(config.APP_DIR),
        cache_mb=_dir_size_mb(config.CACHE_DIR),
        cache_enabled=bool(s.get("cache_enabled", True)),
        cache_keep_days=int(s.get("cache_keep_days", 7)),
        ollama_model=str(s.get("ollama_model") or ""),
        whisper_model=str(s.get("whisper_model") or ""),
        whisper_models=models.list_models(),
        whisper_install=models.WHISPER_STATE.snapshot(),
        fast_youtube_mode=bool(s.get("fast_youtube_mode", True)),
        fast_youtube_realign=bool(s.get("fast_youtube_realign", False)),
        download_quality=str(s.get("download_quality") or "1080"),
        cuda=cuda_mgr.CUDA_STATE.snapshot(),
        force_cpu_encode=bool(s.get("force_cpu_encode", False)),
        studio_prefs=s.get("studio_prefs") or {},
        music_dir=str(config.MUSIC_DIR),
        music_files=render.list_music(),
        youtube=youtube.status(),
        app_dir=str(config.APP_DIR),
        setup=setup.STATE.snapshot(),
    )
    return info


@app.post("/api/setup")
def start_setup(body: SetupIn):
    if body.tier not in hardware.TIERS:
        raise HTTPException(400, "Unknown quality level")
    if not setup.STATE.start(body.tier):
        raise HTTPException(409, "Setup is already running")
    return {"ok": True}


@app.get("/api/setup")
def setup_status():
    return setup.STATE.snapshot()


STUDIO_PREF_KEYS = {
    "layout", "style", "color", "bg", "clips", "min_len", "max_len", "min_score",
    "subs", "words_per_line", "translate_to", "bar", "trim_silence", "punch_in", "emph_zoom",
    "track", "sfx", "keywords", "music", "music_vol", "cta", "cam", "cam_w", "cam_h", "cx",
}


def _clean_studio_prefs(raw: dict) -> dict:
    return {k: v for k, v in raw.items() if k in STUDIO_PREF_KEYS and isinstance(v, (str, int, float, bool))}


@app.post("/api/settings")
def save_settings(body: SettingsIn):
    updates = {}
    if body.output_dir:
        p = Path(body.output_dir).expanduser()
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise HTTPException(400, "Cannot use that folder")
        updates["output_dir"] = str(p)
    if body.cache_enabled is not None:
        updates["cache_enabled"] = body.cache_enabled
    if body.cache_keep_days is not None:
        updates["cache_keep_days"] = body.cache_keep_days
    if body.ollama_model is not None:
        updates["ollama_model"] = body.ollama_model.strip()
    if body.whisper_model is not None:
        wm = body.whisper_model.strip()
        if wm and wm not in models.REPOS:
            raise HTTPException(400, f"Unknown Whisper model: {wm}")
        updates["whisper_model"] = wm
    if body.fast_youtube_mode is not None:
        updates["fast_youtube_mode"] = body.fast_youtube_mode
    if body.fast_youtube_realign is not None:
        updates["fast_youtube_realign"] = body.fast_youtube_realign
    if body.download_quality is not None:
        dq = body.download_quality.strip().lower()
        if dq not in ("720", "1080", "1440", "best"):
            raise HTTPException(400, f"Unsupported download quality: {body.download_quality}")
        updates["download_quality"] = dq
    if body.force_cpu_encode is not None:
        updates["force_cpu_encode"] = body.force_cpu_encode
    if body.studio_prefs is not None:
        updates["studio_prefs"] = _clean_studio_prefs(body.studio_prefs)
    return config.save_settings(updates)


@app.get("/api/ollama/models")
def list_ollama_models():
    return ollama_mgr.list_models()


@app.get("/api/whisper/status")
def whisper_status():
    return {"models": models.list_models(), "install": models.WHISPER_STATE.snapshot()}


@app.post("/api/whisper/install")
def install_whisper_model(body: WhisperInstallIn):
    wm = body.model.strip()
    if wm not in models.REPOS:
        raise HTTPException(400, f"Unknown Whisper model: {wm}")
    if not models.WHISPER_STATE.start(wm):
        raise HTTPException(409, "A speech model download is already running.")
    return {"ok": True, "model": wm}


@app.get("/api/cuda/status")
def cuda_status():
    return cuda_mgr.CUDA_STATE.snapshot()


@app.post("/api/cuda/install")
def install_cuda():
    if not cuda_mgr.CUDA_STATE.start():
        raise HTTPException(409, "GPU speech acceleration download is already running.")
    return {"ok": True}


def redact_diagnostics_text(text: str) -> str:
    """Scrub Windows usernames/home paths, URL query strings, and OAuth secrets/tokens from diagnostics."""
    home = os.path.expanduser("~")
    if home and len(home) > 3:
        text = text.replace(home, "%USERPROFILE%")
    text = re.sub(r"[A-Za-z]:\\Users\\[^\\/\s\"']+", r"C:\\Users\\<user>", text)
    text = re.sub(r"/(?:Users|home)/[^/\s\"']+", "/<user>", text)
    text = re.sub(r"(https?://[^\s?\"']+)\?[^\s\"']*", r"\1?<redacted>", text)
    text = re.sub(r"(?i)(client_secret|refresh_token|access_token)\s*[:=]\s*\S+", r"\1=<redacted>", text)
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]+", "Bearer <redacted>", text)
    return text


@app.get("/api/diagnostics")
def get_diagnostics(request: Request):
    host = (request.headers.get("host") or "").split(":")[0].strip("[]").lower()
    if host and host not in ("127.0.0.1", "localhost", "::1", "testserver"):
        raise HTTPException(403, "Diagnostics are only available locally.")

    s = config.load_settings()
    hw = hardware.detect()
    try:
        ff = tools.find_ffmpeg()
    except Exception:
        ff = ""
    try:
        yt = tools.ensure_ytdlp()
    except Exception:
        yt = ""
    enc = "libx264" if s.get("force_cpu_encode", False) else (render._best_encoder() if ff else "unknown")
    ol = ollama_mgr.list_models()
    yt_conn = False
    try:
        yt_conn = bool(youtube.status().get("connected"))
    except Exception:
        yt_conn = False

    lines = [
        f"ClipApp Version: {config.VERSION}",
        f"OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"Python: {platform.python_version()}",
        f"Tier: {s.get('tier') or 'unset'}",
        f"Hardware: {hw.summary() if hasattr(hw, 'summary') else hw}",
        f"Encoder: {enc} (force_cpu={bool(s.get('force_cpu_encode', False))})",
        f"ffmpeg: {'found' if ff else 'missing'}",
        f"yt-dlp: {'found' if yt else 'missing'}",
        f"Ollama: {'running' if ol.get('running') else 'stopped'} | selected={s.get('ollama_model') or 'Tier Default'} | pulled={len(ol.get('models') or [])}",
        f"YouTube OAuth connected: {'yes' if yt_conn else 'no'}",
        "",
        "Recent app.log (last 40 lines, redacted):",
    ]
    log_file = config.LOG_DIR / "app.log"
    if log_file.is_file():
        try:
            tail = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            lines.extend(tail if tail else ["<empty>"])
        except Exception:
            lines.append("<unreadable>")
    else:
        lines.append("<no app.log>")

    err_file = config.LOG_DIR / "errors.log"
    if err_file.is_file():
        try:
            err_tail = err_file.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            if err_tail:
                lines.extend(["", "Recent errors.log (last 25 lines, redacted):"] + err_tail)
        except Exception:
            lines.extend(["", "errors.log: <unreadable>"])

    return {"text": redact_diagnostics_text("\n".join(lines))}


@app.post("/api/cache/clear")
def clear_cache():
    if any(j.status in ("queued", "running") for j in manager.list()):
        raise HTTPException(409, "Wait for or cancel the active clip job before clearing the cache.")
    shutil.rmtree(config.CACHE_DIR, ignore_errors=True)
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "cache_mb": 0.0}


@app.get("/api/music")
def get_music():
    config.MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    return {"dir": str(config.MUSIC_DIR), "files": render.list_music()}


@app.post("/api/open-music")
def open_music():
    config.MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    _open_path(str(config.MUSIC_DIR))
    return {"ok": True}


@app.post("/api/reset")
def reset_app_data(body: ResetIn):
    if setup.STATE.running or any(j.status in ("queued", "running") for j in manager.list()):
        raise HTTPException(409, "Wait for setup or cancel the active clip job before deleting app data.")

    removed_ollama = []
    if body.remove_ollama_models:
        for tag in sorted({t.llm for t in hardware.TIERS.values() if t.llm}):
            if ollama_mgr.delete_model(tag):
                removed_ollama.append(tag)

    out_dir_keep = str(config.load_settings().get("output_dir") or config.OUTPUT_DIR)
    for folder in (config.WHISPER_DIR, config.MODELS_DIR, config.CUDA_LIBS_DIR,
                   config.BIN_DIR, config.WORK_DIR, config.CACHE_DIR):
        shutil.rmtree(folder, ignore_errors=True)
    pipeline.reset_cuda_flag()
    manager.jobs.clear()
    manager._restored_dirs.add(out_dir_keep)
    if config.LOG_DIR.exists():
        for p in config.LOG_DIR.iterdir():
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
    try:
        config.SETTINGS_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    youtube.clear_all()
    setup.STATE.reset()
    return {"ok": True, "removed_ollama": removed_ollama}


def _validate_job_opts(body) -> None:
    s = config.load_settings()
    if not s.get("setup_done"):
        raise HTTPException(409, "Finish the setup first")
    if (body.cam not in ("tl", "tr", "bl", "br") or body.layout not in ("fit", "stack", "center", "zoom", "split2")
            or body.bg not in ("blur", "black") or body.style not in render.STYLES
            or body.color not in ("auto", "none", "vivid", "cinematic", "bw")):
        raise HTTPException(400, "Invalid option")
    if body.max_len <= body.min_len:
        raise HTTPException(400, "Maximum length must be longer than the minimum")
    t_lang = str(getattr(body, "translate_to", "") or "").strip()
    if t_lang and t_lang not in translate.SUPPORTED_LANGUAGES:
        raise HTTPException(400, "Unsupported subtitle translation language")


@app.post("/api/jobs")
def create_job(body: JobIn):
    _validate_job_opts(body)
    opts = body.model_dump()
    source = opts.pop("source")
    config.save_settings({"studio_prefs": _clean_studio_prefs(opts)})
    job = manager.submit(source, opts)
    return job.to_dict()


@app.post("/api/jobs/batch/preview")
def preview_batch(body: BatchPreviewIn):
    s = config.load_settings()
    if not s.get("setup_done"):
        raise HTTPException(409, "Finish the setup first")
    return pipeline.expand_sources(body.sources, body.max_items)


@app.post("/api/jobs/batch")
def create_batch(body: BatchIn):
    import uuid
    _validate_job_opts(body)
    opts = body.model_dump()
    raw_sources = opts.pop("sources")
    max_items = opts.pop("max_items")
    auto_expand = opts.pop("auto_expand")
    opts.pop("auto_upload", None)
    if auto_expand:
        expanded = pipeline.expand_sources(raw_sources, max_items)
        resolved = [it["source"] for it in expanded["items"]]
    else:
        resolved = [str(s).strip().strip('"') for s in raw_sources if str(s).strip()][:max_items]
    if not resolved:
        raise HTTPException(400, "No valid video links or files provided.")

    config.save_settings({"studio_prefs": _clean_studio_prefs(opts)})
    batch_id = uuid.uuid4().hex[:10]
    total = len(resolved)
    jobs = [manager.submit(src, dict(opts), batch_id=batch_id, batch_index=idx, batch_total=total).to_dict()
            for idx, src in enumerate(resolved, 1)]
    return {"batch_id": batch_id, "total": total, "jobs": jobs}


@app.get("/api/batches/{batch_id}")
def get_batch(batch_id: str):
    jobs = manager.list_batch(batch_id)
    if not jobs:
        raise HTTPException(404, "Unknown batch")
    return {"batch_id": batch_id, "total": len(jobs), "jobs": [j.to_dict() for j in jobs]}


@app.post("/api/batches/{batch_id}/cancel")
def cancel_batch(batch_id: str):
    jobs = manager.list_batch(batch_id)
    if not jobs:
        raise HTTPException(404, "Unknown batch")
    for j in jobs:
        if j.status in ("queued", "running"):
            j.cancel()
    return {"ok": True, "batch_id": batch_id}


@app.get("/api/jobs")
def list_jobs():
    out_dir = str(config.load_settings().get("output_dir") or config.OUTPUT_DIR)
    if out_dir not in manager._restored_dirs:
        manager.restore_recent_jobs(out_dir)
    return [j.to_dict() for j in manager.list()]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    return j.to_dict()


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    j.cancel()
    return {"ok": True}


@app.post("/api/jobs/{job_id}/clips/{idx}/rerender")
def rerender_clip_endpoint(job_id: str, idx: int, body: RerenderIn):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    if j.status != "done" or not j.clips:
        raise HTTPException(409, "Wait until the job finishes rendering clips.")
    if body.layout and body.layout not in ("fit", "stack", "center", "zoom", "split2"):
        raise HTTPException(400, "Invalid layout")
    if body.style and body.style not in render.STYLES:
        raise HTTPException(400, "Invalid style")
    if body.color and body.color not in ("auto", "none", "vivid", "cinematic", "bw"):
        raise HTTPException(400, "Invalid color grade")
    if body.translate_to and body.translate_to.strip() not in translate.SUPPORTED_LANGUAGES:
        raise HTTPException(400, "Unsupported subtitle translation language")
    try:
        clip = pipeline.rerender_clip(
            j, idx, body.start, body.end,
            hook=body.hook, style=body.style, layout=body.layout, color=body.color,
            edited_text=body.edited_text, words_override=body.words,
            translate_to=body.translate_to,
        )
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))
    except (IndexError, ValueError) as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "clip": clip, "job": j.to_dict()}


@app.patch("/api/jobs/{job_id}/clips/{idx}")
def patch_clip_metadata(job_id: str, idx: int, body: ClipMetaPatchIn):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    if j.status != "done" or not j.clips:
        raise HTTPException(409, "Wait until the job finishes rendering clips.")
    try:
        clip = pipeline.update_clip_metadata(
            j, idx, title=body.title, hook=body.hook, description=body.description, tags=body.tags,
        )
    except IndexError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "clip": clip, "job": j.to_dict()}


@app.get("/api/jobs/{job_id}/source")
def get_job_source(job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    info = j.to_dict()
    if not info.get("full_source_available"):
        raise HTTPException(409, "Preview unavailable in Fast YouTube mode (full video not downloaded). You can still click Create Clip from Selection.")
    if not j.src_path or not Path(j.src_path).is_file():
        raise HTTPException(404, "Source video is unavailable.")
    return FileResponse(j.src_path)


@app.get("/api/preview-frame")
def preview_frame(source: str = ""):
    import hashlib
    src_in = source.strip().strip('"')
    if not src_in or not os.path.isfile(src_in):
        raise HTTPException(404, "Local video file not found.")
    st = Path(src_in).stat()
    key = hashlib.sha1(f"{src_in}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")).hexdigest()[:12]
    cache_dir = config.WORK_DIR / "preview_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_jpg = cache_dir / f"frame_{key}.jpg"
    if not out_jpg.is_file():
        ff = tools.find_ffmpeg()
        for ss in ("2.0", "0.0"):
            subprocess.run(
                [ff, "-hide_banner", "-y", "-ss", ss, "-i", src_in, "-frames:v", "1", "-q:v", "4", str(out_jpg)],
                capture_output=True, **tools.popen_kwargs(),
            )
            if out_jpg.is_file() and out_jpg.stat().st_size > 0:
                break
    if not out_jpg.is_file() or out_jpg.stat().st_size == 0:
        raise HTTPException(422, "Could not extract a preview frame.")
    return FileResponse(out_jpg, media_type="image/jpeg")


@app.get("/api/jobs/{job_id}/transcript")
def get_job_transcript(job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    try:
        return pipeline.load_job_transcript(j)
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/jobs/{job_id}/clips/custom")
def create_custom_clip_endpoint(job_id: str, body: CustomClipIn):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Unknown job")
    if j.status != "done":
        raise HTTPException(409, "Wait until the job finishes first.")
    try:
        new_idx = pipeline.create_custom_clip(j, body.start, body.end, body.title, body.hook)
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "index": new_idx, "job": j.to_dict()}


def _open_path(path: str):
    if sys.platform == "win32":
        os.startfile(path)  # noqa
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class PathIn(BaseModel):
    path: Optional[str] = None


@app.post("/api/open-folder")
def open_folder(body: PathIn):
    root = Path(config.load_settings()["output_dir"]).resolve()
    target = Path(body.path).resolve() if body.path else root
    if root not in target.parents and target != root:
        raise HTTPException(400, "Not allowed")
    target.mkdir(parents=True, exist_ok=True)
    _open_path(str(target))
    return {"ok": True}


@app.post("/api/open-logs")
def open_logs():
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    _open_path(str(config.LOG_DIR))
    return {"ok": True}


@app.post("/api/open-studio")
def open_studio():
    webbrowser.open("https://studio.youtube.com")
    return {"ok": True}


@app.get("/api/youtube/status")
def youtube_status():
    return youtube.status()


@app.post("/api/youtube/config")
def youtube_config(body: YouTubeConfigIn):
    try:
        youtube.save_client_config(body.client_id, body.client_secret, body.raw_json)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return youtube.status()


@app.post("/api/youtube/connect")
def youtube_connect():
    try:
        started = youtube.start_auth()
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "started": started, **youtube.status()}


@app.post("/api/youtube/disconnect")
def youtube_disconnect():
    youtube.disconnect()
    return youtube.status()


@app.post("/api/jobs/{job_id}/upload")
def youtube_upload(job_id: str, body: YouTubeUploadIn):
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown job")
    if job.status != "done" or not job.clips:
        raise HTTPException(409, "Wait until the job finishes rendering clips.")
    items = []
    for it in body.items:
        if it.index < 0 or it.index >= len(job.clips):
            raise HTTPException(400, f"Invalid clip index {it.index}")
        items.append(it.model_dump())
    try:
        return youtube.start_upload(job, items, body.first_publish_in_hours, body.schedule_gap_hours)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/youtube/upload/{upload_id}")
def youtube_upload_status(upload_id: str):
    t = youtube.get_upload(upload_id)
    if not t:
        raise HTTPException(404, "Unknown upload")
    return t


@app.get("/files/{rel:path}")
def serve_file(rel: str):
    root = Path(config.load_settings()["output_dir"]).resolve()
    p = (root / rel).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(p)


@app.exception_handler(Exception)
async def on_error(_, exc):
    return JSONResponse({"detail": str(exc) or exc.__class__.__name__}, status_code=500)
