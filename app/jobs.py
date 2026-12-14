"""A tiny one-at-a-time job queue (one job at a time keeps weaker PCs responsive)."""
import hashlib
import json
from pathlib import Path
import queue
import threading
import time
import traceback
import uuid

from . import config, tools
from .tools import Cancelled


class Job:
    def __init__(self, source: str, opts: dict):
        self.id = uuid.uuid4().hex[:10]
        self.source = source
        self.opts = opts
        self.status = "queued"       # queued | running | done | error | cancelled
        self.stage = "queued"
        self.progress = 0.0
        self.message = "Waiting in line..."
        self.title = ""
        self.uploader = ""
        self.folder = ""
        self.src_path = ""
        self.transcript_cache_path = ""
        self.fast_mode = False
        self.runtime_flags: list[str] = []
        self.clips = []
        self.logs = []
        self.error = ""
        self.batch_id = ""
        self.batch_index = 0
        self.batch_total = 0
        self.created = time.time()
        self.started_at = None
        self.finished_at = None
        self.cancelled = False
        self.proc = None

    def set(self, stage, progress, message):
        self.stage, self.progress, self.message = stage, round(min(progress, 1.0), 4), message
        if stage == "done":
            self.status = "done"

    def log(self, line: str):
        line = (line or "").strip()
        if not line:
            return
        if not self.logs or self.logs[-1] != line:
            self.logs.append(line)
            if len(self.logs) > 80:
                self.logs = self.logs[-80:]

    def add_flag(self, flag: str) -> None:
        if flag and flag not in self.runtime_flags:
            self.runtime_flags.append(flag)

    def check(self):
        if self.cancelled:
            raise Cancelled()

    def cancel(self):
        self.cancelled = True
        if self.status == "queued":
            self.status, self.message = "cancelled", "Cancelled"
        p = self.proc
        if p is not None:
            tools.kill_process_tree(p)

    def to_dict(self):
        end_t = self.finished_at or (time.time() if self.started_at else self.created)
        elapsed = round(max(0.0, end_t - (self.started_at or self.created)), 1)
        src_ok = bool(self.src_path and Path(self.src_path).is_file())
        tr_ok = bool(self.transcript_cache_path and Path(self.transcript_cache_path).is_file())
        has_sec = self.fast_mode or any(float(c.get("src_offset") or 0.0) > 0 for c in self.clips if isinstance(c, dict))
        full_src_ok = bool(src_ok and not has_sec)
        any_src_ok = bool(src_ok or (has_sec and self.source))
        return {"id": self.id, "source": self.source, "status": self.status, "stage": self.stage,
                "progress": self.progress, "message": self.message, "title": self.title,
                "folder": self.folder, "src_path": self.src_path,
                "transcript_cache_path": self.transcript_cache_path,
                "source_available": any_src_ok, "full_source_available": full_src_ok, "transcript_available": tr_ok,
                "runtime_flags": list(self.runtime_flags),
                "batch_id": self.batch_id, "batch_index": self.batch_index, "batch_total": self.batch_total,
                "clips": self.clips, "logs": self.logs[-25:],
                "elapsed": elapsed, "error": self.error}


class JobManager:
    def __init__(self, runner):
        self.runner = runner
        self.jobs = {}
        self._restored_dirs: set[str] = set()
        self.q = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def restore_recent_jobs(self, output_dir: str | Path | None = None, limit: int = 15) -> int:
        """Reload recent completed clip folders containing clips.json after restart/crash."""
        root = Path(output_dir or config.load_settings().get("output_dir") or config.OUTPUT_DIR)
        key = str(root)
        self._restored_dirs.add(key)
        if not root.is_dir():
            return 0
        found: list[tuple[float, Path, Path]] = []
        try:
            for d in root.iterdir():
                if not d.is_dir():
                    continue
                cj = d / "clips.json"
                if cj.is_file():
                    try:
                        found.append((cj.stat().st_mtime, d, cj))
                    except OSError:
                        pass
        except OSError:
            return 0

        existing_folders = {j.folder for j in self.jobs.values() if j.folder}
        restored = 0
        for mtime, d, cj in sorted(found, key=lambda x: x[0], reverse=True)[:limit]:
            if str(d) in existing_folders:
                continue
            try:
                clips = json.loads(cj.read_text(encoding="utf-8"))
                if not isinstance(clips, list) or not clips:
                    continue
            except Exception:
                continue
            first = clips[0] if isinstance(clips[0], dict) else {}
            src_path = str(first.get("src_path") or "")
            tr_path = str(first.get("transcript_cache_path") or "")
            job = Job(src_path or d.name, {"layout": first.get("layout", "fit"),
                                           "style": first.get("style", "hormozi"),
                                           "color": first.get("color", "auto"),
                                           "translate_to": first.get("translate_to", "")})
            job.id = hashlib.sha1(str(d.resolve()).encode("utf-8")).hexdigest()[:10]
            if job.id in self.jobs:
                continue
            job.status = "done"
            job.stage = "done"
            job.progress = 1.0
            job.message = f"Restored {len(clips)} clip(s)"
            job.title = d.name
            job.folder = str(d)
            job.src_path = src_path
            job.transcript_cache_path = tr_path
            job.fast_mode = any(float(c.get("src_offset") or 0.0) > 0 for c in clips if isinstance(c, dict))
            job.clips = clips
            job.created = mtime
            job.started_at = mtime
            job.finished_at = mtime
            job.protected_paths = self.protected_cache_paths
            self.jobs[job.id] = job
            restored += 1
        return restored

    def protected_cache_paths(self) -> list[str]:
        out = []
        for j in list(self.jobs.values()):
            if j.src_path:
                out.append(j.src_path)
            if j.transcript_cache_path:
                out.append(j.transcript_cache_path)
            for c in (j.clips or ()):
                if isinstance(c, dict) and c.get("src_path"):
                    out.append(c["src_path"])
        return out

    def submit(self, source, opts, batch_id: str = "", batch_index: int = 0, batch_total: int = 0) -> Job:
        job = Job(source, opts)
        job.batch_id = batch_id
        job.batch_index = batch_index
        job.batch_total = batch_total
        job.protected_paths = self.protected_cache_paths
        self.jobs[job.id] = job
        self.q.put(job)
        return job

    def list_batch(self, batch_id: str) -> list[Job]:
        return sorted(
            (j for j in self.jobs.values() if j.batch_id == batch_id),
            key=lambda j: j.batch_index,
        )

    def get(self, job_id):
        return self.jobs.get(job_id)

    def list(self):
        return sorted(self.jobs.values(), key=lambda j: j.created, reverse=True)

    def _worker(self):
        while True:
            job = self.q.get()
            if job.cancelled:
                job.status, job.message = "cancelled", "Cancelled"
                continue
            job.status = "running"
            job.started_at = time.time()
            try:
                self.runner(job)
                job.status = "done"
            except Cancelled:
                job.status, job.message = "cancelled", "Cancelled"
            except Exception as e:
                job.status = "error"
                job.error = str(e) or e.__class__.__name__
                job.message = "Something went wrong"
                try:
                    with open(config.LOG_DIR / "errors.log", "a", encoding="utf-8") as f:
                        f.write(f"--- {time.ctime()} {job.source}\n{traceback.format_exc()}\n")
                except Exception:
                    pass
            finally:
                job.finished_at = time.time()
