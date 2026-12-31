"""Decide which channel of a new playlist is which channel of the old one.

A wrong match would mix two channels' histories, so anything ambiguous is
treated as a new channel.
"""
from __future__ import annotations

from typing import Any, Callable, Hashable, Optional
from urllib.parse import urlsplit


def _name(c: dict[str, Any]) -> Optional[str]:
    return " ".join((c.get("name") or "").split()).casefold() or None


def _stream(c: dict[str, Any]) -> Optional[str]:
    """Last part of the path without its extension. For most providers this is
    the channel's number, which stays when the account or server changes."""
    try:
        last = urlsplit(c.get("url") or "").path.rstrip("/").rpartition("/")[2]
    except ValueError:
        return None
    return last.rpartition(".")[0] or last or None


def _both(a: Optional[str], b: Optional[str]) -> Optional[tuple[str, str]]:
    return (a, b) if a and b else None


# From the surest evidence to the weakest. The name comes before the address:
# providers reuse numbers, and a user means "BBC One", not "number 101".
_KEYS: tuple[Callable[[dict[str, Any]], Optional[Hashable]], ...] = (
    lambda c: _both(_name(c), c.get("url")),
    lambda c: _both(_name(c), _stream(c)),
    _name,
    lambda c: c.get("url"),
)


def _unique(items: dict[int, dict[str, Any]], key: Callable) -> dict[Hashable, int]:
    found: dict[Hashable, list[int]] = {}
    for i, c in items.items():
        if (k := key(c)) is not None:
            found.setdefault(k, []).append(i)
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def match(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[Optional[int]]:
    """For each new channel, the id of the old one it continues, or None.
    Channels in the playlist until now are preferred to earlier removed ones."""
    result: list[Optional[int]] = [None] * len(new)
    todo = dict(enumerate(new))
    for removed in (False, True):
        pool = {c["id"]: c for c in old if bool(c.get("removed")) == removed}
        for key in _KEYS:
            left, right = _unique(pool, key), _unique(todo, key)
            for k in left.keys() & right.keys():
                result[right[k]] = left[k]
                del pool[left[k]], todo[right[k]]
    return result
