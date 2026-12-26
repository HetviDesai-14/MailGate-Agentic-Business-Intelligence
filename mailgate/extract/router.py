"""Route each attachment / the body to the right extractor. Never raises on bad input."""
from __future__ import annotations

from collections.abc import Callable

from mailgate.ingest.models import MailItem, RawAttachment

from .body import extract_body
from .models import ExtractedTable, MessageExtraction, ScanText
from .pdf import extract_pdf
from .tabular import extract_csv, extract_json, extract_xlsx, extract_xml

Extractor = Callable[[bytes, str, str | None], tuple[list[ExtractedTable], str]]

BY_EXTENSION: dict[str, Extractor] = {
    "csv": extract_csv, "txt": extract_csv, "tsv": extract_csv,
    "xlsx": extract_xlsx, "xlsm": extract_xlsx,
    "json": extract_json,
    "xml": extract_xml,
    "pdf": extract_pdf,
}
BY_CONTENT_TYPE: dict[str, Extractor] = {
    "text/csv": extract_csv,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": extract_xlsx,
    "application/json": extract_json,
    "application/xml": extract_xml, "text/xml": extract_xml,
    "application/pdf": extract_pdf,
}


def extractor_for(att: RawAttachment) -> Extractor | None:
    return BY_EXTENSION.get(att.extension) or BY_CONTENT_TYPE.get(att.content_type)


def extract_message(item: MailItem, attachments: list[RawAttachment] | None = None) -> MessageExtraction:
    """Extract tables from the given attachments (default: all) and from the body.

    Pass only the non-duplicate attachments from ingestion to avoid re-extracting forwarded copies.
    """
    out = MessageExtraction(body_text=item.body_text)
    out.texts.append(ScanText("body", item.body_text))
    if item.body_html:
        out.texts.append(ScanText("body_html", item.body_html))
    for att in item.attachments if attachments is None else attachments:
        fn = extractor_for(att)
        if fn is None:
            out.skipped.append((att.filename, f"unsupported type {att.content_type}"))
            continue
        try:
            tables, text = fn(att.data, att.filename, att.sha256)
        except Exception as e:  # noqa: BLE001 - malformed files must not crash the pipeline
            out.skipped.append((att.filename, f"{type(e).__name__}: {str(e)[:200]}"))
            continue
        out.tables.extend(tables)
        out.texts.append(ScanText(f"attachment:{att.filename}", text))
        if not tables:
            out.skipped.append((att.filename, "no table found"))
    out.tables.extend(extract_body(item.body_text, item.body_html))
    return out
