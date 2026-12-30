"""Weighted ranking engine.

Turns raw probe measurements into normalized 0..1 subscores and a final
weighted score. If critical measurements are missing, the source is marked
INCOMPLETE and receives NO score (never a fabricated one).
"""
from __future__ import annotations

from statistics import mean
from typing import Optional

from ..config import ScoringConfig
from ..models import ProbeResult, SourceResult, TestStatus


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


def score_source(
    source: SourceResult,
    probes: list[ProbeResult],
    cfg: ScoringConfig,
) -> SourceResult:
    ref = cfg.references
    tested = [p for p in probes if p.status == TestStatus.STREAM_TESTED]
    reachable = [p for p in probes
                 if p.status in (TestStatus.STREAM_TESTED, TestStatus.SOURCE_REACHABLE)]

    source.channels_tested = len([p for p in probes if p.status != TestStatus.NOT_TESTED])
    source.channels_ok = len(tested)

    # --- raw aggregate metrics (None when unmeasured) ---
    def avg(vals: list[Optional[float]]) -> Optional[float]:
        clean = [v for v in vals if v is not None]
        return round(mean(clean), 2) if clean else None

    startup = avg([p.time_to_first_frame_s for p in tested])
    bitrate = avg([p.avg_bitrate_kbps for p in tested])
    resolution = avg([float(p.height) for p in tested if p.height])
    errors = avg([float(p.playback_errors) for p in tested if p.playback_errors is not None])
    source.metrics = {
        "avg_startup_s": startup,
        "avg_bitrate_kbps": bitrate,
        "avg_resolution_p": resolution,
        "avg_playback_errors": errors,
        "reachable_ratio": (round(len(reachable) / source.channels_tested, 3)
                            if source.channels_tested else None),
    }

    # --- subscores ---
    sub: dict[str, float] = {}

    reach_ratio = source.metrics["reachable_ratio"]
    if reach_ratio is not None:
        sub["source_reliability"] = reach_ratio

    s = _norm_low_good(startup, ref.get("startup_good_s", 1.5), ref.get("startup_bad_s", 8.0))
    if s is not None:
        sub["stream_startup"] = s

    b = _norm_high_good(bitrate, ref.get("bitrate_floor_kbps", 500),
                        ref.get("bitrate_good_kbps", 8000))
    if b is not None:
        sub["bitrate"] = b

    r = _norm_high_good(resolution, 240, ref.get("resolution_good_p", 1080))
    if r is not None:
        sub["resolution"] = r

    if errors is not None:
        # 0 errors -> 1.0 ; degrade gently as errors climb
        sub["stability"] = _clamp(1.0 - min(errors, 10) / 10.0)

    # coverage: breadth of categories + languages, normalized softly
    breadth = len(source.categories) + len(source.languages)
    if source.channels_total:
        sub["coverage"] = _clamp(breadth / 12.0)

    source.subscores = {k: round(v, 3) for k, v in sub.items()}

    # --- critical-measurement gate ---
    critical = {"stream_startup", "bitrate", "resolution", "stability"}
    missing_critical = critical - set(sub.keys())
    if tested and missing_critical:
        source.notes.append(
            "Missing critical metrics: " + ", ".join(sorted(missing_critical))
        )
    if not tested or missing_critical:
        source.status = TestStatus.INCOMPLETE
        source.score = None
        source.notes.append("Marked INCOMPLETE — no score assigned.")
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
