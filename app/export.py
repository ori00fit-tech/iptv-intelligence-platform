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
              "avg_bitrate_kbps", "avg_resolution_p", "avg_playback_errors",
              "reachable_ratio"]
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for i, r in enumerate(results, 1):
        m = r.get("metrics", {})
        w.writerow({
            "rank": i, "label": _csv_safe(r.get("label")), "status": r.get("status"),
            "score": r.get("score"), "channels_total": r.get("channels_total"),
            "channels_tested": r.get("channels_tested"),
            "channels_ok": r.get("channels_ok"),
            "avg_startup_s": m.get("avg_startup_s"),
            "avg_bitrate_kbps": m.get("avg_bitrate_kbps"),
            "avg_resolution_p": m.get("avg_resolution_p"),
            "avg_playback_errors": m.get("avg_playback_errors"),
            "reachable_ratio": m.get("reachable_ratio"),
        })
    return buf.getvalue()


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
              "Bitrate kbps", "Res p", "Errors"]
    data = [header]
    for i, r in enumerate(results, 1):
        m = r.get("metrics", {})
        data.append([
            str(i), r.get("label", "")[:28], r.get("status", ""),
            "—" if r.get("score") is None else f'{r.get("score")}',
            f'{r.get("channels_ok",0)}/{r.get("channels_tested",0)}',
            _fmt(m.get("avg_startup_s")), _fmt(m.get("avg_bitrate_kbps")),
            _fmt(m.get("avg_resolution_p")), _fmt(m.get("avg_playback_errors")),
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
    return "—" if v is None else str(v)
