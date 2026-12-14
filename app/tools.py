"""Locating and running the bundled command line tools (ffmpeg, yt-dlp)."""
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from . import config

IS_WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW


class Cancelled(Exception):
    pass


def popen_kwargs() -> dict:
    return {"creationflags": NO_WINDOW} if IS_WIN else {}


def kill_process_tree(proc) -> None:
    """Terminate a subprocess and any children it spawned (e.g. yt-dlp -> ffmpeg)."""
    if proc is None or proc.poll() is not None:
        return
    if IS_WIN:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                **popen_kwargs(),
            )
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def bundle_dir() -> Path:
    """Folder that holds bundled resources (works in dev and when frozen)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def _exe(name: str) -> str:
    return name + (".exe" if IS_WIN else "")


def find_ffmpeg() -> str:
    cand = bundle_dir() / "tools" / _exe("ffmpeg")
    if cand.exists():
        return str(cand)
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError("ffmpeg was not found. Reinstall ClipApp.")


def fonts_dir() -> str:
    return str(bundle_dir() / "assets" / "fonts")


def find_deno() -> str | None:
    cand = bundle_dir() / "tools" / _exe("deno")
    if cand.exists():
        return str(cand)
    return shutil.which("deno")


def ytdlp_js_args() -> list[str]:
    """Return yt-dlp --js-runtimes flag pointing to bundled deno (or system deno/node) when available."""
    deno = find_deno()
    if deno:
        return ["--js-runtimes", f"deno:{deno}"]
    node = shutil.which("node")
    if node:
        return ["--js-runtimes", f"node:{node}"]
    return []


def ensure_ytdlp() -> str:
    """Returns a writable copy of yt-dlp (so it can update itself)."""
    config.ensure_dirs()
    bundled = bundle_dir() / "tools" / _exe("yt-dlp")
    dest = config.BIN_DIR / _exe("yt-dlp")
    if bundled.exists():
        # Copy to a writable place so yt-dlp can update itself. A self-updated copy is newer than the
        # bundled one, so it is kept until a newer ClipApp ships a newer bundled file.
        if not dest.exists() or bundled.stat().st_mtime > dest.stat().st_mtime + 1:
            shutil.copy2(bundled, dest)
        return str(dest)
    found = shutil.which("yt-dlp")
    if found:
        return found
    raise RuntimeError("yt-dlp was not found. Reinstall ClipApp.")


def update_ytdlp() -> str:
    """Self-update the standalone yt-dlp. Returns a short message."""
    exe = ensure_ytdlp()
    if not exe.startswith(str(config.BIN_DIR)):
        return "yt-dlp is managed by the system (skipped update)"
    try:
        r = subprocess.run([exe, "-U"], capture_output=True, text=True, timeout=180,
                           errors="replace", **popen_kwargs())
        out = (r.stdout + r.stderr).strip().splitlines()
        return out[-1] if out else "yt-dlp update finished"
    except Exception as e:  # network down etc. is not fatal
        return f"yt-dlp update skipped: {e}"


def run_stream(cmd, on_line, job=None):
    """Run a command, feeding each output line to on_line. Returns (returncode, tail)."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", bufsize=1, **popen_kwargs())
    if job is not None:
        job.proc = p
    tail = []
    try:
        for line in p.stdout:
            line = line.rstrip()
            if not line:
                continue
            tail.append(line)
            tail = tail[-25:]
            on_line(line)
            if job is not None and job.cancelled:
                kill_process_tree(p)
                break
        p.wait()
    finally:
        if job is not None:
            job.proc = None
    if job is not None and job.cancelled:
        raise Cancelled()
    return p.returncode, tail


class InstallTaskState:
    """Thread-safe background installer progress state shared by Whisper and CUDA downloads."""

    def __init__(self, extra_fn=None):
        self._lock = threading.Lock()
        self._extra_fn = extra_fn
        self.running = False
        self.done = False
        self.progress = 0.0
        self.message = ""
        self.error = ""
        self.extra: dict = {}

    def snapshot(self) -> dict:
        with self._lock:
            out = {
                "running": self.running,
                "done": self.done,
                "progress": self.progress,
                "message": self.message,
                "error": self.error,
                **self.extra,
            }
        if self._extra_fn:
            out.update(self._extra_fn())
        return out

    def start(self, work_fn, initial_msg: str, extra: dict | None = None) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running, self.done, self.progress, self.error = True, False, 0.0, ""
            self.message = initial_msg
            self.extra = dict(extra or {})

        def worker():
            try:
                done_msg = work_fn(lambda f, m: self._set(f, m))
                with self._lock:
                    self.running, self.done, self.progress = False, True, 1.0
                    self.message = done_msg or "Ready"
            except Exception as exc:
                with self._lock:
                    self.running, self.error, self.message = False, str(exc) or exc.__class__.__name__, "Download failed"

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _set(self, f: float, m: str) -> None:
        with self._lock:
            self.progress = round(min(max(f, 0.0), 1.0), 4)
            self.message = m
