"""Free-text extraction: records written as sentences in an email body (or in a PDF without a table).

The only place an LLM reads email text to pull values out, so it is boxed in on every side:

1. A cheap deterministic gate decides whether the text looks like records at all (several lines that
   each carry several values). Most emails never reach the model.
2. The model chooses the target table from the real table names (or "none").
3. The model copies values for that table's columns. It may only copy text: every value it returns
   must appear word for word in the source text (letter case aside; the source's own spelling is
   kept), or it is thrown away. A thrown-away value becomes
   an empty cell, which validation reports as missing; nothing is ever filled in by the model.
4. The result is an ordinary ExtractedTable (headers = target column names, cells = the copied text),
   so it goes through the same planner, staging, validation and human review as an attachment.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, create_model

from mailgate.llm.factory import StructuredLLM
from mailgate.schema.reflect import TargetTable

from .models import ExtractedTable

_VALUE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?|\b[A-HJ-NPR-Z0-9]{17}\b")
MAX_ROWS = 50


def looks_like_records(text: str, min_lines: int = 2, min_values: int = 3) -> bool:
    """At least `min_lines` lines that each hold `min_values` number-, amount- or code-like tokens."""
    return sum(1 for line in text.splitlines() if len(_VALUE.findall(line)) >= min_values) >= min_lines


def _squash(s: str) -> str:
    return " ".join(s.split())


def find_whole(haystack_folded: str, value: str) -> int:
    """Position of `value` in the (casefolded) text as a whole value, or -1. "0" is not found inside
    "2026" or "$0.00", and "101" not inside "101125": a substring is not proof that a value was written."""
    pattern = r"(?<![0-9a-z])(?<![0-9][.,])" + re.escape(value.casefold()) + r"(?![0-9a-z])(?![.,][0-9])"
    m = re.search(pattern, haystack_folded)
    return m.start() if m else -1


@dataclass
class FreeTextResult:
    table: ExtractedTable | None
    reason: str
    dropped: list[str] = field(default_factory=list)  # values the model returned that are not in the text


class FreeTextExtractor:
    def __init__(self, targets: dict[str, TargetTable], classifier: StructuredLLM, extractor: StructuredLLM) -> None:
        self.targets = targets
        self.classifier = classifier
        self.extractor = extractor

    def extract(self, text: str, *, source: str = "body", filename: str | None = None,
                attachment_sha256: str | None = None, thread_id: str | None = None) -> FreeTextResult:
        if not text.strip() or not looks_like_records(text):
            return FreeTextResult(None, "no record-like lines")
        table_name = self._ask_table(text, thread_id)
        if table_name is None:
            return FreeTextResult(None, "model gave no usable answer")
        if table_name == "none":
            return FreeTextResult(None, "model: the text holds no records for any target table")
        target = self.targets[table_name]
        rows = self._ask_rows(text, target, thread_id)
        if rows is None:
            return FreeTextResult(None, "model gave no usable rows")

        haystack = _squash(text)
        folded = haystack.casefold()
        lines = [_squash(x).casefold() for x in text.splitlines()]
        headers = [c.name for c in target.data_columns]
        kept, dropped, line_of = [], [], []
        for r in rows[:MAX_ROWS]:
            cells = []
            for h in headers:
                v = getattr(r, h, None)
                v = _squash(v) if isinstance(v, str) else ""
                if v:
                    at = find_whole(folded, v)
                    if at < 0 or len(v.casefold()) != len(v):
                        dropped.append(f"{h}={v!r}")
                        v = ""
                    else:
                        v = haystack[at:at + len(v)]  # the source's own spelling, e.g. "cash", not "Cash"
                cells.append(v)
            if not any(cells):
                continue
            kept.append(cells)
            found = [i for i, line in enumerate(lines) if any(c and c.casefold() in line for c in cells)]
            line_of.append(found[0] if found else -1)
        if not kept:
            return FreeTextResult(None, "no values found in the text", dropped)
        notes = ["free text: values copied by the model and checked to appear verbatim in the source",
                 "source lines: " + ", ".join(str(n + 1) for n in line_of)]
        if dropped:
            notes.append(f"dropped {len(dropped)} value(s) not found in the source text")
        table = ExtractedTable(source=source, fmt="prose", headers=headers, rows=kept, filename=filename,
                               attachment_sha256=attachment_sha256, sheet="prose", notes=notes)
        return FreeTextResult(table, f"{len(kept)} row(s) for {table_name}", dropped)

    # ------------------------------------------------------------ model questions

    def _describe(self, t: TargetTable) -> str:
        cols = []
        for c in t.data_columns:
            d = c.name
            fk = t.fk_for(c.name)
            if fk:
                d += f" (refers to {fk.ref_table}: copy the id, name or code written in the text)"
            elif c.enum_values:
                d += f" (one of {'/'.join(c.enum_values)})"
            cols.append(d)
        return f"{t.name}: " + ", ".join(cols)

    def _ask_table(self, text: str, thread_id: str | None) -> str | None:
        options = tuple(sorted(self.targets)) + ("none",)
        schema = create_model("TextTable", table=(Literal[options], Field(description="target table or none")),
                              __base__=BaseModel)
        instruction = ("The email text below may describe business records in sentences. Which target table "
                       "would those records go into? Answer 'none' if it describes no such records.\n"
                       "Target tables:\n" + "\n".join("- " + self._describe(self.targets[n])
                                                       for n in sorted(self.targets)))
        ans = self.classifier.ask(instruction, text, schema, thread_id)
        return ans.table if ans is not None else None

    def _ask_rows(self, text: str, target: TargetTable, thread_id: str | None) -> list | None:
        fields = {c.name: (str | None, Field(default=None)) for c in target.data_columns}
        row = create_model(f"{target.name}Text", __base__=BaseModel, **fields)  # type: ignore[call-overload]
        schema = create_model("TextRows", rows=(list[row], ...), __base__=BaseModel)  # type: ignore[valid-type]
        instruction = (f"Copy every {target.name} record described in the email text below. One item per "
                       "record. For each column copy the exact characters from the text (numbers, amounts, "
                       "dates and names exactly as written). Use null when the text does not state a value. "
                       "Never calculate, reformat, translate or guess a value.\n"
                       "Columns: " + self._describe(target))
        ans = self.extractor.ask(instruction, text, schema, thread_id)
        return list(ans.rows) if ans is not None else None
