"""Deterministic file writers for synthetic attachments (same input -> same bytes)."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date, datetime
from typing import Any
from xml.sax.saxutils import escape, quoteattr

FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return str(v)


def to_csv(headers: list[str], rows: list[list[Any]], *, delimiter: str = ",", preamble: list[str] | None = None,
           bom: bool = False) -> bytes:
    buf = io.StringIO()
    for line in preamble or []:
        buf.write(line + "\r\n")
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\r\n")
    w.writerow(headers)
    for r in rows:
        w.writerow([_cell_text(v) for v in r])
    return (b"\xef\xbb\xbf" if bom else b"") + buf.getvalue().encode("utf-8")


def normalize_zip(data: bytes) -> bytes:
    """Rewrite a zip (xlsx) with fixed timestamps and sorted entries so bytes are reproducible."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        names = src.namelist()
        # [Content_Types].xml first, as Excel writes it
        names.sort(key=lambda n: (n != "[Content_Types].xml", n))
        for name in names:
            info = zipfile.ZipInfo(name, FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            content = src.read(name)
            if name == "docProps/core.xml":  # openpyxl stamps "now" into created/modified at save time
                content = re.sub(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:)",
                                 rb"\g<1>2026-01-01T00:00:00Z\g<2>", content)
            dst.writestr(info, content)
    return out.getvalue()


def to_xlsx(headers: list[str], rows: list[list[Any]], *, sheet: str = "Data", title_rows: list[str] | None = None,
            extra_sheet_first: str | None = None) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    if extra_sheet_first:
        ws.title = extra_sheet_first
        ws["A1"] = "Summary"
        ws["A2"] = "See the data sheet for line items."
        ws = wb.create_sheet(sheet)
    else:
        ws.title = sheet
    for t in title_rows or []:
        ws.append([t])
    ws.append(headers)
    for r in rows:
        ws.append([v if v is not None else None for v in r])
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, datetime):
                cell.number_format = "yyyy-mm-dd"
            elif isinstance(cell.value, date):
                cell.number_format = "yyyy-mm-dd"
    fixed = datetime(2026, 1, 1)
    wb.properties.created = fixed
    wb.properties.modified = fixed
    wb.properties.creator = "MailGate synthetic"
    wb.properties.lastModifiedBy = "MailGate synthetic"
    buf = io.BytesIO()
    wb.save(buf)
    return normalize_zip(buf.getvalue())


def to_json(headers: list[str], rows: list[list[Any]], *, shape: str = "list", meta: dict | None = None) -> bytes:
    records = [{h: (None if v is None else _cell_text(v) if not isinstance(v, (int, float)) else v)
                for h, v in zip(headers, r)} for r in rows]
    if shape == "records":
        doc: Any = {"records": records}
    elif shape == "nested":
        doc = {"report": {**(meta or {}), "data": records}}
    else:
        doc = records
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def xml_tag(header: str) -> str:
    tag = re.sub(r"[^A-Za-z0-9_]", "", header.title().replace(" ", ""))
    return tag if tag and tag[0].isalpha() else "F" + tag


def to_xml(tags: list[str], rows: list[list[Any]], *, root: str, record: str, attributes: bool = False,
           comment: str | None = None) -> bytes:
    """`tags` must already be valid element names (see xml_tag); they are written verbatim."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', f"<{root}>"]
    if comment:
        lines.append(f"  <!--{comment}-->")
    for r in rows:
        if attributes:
            attrs = " ".join(f"{t}={quoteattr(_cell_text(v))}" for t, v in zip(tags, r))
            lines.append(f"  <{record} {attrs}/>")
        else:
            lines.append(f"  <{record}>")
            lines += [f"    <{t}>{escape(_cell_text(v))}</{t}>" for t, v in zip(tags, r)]
            lines.append(f"  </{record}>")
    lines.append(f"</{root}>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def to_pdf(headers: list[str], rows: list[list[Any]], *, title: str, note: str | None = None) -> bytes:
    from reportlab import rl_config
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    rl_config.invariant = 1  # no timestamps / random IDs -> reproducible bytes
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), title=title, author="MailGate synthetic",
                            creator="MailGate synthetic", invariant=1)
    styles = getSampleStyleSheet()
    story = [Paragraph(escape(title), styles["Title"]), Spacer(1, 8)]
    if note:
        story += [Paragraph(escape(note), styles["Normal"]), Spacer(1, 8)]
    data = [headers] + [[_cell_text(v) for v in r] for r in rows]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 7),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
    ]))
    story.append(table)
    doc.build(story)
    return buf.getvalue()


def to_text_table(headers: list[str], rows: list[list[Any]], *, style: str = "pipe") -> str:
    cells = [headers] + [[_cell_text(v) for v in r] for r in rows]
    if style == "tsv":
        return "\n".join("\t".join(r) for r in cells)
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    fmt = lambda r: "| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |"  # noqa: E731
    sep = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    return "\n".join([fmt(cells[0]), sep] + [fmt(r) for r in cells[1:]])
