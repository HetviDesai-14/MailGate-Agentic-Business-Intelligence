"""Correction suggestions for validation errors. A suggestion is never applied by MailGate itself:
it is shown next to the error, and only a reviewer can accept it (which creates a new review version).

Only errors with a closed set of possible answers get a suggestion at all:
  check_violation on a column with allowed values  -> one of the allowed values
  fk_unresolved on a lookup column (names, codes)   -> one of the closest existing names
  ambiguous_date (03/02/2026)                       -> one of its two readings
Anything else (an empty required value, "TBD", a negative price, an unknown id) has no candidates,
so nothing is suggested: the right value is not in the email and must not be made up.

Each suggestion is chosen by a rule (the only candidate the table's rules accept; an obvious
near-spelling; the date convention the same column uses in other rows). Optionally, when no rule
decides, a fixer model may choose from the candidates or decline; it is off by default because on
the synthetic mailbox the 4B local model guessed wrong more often than it had evidence (see
docs/progress.md). Every suggestion, whoever made it, is re-validated: it is kept only if the row's
column is valid with it. The reviewer always sees the full candidate list either way.
"""
from __future__ import annotations

import difflib
import re
from typing import Literal

from pydantic import BaseModel, Field, create_model

from mailgate.llm.factory import StructuredLLM
from mailgate.preprocess.parsing import parse_date
from mailgate.schema.reflect import TargetTable
from mailgate.staging.mapping import Mapping

from .engine import AMBIGUOUS_DATE, CHECK_VIOLATION, FK_UNRESOLVED, ValidationResult, validate_rows
from .reference import ReferenceData

_SLASH = re.compile(r"^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*$")
MAX_CANDIDATES = 5


def date_convention(values: list[str | None]) -> bool | None:
    """True (day first) / False (month first) when the column's unambiguous slash dates all agree."""
    day_first = month_first = 0
    for v in values:
        m = _SLASH.match(v or "")
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        day_first += a > 12 >= b
        month_first += b > 12 >= a
    if day_first and not month_first:
        return True
    if month_first and not day_first:
        return False
    return None


class FixSuggester:
    def __init__(self, target: TargetTable, mapping: Mapping, reference: ReferenceData,
                 fixer: StructuredLLM | None = None) -> None:
        self.t = target
        self.mapping = mapping
        self.ref = reference
        self.fixer = fixer
        self.by_target = {c.target.lower(): c for c in mapping.columns}

    def candidates(self, issue: dict) -> list[str]:
        col = self.t.column(issue.get("column") or "")
        raw = issue.get("value")
        if col is None or not isinstance(raw, str) or not raw.strip():
            return []
        cm = self.by_target.get(col.name.lower())
        if issue["type"] == CHECK_VIOLATION and col.enum_values:
            return list(col.enum_values)
        if issue["type"] == FK_UNRESOLVED and cm is not None and cm.how == "lookup":
            names = self.ref.distinct_values(cm.lookup_table or "", cm.lookup_column or "")
            return difflib.get_close_matches(raw, names, n=MAX_CANDIDATES, cutoff=0.6)
        if issue["type"] == AMBIGUOUS_DATE:
            readings = [parse_date(raw, day_first=df).value for df in (True, False)]
            return sorted({d.isoformat() for d in readings if d is not None})
        return []

    def suggest(self, rows: list[dict[str, str | None]], result: ValidationResult,
                thread_id: str | None = None) -> int:
        """Add suggestion / suggestion_origin / candidates to eligible error issues. Returns how many."""
        open_items: list[tuple[int, dict, list[str]]] = []
        added = 0
        for rr in result.rows:
            for issue in rr.issues:
                if issue["severity"] != "error":
                    continue
                cands = self.candidates(issue)
                validator_hint = issue.pop("suggestion", None)  # re-decided below, and verified
                if not cands:
                    continue
                issue["candidates"] = cands[:MAX_CANDIDATES]
                choice, why = self._rule(issue, cands, validator_hint, rows, rows[rr.row_num])
                if choice is not None and self._verified(rows[rr.row_num], issue["column"], choice):
                    issue.update(suggestion=choice, suggestion_origin="rules", suggestion_why=why)
                    added += 1
                else:
                    open_items.append((rr.row_num, issue, cands))
        if open_items and self.fixer is not None:
            added += self._ask(open_items, rows, thread_id)
        return added

    # ------------------------------------------------------------ rules

    def _rule(self, issue: dict, cands: list[str], hint: str | None,
              rows: list[dict[str, str | None]], row: dict[str, str | None]) -> tuple[str | None, str]:
        # Only for complete candidate sets (every allowed value / both readings of a date). A list of
        # similar names is never complete, so "the only similar name" proves nothing.
        complete = issue["type"] == AMBIGUOUS_DATE or (issue["type"] == CHECK_VIOLATION and len(cands) > 0
                                                      and self.t.column(issue["column"]).enum_values is not None)
        passing = [c for c in cands if self._verified(row, issue["column"], c)] if complete else []
        if len(passing) == 1:  # e.g. 01/11/2026 in a first-of-month column: only one reading is allowed
            return passing[0], "the only candidate the table's rules accept"
        if issue["type"] == AMBIGUOUS_DATE:
            convention = date_convention([r.get(issue["column"]) for r in rows])
            if convention is None:
                return None, ""
            d = parse_date(issue["value"], day_first=convention).value
            return (d.isoformat() if d else None), ("other rows in this column are written "
                                                    + ("day first" if convention else "month first"))
        if hint in cands:
            return hint, "closest spelling"
        return None, ""

    def _verified(self, row: dict[str, str | None], column: str, value: str) -> bool:
        fixed = {**row, column: value}
        res = validate_rows(self.t, self.mapping, self.ref, [fixed])
        return not any(i["severity"] == "error" and i.get("column") == column for i in res.rows[0].issues)

    # ------------------------------------------------------------ model

    def _ask(self, items: list[tuple[int, dict, list[str]]], rows: list[dict[str, str | None]],
             thread_id: str | None) -> int:
        ids = [f"r{n}:{issue['column']}" for n, issue, _ in items]
        values = sorted({c for _, _, cands in items for c in cands})
        choice = create_model("FixChoice", item=(Literal[tuple(ids)], ...),
                              value=(Literal[tuple(values)] | None, Field(description="a listed candidate or null")),
                              __base__=BaseModel)
        schema = create_model("FixChoices", choices=(list[choice], ...), __base__=BaseModel)  # type: ignore[valid-type]
        problems = "\n".join(
            f"- {i}: column {issue['column']} has {issue['value']!r} ({issue['detail']}). Candidates: "
            + ", ".join(cands) for i, (_n, issue, cands) in zip(ids, items))
        instruction = (f"Rows of table {self.t.name} have the problems listed below. For each one, choose the "
                       "candidate that the rest of the row shows to be the intended value. If the row does not "
                       "make it clear, answer null. Never choose a value only because it is similar.\n" + problems)
        data = "\n".join(f"row r{n}: " + ", ".join(f"{k}={v}" for k, v in rows[n].items())
                         for n in sorted({n for n, _, _ in items}))
        ans = self.fixer.ask(instruction, data, schema, thread_id)  # type: ignore[union-attr]
        if ans is None:
            return 0
        by_id = {i: (n, issue, cands) for i, (n, issue, cands) in zip(ids, items)}
        added = 0
        for ch in ans.choices:
            hit = by_id.pop(ch.item, None)
            if hit is None or ch.value is None:
                continue
            n, issue, cands = hit
            if ch.value in cands and self._verified(rows[n], issue["column"], ch.value):
                issue.update(suggestion=ch.value, suggestion_origin="llm",
                             suggestion_why="chosen by the fixer model from the candidates")
                added += 1
        return added
