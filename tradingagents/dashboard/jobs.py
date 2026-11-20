"""Long computations run in the background and are polled by the page.

A handler submits a function that receives a ``progress(done, total,
message)`` callback; the page polls ``GET /api/jobs/{id}`` until the job is
done. ``progress`` is also the cancellation point: after :meth:`cancel` the
next call raises :class:`JobCancelled` inside the worker.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

STATUSES = ("queued", "running", "done", "error", "cancelled")
_FINISHED = ("done", "error", "cancelled")
MAX_KEPT = 200


class JobCancelled(Exception):
    """Raised by ``progress`` inside a job that the user cancelled."""


def _iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts).isoformat(timespec="seconds")


_SECRET_SUFFIXES = ("_API_KEY", "_USER_KEY", "_SECRET", "_TOKEN", "_PASSWORD")


def redact_secrets(text: str, env: Mapping[str, str] | None = None) -> str:
    """``text`` with the value of every key-like environment variable replaced by ``***``."""
    source = os.environ if env is None else env
    out = str(text)
    for name, value in source.items():
        value = str(value or "").strip()
        if len(value) >= 8 and name.upper().endswith(_SECRET_SUFFIXES) and value in out:
            out = out.replace(value, "***")
    return out


def error_text(exc: BaseException) -> str:
    """An Italian sentence describing why a job failed (never a traceback, a path or a key).

    Messages written by our own validators (``ValueError``, ``HttpError``,
    the broker's ``GuardError``) are shown as they are; any other exception
    only names its type, because its text may hold file paths or secrets and
    is not Italian. The full detail goes to the log.
    """
    from tradingagents.dataflows.errors import NoMarketDataError
    from tradingagents.market.store import DataNotCached

    message = getattr(exc, "message", None) or str(exc)
    message = redact_secrets(" ".join(str(message).split()))[:500]
    if isinstance(exc, NoMarketDataError):
        detail = redact_secrets((exc.detail or "").strip())
        return f"Nessun dato di mercato per {exc.symbol}" + (f": {detail}" if detail else ".")
    if isinstance(exc, (ValueError, DataNotCached)) or type(exc).__name__ in ("HttpError",
                                                                               "GuardError"):
        return message or "Dati non validi."
    return (f"Il calcolo si è interrotto per un errore inatteso ({type(exc).__name__}). "
            "Il dettaglio è nel registro della finestra in cui gira la dashboard.")


class _Job:
    __slots__ = ("id", "seq", "kind", "label", "fn", "status", "done", "total", "message",
                 "result", "error", "created", "started", "finished", "cancel_requested")

    def __init__(self, kind: str, label: str, fn: Callable, now: float, seq: int) -> None:
        self.id = uuid.uuid4().hex[:16]
        self.seq = seq
        self.kind = kind
        self.label = label
        self.fn = fn
        self.status = "queued"
        self.done = 0
        self.total = 0
        self.message = "In coda"
        self.result: Any = None
        self.error = ""
        self.created = now
        self.started: float | None = None
        self.finished: float | None = None
        self.cancel_requested = False

    def view(self, with_result: bool) -> dict:
        out = {
            "id": self.id, "kind": self.kind, "label": self.label, "status": self.status,
            "done": self.done, "total": self.total, "message": self.message,
            "error": self.error, "created_at": _iso(self.created),
            "started_at": _iso(self.started), "finished_at": _iso(self.finished),
        }
        if with_result and self.status == "done":
            out["result"] = self.result
        return out


class JobManager:
    """A small pool of worker threads with polling, progress and cancellation."""

    def __init__(self, max_workers: int = 2, keep_seconds: float = 1800.0, *,
                 clock: Callable[[], float] = time.time) -> None:
        if int(max_workers) < 1:
            raise ValueError("max_workers deve essere almeno 1.")
        self.max_workers = int(max_workers)
        self.keep_seconds = float(keep_seconds)
        self._clock = clock
        self._jobs: dict[str, _Job] = {}
        self._lock = threading.RLock()
        self._queue: queue.Queue[_Job | None] = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._closed = False
        self._seq = 0

    # ------------------------------------------------------------------ public

    def submit(self, kind: str, fn: Callable[[Callable[[int, int, str], None]], Any], *,
               label: str = "") -> dict:
        """Queue ``fn(progress)``; returns the job as :meth:`get` shows it."""
        if not callable(fn):
            raise TypeError("fn must be callable")
        with self._lock:
            if self._closed:
                raise RuntimeError("job manager is shut down")
            self._prune()
            self._seq += 1
            job = _Job(str(kind), str(label or ""), fn, self._clock(), self._seq)
            self._jobs[job.id] = job
            self._ensure_workers()
            view = job.view(with_result=False)
        self._queue.put(job)
        return view

    def get(self, job_id: str) -> dict | None:
        """The job with its result when done; ``None`` when unknown or expired."""
        with self._lock:
            self._prune()
            job = self._jobs.get(str(job_id))
            return None if job is None else job.view(with_result=True)

    def list(self) -> list[dict]:
        """Every kept job, newest first, without results."""
        with self._lock:
            self._prune()
            jobs = sorted(self._jobs.values(), key=lambda j: (j.created, j.seq), reverse=True)
            return [j.view(with_result=False) for j in jobs]

    def cancel(self, job_id: str) -> bool:
        """Ask a job to stop; True when it was queued or running."""
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None or job.status in _FINISHED:
                return False
            job.cancel_requested = True
            if job.status == "queued":
                job.status = "cancelled"
                job.message = "Annullato"
                job.finished = self._clock()
                job.fn = None
            else:
                job.message = "Annullamento in corso"
            return True

    def shutdown(self, wait: bool = False, timeout: float = 5.0) -> None:
        """Stop the workers after the jobs already running (tests and process exit)."""
        with self._lock:
            self._closed = True
            for job in self._jobs.values():
                if job.status == "queued":
                    job.cancel_requested = True
                    job.status = "cancelled"
                    job.message = "Annullato"
                    job.finished = self._clock()
                    job.fn = None
            threads = list(self._threads)
        for _ in threads:
            self._queue.put(None)
        if wait:
            for thread in threads:
                thread.join(timeout)

    # ---------------------------------------------------------------- internals

    def _prune(self) -> None:
        now = self._clock()
        finished = [j for j in self._jobs.values() if j.status in _FINISHED]
        for job in finished:
            if job.finished is not None and now - job.finished > self.keep_seconds:
                del self._jobs[job.id]
        if len(self._jobs) > MAX_KEPT:
            old = sorted((j for j in self._jobs.values() if j.status in _FINISHED),
                         key=lambda j: j.finished or j.created)
            for job in old[: len(self._jobs) - MAX_KEPT]:
                del self._jobs[job.id]

    def _ensure_workers(self) -> None:
        self._threads = [t for t in self._threads if t.is_alive()]
        while len(self._threads) < self.max_workers:
            thread = threading.Thread(target=self._loop, daemon=True,
                                      name=f"dashboard-job-{len(self._threads) + 1}")
            self._threads.append(thread)
            thread.start()

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            try:
                self._run(job)
            except Exception:  # never let a worker die
                logger.exception("job %s crashed outside its guard", getattr(job, "id", "?"))

    def _run(self, job: _Job) -> None:
        with self._lock:
            if job.status != "queued":
                return
            job.status = "running"
            job.started = self._clock()
            job.message = "In corso"
            fn = job.fn

        def progress(done: int, total: int, message: str = "") -> None:
            with self._lock:
                if job.cancel_requested:
                    raise JobCancelled()
                if job.status != "running":       # a straggler thread after the end
                    return
                job.done = int(done)
                job.total = int(total)
                if message:
                    job.message = str(message)

        try:
            result = fn(progress)
        except JobCancelled:
            self._finish(job, "cancelled", message="Annullato")
        except Exception as exc:
            logger.warning("job %s (%s) failed: %s", job.id, job.kind, exc,
                           exc_info=not isinstance(exc, ValueError))
            self._finish(job, "error", error=error_text(exc), message="Errore")
        except BaseException as exc:  # SystemExit, KeyboardInterrupt in a worker: never stuck "running"
            logger.error("job %s (%s) stopped by %s", job.id, job.kind, type(exc).__name__)
            self._finish(job, "error", error=error_text(exc), message="Errore")
        else:
            with self._lock:
                cancelled = job.cancel_requested
            if cancelled:
                self._finish(job, "cancelled", message="Annullato")
            else:
                self._finish(job, "done", result=result, message="Completato")

    def _finish(self, job: _Job, status: str, *, result: Any = None, error: str = "",
                message: str = "") -> None:
        with self._lock:
            job.status = status
            job.result = result
            job.error = error
            job.message = message or job.message
            job.finished = self._clock()
            if status == "done" and job.total and job.done < job.total:
                job.done = job.total
            job.fn = None
