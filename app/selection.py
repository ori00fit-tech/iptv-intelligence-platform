"""Choose which channels of a source to list or test.

Only a sample of the whole playlist can judge a source: testing hand-picked
channels says something about those channels, not about the rest.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .models import Channel
from .redact import redact_text

# Kinds of channels that are scored on their own: channel field, values.
GROUPS = {
    "sports": ("category", ("Sports", "Football")),
    "movies_series": ("category", ("Movies", "Series")),
    "arabic": ("language", ("Arabic", "Moroccan")),
}
GROUP_NAMES = {"sports": "Sports", "movies_series": "Movies/series", "arabic": "Arabic"}


def in_group(channel: Channel, group: str) -> bool:
    field, values = GROUPS[group]
    return getattr(channel, field) in values


class Selection(BaseModel):
    """Every condition given must hold; none means the whole playlist. An
    unknown condition is an error, never silently "everything"."""
    model_config = ConfigDict(extra="forbid")

    group: Optional[Literal["sports", "movies_series", "arabic"]] = None
    category: Optional[str] = Field(None, max_length=200)
    search: Optional[str] = Field(None, max_length=100)
    favorites: bool = False
    untried: bool = False                 # never part of a test, failed ones included
    channel_id: Optional[int] = None


@dataclass
class Chosen:
    channels: list[Channel]
    about: Optional[str]                  # None: the whole playlist
    groups: tuple[str, ...]               # kinds of which nothing was left out


def choose(channels: list[Channel], sel: Selection,
           favorites: set[int], tried: set[int]) -> Chosen:
    words = (sel.search or "").casefold().split()
    picked = [c for c in channels
              if (sel.channel_id is None or c.id == sel.channel_id)
              and (sel.group is None or in_group(c, sel.group))
              and (sel.category is None or c.category == sel.category)
              and (not sel.favorites or c.id in favorites)
              and (not sel.untried or c.id not in tried)
              and all(w in (c.name or "").casefold() for w in words)]
    # Judged by what was left out, not by how the choice was made: on a new
    # source, "not tested yet" is simply everything.
    ids = {c.id for c in picked}
    groups = tuple(g for g in GROUPS if all(c.id in ids for c in channels if in_group(c, g)))
    if len(picked) == len(channels):
        return Chosen(picked, None, groups)
    parts = [
        sel.group and GROUP_NAMES[sel.group],
        sel.category,
        sel.favorites and "favorites",
        words and f"“{' '.join(words)}”",
        sel.untried and "not tested yet",
    ]
    if sel.channel_id is not None and picked:
        parts = [picked[0].name]
    return Chosen(picked, redact_text(" · ".join(p for p in parts if p))[:200], groups)
