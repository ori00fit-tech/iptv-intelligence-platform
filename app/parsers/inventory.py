"""Offline inventory parser for portal/MAC subscription dumps.

IMPORTANT — SCOPE AND SAFETY
----------------------------
This module does TEXT PARSING ONLY. It never opens a socket, resolves a
host, authenticates, or activates anything. It exists so you can take a
subscription list you already possess and produce a *masked, offline*
inventory: how many records, duplicate portals, and expiry status by date.

It deliberately provides NO function to connect to a portal or validate a
MAC. Building a reachability/authentication checker on top of this list is
out of scope for IPTV Intelligence by design.
"""
from __future__ import annotations

import re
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

_DATE_FORMATS = [
    "%B %d, %Y, %I:%M %p",
    "%B %d, %Y %I:%M %p",
    "%B %d, %Y",
    "%d/%m/%Y",
    "%Y-%m-%d",
]


def mask_mac(mac: str) -> str:
    """Keep OUI vendor prefix visible, hide the device-unique half."""
    parts = mac.split(":")
    if len(parts) != 6:
        return "**:**:**:**:**:**"
    return ":".join(parts[:2] + ["**", "**", "**", parts[5]])


def _parse_date(text: str) -> Optional[datetime]:
    cleaned = text.strip().rstrip(".")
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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_inventory_text(text: str, now: Optional[datetime] = None) -> dict[str, Any]:
    """Parse a portal/MAC dump into a masked, offline inventory summary.

    The dumps seen in the wild put each field (PORTAL / IP / MAC / Expired on)
    on its own line, often with blank lines *between* fields. So we accumulate
    fields into the current record and start a new record whenever we meet a
    field type that the current record already has (a new PORTAL, or a new MAC
    if there are no portal lines at all).
    """
    now = now or datetime.now()
    has_portal = bool(_PORTAL_RE.search(text) and "portal" in text.lower())

    records: list[InventoryRecord] = []
    cur: dict[str, Any] = {}

    def flush():
        if not cur.get("mac"):
            cur.clear()
            return
        dt = _parse_date(cur["expiry_raw"]) if cur.get("expiry_raw") else None
        records.append(InventoryRecord(
            index=len(records) + 1,
            portal=cur.get("portal"),
            server_ip=cur.get("ip"),
            mac_masked=mask_mac(cur["mac"]),
            expiry_raw=cur.get("expiry_raw"),
            expiry_iso=dt.isoformat() if dt else None,
            expired=(dt < now) if dt else None,
        ))
        cur.clear()

    for line in text.splitlines():
        low = line.lower()
        portal_m = _PORTAL_RE.search(line)
        mac_m = _MAC_RE.search(line)
        exp_m = _EXP_RE.search(line)

        # Record boundary detection.
        if has_portal and portal_m and "portal" in low and cur.get("portal"):
            flush()
        elif not has_portal and mac_m and cur.get("mac"):
            flush()

        if portal_m and "portal" in low:
            cur["portal"] = portal_m.group(1)
        if mac_m:
            cur["mac"] = mac_m.group(1)
        if exp_m:
            cur["expiry_raw"] = exp_m.group(1).strip()
        # IP: only on an explicit IP line, avoid grabbing the portal's digits.
        if "ip" in low and _IP_RE.search(line):
            cur["ip"] = _IP_RE.search(line).group(1)
    flush()

    portals: dict[str, int] = {}
    for r in records:
        if r.portal:
            portals[r.portal] = portals.get(r.portal, 0) + 1

    active = sum(1 for r in records if r.expired is False)
    expired = sum(1 for r in records if r.expired is True)
    unknown = sum(1 for r in records if r.expired is None)

    return {
        "total_records": len(records),
        "distinct_portals": len(portals),
        "portal_counts": portals,
        "single_portal": len(portals) == 1,
        "active": active,
        "expired": expired,
        "expiry_unknown": unknown,
        "records": [r.to_dict() for r in records],
        "note": (
            "Offline inventory only. No portal was contacted and no MAC was "
            "validated. MAC addresses are masked."
        ),
    }


def parse_inventory_file(path: str | Path, now: Optional[datetime] = None) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return parse_inventory_text(text, now=now)
