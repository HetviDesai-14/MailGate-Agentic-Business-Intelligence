"""Tables written inline in an email body: pipe tables, tab-separated blocks and HTML <table>s."""
from __future__ import annotations

import re
from html.parser import HTMLParser

from .models import ExtractedTable

_PIPE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")


def _blocks(lines: list[str], predicate) -> list[list[str]]:  # noqa: ANN001
    blocks, cur = [], []
    for ln in lines:
        if predicate(ln):
            cur.append(ln)
        elif cur:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return blocks


def _pipe_tables(lines: list[str]) -> list[list[list[str]]]:
    grids = []
    for block in _blocks(lines, lambda ln: ln.strip().startswith("|") and ln.count("|") >= 3):
        grid = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in block if not _PIPE_SEP.match(ln)]
        if len(grid) >= 2:
            grids.append(grid)
    return grids


def _tsv_tables(lines: list[str]) -> list[list[list[str]]]:
    grids = []
    for block in _blocks(lines, lambda ln: ln.count("\t") >= 1):
        grid = [ln.split("\t") for ln in block]
        widths = {len(r) for r in grid}
        if len(grid) >= 2 and len(widths) == 1 and widths.pop() >= 2:
            grids.append(grid)
    return grids


class _HtmlTables(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001, ANN201
        if tag == "table":
            self._depth += 1
            self.tables.append([])
        elif tag == "tr" and self._depth:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):  # noqa: ANN001, ANN201
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self.tables and any(self._row):
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._depth:
            self._depth -= 1

    def handle_data(self, data):  # noqa: ANN001, ANN201
        if self._cell is not None:
            self._cell.append(data)


def extract_body(text: str, html: str | None = None) -> list[ExtractedTable]:
    lines = text.splitlines()
    grids = [("body_table", g) for g in _pipe_tables(lines) + _tsv_tables(lines)]
    if not grids and html:
        parser = _HtmlTables()
        parser.feed(html)
        grids = [("html_table", g) for g in parser.tables if len(g) >= 2]
    tables = []
    for i, (fmt, grid) in enumerate(grids):
        headers = [h.strip() for h in grid[0]]
        rows = [(r + [""] * len(headers))[: len(headers)] for r in grid[1:]]
        tables.append(ExtractedTable(source="body", fmt=fmt, headers=headers, rows=rows, table_index=i))
    return tables
