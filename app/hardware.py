"""Detect the PC and recommend a quality tier (lighter models for weaker machines)."""
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, asdict
from typing import Optional

from . import config
from .tools import popen_kwargs


@dataclass(frozen=True)
class Tier:
    key: str
    label: str
    description: str
    whisper: str                 # faster-whisper model size
    llm: Optional[str]           # Ollama model tag, or None = no AI model, smart auto-picking only
    num_ctx: int                 # LLM context window
    chunk_seconds: int           # transcript window sent to the LLM
    max_llm_chunks: int          # how many windows the LLM looks at
    max_height: int              # max download resolution
    preset: str                  # x264 preset (faster = lighter on the CPU)
    crf: int
    download_mb: int             # rough total download size for the setup screen
    min_ram_gb: float


TIERS = {
    "lite": Tier(
        "lite", "Lite",
        "For older or low-memory PCs. Uses the smallest speech model and no AI model at all: "
        "clips are chosen from speech and loudness. Small download, no Ollama needed.",
        "tiny", None, 0, 0, 0, 720, "ultrafast", 24, 80, 3.5),
    "basic": Tier(
        "basic", "Basic",
        "For everyday laptops (about 8 GB RAM). Small speech model and a small AI model (Qwen3.5 2B).",
        "base", "qwen3.5:2b", 4096, 240, 6, 720, "superfast", 23, 1900, 6.0),
    "standard": Tier(
        "standard", "Standard",
        "Good balance for most PCs (12 GB+ RAM or a graphics card). Qwen3.5 4B picks the clips.",
        "small", "qwen3.5:4b", 8192, 420, 10, 1080, "veryfast", 20, 3900, 10.0),
    "high": Tier(
        "high", "High",
        "For PCs with a strong graphics card (8 GB+ VRAM). Qwen3.5 9B gives the best clip choices.",
        "small", "qwen3.5:9b", 12288, 600, 14, 1080, "veryfast", 20, 7200, 16.0),
}


@dataclass
class Hardware:
    ram_gb: float
    cpu_cores: int
    gpu_name: Optional[str]
    vram_gb: float
    disk_free_gb: float


def _ram_gb() -> float:
    try:
        if sys.platform == "win32":
            import ctypes

            class MEMSTAT(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

            m = MEMSTAT()
            m.dwLength = ctypes.sizeof(MEMSTAT)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 1024 ** 3
        if os.path.exists("/proc/meminfo"):
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal"):
                        return int(line.split()[1]) / 1024 ** 2
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except Exception:
        return 8.0  # unknown: assume a modest PC


def _gpu():
    """NVIDIA only (nvidia-smi). Other GPUs are treated as 'no usable GPU' for the AI model."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None, 0.0
    try:
        r = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=8, **popen_kwargs())
        best = None
        for line in r.stdout.strip().splitlines():
            name, mem = [x.strip() for x in line.rsplit(",", 1)]
            mem = float(mem) / 1024
            if best is None or mem > best[1]:
                best = (name, mem)
        return best if best else (None, 0.0)
    except Exception:
        return None, 0.0


def detect() -> Hardware:
    config.ensure_dirs()
    name, vram = _gpu()
    try:
        free = shutil.disk_usage(config.APP_DIR).free / 1024 ** 3
    except Exception:
        free = 50.0
    return Hardware(round(_ram_gb(), 1), os.cpu_count() or 2, name, round(vram, 1), round(free, 1))


def recommend(hw: Hardware) -> str:
    if hw.ram_gb < 6 or hw.cpu_cores < 3 or hw.disk_free_gb < 3:
        return "lite"
    if hw.vram_gb >= 8 and hw.ram_gb >= 16 and hw.disk_free_gb >= 12:
        return "high"
    if hw.vram_gb >= 4 and hw.ram_gb >= 8 and hw.disk_free_gb >= 8:
        return "standard"
    if hw.ram_gb >= 14 and hw.cpu_cores >= 6 and hw.disk_free_gb >= 8:
        return "standard"
    return "basic"


def tier_warning(hw: Hardware, key: str) -> Optional[str]:
    t = TIERS[key]
    if hw.ram_gb < t.min_ram_gb:
        return f"This PC has {hw.ram_gb:.0f} GB RAM; {t.label} wants about {t.min_ram_gb:.0f} GB. It may be slow or crash."
    if hw.disk_free_gb < t.download_mb / 1024 + 2:
        return "Not much free disk space for the downloads."
    if key == "high" and hw.vram_gb < 8:
        return "No strong graphics card found, so the 9B model would be very slow."
    return None


def describe(hw: Hardware) -> dict:
    rec = recommend(hw)
    return {
        "hardware": asdict(hw),
        "recommended": rec,
        "tiers": [dict(asdict(t), warning=tier_warning(hw, t.key)) for t in TIERS.values()],
    }
