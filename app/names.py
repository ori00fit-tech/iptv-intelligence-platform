"""What a channel's name says: which channel it is, and which version of it.

Two names mean the same channel only if they are equal once quality marks are
gone and neither place contradicts the other. Anything weaker is a question for
the user: "AR| beIN Sports 1" and "FR| beIN Sports 1" are different channels.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple, Optional

from .crypto import is_sensitive

# Words that describe a version, not the channel.
_QUALITY = {
    "sd": "SD", "hd": "HD", "hq": "HD", "720p": "HD", "fhd": "FHD", "fullhd": "FHD",
    "1080p": "FHD", "1080i": "FHD", "uhd": "4K", "4k": "4K", "2160p": "4K", "8k": "8K",
    "lq": "SD", "576p": "SD", "480p": "SD", "hevc": "HEVC", "h265": "HEVC", "x265": "HEVC",
    "h264": "H264", "50fps": "50fps", "60fps": "60fps", "raw": "RAW",
    "backup": "Backup", "bkp": "Backup", "bk": "Backup",
}
_PLACES = {
    "ar": "ar arab arabic arabe arabia عربي عربية العربية",
    "ma": "ma mar maroc morocco moroccan المغرب",
    "dz": "dz algerie algeria الجزائر", "tn": "tn tunisie tunisia تونس",
    "eg": "eg egypt egypte مصر", "sa": "sa ksa saudi السعودية",
    "ae": "ae uae emirates الامارات", "qa": "qa qatar قطر",
    "fr": "fr fra france french francais", "uk": "uk gb british england",
    "us": "us usa american", "de": "de ger germany german deutschland allemagne",
    "es": "es esp spain spanish espana espagne", "it": "it ita italy italian italia italie",
    "pt": "pt por portugal", "nl": "nl netherlands nederland", "be": "be belgium belgique",
    "ch": "ch switzerland suisse", "tr": "tr tur turkey turkish turkiye turquie",
    "ca": "ca canada", "in": "in india", "pl": "pl poland polska", "gr": "gr greece",
}
_PLACE = {word: code for code, words in _PLACES.items() for word in words.split()}
# "Arabic" may or may not mean one of these: possibly the same, never surely.
_ARAB = {"ma", "dz", "tn", "eg", "sa", "ae", "qa"}

_SEPARATORS = "|:\\-–—•┃"
_PREFIX = re.compile(rf"^\W*(\w+)\s*[{_SEPARATORS}\])}}]+\s*(.+)$", re.S)
_SUFFIX = re.compile(r"^(.+?)\s*[\[(|]\s*(\w+)\s*[\])|]*\s*$", re.S)
_HEADING = re.compile(r"^([^\w\s])\1+.*([^\w\s])\2+$")          # "#### SPORTS ####"


class Identity(NamedTuple):
    place: str                            # "" when the name does not say
    words: str

    def __str__(self) -> str:
        return f"{self.place}|{self.words}"


class Named(NamedTuple):
    identity: Optional[Identity]          # None: the name says nothing usable
    marks: tuple[str, ...]                # HD, Backup, ...
    loose: str                            # equal for names that may be the same


def _simplify(text: str) -> str:
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text)).casefold()
    text = "".join(c if (d := unicodedata.digit(c, None)) is None else str(d)
                   for c in text if not unicodedata.combining(c))
    return text.replace("ـ", "")


def _place(word: str) -> str:
    """Two letters count only in capitals: "it", "be" and "in" are also words."""
    return _PLACE.get(_simplify(word), "") if len(word) > 2 or word.isupper() else ""


def _group_place(group: str) -> str:
    """A place only if the group title names exactly one."""
    found = {p for w in re.findall(r"\w+", group) if (p := _place(w))}
    return found.pop() if len(found) == 1 else ""


@lru_cache(maxsize=300_000)
def parse(name: str, group: str = "") -> Named:
    if not name or is_sensitive(name) or _HEADING.match(name.strip()):
        return Named(None, (), "")
    text, place = unicodedata.normalize("NFKC", name).strip(), ""
    if (m := _PREFIX.match(text)) and _place(m[1]):
        place, text = _place(m[1]), m[2]
    elif (m := _SUFFIX.match(text)) and _place(m[2]):
        place, text = _place(m[2]), m[1]
    text = _simplify(text)
    text = re.sub(r"\bfull hd\b", "fhd", text).replace("h.265", "h265").replace("h.264", "h264")
    words, marks = [], []
    # "+" matters: "Canal+" is not "Canal", and "+1" is an hour later.
    for w in re.findall(r"\+|[^\W_]+", text):
        if w in _QUALITY:
            marks.append(_QUALITY[w])
        else:
            words.append("plus" if w == "+" else w.lstrip("0") or "0" if w.isdecimal() else w)
    if all(w.isdecimal() for w in words):         # nothing left, or "12"
        return Named(None, tuple(dict.fromkeys(marks)), "")
    loose = "".join(re.sub(r"(?<=\w{3})s$", "", w) for w in words
                    if w not in ("tv", "channel", "قناه", "قناة"))
    return Named(Identity(place or _group_place(group), " ".join(words)),
                 tuple(dict.fromkeys(marks)), loose or "".join(words))


def may_be_same(a: Identity, b: Identity) -> bool:
    """Whether the places leave it possible. The names are compared elsewhere."""
    if a.place == b.place or not a.place or not b.place:
        return True
    return {a.place, b.place} & _ARAB != set() and "ar" in (a.place, b.place)
