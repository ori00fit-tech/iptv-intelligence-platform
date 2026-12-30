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


def classify(channel: Channel) -> Channel:
    hay = f"{_norm(channel.name)} {_norm(channel.group_title)}"

    # Category
    category = None
    for cat, kws in _CATEGORY_KEYWORDS:
        if any(k in hay for k in kws):
            category = cat
            break
    channel.category = category or (channel.group_title or "International")

    # Country (don't overwrite explicit metadata)
    if not channel.country:
        for code, kws in _COUNTRY_KEYWORDS.items():
            if any(k in hay for k in kws):
                channel.country = code
                break

    # Language (don't overwrite explicit metadata)
    if not channel.language:
        for lang, kws in _LANGUAGE_KEYWORDS.items():
            if any(k in hay for k in kws):
                channel.language = lang
                break

    return channel


def classify_all(channels: list[Channel]) -> list[Channel]:
    return [classify(c) for c in channels]


def tally(channels: list[Channel], attr: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in channels:
        key = getattr(c, attr) or "Unknown"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True))
