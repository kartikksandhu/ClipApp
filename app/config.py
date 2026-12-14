"""Paths and persisted settings."""
import json
import os
import sys
import threading
from pathlib import Path

APP_NAME = "ClipApp"
VERSION = "0.5.1"


def _app_dir() -> Path:
    env = os.environ.get("CLIPAPP_HOME")
    if env:
        return Path(env)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP_NAME
    return Path.home() / ".clipapp"


APP_DIR = _app_dir()
MODELS_DIR = APP_DIR / "models"
WHISPER_DIR = MODELS_DIR / "whisper"
BIN_DIR = APP_DIR / "bin"
WORK_DIR = APP_DIR / "work"
CACHE_DIR = APP_DIR / "cache"
MUSIC_DIR = APP_DIR / "music"
LOG_DIR = APP_DIR / "logs"
CUDA_LIBS_DIR = APP_DIR / "cuda_libs"
SETTINGS_FILE = APP_DIR / "settings.json"


def ensure_dirs() -> None:
    for d in (APP_DIR, MODELS_DIR, WHISPER_DIR, BIN_DIR, WORK_DIR, CACHE_DIR, MUSIC_DIR, LOG_DIR, CUDA_LIBS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def cleanup_stale_work() -> None:
    """Remove leftover temporary job folders from interrupted runs."""
    import shutil
    if not WORK_DIR.exists():
        return
    for item in WORK_DIR.iterdir():
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)


def cleanup_cache(keep_days: float | None = None, protect=()) -> int:
    """Remove cached downloads and transcripts older than `keep_days` days, skipping protected paths."""
    import time
    if not CACHE_DIR.exists():
        return 0
    if keep_days is None:
        keep_days = float(load_settings().get("cache_keep_days", 7))
    if keep_days <= 0:
        return 0
    protected = set()
    for p in (protect or ()):
        if not p:
            continue
        try:
            rp = Path(p).resolve()
            protected.add(rp)
            if rp.name.startswith("dl_") and rp.suffix == ".mp4":
                protected.add(rp.with_suffix(".info.json"))
        except OSError:
            pass
    cutoff = time.time() - keep_days * 86400
    removed = 0
    for item in CACHE_DIR.iterdir():
        try:
            if item.is_file() and item.resolve() not in protected and item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
                removed += 1
        except OSError:
            pass
    return removed


def default_output_dir() -> Path:
    base = Path.home() / "Videos"
    if not base.exists():
        base = Path.home()
    return base / APP_NAME


DEFAULTS = {
    "tier": None,              # chosen during first-run setup
    "setup_done": False,
    "llm_ready": False,
    "output_dir": str(default_output_dir()),
    "cache_enabled": True,
    "cache_keep_days": 7,
    "ollama_model": "",
    "whisper_model": "",
    "fast_youtube_mode": True,
    "fast_youtube_realign": False,
    "download_quality": "1080",
    "force_cpu_encode": False,
    "studio_prefs": {},
}

_lock = threading.Lock()


def load_settings() -> dict:
    ensure_dirs()
    data = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            data.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return data


def save_settings(updates: dict) -> dict:
    with _lock:
        data = load_settings()
        data.update(updates)
        SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data
