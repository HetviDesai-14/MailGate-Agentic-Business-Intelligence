"""Structural clean-up of extracted tables. Values are never re-interpreted here (that is validation's
job); every change is recorded so lineage can show exactly what happened to the source."""
from __future__ import annotations

from dataclasses import dataclass, field

from mailgate.extract.models import ExtractedTable
from mailgate.guard import sanitize_text


@dataclass
class CleanTable:
    table: ExtractedTable
    headers: list[str]  # cleaned, unique
    original_headers: list[str]
    rows: list[list[str]]
    source_row_numbers: list[int]  # index of each kept row in table.rows (for lineage)
    transforms: list[str] = field(default_factory=list)


def normalize_header(h: str) -> str:
    return " ".join(sanitize_text(h).replace("\n", " ").split())


def clean_table(t: ExtractedTable) -> CleanTable:
    transforms: list[str] = []
    headers = [normalize_header(h) for h in t.headers]
    if headers != t.headers:
        transforms.append("normalised header whitespace/characters")
    for i, h in enumerate(headers):
        if not h:
            headers[i] = f"Column{i + 1}"
            transforms.append(f"named empty header Column{i + 1}")
    seen: dict[str, int] = {}
    for i, h in enumerate(headers):
        key = h.lower()
        if key in seen:
            seen[key] += 1
            headers[i] = f"{h}_{seen[key]}"
            transforms.append(f"renamed duplicate header {h!r} -> {headers[i]!r}")
        else:
            seen[key] = 1

    rows, numbers, sanitized, trimmed = [], [], 0, 0
    for n, raw in enumerate(t.rows):
        row = (list(raw) + [""] * len(headers))[: len(headers)]
        clean = []
        for c in row:
            s = sanitize_text(c)
            sanitized += s != c
            collapsed = " ".join(s.split())
            trimmed += collapsed != s
            clean.append(collapsed)
        if any(clean):
            rows.append(clean)
            numbers.append(n)
    if sanitized:
        transforms.append(f"removed invisible/control characters in {sanitized} cells")
    if trimmed:
        transforms.append(f"trimmed/collapsed whitespace in {trimmed} cells")
    if len(rows) < len(t.rows):
        transforms.append(f"dropped {len(t.rows) - len(rows)} empty rows")

    keep = [i for i in range(len(headers)) if headers[i] != f"Column{i + 1}" or any(r[i] for r in rows)]
    if len(keep) < len(headers):
        transforms.append(f"dropped {len(headers) - len(keep)} empty unnamed columns")
        headers = [headers[i] for i in keep]
        rows = [[r[i] for i in keep] for r in rows]
    return CleanTable(t, headers, list(t.headers), rows, numbers, transforms)
