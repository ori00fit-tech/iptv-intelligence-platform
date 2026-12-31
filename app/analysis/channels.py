"""Score one channel from all its recent tests, and say how sure that is.

score = quality of the tests that played x share of attempts that played
"""
from __future__ import annotations

from statistics import mean, median
from typing import Any, NamedTuple, Optional

from ..config import ScoringConfig
from .scoring import channel_stability, normalize

DAY = 86400
# Tests closer together than this see the same conditions, so they add to the
# score but not to the confidence.
SEPARATE_S = 3600


class Measured(NamedTuple):
    """What a score needs of a stored test. Small, as there can be very many."""
    played: float                         # share of attempts, 0..1
    time_to_first_frame_s: Optional[float]
    avg_bitrate_kbps: Optional[float]
    height: Optional[int]
    rebuffer_ratio: Optional[float]
    interruptions: Optional[float]
    playback_errors: Optional[float]

    @classmethod
    def of(cls, p: dict[str, Any]) -> "Measured":
        done = p.get("repeats_done")
        return cls(p["repeats_ok"] / done if done else float(p.get("status") == "STREAM_TESTED"),
                   *(p.get(k) for k in cls._fields[1:]))


def _parts(p: Measured, cfg: ScoringConfig) -> Optional[dict[str, float]]:
    """Each measurement as 0..1, or None unless all four measurements exist."""
    parts = {**normalize(p.time_to_first_frame_s, p.avg_bitrate_kbps, p.height, cfg.references),
             "stability": channel_stability(p)}
    weights = cfg.channel.weights
    if any(parts[k] is None for k in weights):
        return None
    return {k: parts[k] for k in weights}


def score_test(p: Measured, cfg: ScoringConfig) -> Optional[float]:
    """One test alone, 0..100; None if it played but was not fully measured."""
    if not p.played:
        return 0.0
    parts = _parts(p, cfg)
    if parts is None:
        return None
    return 100 * p.played * sum(parts[k] * w for k, w in cfg.channel.weights.items())


def _separate(times: list[float]) -> int:
    count, last = 0, None
    for t in sorted(times):
        if last is None or t - last >= SEPARATE_S:
            count, last = count + 1, t
    return count


def score_channel(tests: list[tuple[float, Measured]], cfg: ScoringConfig, now: float,
                  last_tested: Optional[float] = None) -> dict[str, Any]:
    """`tests` are (time, measurement) pairs in any order. Tests too old to be
    passed are known only by `last_tested`."""
    c = cfg.channel
    recent = sorted((t for t in tests if now - t[0] <= c.window_days * DAY), key=lambda t: -t[0])
    recent = recent[:c.max_tests]
    probes = [p for _, p in recent]
    played = [p.played for p in probes]
    out: dict[str, Any] = {"score": None, "confidence": None, "tests": len(recent),
                           "last_tested": last_tested, "why": None, "parts": None}

    def typical(name: str, digits: int) -> Optional[float]:
        values = [v for p in probes if (v := getattr(p, name)) is not None]
        return round(median(values), digits or None) if values else None

    out.update(play_ratio=round(mean(played), 3) if played else None,
               startup_s=typical("time_to_first_frame_s", 2),
               bitrate_kbps=typical("avg_bitrate_kbps", 0), height=typical("height", 0),
               stalled_ratio=typical("rebuffer_ratio", 4))
    if not recent:
        out["why"] = f"No test in the last {c.window_days} days" if last_tested else "Not tested yet"
        return out
    if len(recent) < c.min_tests:
        out["why"] = f"{len(recent)} of at least {c.min_tests} tests"
        return out
    quality = [q for p in probes if (q := _parts(p, cfg)) is not None]
    if not any(played):
        score = 0.0                       # known for certain, without any quality
    elif len(quality) < min(c.min_tests, sum(x > 0 for x in played)):
        out["why"] = "Played, but not everything could be measured"
        return out
    else:
        parts = {k: mean(q[k] for q in quality) for k in c.weights}
        out["parts"] = {k: round(v, 3) for k, v in parts.items()}
        score = sum(parts[k] * w for k, w in c.weights.items()) * mean(played)
    out["score"] = round(score * 100, 1)
    separate = _separate([t for t, _ in recent])
    fresh = now - recent[0][0] <= c.fresh_days * DAY
    out["confidence"] = ("high" if separate >= c.high_tests and fresh else
                         "medium" if separate >= c.medium_tests else "low")
    return out
