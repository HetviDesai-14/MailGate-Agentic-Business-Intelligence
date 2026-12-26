"""CSV, Excel, JSON and XML extraction."""
from __future__ import annotations

import csv
import io
import json
from typing import Any

from defusedxml import ElementTree as SafeET

from .models import ExtractedTable, cell_to_text

CANDIDATE_DELIMITERS = ",;\t|"


# ------------------------------------------------------------------ helpers


def _looks_numeric(s: str) -> bool:
    t = s.strip().replace(",", "").replace("$", "").replace("USD", "").strip()
    try:
        float(t)
        return True
    except ValueError:
        return False


def detect_header_row(grid: list[list[str]], max_scan: int = 10) -> int:
    """Index of the first row that looks like a header: wide enough, all text, followed by data."""
    width = max((len([c for c in r if c.strip()]) for r in grid), default=0)
    if width == 0:
        return 0
    for i, row in enumerate(grid[:max_scan]):
        filled = [c for c in row if c.strip()]
        if len(filled) >= max(2, int(0.6 * width)) and not any(_looks_numeric(c) for c in filled):
            if i + 1 < len(grid):
                return i
    return 0


def grid_to_table(grid: list[list[str]], **kw: Any) -> ExtractedTable | None:
    grid = [r for r in grid]
    if not grid:
        return None
    h = detect_header_row(grid)
    headers = [c.strip() for c in grid[h]]
    while headers and not headers[-1]:
        headers.pop()
    if len(headers) < 2:
        return None
    rows = []
    for r in grid[h + 1:]:
        r = (list(r) + [""] * len(headers))[: len(headers)]
        if any(c.strip() for c in r):
            rows.append(r)
    if not rows:
        return None
    return ExtractedTable(headers=headers, rows=rows, header_row=h, **kw)


def decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


# ------------------------------------------------------------------ CSV


def extract_csv(data: bytes, filename: str, sha256: str | None = None) -> tuple[list[ExtractedTable], str]:
    text = decode_text(data)
    sample = "\n".join(text.splitlines()[:20])
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=CANDIDATE_DELIMITERS).delimiter
    except csv.Error:
        delimiter = max(CANDIDATE_DELIMITERS, key=sample.count)
    grid = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    table = grid_to_table(grid, source="attachment", fmt="csv", filename=filename, attachment_sha256=sha256,
                          notes=[f"delimiter={delimiter!r}"])
    return ([table] if table else []), text


# ------------------------------------------------------------------ Excel


def extract_xlsx(data: bytes, filename: str, sha256: str | None = None) -> tuple[list[ExtractedTable], str]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)  # data_only: cached values, no formulas
    tables, texts = [], []
    for idx, ws in enumerate(wb.worksheets):
        grid = [[cell_to_text(v) for v in row] for row in ws.iter_rows(values_only=True)]
        texts.append("\n".join(" ".join(c for c in r if c) for r in grid))
        t = grid_to_table(grid, source="attachment", fmt="xlsx", filename=filename, attachment_sha256=sha256,
                          sheet=ws.title, table_index=idx)
        if t:
            tables.append(t)
    wb.close()
    return tables, "\n".join(texts)


# ------------------------------------------------------------------ JSON


def _find_records(node: Any, depth: int = 0) -> list[dict] | None:
    if isinstance(node, list) and node and all(isinstance(x, dict) for x in node):
        return node
    if depth < 4 and isinstance(node, dict):
        for value in node.values():
            found = _find_records(value, depth + 1)
            if found:
                return found
    return None


def extract_json(data: bytes, filename: str, sha256: str | None = None) -> tuple[list[ExtractedTable], str]:
    text = decode_text(data)
    records = _find_records(json.loads(text))
    if not records:
        return [], text
    headers: list[str] = []
    for rec in records:
        for k in rec:
            if k not in headers:
                headers.append(k)
    rows = []
    for rec in records:
        row = []
        for h in headers:
            v = rec.get(h)
            row.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else cell_to_text(v))
        rows.append(row)
    return [ExtractedTable(source="attachment", fmt="json", headers=headers, rows=rows, filename=filename,
                           attachment_sha256=sha256)], text


# ------------------------------------------------------------------ XML


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def extract_xml(data: bytes, filename: str, sha256: str | None = None) -> tuple[list[ExtractedTable], str]:
    text = decode_text(data)
    root = SafeET.fromstring(data)
    # Records = the most frequent child tag under any single parent.
    best: tuple[int, list] = (0, [])
    for parent in root.iter():
        children = list(parent)
        if not children:
            continue
        tags: dict[str, list] = {}
        for c in children:
            tags.setdefault(_local(c.tag), []).append(c)
        tag, items = max(tags.items(), key=lambda kv: len(kv[1]))
        if len(items) > best[0]:
            best = (len(items), items)
    records = best[1]
    if not records:
        return [], text
    headers: list[str] = []
    rows_dicts = []
    for rec in records:
        d = {_local(k): v for k, v in rec.attrib.items()}
        for child in rec:
            if len(child) == 0:
                d[_local(child.tag)] = (child.text or "")
        rows_dicts.append(d)
        for k in d:
            if k not in headers:
                headers.append(k)
    rows = [[d.get(h, "") for h in headers] for d in rows_dicts]
    return [ExtractedTable(source="attachment", fmt="xml", headers=headers, rows=rows, filename=filename,
                           attachment_sha256=sha256)], text
