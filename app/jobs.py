"""Live benchmark job manager.

Each benchmark runs as a Job with its own control (pause/resume/cancel) and a
set of SSE subscriber queues. Events are buffered in `history` so a client
that connects slightly late still replays everything from the start.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Callable, Optional

from .analysis.benchmark import JobControl, benchmark_stream
from .config import Config
from .database import DB
from .redact import sanitize
from .selection import Chosen, Selection
from .service import build_and_store_result, chosen_for

_END = {"type": "__end__"}
_FINISHED = ("completed", "cancelled", "failed")
MAX_ACTIVE_JOBS = 1        # parallel runs would distort each other
MAX_KEPT_JOBS = 20
HEARTBEAT_SECONDS = 5.0


class TooManyJobs(Exception):
    pass


class Job:
    def __init__(self, source_id: str, sample_size: Optional[int],
                 chosen: Optional[Chosen] = None):
        self.id = uuid.uuid4().hex[:12]
        self.source_id = source_id
        self.sample_size = sample_size
        self.chosen = chosen or Chosen([], None, ())
        self.status = "pending"           # pending|running|paused|completed|cancelled|failed
        self.created_at = time.time()
        self.control = JobControl()
        self.history: list[dict] = []
        self.subscribers: set[asyncio.Queue] = set()
        self.task: Optional[asyncio.Task] = None
        self.result: Optional[dict] = None

    def snapshot(self) -> dict[str, Any]:
        return {"job_id": self.id, "source_id": self.source_id,
                "status": self.status, "sample_size": self.sample_size,
                "about": self.chosen.about}


class JobManager:
    def __init__(self, db: DB, cfg: Config):
        self.db = db
        self.cfg = cfg
        self.jobs: dict[str, Job] = {}

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def busy(self) -> bool:
        return sum(j.status not in _FINISHED for j in self.jobs.values()) >= MAX_ACTIVE_JOBS

    def active(self) -> Optional[Job]:
        return next((j for j in self.jobs.values() if j.status not in _FINISHED), None)

    async def _emit(self, job: Job, event: dict) -> None:
        if event is not _END:
            event = sanitize(event)
        job.history.append(event)
        for q in list(job.subscribers):
            await q.put(event)

    def start(self, source_id: str, sample_size: Optional[int],
              selection: Optional[Selection] = None) -> Job:
        if not self.db.get_source(source_id):
            raise KeyError(f"source {source_id} not found")
        if self.busy():
            raise TooManyJobs("Another benchmark is running. Wait for it or cancel it.")
        chosen = chosen_for(self.db, source_id, selection)
        for old in [j.id for j in self.jobs.values()
                    if j.status in _FINISHED][:-MAX_KEPT_JOBS]:
            del self.jobs[old]
        job = Job(source_id, sample_size, chosen)
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job))
        return job

    async def _run(self, job: Job) -> None:
        job.status = "running"
        try:
            async def emit(ev: dict) -> None:
                if job.control.paused and ev.get("type") == "channel_start":
                    job.status = "paused"
                await self._emit(job, ev)

            probes = await benchmark_stream(
                job.chosen.channels, self.cfg.benchmark, job.control, emit,
                sample_size=job.sample_size, policy=self.cfg.network,
            )
            if job.control.cancelled:
                job.status = "cancelled"
                # Still store whatever completed before cancellation.
                payload = build_and_store_result(self.db, self.cfg, job.source_id, probes,
                                                 job.chosen)
                job.result = payload
                await self._emit(job, {"type": "job_cancelled",
                                       "status": payload["status"],
                                       "score": payload["score"],
                                       "result": payload})
            else:
                payload = build_and_store_result(self.db, self.cfg, job.source_id, probes,
                                                 job.chosen)
                job.result = payload
                job.status = "completed"
                await self._emit(job, {"type": "job_done",
                                       "status": payload["status"],
                                       "score": payload["score"],
                                       "result": payload})
        except Exception as exc:  # pragma: no cover - defensive
            job.status = "failed"
            await self._emit(job, {"type": "job_error", "error": str(exc)[:300]})
        finally:
            await self._emit(job, _END)

    # --- controls ---
    def pause(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status not in ("running",):
            return False
        job.control.pause()
        job.status = "paused"
        asyncio.create_task(self._emit(job, {"type": "job_paused"}))
        return True

    def resume(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status != "paused":
            return False
        job.control.resume()
        job.status = "running"
        asyncio.create_task(self._emit(job, {"type": "job_resumed"}))
        return True

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status in ("completed", "cancelled", "failed"):
            return False
        job.control.cancel()
        return True

    async def subscribe(self, job: Job, authorized: Callable[[], bool] = lambda: True):
        """Yield SSE strings: buffered history, then live events to the end.

        The queue is registered in the same step as the history snapshot, so no
        event can fall between the two. `authorized` is re-checked before each
        send and on every heartbeat, so revoking a device ends its stream.
        """
        q: asyncio.Queue = asyncio.Queue()
        for ev in job.history:
            q.put_nowait(ev)
        job.subscribers.add(q)
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    ev = None
                if not authorized():
                    return
                if ev is None:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(ev)
                if ev is _END:
                    return
        finally:
            job.subscribers.discard(q)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
