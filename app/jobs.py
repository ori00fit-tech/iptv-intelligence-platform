"""Live benchmark job manager.

Each benchmark runs as a Job with its own control (pause/resume/cancel) and a
set of SSE subscriber queues. Events are buffered in `history` so a client
that connects slightly late still replays everything from the start.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Optional

from .analysis.benchmark import JobControl, benchmark_stream
from .config import Config
from .database import DB
from .service import build_and_store_result, channels_for

_END = {"type": "__end__"}


class Job:
    def __init__(self, source_id: str, sample_size: Optional[int]):
        self.id = uuid.uuid4().hex[:12]
        self.source_id = source_id
        self.sample_size = sample_size
        self.status = "pending"           # pending|running|paused|completed|cancelled|failed
        self.created_at = time.time()
        self.control = JobControl()
        self.history: list[dict] = []
        self.subscribers: set[asyncio.Queue] = set()
        self.task: Optional[asyncio.Task] = None
        self.result: Optional[dict] = None

    def snapshot(self) -> dict[str, Any]:
        return {"job_id": self.id, "source_id": self.source_id,
                "status": self.status, "sample_size": self.sample_size}


class JobManager:
    def __init__(self, db: DB, cfg: Config):
        self.db = db
        self.cfg = cfg
        self.jobs: dict[str, Job] = {}

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    async def _emit(self, job: Job, event: dict) -> None:
        job.history.append(event)
        for q in list(job.subscribers):
            await q.put(event)

    def start(self, source_id: str, sample_size: Optional[int]) -> Job:
        if not self.db.get_source(source_id):
            raise KeyError(f"source {source_id} not found")
        job = Job(source_id, sample_size)
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job))
        return job

    async def _run(self, job: Job) -> None:
        job.status = "running"
        try:
            channels = channels_for(self.db, job.source_id)

            async def emit(ev: dict) -> None:
                if job.control.paused and ev.get("type") == "channel_start":
                    job.status = "paused"
                await self._emit(job, ev)

            probes = await benchmark_stream(
                channels, self.cfg.benchmark, job.control, emit,
                sample_size=job.sample_size,
            )
            if job.control.cancelled:
                job.status = "cancelled"
                # Still store whatever completed before cancellation.
                payload = build_and_store_result(self.db, self.cfg, job.source_id, probes)
                job.result = payload
                await self._emit(job, {"type": "job_cancelled",
                                       "status": payload["status"],
                                       "score": payload["score"],
                                       "result": payload})
            else:
                payload = build_and_store_result(self.db, self.cfg, job.source_id, probes)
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

    async def subscribe(self, job: Job):
        """Async generator of SSE-formatted strings: replays history, then
        streams live events until the terminal sentinel."""
        q: asyncio.Queue = asyncio.Queue()
        # Replay buffered history first.
        for ev in list(job.history):
            if ev is _END:
                continue
            yield _sse(ev)
        if job.status in ("completed", "cancelled", "failed"):
            yield _sse({"type": "__end__"})
            return
        job.subscribers.add(q)
        try:
            while True:
                ev = await q.get()
                if ev is _END:
                    yield _sse({"type": "__end__"})
                    break
                yield _sse(ev)
        finally:
            job.subscribers.discard(q)


def _sse(event: dict) -> str:
    import json
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
