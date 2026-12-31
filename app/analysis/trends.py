"""Did something change over time, and is it weaker at some hours?

Single tests vary a lot, so a change is reported only if it is both large
enough to notice and unlikely to be chance.
"""
from __future__ import annotations

import random
import time
from itertools import combinations
from math import comb
from statistics import mean
from typing import Any, Optional

from .channels import DAY, SEPARATE_S

HISTORY_DAYS = 90
RECENT_DAYS = 7
MIN_TIMES = 4                             # separate test times on each side
MIN_DAYS = 3                              # for a part of the day
CHANCE = 0.025                            # each way, so 5% for "better or worse"
HOURS = ("night", "morning", "afternoon", "evening")        # six hours each, from midnight

Series = list[tuple[float, float]]        # (time, value)


def separate_times(series: Series) -> Series:
    """Average the tests of about the same time: they are one observation."""
    out: list[tuple[float, list[float]]] = []
    for t, v in sorted(series):
        if out and t - out[-1][0] < SEPARATE_S:
            out[-1][1].append(v)
        else:
            out.append((t, [v]))
    return [(t, mean(v)) for t, v in out]


def chance(a: list[float], b: list[float]) -> float:
    """How often a random split of all values would put `a` as far from `b`, in
    the same direction (a permutation test)."""
    both, n = a + b, len(a)
    sign = 1 if mean(a) >= mean(b) else -1
    limit = sign * sum(a) - 1e-9
    if comb(len(both), n) <= 5000:
        sums = [sign * sum(c) for c in combinations(both, n)]
    else:
        rng = random.Random(0)            # the same data always gives the same answer
        sums = [sign * sum(rng.sample(both, n)) for _ in range(4000)]
    return sum(s >= limit for s in sums) / len(sums)


def change(series: Series, now: float, least: float,
           least_share: float = 0.0) -> Optional[dict[str, Any]]:
    """The last week against the time before. `direction` is 0 without a clear
    change; None if there are too few tests to compare."""
    times = [(t, v) for t, v in separate_times(series) if now - t <= HISTORY_DAYS * DAY]
    recent = [v for t, v in times if now - t <= RECENT_DAYS * DAY]
    before = [v for t, v in times if now - t > RECENT_DAYS * DAY]
    if min(len(recent), len(before)) < MIN_TIMES:
        return None
    x, y = mean(recent), mean(before)
    clear = abs(x - y) >= max(least, least_share * abs(y)) and chance(recent, before) <= CHANCE
    return {"direction": 0 if not clear else 1 if x > y else -1, "recent": round(x, 2),
            "before": round(y, 2), "times_recent": len(recent), "times_before": len(before)}


def by_hour(series: Series, now: float, least: float) -> list[dict[str, Any]]:
    """Each quarter of the day, by this computer's clock. `weak` needs tests on
    three different days, and a clear gap to the other hours."""
    parts: list[list[tuple[float, float]]] = [[], [], [], []]
    for t, v in separate_times(series):
        if now - t <= HISTORY_DAYS * DAY:
            parts[time.localtime(t).tm_hour // 6].append((t, v))
    out = []
    for i, part in enumerate(parts):
        here = [v for _, v in part]
        rest = [v for j, p in enumerate(parts) if j != i for _, v in p]
        days = {time.localtime(t)[:3] for t, _ in part}
        enough = len(days) >= MIN_DAYS and len(rest) >= MIN_TIMES
        out.append({
            "part": HOURS[i], "times": len(part), "average": round(mean(here), 1) if here else None,
            "enough": enough,
            # Four questions are asked at once, so each needs stronger evidence.
            "weak": enough and mean(rest) - mean(here) >= least
            and chance(here, rest) <= 0.05 / len(parts)})
    return out
