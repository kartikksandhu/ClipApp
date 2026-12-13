"""Local web server: JSON API + the user interface (shown inside the app window)."""
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import config, hardware, models, ollama_mgr, pipeline, render, setup, tools, youtube
from .jobs import JobManager

app = FastAPI(title="ClipApp")
manager = JobManager(pipeline.run_job)
UI_DIR = tools.bundle_dir() / "app" / "ui"


class JobIn(BaseModel):
    source: str = Field(min_length=3, max_length=2000)
    layout: str = "fit"                      # fit | stack | center | zoom
    style: str = "hormozi"                   # hormozi | neon | fire | minimal | cinema | boxed
    color: str = "auto"                      # auto | none | vivid | cinematic | bw
    bg: str = "blur"                         # blur | black (fit / zoom layout)
    clips: int = Field(3, ge=1, le=10)
    min_len: int = Field(20, ge=8, le=90)
    max_len: int = Field(60, ge=15, le=180)
    min_score: float = Field(6.5, ge=0.0, le=10.0)
    subs: bool = True
    words_per_line: int = Field(3, ge=1, le=6)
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


@app.get("/")
def index():
    return FileResponse(UI_DIR / "index.html")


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
    return config.save_settings(updates)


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

    for folder in (config.WHISPER_DIR, config.MODELS_DIR, config.BIN_DIR, config.WORK_DIR, config.CACHE_DIR):
        shutil.rmtree(folder, ignore_errors=True)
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


@app.post("/api/jobs")
def create_job(body: JobIn):
    s = config.load_settings()
    if not s.get("setup_done"):
        raise HTTPException(409, "Finish the setup first")
    if (body.cam not in ("tl", "tr", "bl", "br") or body.layout not in ("fit", "stack", "center", "zoom")
            or body.bg not in ("blur", "black") or body.style not in render.STYLES
            or body.color not in ("auto", "none", "vivid", "cinematic", "bw")):
        raise HTTPException(400, "Invalid option")
    if body.max_len <= body.min_len:
        raise HTTPException(400, "Maximum length must be longer than the minimum")
    opts = body.model_dump()
    source = opts.pop("source")
    job = manager.submit(source, opts)
    return job.to_dict()


@app.get("/api/jobs")
def list_jobs():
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
