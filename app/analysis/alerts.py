"""Flag sources whose quality or availability has dropped (read-only).

Everything is derived from the stored run history, with the same permutation
test the trend view uses, so a drop is reported only when it is both large and
unlikely to be chance. Nothing is fabricated and nothing is sent anywhere:
these are local findings a caller can show. A source without enough history to
compare yields no alert rather than a guess.
"""
from __future__ import annotations

from typing import Any

from .trends import change

# A run counts as "delivered a result" when it produced a 0..100 score.
_SCORE_DROP = 5.0          # points; a smaller swing is treated as noise
_AVAIL_DROP = 0.25         # share of runs that stopped yielding a score


def source_alerts(runs: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """`runs` are the source's stored runs, newest first, as list_runs returns
    them (created_at, status, score, trust, about). Returns zero or more
    alerts, each a dict with a `kind` and the evidence behind it."""
    full = [r for r in runs if not r.get("about") and r.get("trust") == "TRUSTED"]
    alerts: list[dict[str, Any]] = []

    scores = [(r["created_at"], float(r["score"])) for r in full if r.get("score") is not None]
    drop = change(scores, now, _SCORE_DROP)
    if drop and drop["direction"] == -1:
        alerts.append({"kind": "quality_drop", "recent": drop["recent"],
                       "before": drop["before"], "times_recent": drop["times_recent"],
                       "times_before": drop["times_before"]})

    delivered = [(r["created_at"], 1.0 if r.get("score") is not None else 0.0) for r in full]
    avail = change(delivered, now, _AVAIL_DROP)
    if avail and avail["direction"] == -1:
        alerts.append({"kind": "availability_drop",
                       "recent": round(avail["recent"], 2), "before": round(avail["before"], 2),
                       "times_recent": avail["times_recent"], "times_before": avail["times_before"]})

    # A plain health flag (not a statistical claim): the newest full run gave no
    # score, so the source is not delivering a result right now.
    if full and full[0].get("score") is None:
        alerts.append({"kind": "no_result", "status": full[0].get("status")})
    return alerts
