"""Find, install, start and talk to Ollama (only needed for tiers that use an AI model)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from . import config
from .tools import IS_WIN, Cancelled, popen_kwargs

HOST = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
INSTALLER_URL = "https://ollama.com/download/OllamaSetup.exe"


def find_ollama():
    found = shutil.which("ollama")
    if found:
        return found
    if IS_WIN:
        for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")):
            if not base:
                continue
            for sub in ("Programs/Ollama/ollama.exe", "Ollama/ollama.exe"):
                p = Path(base) / sub
                if p.exists():
                    return str(p)
    return None


def is_running() -> bool:
    try:
        return requests.get(f"{HOST}/api/version", timeout=2).status_code == 200
    except requests.RequestException:
        return False


def install(progress=lambda f, m: None):
    """Download the official installer and run it silently (Windows only)."""
    if not IS_WIN:
        raise RuntimeError("Please install Ollama from https://ollama.com and try again.")
    tmp = Path(tempfile.gettempdir()) / "OllamaSetup.exe"
    progress(0.0, "Downloading Ollama...")
    with requests.get(INSTALLER_URL, stream=True, timeout=(15, 60)) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0) or 1
        got = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                f.write(chunk)
                got += len(chunk)
                progress(min(got / total, 0.95) * 0.9, f"Downloading Ollama ({got / 1e6:.0f} of {total / 1e6:.0f} MB)")
    progress(0.92, "Installing Ollama (this can take a minute)...")
    subprocess.run([str(tmp), "/SILENT", "/NORESTART"], check=False, timeout=900, **popen_kwargs())
    for _ in range(30):
        if find_ollama():
            break
        time.sleep(1)
    if not find_ollama():
        raise RuntimeError("Ollama could not be installed automatically. Install it from https://ollama.com, then press Retry.")
    progress(1.0, "Ollama installed")


def ensure_running(timeout: int = 45):
    if is_running():
        return
    exe = find_ollama()
    if not exe:
        raise RuntimeError("Ollama is not installed.")
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **popen_kwargs())
    for _ in range(timeout):
        if is_running():
            return
        time.sleep(1)
    raise RuntimeError("Ollama did not start. Restart the app or reboot and try again.")


def has_model(tag: str) -> bool:
    try:
        r = requests.get(f"{HOST}/api/tags", timeout=5)
        names = {m.get("name", "") for m in r.json().get("models", [])}
        return tag in names or f"{tag}:latest" in names
    except Exception:
        return False


def list_models() -> dict:
    """Return locally pulled Ollama models, or a helpful message if Ollama is not running."""
    try:
        r = requests.get(f"{HOST}/api/tags", timeout=3)
        r.raise_for_status()
        names = sorted({m.get("name", "").strip() for m in r.json().get("models", []) if m.get("name")})
        return {"running": True, "models": names, "message": ""}
    except requests.RequestException:
        if find_ollama():
            msg = "Ollama is not running. Start Ollama from the Start Menu (or run 'ollama serve') and click Refresh."
        else:
            msg = "Ollama is not installed yet. Run Setup with Basic or higher, or install it from ollama.com."
        return {"running": False, "models": [], "message": msg}


def effective_llm(tier, settings: dict | None = None) -> str | None:
    """Return the user's selected local Ollama model override, or the tier's default model."""
    s = settings if settings is not None else config.load_settings()
    custom = str(s.get("ollama_model") or "").strip()
    return custom or getattr(tier, "llm", None)


def effective_num_ctx(tier) -> int:
    """Single consistent context window size across both picker and metadata calls."""
    base = int(getattr(tier, "num_ctx", 0) or 4096)
    return min(max(base, 4096), 8192)


def pull(tag: str, progress=lambda f, m: None):
    layers = {}
    progress(0.0, f"Downloading AI model {tag}...")
    with requests.post(f"{HOST}/api/pull", json={"model": tag, "stream": True}, stream=True, timeout=(15, 600)) as r:
        r.raise_for_status()
        for raw in r.iter_lines():
            if not raw:
                continue
            ev = json.loads(raw)
            if ev.get("error"):
                raise RuntimeError(f"Ollama: {ev['error']}")
            digest, total = ev.get("digest"), ev.get("total")
            if digest and total:
                layers[digest] = (ev.get("completed", 0), total)
            tot = sum(t for _, t in layers.values())
            if tot:
                comp = sum(c for c, _ in layers.values())
                progress(min(comp / tot, 0.999), f"Downloading AI model {tag} ({comp / 1e9:.1f} of {tot / 1e9:.1f} GB)")
            elif ev.get("status"):
                progress(0.0, ev["status"].capitalize())
    progress(1.0, "AI model ready")


def extract_json(text: str):
    """Pull the first JSON object out of a model reply (handles ``` fences and chatter)."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    a, b = text.find("{"), text.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(text[a:b + 1])
        except Exception:
            return None
    return None


_tls = threading.local()


@contextmanager
def cancellable(fn):
    prev = getattr(_tls, "cancelled", None)
    _tls.cancelled = fn
    try:
        yield
    finally:
        _tls.cancelled = prev


def chat_json(model: str, system: str, user: str, num_ctx: int, timeout: int = 900,
              temperature: float = 0.3, num_predict: int = 700, format_schema=None):
    cancelled = getattr(_tls, "cancelled", None)
    body = {
        "model": model, "stream": True, "think": False,
        "format": format_schema if format_schema is not None else "json",
        "keep_alive": "10m",
        "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": num_predict},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    chunks = []
    with requests.post(f"{HOST}/api/chat", json=body, stream=True, timeout=(15, min(timeout, 120))) as r:
        r.raise_for_status()
        for raw in r.iter_lines():
            if cancelled and cancelled():
                raise Cancelled()
            if not raw:
                continue
            ev = json.loads(raw)
            if ev.get("error"):
                raise RuntimeError(f"Ollama: {ev['error']}")
            part = ev.get("message", {}).get("content", "")
            if part:
                chunks.append(part)
            if ev.get("done"):
                break
    return extract_json("".join(chunks))


def unload(model: str):
    try:
        requests.post(f"{HOST}/api/generate", json={"model": model, "keep_alive": 0}, timeout=10)
    except Exception:
        pass


def delete_model(tag: str) -> bool:
    """Remove a pulled Ollama model if present, without installing or starting Ollama unnecessarily."""
    if not tag:
        return False
    if is_running():
        try:
            r = requests.delete(f"{HOST}/api/delete", json={"model": tag}, timeout=20)
            return r.status_code in (200, 204)
        except Exception:
            return False
    exe = find_ollama()
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "rm", tag], capture_output=True, text=True, timeout=30, **popen_kwargs())
        return r.returncode == 0
    except Exception:
        return False
