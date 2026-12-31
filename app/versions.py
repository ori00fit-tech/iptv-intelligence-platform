"""Versions of one channel across all sources: grouping, and the best of them."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Iterable, Optional

from .names import Identity, may_be_same, parse

# Taken off a score only to order versions, so that one lucky test does not
# beat a channel known to be good.
DOUBT = {"high": 0.0, "medium": 2.0, "low": 5.0}


@dataclass
class Group:
    identities: list[Identity]
    members: list[Any] = field(default_factory=list)      # in the order given
    similar: list["Group"] = field(default_factory=list)


def pair(a: Identity, b: Identity) -> tuple[str, str]:
    x, y = sorted((str(a), str(b)))
    return x, y


def group(items: Iterable[tuple[Any, Identity, str]],
          decisions: dict[tuple[str, str], bool]) -> list[Group]:
    """`items` are (member, identity, loose name). `decisions` hold the user's
    answers for pairs of identities: the same channel, or not."""
    members: dict[Identity, list[Any]] = defaultdict(list)
    loose: dict[str, set[Identity]] = defaultdict(set)
    for member, identity, name in items:
        members[identity].append(member)
        loose[name].add(identity)

    parent = {i: i for i in members}

    def root(i: Identity) -> Identity:
        while parent[i] != i:
            parent[i] = i = parent[parent[i]]
        return i
    by_text = {str(i): i for i in members}
    for (a, b), same in decisions.items():
        if same and a in by_text and b in by_text:
            parent[root(by_text[a])] = root(by_text[b])

    groups: dict[Identity, Group] = {}
    for i, m in members.items():
        g = groups.setdefault(root(i), Group([]))
        g.identities.append(i)
        g.members += m
    for alike in loose.values():
        if len(alike) < 2:
            continue
        near = list({id(g): g for i in alike for g in [groups[root(i)]]}.values())
        for a, b in combinations(near, 2):
            pairs = [(x, y) for x in a.identities for y in b.identities]
            if b not in a.similar and all(may_be_same(x, y) for x, y in pairs) \
                    and not any(decisions.get(pair(x, y)) is False for x, y in pairs):
                a.similar.append(b)
                b.similar.append(a)
    return list(groups.values())


def _rank(q: dict[str, Any]) -> float:
    return q["score"] - DOUBT[q["confidence"]]


def order(versions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Best first; versions without a score last."""
    return sorted(versions, key=lambda v: 1 if v["quality"]["score"] is None
                  else -_rank(v["quality"]))


def _advantages(a: dict[str, Any], b: dict[str, Any], weights: dict[str, float]) -> list[str]:
    """How `a` beats `b`, the most important first."""
    gains = []
    if a["play_ratio"] > b["play_ratio"]:
        gains.append((a["play_ratio"] - b["play_ratio"],
                      f"plays more often ({a['play_ratio']:.0%} against {b['play_ratio']:.0%})"))
    texts = {
        "stability": "more stable",
        "stream_startup": f"starts faster ({a['startup_s']} s against {b['startup_s']} s)",
        "resolution": f"sharper ({a['height']}p against {b['height']}p)",
        "bitrate": "higher bitrate",
    }
    for k, text in texts.items():
        if a["parts"] and b["parts"]:
            gains.append(((a["parts"][k] - b["parts"][k]) * weights[k], text))
    return [text for gain, text in sorted(gains, reverse=True) if gain >= 0.01]


def verdict(ordered: list[dict[str, Any]], weights: dict[str, float]) -> Optional[str]:
    """Why the first version is the best, or None if no version can be called best."""
    scored = [v["quality"] for v in ordered if v["quality"]["score"] is not None]
    if not scored or not scored[0]["score"]:
        return None
    if len(scored) == 1:
        return "The only version with a score so far" if len(ordered) > 1 else None
    best, second = scored[:2]
    if abs(best["score"] - second["score"]) < 1:
        return "Practically equal to the next one"
    if best["score"] < second["score"]:
        return "The next one scored higher, but its score is less certain"
    good, bad = _advantages(best, second, weights)[:2], _advantages(second, best, weights)[:1]
    text = ", ".join(good) or "slightly better overall"
    return text[0].upper() + text[1:] + (f"; the next one is better in one point: {bad[0]}" if bad else "")
