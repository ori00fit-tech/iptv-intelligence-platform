"""Offline inventory parser for portal/MAC subscription dumps.

IMPORTANT — SCOPE AND SAFETY
----------------------------
This module does TEXT PARSING ONLY. It never opens a socket, resolves a
host, authenticates, or activates anything. It exists so you can take a
subscription list you already possess and produce a *masked, offline*
inventory: how many records, duplicates, and expiry status by date.

It deliberately provides NO function to connect to a portal or validate a
MAC. Building a portal/MAC reachability or authentication checker on top of
this list is out of scope for IPTV Intelligence by design: this module neither
reads a MAC against a portal nor contacts any host here.

(A separate, standalone feature — `app/net/health.py` — can check whether an
http(s) URL the user explicitly authorizes is reachable, as a read-only
DNS/TLS/HTTP-status/latency diagnostic. It is NOT wired to this inventory list,
sends no MAC, performs no authentication, and speaks no portal/Stalker
protocol. It does not change the boundary stated above.)

Nothing here is stored: every function is pure. It takes text in and returns
a masked summary; the raw text and raw MAC addresses live only on the stack
for the duration of the call and are never persisted or logged.
"""
from __future__ import annotations

import csv as _csv
import io
import json as _json
import re
from collections import Counter
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

# Matches a MAC address anywhere in a line.
_MAC_RE = re.compile(r"\b([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\b")
_PORTAL_RE = re.compile(r"(https?://[^\s]+)", re.IGNORECASE)
_IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
# e.g. "Expired on : June 11, 2027, 1:37 am"
_EXP_RE = re.compile(r"Expired on\s*[:：]?\s*(.+)$", re.IGNORECASE)
# e.g. "Country : France" (the label is required, so a country name inside a
# portal path or channel name is never mistaken for the record's country).
_COUNTRY_RE = re.compile(r"country\s*[:：]?\s*([A-Za-z][A-Za-z .'\-]{1,40})", re.IGNORECASE)
# An IANA zone ("Europe/Paris"), or a UTC/GMT offset, on a line that names a zone.
_TZ_RE = re.compile(
    r"(?:time\s*zone|timezone|tz)\b\s*[:：]?\s*"
    r"([A-Za-z]+/[A-Za-z0-9_+\-]+|UTC[+\-]?\d{1,2}|GMT[+\-]?\d{1,2})", re.IGNORECASE)

_DATE_FORMATS = [
    "%B %d, %Y, %I:%M %p",
    "%B %d, %Y %I:%M %p",
    "%B %d, %Y",
    "%d/%m/%Y",
    "%Y-%m-%d",
    "%Y-%m-%d %H:%M:%S",
]

DEFAULT_NEAR_DAYS = 30

# Field names accepted in JSON objects and CSV columns (compared lower-cased).
_MAC_KEYS = ("mac", "mac_address", "macaddress", "stb_mac")
_PORTAL_KEYS = ("portal", "portal_url", "url", "server", "host")
_IP_KEYS = ("ip", "server_ip", "serverip")
_EXP_KEYS = ("expiry", "expires", "expiration", "expired", "exp_date",
             "end_date", "expire_date", "expired on", "expires_at")
_COUNTRY_KEYS = ("country", "country_name", "geo", "nation")
_TZ_KEYS = ("timezone", "time_zone", "tz", "server_timezone", "zone")
_JSON_LIST_KEYS = ("records", "data", "items", "subscriptions", "list", "accounts")


def mask_mac(mac: str) -> str:
    """Keep OUI vendor prefix visible, hide the device-unique half."""
    parts = mac.split(":")
    if len(parts) != 6:
        return "**:**:**:**:**:**"
    return ":".join(parts[:2] + ["**", "**", "**", parts[5]])


def _normalize_mac(mac: Optional[str]) -> str:
    """Lower-cased canonical MAC for duplicate detection only. Never emitted."""
    m = _MAC_RE.search(mac or "")
    return m.group(1).lower() if m else ""


def _parse_date(text: str) -> Optional[datetime]:
    cleaned = str(text).strip().rstrip(".")
    if not cleaned:
        return None
    # Epoch seconds / milliseconds (common in JSON exports).
    if cleaned.isdigit() and len(cleaned) in (10, 13):
        ts = int(cleaned)
        try:
            return datetime.fromtimestamp(ts / 1000 if len(cleaned) == 13 else ts)
        except (ValueError, OverflowError, OSError):
            return None
    try:                                              # ISO 8601, tz dropped to stay naive
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


@dataclass
class InventoryRecord:
    index: int
    portal: Optional[str]
    server_ip: Optional[str]
    mac_masked: Optional[str]
    expiry_raw: Optional[str]
    expiry_iso: Optional[str]
    expired: Optional[bool]
    expires_in_days: Optional[int]
    country: Optional[str] = None
    timezone: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _build_record(index: int, portal: Optional[str], ip: Optional[str],
                  mac_raw: Optional[str], expiry_raw: Optional[str],
                  now: datetime, country: Optional[str] = None,
                  timezone: Optional[str] = None) -> InventoryRecord:
    dt = _parse_date(expiry_raw) if expiry_raw else None
    expired = (dt < now) if dt else None
    days = int((dt - now).total_seconds() // 86400) if dt else None
    return InventoryRecord(
        index=index,
        portal=portal,
        server_ip=ip,
        mac_masked=mask_mac(mac_raw) if mac_raw else None,
        expiry_raw=expiry_raw,
        expiry_iso=dt.isoformat() if dt else None,
        expired=expired,
        expires_in_days=days,
        country=(country or None),
        timezone=(timezone or None),
    )


def _first(row: dict[str, Any], keys: tuple[str, ...]) -> Optional[str]:
    for k in keys:
        v = row.get(k)
        if v not in (None, ""):
            return str(v)
    return None


def _summarize(records: list[InventoryRecord], raw_macs: list[str], now: datetime,
               near_days: int, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Aggregate masked records. Raw MACs are used only for counts, never output."""
    portals: dict[str, int] = {}
    for r in records:
        if r.portal:
            portals[r.portal] = portals.get(r.portal, 0) + 1

    active = sum(1 for r in records if r.expired is False)
    expired = sum(1 for r in records if r.expired is True)
    unknown = sum(1 for r in records if r.expired is None)
    near = sum(1 for r in records if r.expired is False
               and r.expires_in_days is not None and 0 <= r.expires_in_days <= near_days)

    mac_counts = Counter(m for m in raw_macs if m)
    duplicate_macs = sum(1 for c in mac_counts.values() if c > 1)
    pair_counts = Counter((r.portal, m) for r, m in zip(records, raw_macs) if m)
    duplicate_records = sum(c - 1 for c in pair_counts.values() if c > 1)

    countries = sorted({r.country for r in records if r.country})
    timezones = sorted({r.timezone for r in records if r.timezone})

    out = {
        "total_records": len(records),
        "distinct_portals": len(portals),
        "portal_counts": portals,
        "single_portal": len(portals) == 1,
        "active": active,
        "expired": expired,
        "expiry_unknown": unknown,
        "near_expiry": near,
        "near_expiry_days": near_days,
        "duplicate_macs": duplicate_macs,
        "duplicate_records": duplicate_records,
        "countries": countries,
        "timezones": timezones,
        "records": [r.to_dict() for r in records],
        "note": (
            "Offline inventory only. No portal was contacted and no MAC was "
            "validated. MAC addresses are masked and nothing is stored."
        ),
    }
    if extra:
        out.update(extra)
    return out


def _parse_txt(text: str, now: datetime) -> tuple[list[InventoryRecord], list[str]]:
    """Line-oriented dumps: each field (PORTAL / IP / MAC / Expired on) on its
    own line, often with blank lines between fields. A new record starts on a
    field type the current record already has."""
    has_portal = bool(_PORTAL_RE.search(text) and "portal" in text.lower())
    rows: list[dict[str, str]] = []
    cur: dict[str, str] = {}

    def flush():
        if cur.get("mac"):
            rows.append(dict(cur))
        cur.clear()

    for line in text.splitlines():
        low = line.lower()
        portal_m = _PORTAL_RE.search(line)
        mac_m = _MAC_RE.search(line)
        exp_m = _EXP_RE.search(line)

        if has_portal and portal_m and "portal" in low and cur.get("portal"):
            flush()
        elif not has_portal and mac_m and cur.get("mac"):
            flush()

        country_m = _COUNTRY_RE.search(line) if "country" in low else None
        tz_m = _TZ_RE.search(line)

        if portal_m and "portal" in low:
            cur["portal"] = portal_m.group(1)
        if mac_m:
            cur["mac"] = mac_m.group(1)
        if exp_m:
            cur["expiry_raw"] = exp_m.group(1).strip()
        if "ip" in low and _IP_RE.search(line):
            cur["ip"] = _IP_RE.search(line).group(1)
        if country_m:
            cur["country"] = country_m.group(1).strip()
        if tz_m:
            cur["timezone"] = tz_m.group(1).strip()
    flush()

    records, raw_macs = [], []
    for i, f in enumerate(rows, 1):
        records.append(_build_record(i, f.get("portal"), f.get("ip"), f["mac"],
                                     f.get("expiry_raw"), now,
                                     f.get("country"), f.get("timezone")))
        raw_macs.append(_normalize_mac(f["mac"]))
    return records, raw_macs


def _rows_to_records(rows: list[dict[str, Any]], now: datetime
                     ) -> tuple[list[InventoryRecord], list[str], int]:
    records, raw_macs, invalid = [], [], 0
    for row in rows:
        low = {str(k).lower(): v for k, v in row.items()} if isinstance(row, dict) else {}
        mac = _first(low, _MAC_KEYS)
        if not mac or not _MAC_RE.search(mac):
            invalid += 1
            continue
        mac = _MAC_RE.search(mac).group(1)
        records.append(_build_record(
            len(records) + 1, _first(low, _PORTAL_KEYS), _first(low, _IP_KEYS),
            mac, _first(low, _EXP_KEYS), now,
            _first(low, _COUNTRY_KEYS), _first(low, _TZ_KEYS)))
        raw_macs.append(_normalize_mac(mac))
    return records, raw_macs, invalid


def _parse_json(text: str, now: datetime) -> tuple[list[InventoryRecord], list[str], int]:
    doc = _json.loads(text)
    if isinstance(doc, list):
        rows = doc
    elif isinstance(doc, dict):
        rows = next((doc[k] for k in _JSON_LIST_KEYS if isinstance(doc.get(k), list)), [doc])
    else:
        rows = []
    return _rows_to_records([r for r in rows if isinstance(r, dict)], now)


def _parse_csv(text: str, now: datetime) -> tuple[list[InventoryRecord], list[str], int]:
    reader = _csv.DictReader(io.StringIO(text))
    rows = [{(k or ""): v for k, v in row.items()} for row in reader]
    return _rows_to_records(rows, now)


# Field names that make a comma-separated first line look like a CSV header.
_CSV_HEADER_TOKENS = frozenset(_MAC_KEYS + _PORTAL_KEYS + _IP_KEYS + _EXP_KEYS)


def detect_format(text: str, filename: Optional[str] = None) -> str:
    """Pick txt / json / csv from the file name, then from the content.

    CSV is chosen only when the first non-empty line is a real header: comma-
    separated tokens that exactly match known field names, with no URL. This
    keeps a line-oriented TXT dump (whose "PORTAL : http://...,..." line holds
    a comma and the word "portal") from being mistaken for CSV and read as zero
    records, while a genuine "mac,portal,expiry" header is still detected.
    """
    if filename:
        fl = filename.lower()
        if fl.endswith(".json"):
            return "json"
        if fl.endswith(".csv"):
            return "csv"
        if fl.endswith(".txt"):
            return "txt"
    stripped = text.lstrip()
    if stripped[:1] in "{[":
        return "json"
    first = next((ln for ln in stripped.splitlines() if ln.strip()), "")
    if "," in first and "://" not in first:
        tokens = [t.strip().strip('"').lower() for t in first.split(",")]
        if len(tokens) >= 2 and any(t in _CSV_HEADER_TOKENS for t in tokens):
            return "csv"
    return "txt"


def parse_inventory(data: str, now: Optional[datetime] = None,
                    filename: Optional[str] = None,
                    near_days: int = DEFAULT_NEAR_DAYS) -> dict[str, Any]:
    """Parse a dump (auto-detected TXT/JSON/CSV) into a masked offline summary.

    A malformed file never raises: it yields an empty, safe summary with a
    generic error note. The note never echoes file content, so a raw MAC in a
    broken file cannot leak through an error message.
    """
    now = now or datetime.now()
    fmt = detect_format(data, filename)
    try:
        if fmt == "json":
            records, raw_macs, invalid = _parse_json(data, now)
        elif fmt == "csv":
            records, raw_macs, invalid = _parse_csv(data, now)
        else:
            records, raw_macs = _parse_txt(data, now)
            invalid = 0
    except Exception:                       # noqa: BLE001 - never surface raw content
        return _summarize([], [], now, near_days,
                          {"format": fmt, "invalid_rows": 0,
                           "error": f"The file could not be read as {fmt.upper()}."})
    return _summarize(records, raw_macs, now, near_days,
                      {"format": fmt, "invalid_rows": invalid})


def parse_inventory_text(text: str, now: Optional[datetime] = None,
                         near_days: int = DEFAULT_NEAR_DAYS) -> dict[str, Any]:
    """Parse a line-oriented (TXT) dump. Kept for callers that know the format."""
    now = now or datetime.now()
    records, raw_macs = _parse_txt(text, now)
    return _summarize(records, raw_macs, now, near_days, {"format": "txt", "invalid_rows": 0})


def parse_inventory_file(path: str | Path, now: Optional[datetime] = None,
                         near_days: int = DEFAULT_NEAR_DAYS) -> dict[str, Any]:
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    return parse_inventory(text, now=now, filename=p.name, near_days=near_days)
