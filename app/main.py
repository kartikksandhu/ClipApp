"""Entry point: starts the local server and opens the app window."""
import argparse
import os
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from . import config, tools


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int):
    from .server import app
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.1)
    raise RuntimeError("The app server did not start")


class WindowApi:
    """Functions the page can call (file and folder pickers)."""

    def pick_file(self):
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        res = webview.windows[0].create_file_dialog(
            dialog_type, file_types=("Video files (*.mp4;*.mkv;*.mov;*.webm;*.avi)", "All files (*.*)"))
        return res[0] if res else None

    def pick_folder(self):
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        res = webview.windows[0].create_file_dialog(dialog_type)
        return res[0] if res else None


def run_cli(args):
    """Headless mode, handy for testing: python -m app.main --cli <link> --tier lite"""
    from . import hardware, setup
    from .server import manager
    s = config.load_settings()
    tier = args.tier or s.get("tier") or hardware.recommend(hardware.detect())
    if not s.get("setup_done") or s.get("tier") != tier:
        setup.STATE.start(tier)
        while setup.STATE.running:
            print(f"\r{setup.STATE.progress * 100:5.1f}%  {setup.STATE.message[:70]:70}", end="", flush=True)
            time.sleep(1)
        print()
        if setup.STATE.error:
            sys.exit("Setup failed: " + setup.STATE.error)
    job = manager.submit(args.cli, {"layout": args.layout, "clips": args.clips, "min_len": 20, "max_len": 60})
    while job.status in ("queued", "running"):
        print(f"\r{job.progress * 100:5.1f}%  {job.message[:70]:70}", end="", flush=True)
        time.sleep(1)
    print()
    if job.status == "error":
        sys.exit("Failed: " + job.error)
    print("Saved to:", job.folder)


def _fix_stdio():
    """A windowed Windows app has no console (sys.stdout is None). Send output to a log file instead."""
    if sys.stdout is None or sys.stderr is None:
        try:
            log = open(config.LOG_DIR / "app.log", "a", encoding="utf-8", buffering=1)
        except Exception:
            log = open(os.devnull, "w")
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log


def _crash_box(text: str):
    """Show a readable error window on Windows instead of silently closing."""
    try:
        with open(config.LOG_DIR / "crash.log", "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, f"ClipApp could not start.\n\n{text[-700:]}\n\nDetails: {config.LOG_DIR}", "ClipApp", 0x10)
        except Exception:
            pass


def main():
    config.ensure_dirs()
    _fix_stdio()
    try:
        _main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        _crash_box(traceback.format_exc())
        sys.exit(1)


def _has_webview2() -> bool:
    if sys.platform != "win32":
        return True
    import winreg
    guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    checks = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{guid}"),
    ]
    for root, subkey in checks:
        try:
            with winreg.OpenKey(root, subkey) as k:
                ver, _ = winreg.QueryValueEx(k, "pv")
                if ver and ver != "0.0.0.0":
                    return True
        except OSError:
            pass
    return False


def _ensure_webview2() -> bool:
    """Install Microsoft Edge WebView2 Runtime silently on Windows if missing."""
    if sys.platform != "win32" or _has_webview2():
        return True
    import subprocess
    import tempfile
    from pathlib import Path
    import requests
    tmp = Path(tempfile.gettempdir()) / "MicrosoftEdgeWebView2Setup.exe"
    try:
        print("[ClipApp] WebView2 Runtime missing, downloading installer...", file=sys.stderr)
        with requests.get("https://go.microsoft.com/fwlink/p/?LinkId=2124703", stream=True, timeout=(10, 60)) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
        subprocess.run([str(tmp), "/silent", "/install"], check=False, timeout=300, creationflags=0x08000000)
        return _has_webview2()
    except Exception as exc:
        print(f"[ClipApp] WebView2 auto-install failed: {exc!r}", file=sys.stderr)
        return False
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _open_app_window(url: str) -> None:
    """Fallback if pywebview fails: open in Edge/Chrome app mode (standalone window), else default browser."""
    import shutil
    import subprocess
    if sys.platform == "win32":
        candidates = [
            shutil.which("msedge"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
            shutil.which("chrome"),
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        ]
        for exe in candidates:
            if exe and os.path.exists(exe):
                try:
                    subprocess.Popen([exe, f"--app={url}", "--window-size=1100,800"])
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def _main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", help="run once on this link/file without the window")
    ap.add_argument("--tier", choices=["lite", "basic", "standard", "high"])
    ap.add_argument("--layout", default="fit")
    ap.add_argument("--clips", type=int, default=3)
    ap.add_argument("--browser", action="store_true", help="open in the browser instead of a window")
    args = ap.parse_args()
    config.ensure_dirs()
    config.cleanup_stale_work()
    config.cleanup_cache()
    if args.cli:
        return run_cli(args)

    port = free_port()
    start_server(port)
    url = f"http://127.0.0.1:{port}/"
    if not args.browser:
        try:
            _ensure_webview2()
            import webview
            webview.create_window("ClipApp", url, width=1100, height=800, min_size=(820, 600), js_api=WindowApi())
            icon_path = tools.bundle_dir() / "assets" / "logo.ico"
            webview.start(icon=str(icon_path) if icon_path.exists() else None)
            return
        except Exception as exc:
            print(f"[ClipApp] pywebview failed, falling back to app window: {exc!r}", file=sys.stderr)
    _open_app_window(url)
    print(f"ClipApp is running at {url}  (press Ctrl+C to quit)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
