"""Turns the packet trace of one trial into measurements (pure functions)."""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median, stdev
from typing import Any, NamedTuple, Optional

_JITTER_S = 0.05


@dataclass
class Packet:
    arrived: float      # wall clock, seconds
    dts: float          # media clock, seconds
    duration: float
    size: int


@dataclass
class Trial:
    """One playback attempt. None always means 'not measured'."""
    media_s: float = 0.0
    connect_s: Optional[float] = None
    startup_s: Optional[float] = None
    ttfb_s: Optional[float] = None          # first request -> first media packet
    decode_delay_s: Optional[float] = None  # first media packet -> first decoded frame
    bitrate_kbps: Optional[float] = None
    stalls: Optional[int] = None
    stall_ratio: Optional[float] = None
    longest_stall_s: Optional[float] = None
    recoveries: Optional[int] = None
    interruptions: Optional[int] = None
    decode_errors: Optional[int] = None
    fps: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    container: Optional[str] = None
    complete: bool = False              # enough media received and decodable
    error: Optional[str] = None
    unknown: dict[str, str] = field(default_factory=dict)


def media_timeline(packets: list[Packet]) -> tuple[list[tuple[float, float]], int]:
    """Return ([(arrival, media seconds received so far)], missing-media gaps).

    Gaps in the timestamps are media that never arrived. They are counted, not
    added to the duration, so they cannot dilute the bitrate."""
    if not packets:
        return [], 0
    steps = [b.dts - a.dts for a, b in zip(packets, packets[1:]) if b.dts > a.dts]
    usual = median(steps) if steps else max(packets[0].duration, 0.0)
    limit = max(0.5, 3 * usual)
    total, gaps, out = 0.0, 0, []
    prev: Optional[Packet] = None
    for p in packets:
        length = p.duration if 0 < p.duration <= limit else usual
        if prev is None:
            total = length
        else:
            step = p.dts - prev.dts
            if step > limit:
                gaps += 1
                step = usual
            elif step < 0:              # timestamp reset
                step = usual
            total += step
        out.append((p.arrived, total))
        prev = p
    return out, gaps


class Stalls(NamedTuple):
    count: int
    ratio: float            # share of time spent stalled
    longest_s: float        # the single longest stall
    recoveries: int         # stalls the player recovered from (resumed playing)


def simulate_player(timeline: list[tuple[float, float]], ended_at: float,
                    finished: bool, buffer_s: float) -> Stalls:
    """Replay the arrivals through a player with a `buffer_s` second buffer.

    It starts once the buffer is full, or `buffer_s` seconds after the first
    packet at the latest, so a slow beginning cannot hide a stall. After a
    stall it waits for a full buffer. Returns the count and share of time
    stalled, plus the longest single stall and how many stalls it recovered
    from. The count and ratio are computed exactly as before.
    """
    if not timeline:
        raise ValueError("empty timeline")
    playing = started = False
    start_by = timeline[0][0] + buffer_s
    pos = media = clock = stalled = longest = 0.0
    stalls = recoveries = 0
    stall_from: Optional[float] = None

    def advance(now: float) -> None:
        nonlocal playing, started, pos, clock, stalls, stall_from
        if not started and now >= start_by:
            playing = started = True
            clock = start_by
        if not playing:
            return
        if pos + (now - clock) > media + _JITTER_S:
            stall_from = clock + max(0.0, media - pos)
            playing, pos = False, media
            stalls += 1
        else:
            pos += now - clock

    for arrived, received in timeline:
        advance(arrived)
        clock, media = arrived, received
        if not playing and media - pos >= buffer_s - _JITTER_S:
            playing = started = True
            if stall_from is not None:
                this_stall = arrived - stall_from
                stalled += this_stall
                longest = max(longest, this_stall)
                recoveries += 1
                stall_from = None
    if not finished:                    # the stream dried up: keep waiting
        advance(ended_at)
        clock = ended_at
    if stall_from is not None:          # a stall the player never recovered from
        tail = max(0.0, clock - stall_from)
        stalled += tail
        longest = max(longest, tail)
    return Stalls(stalls, round(stalled / (stalled + media), 4), round(longest, 4), recoveries)


def summarize(values: list[float]) -> dict[str, Any]:
    return {"n": len(values), "median": round(median(values), 3),
            "min": round(min(values), 3), "max": round(max(values), 3),
            "stdev": round(stdev(values), 3) if len(values) > 1 else None}
