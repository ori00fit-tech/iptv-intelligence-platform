"""Compare the same channel across different sources (local, data-only).

Channels are grouped by normalized name — the one identity that holds across
sources, since URLs and provider numbers differ between them. For each channel
carried by two or more sources it reports every source's measured score and
which source serves it best, and it tallies how many of those comparisons each
source wins. Nothing is fabricated: a channel a source never measured is shown
as unscored, never as zero, and it takes part in no "best".
"""
from __future__ import annotations

from typing import Any, Optional

from ..matching import _name as _channel_key   # the exact cross-source identity rule


def _rank(entry: dict[str, Any]) -> float:
    """Unscored sorts below any real score, without inventing a number."""
    return entry["score"] if entry["score"] is not None else -1.0


def compare_sources(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """`sources` is a list of
        {"source_id", "label", "channels": [{"name", "category",
                                             "score": float|None,
                                             "confidence": str|None}]}.
    Returns the channels shared by two or more sources, each with its per-source
    scores (best first) and best source, plus a per-source tally of wins.
    """
    groups: dict[str, dict[str, Any]] = {}
    for src in sources:
        best_per_name: dict[str, dict[str, Any]] = {}
        display: dict[str, str] = {}
        category: dict[str, Optional[str]] = {}
        for ch in src.get("channels", []):
            key = _channel_key(ch)
            if key is None:
                continue
            entry = {"source_id": src["source_id"], "label": src.get("label", ""),
                     "score": ch.get("score"), "confidence": ch.get("confidence")}
            # A source can list a name more than once; keep its best-scored one.
            if key not in best_per_name or _rank(entry) > _rank(best_per_name[key]):
                best_per_name[key] = entry
            display.setdefault(key, ch.get("name") or key)
            category.setdefault(key, ch.get("category"))
        for key, entry in best_per_name.items():
            g = groups.setdefault(key, {"name": key, "display": display[key],
                                        "category": category[key], "by_source": []})
            g["by_source"].append(entry)

    channels: list[dict[str, Any]] = []
    wins: dict[str, dict[str, Any]] = {}
    for g in groups.values():
        by = sorted(g["by_source"], key=_rank, reverse=True)
        if len(by) < 2:                       # a comparison needs at least two sources
            continue
        scored = [e for e in by if e["score"] is not None]
        best = scored[0] if scored else None
        spread = round(scored[0]["score"] - scored[-1]["score"], 1) if len(scored) >= 2 else None
        channels.append({
            "name": g["name"], "display": g["display"], "category": g["category"],
            "sources": by,
            "best": ({"source_id": best["source_id"], "label": best["label"],
                      "score": best["score"]} if best else None),
            "spread": spread})
        if best is not None:
            w = wins.setdefault(best["source_id"],
                                {"source_id": best["source_id"], "label": best["label"], "wins": 0})
            w["wins"] += 1

    # Widest gap first, so the channels where the source matters most lead.
    channels.sort(key=lambda c: (-(c["spread"] if c["spread"] is not None else -1.0), c["display"]))
    summary = sorted(wins.values(), key=lambda w: (-w["wins"], w["label"]))
    return {"channels": channels, "shared": len(channels), "summary": summary}
