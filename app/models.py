"""Download the Whisper speech model with resume, retries and real progress."""
import fnmatch
import threading
import time
from pathlib import Path

import requests

from . import config

REPOS = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v3-turbo": "Systran/faster-whisper-large-v3-turbo",
}
MODEL_META = {
    "tiny": {"label": "tiny (~80 MB)", "mb": 80},
    "base": {"label": "base (~150 MB)", "mb": 150},
    "small": {"label": "small (~500 MB)", "mb": 500},
    "medium": {"label": "medium (~1.5 GB)", "mb": 1500},
    "large-v3-turbo": {"label": "large-v3-turbo (~1.6 GB · best for Hindi/Hinglish)", "mb": 1600},
}
WANTED = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
HF = "https://huggingface.co"


def effective_whisper(tier, settings: dict | None = None) -> str:
    """Return user's custom Whisper model if selected and valid, otherwise the tier default."""
    s = settings if settings is not None else config.load_settings()
    custom = str(s.get("whisper_model") or "").strip()
    if custom in REPOS:
        return custom
    return getattr(tier, "whisper", "small")


def list_models() -> list[dict]:
    return [
        {"key": k, "label": MODEL_META[k]["label"], "mb": MODEL_META[k]["mb"], "installed": is_ready(k)}
        for k in REPOS
    ]


def model_dir(name: str) -> Path:
    return config.WHISPER_DIR / name


def is_ready(name: str) -> bool:
    d = model_dir(name)
    return (d / ".complete").exists() and (d / "model.bin").exists()


def _list_files(repo: str):
    r = requests.get(f"{HF}/api/models/{repo}", params={"blobs": "true"}, timeout=30)
    r.raise_for_status()
    files = []
    for s in r.json().get("siblings", []):
        n = s["rfilename"]
        if any(fnmatch.fnmatch(n, p) for p in WANTED):
            files.append((n, int(s.get("size") or 0)))
    if not files:
        raise RuntimeError(f"No model files found for {repo}")
    return files


def _fetch(url: str, dest: Path, expected: int, on_bytes, retries: int = 8):
    part = dest.with_suffix(dest.suffix + ".part")
    attempt = 0
    while True:
        have = part.stat().st_size if part.exists() else 0
        if expected and have == expected:
            break
        try:
            headers = {"Range": f"bytes={have}-"} if have else {}
            with requests.get(url, headers=headers, stream=True, timeout=(15, 60)) as r:
                if r.status_code == 416:      # already complete
                    break
                r.raise_for_status()
                mode = "ab" if (have and r.status_code == 206) else "wb"
                if mode == "wb":
                    have = 0
                with open(part, mode) as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            f.write(chunk)
                            have += len(chunk)
                            on_bytes(len(chunk))
            if not expected or part.stat().st_size >= expected:
                break
        except (requests.RequestException, OSError):
            attempt += 1
            if attempt > retries:
                raise
            time.sleep(min(2 * attempt, 15))
    part.replace(dest)


def download_whisper(name: str, progress=lambda frac, msg: None) -> Path:
    """progress(fraction 0..1, message)"""
    if name not in REPOS:
        raise ValueError(f"Unknown Whisper model: {name}")
    config.ensure_dirs()
    d = model_dir(name)
    if is_ready(name):
        progress(1.0, "Speech model already installed")
        return d
    d.mkdir(parents=True, exist_ok=True)
    repo = REPOS[name]
    progress(0.0, "Preparing speech model download...")
    files = _list_files(repo)
    total = sum(s for _, s in files) or 1
    done = 0
    last = [0.0]

    def on_bytes(n):
        nonlocal done
        done += n
        now = time.time()
        if now - last[0] > 0.25:
            last[0] = now
            progress(min(done / total, 0.999),
                     f"Downloading speech model ({done / 1e6:.0f} of {total / 1e6:.0f} MB)")

    for fname, size in files:
        dest = d / fname
        if dest.exists() and (not size or dest.stat().st_size == size):
            done += dest.stat().st_size
            continue
        _fetch(f"{HF}/{repo}/resolve/main/{fname}", dest, size, on_bytes)
    (d / ".complete").write_text("ok")
    progress(1.0, "Speech model ready")
    return d


class WhisperInstallState:
    def __init__(self):
        self._lock = threading.Lock()
        self.running = False
        self.done = False
        self.progress = 0.0
        self.message = ""
        self.error = ""
        self.model = ""

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self.running, "done": self.done,
                "progress": self.progress, "message": self.message,
                "error": self.error, "model": self.model,
            }

    def start(self, name: str) -> bool:
        if name not in REPOS:
            raise ValueError(f"Unknown Whisper model: {name}")
        with self._lock:
            if self.running:
                return False
            self.running, self.done, self.progress, self.error, self.model = True, False, 0.0, "", name
            self.message = f"Downloading {name}..."

        def worker():
            try:
                download_whisper(name, progress=lambda f, m: self._set(f, m))
                with self._lock:
                    self.running, self.done, self.progress, self.message = False, True, 1.0, f"{name} ready"
            except Exception as exc:
                with self._lock:
                    self.running, self.error, self.message = False, str(exc) or exc.__class__.__name__, "Download failed"

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _set(self, f: float, m: str) -> None:
        with self._lock:
            self.progress = round(min(max(f, 0.0), 1.0), 4)
            self.message = m


WHISPER_STATE = WhisperInstallState()
