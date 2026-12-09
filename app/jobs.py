"""A tiny one-at-a-time job queue (one job at a time keeps weaker PCs responsive)."""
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
        self.clips = []
        self.logs = []
        self.error = ""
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

    def check(self):
        if self.cancelled:
            raise Cancelled()

    def cancel(self):
        self.cancelled = True
        p = self.proc
        if p is not None:
            tools.kill_process_tree(p)

    def to_dict(self):
        end_t = self.finished_at or (time.time() if self.started_at else self.created)
        elapsed = round(max(0.0, end_t - (self.started_at or self.created)), 1)
        return {"id": self.id, "source": self.source, "status": self.status, "stage": self.stage,
                "progress": self.progress, "message": self.message, "title": self.title,
                "folder": self.folder, "clips": self.clips, "logs": self.logs[-25:],
                "elapsed": elapsed, "error": self.error}


class JobManager:
    def __init__(self, runner):
        self.runner = runner
        self.jobs = {}
        self.q = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def submit(self, source, opts) -> Job:
        job = Job(source, opts)
        self.jobs[job.id] = job
        self.q.put(job)
        return job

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
