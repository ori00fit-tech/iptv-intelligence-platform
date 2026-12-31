"""Export results to CSV, JSON and PDF. Input is redacted here as well as
upstream, so credentials in URLs and MAC addresses never reach a report."""
from __future__ import annotations

import csv
import io
import json
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                TableStyle)

from .redact import sanitize


UNKNOWN = "UNKNOWN"


def _trust(r: dict[str, Any]) -> str:
    if r.get("legacy"):
        return "LEGACY_UNTRUSTED"
    return "NONE" if r.get("status") == "NOT_TESTED" else "TRUSTED"


def _csv_safe(value: Any) -> Any:
    """Stop spreadsheets from running a text cell as a formula."""
    if isinstance(value, str) and value.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def to_json(results: list[dict[str, Any]]) -> str:
    results = sanitize(results)
    return json.dumps({"sources": results}, indent=2, ensure_ascii=False)


def to_csv(results: list[dict[str, Any]]) -> str:
    results = sanitize(results)
    buf = io.StringIO()
    fields = ["rank", "label", "status", "score", "channels_total",
              "channels_tested", "channels_ok", "avg_startup_s",
              "avg_bitrate_kbps", "avg_resolution_p", "avg_connect_s",
              "avg_rebuffer_pct", "avg_interruptions", "avg_playback_errors",
              "reachable_ratio", "play_success_ratio", "trust", "legacy_score"]
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for i, r in enumerate(results, 1):
        m = r.get("metrics", {})
        w.writerow({
            "rank": i, "label": _csv_safe(r.get("label")), "status": r.get("status"),
            "score": r.get("score"), "channels_total": r.get("channels_total"),
            "channels_tested": r.get("channels_tested"),
            "channels_ok": r.get("channels_ok"),
            **{k: UNKNOWN if m.get(k) is None else m[k] for k in fields[7:-2]},
            "trust": _trust(r), "legacy_score": (r.get("legacy") or {}).get("score"),
        })
    return buf.getvalue()


def to_m3u(channels: list[dict[str, Any]]) -> str:
    """A playlist for a player. The one output that is NOT redacted: callers
    must have the user's confirmation."""
    def clean(text: Any) -> str:          # one line, and no quote inside an attribute
        return " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    lines = ["#EXTM3U"]
    for c in channels:
        url = c["url"] or ""
        if not url.lower().startswith(("http://", "https://")) or any(
                not ch.isprintable() or ch.isspace() for ch in url):
            continue
        title = clean(c["category"]).replace('"', "'")
        lines += [f'#EXTINF:-1 group-title="{title}",{clean(c["name"])}', url]
    return "\n".join(lines) + "\n"


def to_pdf(results: list[dict[str, Any]]) -> bytes:
    results = sanitize(results)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title="IPTV Intelligence Report",
                            leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=18 * mm, bottomMargin=18 * mm)
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("Small", parent=styles["Normal"], fontSize=8,
                              textColor=colors.HexColor("#555555")))
    story = []
    story.append(Paragraph("IPTV Intelligence — Benchmark Report", styles["Title"]))
    story.append(Paragraph(
        "Local media-QA results for authorized sources. "
        "No credentials, MAC addresses or portal secrets are included.",
        styles["Small"]))
    story.append(Spacer(1, 8 * mm))

    header = ["#", "Source", "Status", "Score", "Tested", "Startup s",
              "Bitrate kbps", "Res p", "Stalled %"]
    data = [header]
    for i, r in enumerate(results, 1):
        m = r.get("metrics", {})
        data.append([
            str(i), r.get("label", "")[:28], r.get("status", ""),
            "—" if r.get("score") is None else f'{r.get("score")}',
            f'{r.get("channels_ok",0)}/{r.get("channels_tested",0)}',
            _fmt(m.get("avg_startup_s")), _fmt(m.get("avg_bitrate_kbps")),
            _fmt(m.get("avg_resolution_p")), _fmt(m.get("avg_rebuffer_pct")),
        ])
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cccccc")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, colors.HexColor("#f3f4f6")]),
        ("ALIGN", (2, 1), (-1, -1), "CENTER"),
    ]))
    story.append(table)
    doc.build(story)
    return buf.getvalue()


def _fmt(v) -> str:
    return UNKNOWN if v is None else str(v)
