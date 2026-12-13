import importlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIPAPP_HOME", str(tmp_path / "home"))
    import app.config as config
    importlib.reload(config)
    config.OUTPUT_DIR = tmp_path / "out"
    config.DEFAULTS["output_dir"] = str(config.OUTPUT_DIR)
    for m in ("app.models", "app.pipeline", "app.hardware"):
        if m in sys.modules:
            importlib.reload(sys.modules[m])
    config.ensure_dirs()
    return tmp_path


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory):
    from app import tools
    p = tmp_path_factory.mktemp("vid") / "in.mp4"
    subprocess.run([tools.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=1280x720:r=30:d=100", "-f", "lavfi", "-i", "sine=f=300:d=100",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(p)], check=True)
    return p
