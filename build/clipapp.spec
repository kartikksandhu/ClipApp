# PyInstaller spec: builds dist\ClipApp\ClipApp.exe (folder build: starts faster, fewer antivirus false alarms)
from PyInstaller.utils.hooks import collect_all, collect_submodules
import os

root = os.path.abspath(os.path.join(SPECPATH, ".."))
datas, binaries, hidden = [], [], []
for pkg in ("faster_whisper", "ctranslate2", "av", "tokenizers", "onnxruntime", "webview",
            "cv2", "googleapiclient", "google_auth_oauthlib", "google.auth"):
    try:
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hidden += h
    except Exception:
        pass
hidden += collect_submodules("app")
hidden += ["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto", "uvicorn.lifespan.on",
           "webview.platforms.edgechromium", "googleapiclient.discovery", "google_auth_oauthlib.flow"]
datas += [(os.path.join(root, "app", "ui"), os.path.join("app", "ui")),
          (os.path.join(root, "assets"), "assets"),  # includes fonts and assets/models/face_detection_yunet_2023mar.onnx
          (os.path.join(root, "tools"), "tools"),
          (os.path.join(root, "LICENSE"), "."),
          (os.path.join(root, "THIRD_PARTY_NOTICES.md"), ".")]

a = Analysis([os.path.join(root, "run_clipapp.py")], pathex=[root], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["tkinter", "matplotlib", "pytest"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ClipApp", console=False, icon=os.path.join(root, "assets", "logo.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="ClipApp")
