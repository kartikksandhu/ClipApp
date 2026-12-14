"""On-demand NVIDIA CUDA 12 runtime DLL installer for faster-whisper GPU acceleration."""
import ctypes
import os
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import requests

from . import config

_DLL_HANDLES = []
_PACKAGES = ("nvidia-cublas-cu12", "nvidia-cudnn-cu12")


def register_dll_dirs() -> None:
    """Register %LOCALAPPDATA%\\ClipApp\\cuda_libs for Windows DLL lookup if present."""
    d = config.CUDA_LIBS_DIR
    if not d.is_dir():
        return
    sd = str(d)
    if sd not in os.environ.get("PATH", ""):
        os.environ["PATH"] = sd + os.pathsep + os.environ.get("PATH", "")
    if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
        try:
            _DLL_HANDLES.append(os.add_dll_directory(sd))
        except OSError:
            pass


def is_ready() -> bool:
    """Return True if cublas64_12.dll + cudnn runtime DLLs are available locally or on system."""
    d = config.CUDA_LIBS_DIR
    if (d / ".complete").is_file() and (d / "cublas64_12.dll").is_file():
        return True
    if sys.platform == "win32":
        register_dll_dirs()
        try:
            ctypes.WinDLL("cublas64_12.dll")
            return True
        except OSError:
            return False
    return False


def _pypi_win64_wheel(pkg: str) -> tuple[str, int]:
    r = requests.get(f"https://pypi.org/pypi/{pkg}/json", timeout=30)
    r.raise_for_status()
    data = r.json()
    for item in data.get("urls") or []:
        fn = item.get("filename", "")
        if fn.endswith(".whl") and "win_amd64" in fn:
            return item["url"], int(item.get("size") or 0)
    raise RuntimeError(f"No Windows x64 wheel found for {pkg}")


def install_cuda_libs(progress=lambda frac, msg: None) -> Path:
    """Download nvidia-cublas-cu12 and nvidia-cudnn-cu12 DLLs into config.CUDA_LIBS_DIR."""
    config.ensure_dirs()
    dest = config.CUDA_LIBS_DIR
    dest.mkdir(parents=True, exist_ok=True)
    if is_ready():
        register_dll_dirs()
        progress(1.0, "GPU speech acceleration ready")
        return dest

    progress(0.02, "Checking NVIDIA CUDA runtime packages...")
    wheels = [_pypi_win64_wheel(pkg) for pkg in _PACKAGES]
    total = sum(sz for _, sz in wheels) or 1
    done = 0

    for idx, (url, _) in enumerate(wheels, 1):
        with tempfile.NamedTemporaryFile(suffix=".whl", delete=False) as tf:
            tmp_path = Path(tf.name)
        try:
            with requests.get(url, stream=True, timeout=(15, 120)) as r:
                r.raise_for_status()
                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            f.write(chunk)
                            done += len(chunk)
                            progress(min(done / total, 0.92),
                                     f"Downloading CUDA runtime ({done / 1e6:.0f} of {total / 1e6:.0f} MB)...")
            progress(0.93 + 0.03 * idx, f"Extracting CUDA libraries ({idx}/{len(wheels)})...")
            with zipfile.ZipFile(tmp_path) as zf:
                for member in zf.namelist():
                    if member.lower().endswith(".dll"):
                        name = Path(member).name
                        with zf.open(member) as src_f, open(dest / name, "wb") as out_f:
                            out_f.write(src_f.read())
        finally:
            tmp_path.unlink(missing_ok=True)

    (dest / ".complete").write_text("ok", encoding="utf-8")
    register_dll_dirs()
    progress(1.0, "GPU speech acceleration ready")
    return dest


class CudaInstallState:
    def __init__(self):
        self._lock = threading.Lock()
        self.running = False
        self.done = False
        self.progress = 0.0
        self.message = ""
        self.error = ""

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "installed": is_ready(),
                "running": self.running,
                "done": self.done,
                "progress": self.progress,
                "message": self.message,
                "error": self.error,
            }

    def start(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running, self.done, self.progress, self.error = True, False, 0.0, ""
            self.message = "Starting GPU speech acceleration setup..."

        def worker():
            try:
                from . import pipeline
                install_cuda_libs(progress=lambda f, m: self._set(f, m))
                pipeline.reset_cuda_flag()
                with self._lock:
                    self.running, self.done, self.progress, self.message = False, True, 1.0, "GPU speech acceleration ready"
            except Exception as exc:
                with self._lock:
                    self.running, self.error, self.message = False, str(exc) or exc.__class__.__name__, "GPU install failed"

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _set(self, f: float, m: str) -> None:
        with self._lock:
            self.progress = round(min(max(f, 0.0), 1.0), 4)
            self.message = m


CUDA_STATE = CudaInstallState()
