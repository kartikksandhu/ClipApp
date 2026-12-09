"""Entry point: starts the local server and opens the app window."""
import argparse
import os
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from . import config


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
    if args.cli:
        return run_cli(args)

    port = free_port()
    start_server(port)
    url = f"http://127.0.0.1:{port}/"
    if not args.browser:
        try:
            import webview
            webview.create_window("ClipApp", url, width=1100, height=800, min_size=(820, 600), js_api=WindowApi())
            webview.start()
            return
        except Exception:
            pass  # fall back to the browser
    webbrowser.open(url)
    print(f"ClipApp is running at {url}  (press Ctrl+C to quit)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
