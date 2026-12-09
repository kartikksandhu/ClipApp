"""Launcher used by PyInstaller (and handy for double-click running from source)."""
import multiprocessing

from app.main import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
