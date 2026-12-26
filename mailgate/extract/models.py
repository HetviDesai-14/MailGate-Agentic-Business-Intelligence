"""Extraction results. Every cell is kept as raw text; typing happens later, in validation."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any


@dataclass
class ExtractedTable:
    source: str  # "attachment" | "body"
    fmt: str  # xlsx | csv | json | xml | pdf | body_table | html_table
    headers: list[str]
    rows: list[list[str]]
    filename: str | None = None
    attachment_sha256: str | None = None
    sheet: str | None = None
    table_index: int = 0
    header_row: int = 0  # row index of the header inside the source (csv/xlsx)
    notes: list[str] = field(default_factory=list)

    @property
    def source_ref(self) -> str:
        parts = [self.filename or "body"]
        if self.sheet:
            parts.append(self.sheet)
        parts.append(f"table{self.table_index}")
        return "/".join(parts)


@dataclass
class ScanText:
    """Text a guard must scan (e.g. raw XML incl. comments, PDF text, HTML, body)."""
    where: str
    text: str


@dataclass
class MessageExtraction:
    tables: list[ExtractedTable] = field(default_factory=list)
    texts: list[ScanText] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (filename, reason)
    body_text: str = ""  # candidate for free-text (LLM) extraction when no table was found


def cell_to_text(v: Any) -> str:
    """Render a native cell value as text without losing precision."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == time(0) else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v)
