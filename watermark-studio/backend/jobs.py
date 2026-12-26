"""A single-threaded job queue. One GPU, one worker: jobs can never compete for memory."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import torch

from engine.device import release_memory
from engine.errors import JobCancelled, StudioError
from engine.manager import ModelManager
from engine.progress import Progress
from utils.ffmpeg import FFmpegError

from .storage import NotFound, new_id

log = logging.getLogger("studio.jobs")
_HISTORY = 100


@dataclass
class Job:
    id: str
    kind: str
    status: str = "queued"  # queued | running | done | error | cancelled
    progress: float = 0.0
    message: str = "Waiting"
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    artifact: bytes | None = None  # Binary result, such as a detected mask
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def as_dict(self) -> dict:
        end = self.finished or time.time()
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "progress": round(self.progress, 4),
            "message": self.message,
            "result": self.result,
            "error": self.error,
            "elapsed": round(end - self.started, 2) if self.started else 0,
        }


class JobQueue:
    def __init__(self) -> None:
        self.manager = ModelManager()
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._lock = threading.Lock()
        # Exactly one worker: MLX and Metal objects stay on the thread that created them.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gpu-worker")

    def submit(self, kind: str, work: Callable[[Job, ModelManager, Progress], dict]) -> Job:
        job = Job(new_id(), kind)
        with self._lock:
            self._jobs[job.id] = job
            for old in list(self._jobs.values())[:-_HISTORY]:
                if old.finished:
                    del self._jobs[old.id]
        self._executor.submit(self._run, job, work)
        return job

    def _run(self, job: Job, work: Callable[[Job, ModelManager, Progress], dict]) -> None:
        def report(fraction: float, message: str) -> None:
            job.progress = fraction
            if message:
                job.message = message

        job.started = time.time()
        failed = True
        try:
            if job.cancel_event.is_set():
                raise JobCancelled()
            job.status, job.message = "running", "Starting"
            job.result = work(job, self.manager, Progress(report, job.cancel_event.is_set))
            job.progress = 1.0
            failed = False
            self._finish(job, "done", "Done")
        except JobCancelled:
            self._finish(job, "cancelled", "Cancelled")
        except (StudioError, FFmpegError, ValueError) as exc:
            log.warning("%s failed: %s", job.kind, exc)
            job.error = str(exc)
            self._finish(job, "error", "Failed")
        except (torch.OutOfMemoryError, MemoryError):
            log.exception("%s ran out of memory", job.kind)
            self.manager.unload_all()
            job.error = (
                "This job needed more memory than the app allows itself. All models were unloaded; try Fast mode "
                "or a smaller mask."
            )
            self._finish(job, "error", "Out of memory")
        except Exception as exc:
            log.exception("%s crashed", job.kind)
            job.error = f"Unexpected error: {type(exc).__name__}: {exc}"
            if "out of memory" in str(exc).lower():
                self.manager.unload_all()
            self._finish(job, "error", "Failed")
        if failed:
            release_memory()

    @staticmethod
    def _finish(job: Job, status: str, message: str) -> None:
        # Status last: clients act on it, so everything else must already be in place.
        job.finished = time.time()
        job.message = message
        job.status = status

    def get(self, job_id: str) -> Job:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise NotFound("This job does not exist any more.") from None

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        job.cancel_event.set()
        return job

    def cancel_all(self) -> None:
        for job in list(self._jobs.values()):
            if not job.finished:
                job.cancel_event.set()

    @property
    def active(self) -> int:
        return sum(1 for job in list(self._jobs.values()) if not job.finished)

    def shutdown(self) -> None:
        self.cancel_all()
        self._executor.submit(self.manager.unload_all)
        self._executor.shutdown(wait=True)
