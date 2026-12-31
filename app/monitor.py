"""Optional periodic re-benchmarking.

Off unless config turns it on. When on, a pass re-tests only sources whose last
run is stale, oldest first, up to a per-pass cap, and never while a manual
benchmark is running — so it keeps quality history fresh without flooding the
network or competing with a user-started run. It starts nothing new on its own:
it reuses the same JobManager a manual run uses.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from .config import Config
from .database import DB
from .jobs import JobManager, TooManyJobs

log = logging.getLogger("iptv_intelligence")


def due_sources(db: DB, cfg: Config, now: float) -> list[str]:
    """Active sources whose newest run is older than stale_hours (or that were
    never run), oldest first, capped at max_sources_per_pass."""
    cutoff = now - cfg.monitor.stale_hours * 3600
    due: list[tuple[float, str]] = []
    for src in db.list_sources():
        latest = db.latest_run(src["id"])
        last_at = latest["created_at"] if latest else 0.0
        if last_at <= cutoff:
            due.append((last_at, src["id"]))
    due.sort()                                   # oldest (incl. never-run at 0.0) first
    return [sid for _, sid in due[:cfg.monitor.max_sources_per_pass]]


async def monitor_pass(db: DB, cfg: Config, jobs: JobManager) -> list[str]:
    """Re-benchmark the due sources, one at a time, waiting for each to finish.
    Yields to a manual run: if one is active, this pass does nothing."""
    if jobs.busy():
        return []
    started: list[str] = []
    for sid in due_sources(db, cfg, time.time()):
        try:
            job = jobs.start(sid, cfg.monitor.sample_size)
        except TooManyJobs:
            break                                # a manual run slipped in; leave it alone
        except KeyError:
            continue                             # source vanished between listing and start
        started.append(sid)
        if job.task is not None:
            try:
                await job.task                   # one benchmark at a time
            except Exception:                    # a failed run must not stop the pass
                log.exception("monitor: benchmark for %s failed", sid)
    return started


async def monitor_loop(db: DB, cfg: Config, jobs: JobManager,
                       stop: asyncio.Event) -> None:
    """Run a pass every interval until `stop` is set. Cancellation-safe."""
    interval = cfg.monitor.interval_minutes * 60
    while not stop.is_set():
        try:
            await monitor_pass(db, cfg, jobs)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("monitor: pass failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass                                 # interval elapsed; run the next pass


def status(db: DB, cfg: Config, jobs: JobManager) -> dict[str, Any]:
    """What the monitor would do right now (read-only)."""
    m, b = cfg.monitor, cfg.benchmark
    active = jobs.active()
    return {"enabled": m.enabled, "interval_minutes": m.interval_minutes,
            "stale_hours": m.stale_hours, "max_sources_per_pass": m.max_sources_per_pass,
            "due": [] if active else due_sources(db, cfg, time.time()),
            "active_job": active.id if active else None,
            # the bounds that cap how much load monitoring (and any run) may create
            "limits": {"max_concurrency": b.max_concurrency, "repeats": b.repeats,
                       "timeout_seconds": b.timeout_seconds,
                       "sample_seconds": b.sample_seconds}}
