"""Weighted ranking engine.

Turns raw probe measurements into normalized 0..1 subscores and a final
weighted score. If too few channels have every critical measurement, the source
is marked INCOMPLETE and receives NO score (never a fabricated one).
"""
from __future__ import annotations

from statistics import mean
from typing import Any, Optional

from ..config import ScoringConfig
from ..models import ProbeResult, SourceResult, TestStatus
from .trace import summarize


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _norm_high_good(value: Optional[float], floor: float, good: float) -> Optional[float]:
    """Higher is better (bitrate, resolution)."""
    if value is None:
        return None
    if good == floor:
        return None
    return _clamp((value - floor) / (good - floor))


def _norm_low_good(value: Optional[float], good: float, bad: float) -> Optional[float]:
    """Lower is better (startup time)."""
    if value is None:
        return None
    if bad == good:
        return None
    return _clamp((bad - value) / (bad - good))


def normalize(startup: Optional[float], bitrate: Optional[float], height: Optional[float],
              ref: dict[str, float]) -> dict[str, Optional[float]]:
    """0..1 against the configured reference points; None stays None."""
    return {
        "stream_startup": _norm_low_good(
            startup, ref.get("startup_good_s", 1.5), ref.get("startup_bad_s", 8.0)),
        "bitrate": _norm_high_good(bitrate, ref.get("bitrate_floor_kbps", 500),
                                   ref.get("bitrate_good_kbps", 8000)),
        "resolution": _norm_high_good(height, 240, ref.get("resolution_good_p", 1080)),
    }


def channel_stability(p: Any) -> Optional[float]:
    """Worst of three checks, each reaching 0 at: 10% of the time stalled,
    3 interruptions per repeat, 10 decode errors per repeat."""
    if None in (p.rebuffer_ratio, p.interruptions, p.playback_errors):
        return None
    return _clamp(1 - max(p.rebuffer_ratio / 0.10, p.interruptions / 3, p.playback_errors / 10))


def score_source(
    source: SourceResult,
    probes: list[ProbeResult],
    cfg: ScoringConfig,
    *,
    breadth: bool = True,
) -> SourceResult:
    """`breadth` counts the variety of content; it is off for a single kind."""
    ref = cfg.references
    attempted = [p for p in probes if p.status != TestStatus.NOT_TESTED]
    tested = [p for p in probes if p.status == TestStatus.STREAM_TESTED]
    reachable = [p for p in attempted if p.status != TestStatus.TEST_FAILED]
    source.channels_tested = len(attempted)
    source.channels_ok = len(tested)

    # --- one value per channel, None when unmeasured ---
    per_channel = {
        "stream_startup": [p.time_to_first_frame_s for p in tested],
        "bitrate": [p.avg_bitrate_kbps for p in tested],
        "resolution": [p.height for p in tested],
        "stability": [channel_stability(p) for p in tested],
    }

    def avg(name: str, vals: list, digits: int = 2) -> Optional[float]:
        clean = [float(v) for v in vals if v is not None]
        if not clean:
            return None
        source.stats[name] = summarize(clean)
        return round(mean(clean), digits)

    startup = avg("startup_s", per_channel["stream_startup"])
    bitrate = avg("bitrate_kbps", per_channel["bitrate"])
    resolution = avg("resolution_p", per_channel["resolution"])
    stability = avg("stability", per_channel["stability"], 3)
    plays = [p.repeats_ok / p.repeats_done if p.repeats_done else
             float(p.status == TestStatus.STREAM_TESTED) for p in attempted]
    source.metrics = {
        "avg_connect_s": avg("connect_s", [p.connect_s for p in tested], 3),
        "avg_startup_s": startup,
        "avg_ttfb_s": avg("ttfb_s", [p.ttfb_s for p in tested], 3),
        "avg_decode_delay_s": avg("decode_delay_s", [p.decode_delay_s for p in tested], 3),
        "avg_bitrate_kbps": bitrate,
        "avg_resolution_p": resolution,
        "avg_rebuffer_pct": avg("rebuffer_pct", [
            None if p.rebuffer_ratio is None else p.rebuffer_ratio * 100 for p in tested]),
        "avg_longest_stall_s": avg("longest_stall_s", [p.longest_stall_s for p in tested]),
        "avg_recoveries": avg("recoveries", [p.recoveries for p in tested]),
        "avg_interruptions": avg("interruptions", [p.interruptions for p in tested]),
        "avg_playback_errors": avg("playback_errors", [p.playback_errors for p in tested]),
        "reachable_ratio": round(len(reachable) / len(attempted), 3) if attempted else None,
        "play_success_ratio": round(mean(plays), 3) if plays else None,
    }

    # --- subscores ---
    raw = {
        "source_reliability": source.metrics["play_success_ratio"],
        **normalize(startup, bitrate, resolution, ref),
        "stability": stability,
        # breadth of categories + languages, normalized softly
        "coverage": (_clamp((len(source.categories) + len(source.languages)) / 12.0)
                     if breadth and source.channels_total else None),
    }
    sub: dict[str, float] = {k: v for k, v in raw.items() if v is not None}
    source.subscores = {k: round(v, 3) for k, v in sub.items()}

    # --- measurement-coverage gate ---
    # Failed and refused channels count as unmeasured, so a source cannot be
    # judged by the one channel that happened to work.
    full = sum(all(per_channel[m][i] is not None for m in per_channel)
               for i in range(len(tested)))
    sampled = len(probes)
    need = min(cfg.min_channels, source.channels_total or cfg.min_channels)
    source.coverage = {
        "channels_sampled": sampled, "channels_fully_measured": full,
        "ratio": round(full / sampled, 3) if sampled else 0.0,
        "required_ratio": cfg.min_coverage, "required_channels": need,
        "per_metric": {m: sum(v is not None for v in vals)
                       for m, vals in per_channel.items()},
    }
    if full < need or full < cfg.min_coverage * sampled:
        source.status = TestStatus.INCOMPLETE
        source.score = None
        source.notes.append(
            f"No score: {full} of {sampled} channels fully measured; at least {need} "
            f"and {cfg.min_coverage:.0%} are required.")
        return source

    # --- weighted score over available subscores (reweighted to their sum) ---
    weights = cfg.weights
    active = {k: weights[k] for k in sub if k in weights}
    wsum = sum(active.values())
    if wsum <= 0:
        source.status = TestStatus.INCOMPLETE
        source.score = None
        return source
    final = sum(sub[k] * (active[k] / wsum) for k in active)
    source.score = round(final * 100, 1)   # 0..100
    source.status = TestStatus.STREAM_TESTED
    return source


def rank(sources: list[SourceResult]) -> list[SourceResult]:
    """Best-to-worst. Scored sources first (desc), then INCOMPLETE/unscored."""
    scored = [s for s in sources if s.score is not None]
    unscored = [s for s in sources if s.score is None]
    scored.sort(key=lambda s: s.score, reverse=True)
    return scored + unscored
