"""First-run setup: check tools, download the speech model, install Ollama + AI model if the tier needs it."""
import threading
import traceback

from . import config, hardware, models, ollama_mgr, tools

WHISPER_MB = {"tiny": 75, "base": 145, "small": 485, "medium": 1500}


class SetupState:
    def __init__(self):
        self.running = False
        self.done = False
        self.progress = 0.0
        self.message = ""
        self.error = ""
        self._lock = threading.Lock()

    def snapshot(self):
        return {"running": self.running, "done": self.done, "progress": round(self.progress, 4),
                "message": self.message, "error": self.error}

    def reset(self):
        with self._lock:
            self.running = False
            self.done = False
            self.progress = 0.0
            self.message = ""
            self.error = ""

    def start(self, tier_key: str) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running, self.done, self.error, self.progress, self.message = True, False, "", 0.0, "Starting..."
        threading.Thread(target=self._run, args=(tier_key,), daemon=True).start()
        return True

    def _set(self, base, share, frac, msg):
        self.progress = min(base + share * frac, 0.999)
        self.message = msg

    def _run(self, tier_key):
        try:
            tier = hardware.TIERS[tier_key]
            config.ensure_dirs()
            self.message = "Checking built-in tools..."
            tools.find_ffmpeg()
            tools.ensure_ytdlp()

            ollama_missing = bool(tier.llm) and tools.IS_WIN and not ollama_mgr.find_ollama()
            w_whisper = WHISPER_MB[tier.whisper]
            w_install = 1000 if ollama_missing else 0
            w_pull = max(tier.download_mb - w_whisper, 0) if tier.llm else 0
            total = float(w_whisper + w_install + w_pull) or 1.0
            a = w_whisper / total
            b = w_install / total
            c = w_pull / total

            models.download_whisper(tier.whisper, lambda f, m: self._set(0.0, a, f, m))

            if tier.llm:
                if not ollama_mgr.find_ollama():
                    ollama_mgr.install(lambda f, m: self._set(a, b, f, m))
                self.message = "Starting Ollama..."
                ollama_mgr.ensure_running()
                if not ollama_mgr.has_model(tier.llm):
                    ollama_mgr.pull(tier.llm, lambda f, m: self._set(a + b, c, f, m))
                config.save_settings({"llm_ready": True})
            else:
                config.save_settings({"llm_ready": False})

            self.message = "Updating the video downloader..."
            tools.update_ytdlp()
            config.save_settings({"tier": tier_key, "setup_done": True})
            self.progress, self.message, self.done = 1.0, "All set!", True
        except Exception as e:
            self.error = str(e) or e.__class__.__name__
            self.message = "Setup stopped"
            try:
                with open(config.LOG_DIR / "errors.log", "a", encoding="utf-8") as f:
                    f.write(traceback.format_exc() + "\n")
            except Exception:
                pass
        finally:
            self.running = False


STATE = SetupState()
