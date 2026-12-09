"""Paths and persisted settings."""
import json
import os
import sys
import threading
from pathlib import Path

APP_NAME = "ClipApp"
VERSION = "0.2.0"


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
LOG_DIR = APP_DIR / "logs"
SETTINGS_FILE = APP_DIR / "settings.json"


def ensure_dirs() -> None:
    for d in (APP_DIR, MODELS_DIR, WHISPER_DIR, BIN_DIR, WORK_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


def cleanup_stale_work() -> None:
    """Remove leftover temporary job folders from interrupted runs."""
    import shutil
    if not WORK_DIR.exists():
        return
    for item in WORK_DIR.iterdir():
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)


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
