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


def to_json(results: list[dict[str, Any]], comparison: dict[str, Any] | None = None) -> str:
    out: dict[str, Any] = {"sources": sanitize(results)}
    if comparison is not None:
        out["comparison"] = sanitize(comparison)
    return json.dumps(out, indent=2, ensure_ascii=False)


def to_csv(results: list[dict[str, Any]]) -> str:
    results = sanitize(results)
    buf = io.StringIO()
    fields = ["rank", "label", "status", "score", "channels_total",
              "channels_tested", "channels_ok", "avg_startup_s",
              "avg_bitrate_kbps", "avg_resolution_p", "avg_connect_s",
              "avg_rebuffer_pct", "avg_interruptions", "avg_playback_errors",
              "reachable_ratio", "play_success_ratio",
              "avg_ttfb_s", "avg_decode_delay_s", "avg_longest_stall_s",
              "avg_recoveries", "trust", "legacy_score"]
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


def to_pdf(results: list[dict[str, Any]], comparison: dict[str, Any] | None = None) -> bytes:
    results = sanitize(results)
    comparison = sanitize(comparison) if comparison is not None else None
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

    header = ["#", "Source", "Status", "Score", "Tested", "Startup s", "TTFB s",
              "Bitrate kbps", "Res p", "Stalled %", "Worst stall s"]
    data = [header]
    for i, r in enumerate(results, 1):
        m = r.get("metrics", {})
        data.append([
            str(i), r.get("label", "")[:24], r.get("status", ""),
            "—" if r.get("score") is None else f'{r.get("score")}',
            f'{r.get("channels_ok",0)}/{r.get("channels_tested",0)}',
            _fmt(m.get("avg_startup_s")), _fmt(m.get("avg_ttfb_s")),
            _fmt(m.get("avg_bitrate_kbps")), _fmt(m.get("avg_resolution_p")),
            _fmt(m.get("avg_rebuffer_pct")), _fmt(m.get("avg_longest_stall_s")),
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
    _comparison_section(story, comparison, styles)
    doc.build(story)
    return buf.getvalue()


def _comparison_section(story: list, comparison: dict[str, Any] | None, styles) -> None:
    """A table of the channels several sources share and which serves each best."""
    channels = (comparison or {}).get("channels") or []
    if not channels:
        return
    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph("Same channel across sources — who serves it best", styles["Heading2"]))
    rows = [["Channel", "Best source", "Best score", "Spread"]]
    for c in channels[:40]:
        best = c.get("best") or {}
        rows.append([str(c.get("display", ""))[:34], str(best.get("label", "—"))[:22],
                     _fmt(best.get("score")), _fmt(c.get("spread"))])
    t = Table(rows, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cccccc")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
        ("ALIGN", (2, 1), (-1, -1), "CENTER"),
    ]))
    story.append(t)


def _fmt(v) -> str:
    return UNKNOWN if v is None else str(v)
