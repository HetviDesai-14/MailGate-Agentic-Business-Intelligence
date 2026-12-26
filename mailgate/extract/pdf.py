"""PDF table extraction (text-based PDFs). Scanned PDFs need OCR, which is post-MVP."""
from __future__ import annotations

import io

from .models import ExtractedTable


def _is_header(row: list[str]) -> bool:
    return all(c and not any(ch.isdigit() for ch in c) for c in row)


def extract_pdf(data: bytes, filename: str, sha256: str | None = None) -> tuple[list[ExtractedTable], str]:
    import pdfplumber

    tables: list[ExtractedTable] = []
    last_page_of_table: int | None = None
    page_texts = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page_no, page in enumerate(pdf.pages):
            page_texts.append(page.extract_text() or "")
            for i, raw in enumerate(page.extract_tables()):
                grid = [[(c or "").strip() for c in row] for row in raw if row and any(c for c in row)]
                if not grid or len(grid[0]) < 2:
                    continue
                continues = (i == 0 and tables and last_page_of_table == page_no - 1
                             and len(grid[0]) == len(tables[-1].headers))
                if continues:
                    body = grid[1:] if grid[0] == tables[-1].headers else grid
                    tables[-1].rows.extend(body)
                    last_page_of_table = page_no
                    continue
                if len(grid) < 2 or not _is_header(grid[0]):
                    continue
                tables.append(ExtractedTable(source="attachment", fmt="pdf", headers=grid[0], rows=grid[1:],
                                             filename=filename, attachment_sha256=sha256,
                                             table_index=len(tables)))
                last_page_of_table = page_no
    return tables, "\n".join(page_texts)
