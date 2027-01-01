"""Channel Intelligence: offline, data-only statistics over imported channels,
and a comparison between two imported playlists.

Nothing here contacts the network. It summarizes what was imported — totals,
category distribution, duplicates, and channels missing a logo or metadata — and
diffs two playlists (new / removed / changed metadata / duplicates, and, when
availability results are supplied, availability changes). Availability itself is
measured elsewhere (app/analysis/availability.py); this module never fabricates
it and treats a missing status as unknown, never as a failure.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Optional

from ..matching import _name as _norm_name


def _tally(channels: list[dict[str, Any]], key: str) -> dict[str, int]:
    c: Counter = Counter()
    for ch in channels:
        v = ch.get(key)
        c[v if v else "Unknown"] += 1
    return dict(c.most_common())


def _has_logo(ch: dict[str, Any]) -> bool:
    return bool((ch.get("logo") or "").strip())


def _has_metadata(ch: dict[str, Any]) -> bool:
    """At least one identifying attribute beyond the display name."""
    return any((ch.get(k) or "").strip() for k in ("tvg_id", "group_title", "category")
               if ch.get(k) not in (None, "", "Uncategorized"))


def channel_intelligence(channels: list[dict[str, Any]]) -> dict[str, Any]:
    """Static, network-free intelligence over a source's channels."""
    total = len(channels)
    names = [n for ch in channels if (n := _norm_name(ch))]
    name_counts = Counter(names)
    dup_names = {n: k for n, k in name_counts.items() if k > 1}
    duplicate_channels = sum(k - 1 for k in dup_names.values())      # extra copies
    top_duplicates = [{"name": n, "count": k}
                      for n, k in sorted(dup_names.items(), key=lambda x: (-x[1], x[0]))[:20]]

    without_logo = [ch for ch in channels if not _has_logo(ch)]
    without_metadata = [ch for ch in channels if not _has_metadata(ch)]

    return {
        "total": total,
        "distinct_names": len(name_counts),
        "duplicate_groups": len(dup_names),
        "duplicate_channels": duplicate_channels,
        "top_duplicates": top_duplicates,
        "without_logo": len(without_logo),
        "without_metadata": len(without_metadata),
        "categories": _tally(channels, "category"),
        "groups": _tally(channels, "group_title"),
        "countries": _tally(channels, "country"),
        "languages": _tally(channels, "language"),
    }


# Metadata fields a comparison reports a change in.
_META_FIELDS = ("logo", "group_title", "category", "country", "language")


def _by_name(channels: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Keep the first channel seen for each normalized name (for identity)."""
    out: dict[str, dict[str, Any]] = {}
    for ch in channels:
        n = _norm_name(ch)
        if n and n not in out:
            out[n] = ch
    return out


def _status_by_name(channels: list[dict[str, Any]],
                    avail: Optional[dict[int, str]]) -> dict[str, str]:
    if not avail:
        return {}
    out: dict[str, str] = {}
    for ch in channels:
        n = _norm_name(ch)
        cid = ch.get("id")
        if n and cid in avail and n not in out:
            out[n] = avail[cid]
    return out


def compare_playlists(a: list[dict[str, Any]], b: list[dict[str, Any]], *,
                      label_a: str = "A", label_b: str = "B",
                      avail_a: Optional[dict[int, str]] = None,
                      avail_b: Optional[dict[int, str]] = None) -> dict[str, Any]:
    """Diff two imported playlists by normalized channel name."""
    ia, ib = _by_name(a), _by_name(b)
    only_b = sorted(ib.keys() - ia.keys())
    only_a = sorted(ia.keys() - ib.keys())
    shared = ia.keys() & ib.keys()

    changed = []
    for n in sorted(shared):
        diffs = {}
        for f in _META_FIELDS:
            va, vb = ia[n].get(f) or None, ib[n].get(f) or None
            if va != vb:
                diffs[f] = {"from": va, "to": vb}
        if diffs:
            changed.append({"name": ia[n].get("name") or n, "changes": diffs})

    avail_changes = []
    sa, sb = _status_by_name(a, avail_a), _status_by_name(b, avail_b)
    for n in sorted(sa.keys() & sb.keys()):
        if sa[n] != sb[n]:
            avail_changes.append({"name": ia.get(n, {}).get("name") or n,
                                  "from": sa[n], "to": sb[n]})

    return {
        "label_a": label_a, "label_b": label_b,
        "count_a": len(a), "count_b": len(b),
        "new": [ib[n].get("name") or n for n in only_b],
        "removed": [ia[n].get("name") or n for n in only_a],
        "changed": changed,
        "shared": len(shared),
        "duplicates_a": channel_intelligence(a)["duplicate_channels"],
        "duplicates_b": channel_intelligence(b)["duplicate_channels"],
        "availability_changes": avail_changes,
    }
