"""Heuristic channel categorization by content type, country and language.

Uses group-title hints plus keyword matching on channel names. Everything is
local string analysis.
"""
from __future__ import annotations

import re
from .models import Channel

# Content-type keywords (order matters: first match wins).
_CATEGORY_KEYWORDS: list[tuple[str, list[str]]] = [
    ("Football", ["football", "soccer", "foot ", "bein sport", "premier league",
                   "la liga", "ligue 1", "serie a", "champions", "botola"]),
    ("Sports", ["sport", "sports", "espn", "dazn", "ufc", "wwe", "tennis",
                "nba", "f1", "formula"]),
    ("Movies", ["movie", "cinema", "cine", "film", "films", "mbc max",
                "osn movies", "action", "aflam"]),
    ("Series", ["series", "serie", "netflix", "shahid", "drama", "series tv"]),
    ("Documentaries", ["document", "discovery", "nat geo", "national geographic",
                        "history", "animal planet", "wild"]),
    ("Kids", ["kids", "cartoon", "baby", "disney", "nick", "junior", "spacetoon",
              "atfal"]),
    ("News", ["news", "cnn", "bbc", "al jazeera", "aljazeera", "france 24",
              "sky news", "akhbar", "info"]),
    ("Music", ["music", "mtv", "clip", "radio"]),
]

# Consulted only when no primary keyword and no group title apply, so it can
# shrink the "International" catch-all without ever changing a channel that is
# already matched or that carries a group title.
_EXTRA_CATEGORY_KEYWORDS: list[tuple[str, list[str]]] = [
    ("Sports", ["bein", "ssc", "eurosport", "setanta", "arena sport", "sport tv",
                "match!", "sportitalia"]),
    ("Movies", ["osn", "cinemax", "paramount", "starz", "zee cinema", "box office"]),
    ("News", ["cnbc", "euronews", "rt ", "trt", "sky news arabia", "i24"]),
    ("Kids", ["cbeebies", "boomerang", "majid", "toon", "pogo"]),
    ("Documentaries", ["dmax", "curiosity", "viasat", "investigation"]),
    ("Entertainment", ["dubai tv", "rotana", "entertainment", "variety", "mbc 1", "mbc1"]),
]

# Country / region hints from tokens in names or group titles.
_COUNTRY_KEYWORDS: dict[str, list[str]] = {
    "MA": ["maroc", "morocco", "moroccan", "2m", "al aoula", "arryadia", "tamazight"],
    "FR": ["france", "french", "tf1", "m6", "canal+", "fr "],
    "GB": ["uk", "british", "bbc", "itv", "sky "],
    "US": ["usa", "us ", "american", "nbc", "abc", "fox"],
    "SA": ["ksa", "saudi", "mbc", "rotana"],
    "AE": ["uae", "dubai", "abu dhabi", "ad "],
    "QA": ["qatar", "bein", "al jazeera"],
    "EG": ["egypt", "masr", "cairo", "on e"],
}

_LANGUAGE_KEYWORDS: dict[str, list[str]] = {
    "Arabic": ["arab", "arabic", "عربي", "mbc", "rotana", "aljazeera", "al jazeera"],
    "Moroccan": ["maroc", "morocco", "moroccan", "darija", "tamazight", "2m", "al aoula"],
    "French": ["france", "french", "francais", "français", "tf1", "canal+"],
    "English": ["english", "uk", "usa", "bbc", "cnn", "sky"],
}


def _norm(s: str | None) -> str:
    return (s or "").lower()


def _hay(channel: Channel) -> str:
    return f"{_norm(channel.name)} {_norm(channel.group_title)}"


def _match(table, hay: str) -> tuple[str | None, str | None]:
    """First (label, keyword) whose keyword is in `hay`, in table order."""
    for label, kws in (table.items() if isinstance(table, dict) else table):
        for k in kws:
            if k in hay:
                return label, k
    return None, None


def classify(channel: Channel) -> Channel:
    hay = _hay(channel)

    # Category: a primary keyword, else the provider's group title, else an
    # extra keyword (which therefore only ever replaces "International").
    category, _ = _match(_CATEGORY_KEYWORDS, hay)
    if category is None and not channel.group_title:
        category, _ = _match(_EXTRA_CATEGORY_KEYWORDS, hay)
    channel.category = category or (channel.group_title or "International")

    if not channel.country:                      # don't overwrite explicit metadata
        channel.country = _match(_COUNTRY_KEYWORDS, hay)[0]
    if not channel.language:
        channel.language = _match(_LANGUAGE_KEYWORDS, hay)[0]

    return channel


def explain(channel: Channel) -> dict[str, str | None]:
    """Why this channel landed in its category, for display — it changes nothing.

    confidence: "keyword" (a primary keyword matched), "extra" (a secondary
    keyword), "group" (the provider's group title) or "default" (none; it fell
    to International)."""
    hay = _hay(channel)
    cat, kw = _match(_CATEGORY_KEYWORDS, hay)
    if cat is not None:
        confidence, reason = "keyword", f"name or group contains '{kw}'"
    elif channel.group_title:
        cat, confidence, reason = channel.group_title, "group", "the provider's group title"
    else:
        cat, kw = _match(_EXTRA_CATEGORY_KEYWORDS, hay)
        if cat is not None:
            confidence, reason = "extra", f"name contains '{kw}'"
        else:
            cat, confidence, reason = "International", "default", "no keyword or group matched"
    country, ckw = _match(_COUNTRY_KEYWORDS, hay)
    language, lkw = _match(_LANGUAGE_KEYWORDS, hay)
    return {"category": cat, "confidence": confidence, "reason": reason,
            "country": channel.country or country,
            "country_reason": None if channel.country else (f"'{ckw}'" if ckw else None),
            "language": channel.language or language,
            "language_reason": None if channel.language else (f"'{lkw}'" if lkw else None)}


def classify_all(channels: list[Channel]) -> list[Channel]:
    return [classify(c) for c in channels]


def tally(channels: list[Channel], attr: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in channels:
        key = getattr(c, attr) or "Unknown"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True))
