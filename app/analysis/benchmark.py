"""Async benchmark engine with strict concurrency + retry controls."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Iterable, Optional

from ..config import BenchmarkConfig
from ..models import Channel, ProbeResult, TestStatus
from .probe import probe_stream

logger = logging.getLogger("iptv_intelligence")


class JobControl:
    """Cooperative pause/resume/cancel shared with the streaming engine."""
    def __init__(self) -> None:
        self._resume = asyncio.Event()
        self._resume.set()                 # start un-paused
        self._cancel = asyncio.Event()

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def cancel(self) -> None:
        self._cancel.set()
        self._resume.set()                 # release anyone waiting on pause

    async def gate(self) -> None:
        await self._resume.wait()


async def _probe_with_retries(ch: Channel, cfg: BenchmarkConfig) -> ProbeResult:
    attempts = cfg.retries + 1
    res = ProbeResult(url=ch.url, status=TestStatus.NOT_TESTED)
    for attempt in range(attempts):
        try:
            res = await probe_stream(
                ch.url,
                sample_seconds=cfg.sample_seconds,
                timeout_seconds=cfg.timeout_seconds,
                user_agent=cfg.user_agent,
            )
        except Exception as exc:  # never crash the batch
            res = ProbeResult(url=ch.url, status=TestStatus.TEST_FAILED,
                              error=str(exc)[:300])
        if res.status in (TestStatus.STREAM_TESTED, TestStatus.SOURCE_REACHABLE):
            break
        if attempt < attempts - 1:
            await asyncio.sleep(cfg.retry_backoff_seconds)
    return res


EventCb = Callable[[dict], Awaitable[None]]


async def benchmark_stream(
    channels: Iterable[Channel],
    cfg: BenchmarkConfig,
    control: JobControl,
    emit: EventCb,
    *,
    sample_size: Optional[int] = None,
) -> list[ProbeResult]:
    """Probe channels with bounded concurrency, emitting live events and
    honoring pause/resume/cancel. Returns the probes completed before any
    cancellation (partial results are never fabricated)."""
    chans = list(channels)
    if sample_size is not None and sample_size > 0:
        chans = chans[:sample_size]

    sem = asyncio.Semaphore(cfg.max_concurrency)
    total = len(chans)
    done = 0
    ok = 0
    lock = asyncio.Lock()
    results: list[ProbeResult] = []

    async def worker(index: int, ch: Channel) -> None:
        nonlocal done, ok
        await control.gate()
        if control.cancelled:
            return
        async with sem:
            await control.gate()
            if control.cancelled:
                return
            await emit({"type": "channel_start", "index": index,
                        "name": ch.name, "category": ch.category})
            res = await _probe_with_retries(ch, cfg)
            async with lock:
                done += 1
                if res.status == TestStatus.STREAM_TESTED:
                    ok += 1
                results.append(res)
            await emit({
                "type": "channel_done", "index": index, "name": ch.name,
                "done": done, "ok": ok, "total": total,
                "status": res.status.value,
                "result": res.to_dict(),
            })

    await emit({"type": "job_start", "total": total})
    await asyncio.gather(*[worker(i, c) for i, c in enumerate(chans)])
    return results


async def benchmark_channels(
    channels: Iterable[Channel],
    cfg: BenchmarkConfig,
    *,
    sample_size: Optional[int] = None,
    progress=None,
) -> list[ProbeResult]:
    """Simple (non-streaming) batch benchmark — retained for internal use."""
    control = JobControl()
    done = 0

    async def emit(ev: dict) -> None:
        nonlocal done
        if ev.get("type") == "channel_done":
            done = ev["done"]
            if progress:
                await progress(done, ev["total"])

    return await benchmark_stream(channels, cfg, control, emit, sample_size=sample_size)

