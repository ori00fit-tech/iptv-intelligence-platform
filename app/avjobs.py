"""Live channel-availability job manager.

Each availability run is a Job with a cancel control and SSE subscriber queues,
mirroring the benchmark JobManager but kept separate so the benchmark is
untouched. Events are buffered in ``history`` so a client that connects slightly
late still replays everything from the start. Availability results are ephemeral:
the final event carries them, nothing is written to the database.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Callable, Optional

from .analysis.benchmark import JobControl
from .config import Config
from .database import DB
from .redact import sanitize
from .service import availability_run

_END = {"type": "__end__"}
_FINISHED = ("completed", "cancelled", "failed")
MAX_ACTIVE_JOBS = 1        # one availability run at a time keeps load bounded
MAX_KEPT_JOBS = 20
HEARTBEAT_SECONDS = 5.0


class TooManyJobs(Exception):
    pass


class AvailabilityJob:
    def __init__(self, source_id: str, channel_ids: Optional[list[int]]):
        self.id = uuid.uuid4().hex[:12]
        self.source_id = source_id
        self.channel_ids = channel_ids
        self.status = "pending"           # pending|running|completed|cancelled|failed
        self.created_at = time.time()
        self.control = JobControl()
        self.history: list[dict] = []
        self.subscribers: set[asyncio.Queue] = set()
        self.task: Optional[asyncio.Task] = None
        self.result: Optional[dict] = None

    def snapshot(self) -> dict[str, Any]:
        return {"job_id": self.id, "source_id": self.source_id, "status": self.status}


class AvailabilityJobManager:
    def __init__(self, db: DB, cfg: Config):
        self.db = db
        self.cfg = cfg
        self.jobs: dict[str, AvailabilityJob] = {}

    def get(self, job_id: str) -> Optional[AvailabilityJob]:
        return self.jobs.get(job_id)

    def busy(self) -> bool:
        return sum(j.status not in _FINISHED for j in self.jobs.values()) >= MAX_ACTIVE_JOBS

    async def _emit(self, job: AvailabilityJob, event: dict) -> None:
        if event is not _END:
            event = sanitize(event)
        job.history.append(event)
        for q in list(job.subscribers):
            await q.put(event)

    def start(self, source_id: str, channel_ids: Optional[list[int]] = None) -> AvailabilityJob:
        if not self.db.get_source(source_id):
            raise KeyError(f"source {source_id} not found")
        if self.busy():
            raise TooManyJobs("Another availability run is in progress. Wait for it or cancel it.")
        for old in [j.id for j in self.jobs.values()
                    if j.status in _FINISHED][:-MAX_KEPT_JOBS]:
            del self.jobs[old]
        job = AvailabilityJob(source_id, channel_ids)
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job))
        return job

    async def _run(self, job: AvailabilityJob) -> None:
        job.status = "running"
        try:
            async def emit(ev: dict) -> None:
                await self._emit(job, ev)

            payload = await availability_run(
                self.db, self.cfg, job.source_id,
                channel_ids=job.channel_ids, control=job.control, emit=emit)
            job.result = payload
            job.status = "cancelled" if payload.get("cancelled") else "completed"
            await self._emit(job, {"type": "job_done", "status": job.status,
                                   "result": payload})
        except Exception as exc:  # pragma: no cover - defensive
            job.status = "failed"
            await self._emit(job, {"type": "job_error", "error": str(exc)[:300]})
        finally:
            await self._emit(job, _END)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status in _FINISHED:
            return False
        job.control.cancel()
        return True

    async def subscribe(self, job: AvailabilityJob,
                        authorized: Callable[[], bool] = lambda: True):
        """Yield SSE strings: buffered history, then live events to the end."""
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
