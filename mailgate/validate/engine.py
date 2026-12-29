"""Validate staged rows against the reflected target schema and the existing reference data.

Everything here is deterministic. The validator never invents a value:
- a value is accepted only if it parses with exactly one reading;
- the only automatic corrections ("fixes") are verifiable ones: a pure reformat of the same value
  (letter case of an allowed value) or a single exact match in a reference table (dealer name ->
  DealershipID). Every fix is recorded so the reviewer and the lineage can see it;
- anything else becomes an issue for the human reviewer, with a suggestion where one is obvious.

Severity:
  error    the row cannot be loaded as it is
  warning  the row can be loaded, but a human should look (e.g. the database default would apply)
  fix      a verified automatic correction (shown, not hidden)
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from mailgate.preprocess.parsing import Parsed, parse_bool, parse_date, parse_decimal, parse_int, parse_text
from mailgate.schema.reflect import TargetColumn, TargetTable
from mailgate.staging.mapping import Mapping

from .reference import ReferenceData, norm_key

INT_RANGES = {"TINYINT": (0, 255), "SMALLINT": (-32768, 32767), "INTEGER": (-2**31, 2**31 - 1),
              "INT": (-2**31, 2**31 - 1), "BIGINT": (-2**63, 2**63 - 1)}

# Issue types (stable names: the benchmarks and the review UI rely on them)
MISSING_REQUIRED = "missing_required"
INVALID_VALUE = "invalid_value"
AMBIGUOUS_DATE = "ambiguous_date"
AMBIGUOUS_VALUE = "ambiguous_value"
CHECK_VIOLATION = "check_violation"
FK_UNRESOLVED = "fk_unresolved"
AMBIGUOUS_LOOKUP = "ambiguous_lookup"
DUPLICATE_IN_BATCH = "duplicate_in_batch"
ALREADY_IN_DB = "already_in_db"
CONFLICTS_WITH_DB = "conflicts_with_db"
UNIQUE_CONFLICT = "unique_conflict"


@dataclass
class RowResult:
    row_num: int
    status: str  # VALID | WARNING | ERROR
    issues: list[dict] = field(default_factory=list)  # severity error|warning|fix
    values: dict[str, Any] = field(default_factory=dict)  # typed values, ready for loading

    def add(self, severity: str, type_: str, column: str | None, value: Any = None, detail: str = "",
            **extra: Any) -> None:
        issue = {"severity": severity, "type": type_, "column": column, "value": value, "detail": detail}
        issue.update({k: v for k, v in extra.items() if v is not None})
        self.issues.append(issue)

    @property
    def errors(self) -> list[dict]:
        return [i for i in self.issues if i["severity"] == "error"]


@dataclass
class ValidationResult:
    target_table: str
    rows: list[RowResult]
    batch_issues: list[dict] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        c = {"rows": len(self.rows), "VALID": 0, "WARNING": 0, "ERROR": 0, "fixes": 0}
        for r in self.rows:
            c[r.status] += 1
            c["fixes"] += sum(1 for i in r.issues if i["severity"] == "fix")
        return c

    def issue_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.rows:
            for i in r.issues:
                if i["severity"] != "fix":
                    out[i["type"]] = out.get(i["type"], 0) + 1
        return dict(sorted(out.items()))


def _suggest(raw: str, candidates: list[str]) -> str | None:
    """A suggestion for the reviewer only; it is never applied automatically."""
    m = difflib.get_close_matches(raw, candidates, n=1, cutoff=0.75)
    return m[0] if m else None


class Validator:
    def __init__(self, target: TargetTable, mapping: Mapping, reference: ReferenceData,
                 day_first: bool | None = None) -> None:
        self.t = target
        self.mapping = mapping
        self.ref = reference
        self.day_first = day_first  # only when the sender's date convention is confirmed
        self.by_target = {c.target.lower(): c for c in mapping.columns}

    # ------------------------------------------------------------ single values

    def _parse(self, col: TargetColumn, raw: str | None) -> Parsed:
        if col.kind == "int":
            return parse_int(raw)
        if col.kind in ("decimal", "float"):
            return parse_decimal(raw)
        if col.kind in ("date", "datetime"):
            return parse_date(raw, day_first=self.day_first)
        if col.kind == "bool":
            return parse_bool(raw)
        return parse_text(raw)

    def _check_value(self, row: RowResult, col: TargetColumn, raw: str | None) -> None:
        cm = self.by_target.get(col.name.lower())
        p = parse_text(raw) if cm is not None and cm.how == "lookup" else self._parse(col, raw)
        if p.status == "empty":
            if col.required:
                row.add("error", MISSING_REQUIRED, col.name, raw, "a value is required")
            elif not col.nullable:
                row.add("warning", MISSING_REQUIRED, col.name, raw,
                        "empty; the database default would be used", )
            row.values[col.name] = None
            return
        if p.status == "ambiguous":
            kind = AMBIGUOUS_DATE if col.kind in ("date", "datetime") else AMBIGUOUS_VALUE
            row.add("error", kind, col.name, raw, f"more than one reading: {p.detail}")
            return
        if p.status == "invalid":
            row.add("error", INVALID_VALUE, col.name, raw, f"not a valid {col.kind}: {p.detail}")
            return

        value = p.value
        if cm is not None and cm.how == "lookup":
            value = self._resolve_lookup(row, col, cm.lookup_table, cm.lookup_column, raw)
            if value is None:
                return
        elif col.kind == "text":
            value = self._check_text(row, col, raw, value)
            if value is None:
                return
        elif col.kind == "int":
            lo, hi = INT_RANGES.get(col.sql_type.split("(")[0].upper(), INT_RANGES["BIGINT"])
            if not lo <= value <= hi:
                row.add("error", INVALID_VALUE, col.name, raw, f"outside the {col.sql_type} range")
                return
        elif col.kind == "decimal" and col.scale is not None:
            exp = value.as_tuple().exponent
            if isinstance(exp, int) and -exp > col.scale:
                row.add("error", INVALID_VALUE, col.name, raw,
                        f"more than {col.scale} decimal places; rounding would change the value")
                return
            if col.precision is not None and len(str(abs(int(value)))) > col.precision - col.scale:
                row.add("error", INVALID_VALUE, col.name, raw, f"too large for {col.sql_type}")
                return

        for b in col.bounds:
            v = Decimal(value) if not isinstance(value, Decimal) else value
            ok = {">": v > b.value, ">=": v >= b.value, "<": v < b.value, "<=": v <= b.value}[b.op]
            if not ok:
                row.add("error", CHECK_VIOLATION, col.name, raw, f"must be {b.op} {b.value}")
                return
        if col.first_of_month and value.day != 1:
            row.add("error", CHECK_VIOLATION, col.name, raw, "must be the first day of a month")
            return

        fk = self.t.fk_for(col.name)
        if fk is not None and (cm is None or cm.how != "lookup"):
            if not self.ref.has_value(fk.ref_table, fk.ref_columns[0], value):
                row.add("error", FK_UNRESOLVED, col.name, raw, f"no {fk.ref_table} with {fk.ref_columns[0]} = {value}")
                return
        row.values[col.name] = value

    def _check_text(self, row: RowResult, col: TargetColumn, raw: str | None, value: str) -> str | None:
        if col.enum_values:
            matches = [e for e in col.enum_values if e.casefold() == value.casefold()]
            if not matches:
                row.add("error", CHECK_VIOLATION, col.name, raw,
                        f"allowed values: {', '.join(col.enum_values)}",
                        suggestion=_suggest(value, list(col.enum_values)))
                return None
            if matches[0] != value:
                row.add("fix", "case_normalised", col.name, raw, "letter case of an allowed value",
                        **{"from": value, "to": matches[0]})
            value = matches[0]
        if col.max_length is not None and len(value) > col.max_length:
            row.add("error", CHECK_VIOLATION, col.name, raw, f"longer than {col.max_length} characters")
            return None
        return value

    def _resolve_lookup(self, row: RowResult, col: TargetColumn, table: str | None, match_col: str | None,
                        raw: str | None) -> Any:
        fk = self.t.fk_for(col.name)
        key_col = fk.ref_columns[0] if fk else col.name
        hits = self.ref.lookup(table or "", match_col or "", raw or "")
        keys = sorted({h[key_col] for h in hits})
        if not keys:
            row.add("error", FK_UNRESOLVED, col.name, raw, f"no {table} with {match_col} = {raw!r}",
                    suggestion=_suggest(raw or "", self.ref.distinct_values(table or "", match_col or "")))
            return None
        if len(keys) > 1:
            row.add("error", AMBIGUOUS_LOOKUP, col.name, raw, f"{len(keys)} {table} rows match {raw!r}")
            return None
        canonical = hits[0][match_col]
        row.add("fix", "lookup", col.name, raw, f"{table}.{match_col} -> {key_col}",
                **{"from": raw, "to": keys[0], "matched": canonical})
        return keys[0]

    # ------------------------------------------------------------ whole batch

    def validate(self, rows: list[dict[str, str | None]]) -> ValidationResult:
        result = ValidationResult(self.t.name, [])
        mapped = {c.target.lower() for c in self.mapping.columns}
        for col in self.t.data_columns:
            if col.name.lower() not in mapped and col.required:
                result.batch_issues.append({"severity": "error", "type": MISSING_REQUIRED, "column": col.name,
                                            "detail": "required column is not in the source"})
            elif col.name.lower() not in mapped and not col.nullable:
                result.batch_issues.append({"severity": "warning", "type": MISSING_REQUIRED, "column": col.name,
                                            "detail": "column not in the source; the database default would apply"})
        db_only = [c.name for c in self.t.checks if not c.understood]
        if db_only:
            result.batch_issues.append({"severity": "warning", "type": "db_only_check", "column": None,
                                        "detail": f"checked by the database only: {', '.join(db_only)}"})

        for n, raw_row in enumerate(rows):
            rr = RowResult(n, "VALID")
            for col in self.t.data_columns:
                if col.name.lower() in mapped:
                    self._check_value(rr, col, raw_row.get(col.name))
                elif col.required:
                    rr.add("error", MISSING_REQUIRED, col.name, None, "required column is not in the source")
            result.rows.append(rr)

        self._duplicates(rows, result)
        self._against_database(result)
        for rr in result.rows:
            sev = {i["severity"] for i in rr.issues}
            rr.status = "ERROR" if "error" in sev else "WARNING" if "warning" in sev else "VALID"
        return result

    def _keys(self) -> list[tuple[str, ...]]:
        return [self.t.primary_key] + [u for u in self.t.unique if u != self.t.primary_key]

    def _duplicates(self, raw_rows: list[dict], result: ValidationResult) -> None:
        seen: dict[tuple, dict[tuple, int]] = {k: {} for k in self._keys()}
        for rr in result.rows:
            for key in self._keys():
                vals = tuple(rr.values.get(c) for c in key)
                if not key or any(v is None for v in vals):
                    continue
                norm = tuple(norm_key(v) if isinstance(v, str) else v for v in vals)
                first = seen[key].get(norm)
                if first is None:
                    seen[key][norm] = rr.row_num
                    continue
                exact = raw_rows[first] == raw_rows[rr.row_num]
                rr.add("error", DUPLICATE_IN_BATCH, None, None,
                       f"same {', '.join(key)} as row {first}" + (" (exact copy)" if exact else ""),
                       duplicate_of_row=first)
                break  # one duplicate issue per row

    def _against_database(self, result: ValidationResult) -> None:
        pk = self.t.primary_key
        mapped = [c.name for c in self.t.data_columns if c.name.lower() in self.by_target]
        for rr in result.rows:
            if any(i["type"] == DUPLICATE_IN_BATCH for i in rr.issues):
                continue
            pk_vals = tuple(rr.values.get(c) for c in pk)
            if pk and all(v is not None for v in pk_vals):
                existing = self.ref.find(self.t.name, pk, pk_vals)
                if existing:
                    diff = [c for c in mapped if c in rr.values and rr.values[c] != existing[0].get(c)]
                    if diff:
                        rr.add("error", CONFLICTS_WITH_DB, None, None,
                               f"{', '.join(pk)} {pk_vals[0] if len(pk) == 1 else pk_vals} already exists "
                               f"with different {', '.join(diff)}")
                    else:
                        rr.add("warning", ALREADY_IN_DB, None, None, "identical row already loaded")
                    continue
            for key in self.t.unique:
                vals = tuple(rr.values.get(c) for c in key)
                if any(v is None for v in vals):
                    continue
                owners = [o for o in self.ref.find(self.t.name, key, vals)
                          if tuple(o.get(c) for c in pk) != pk_vals]
                if owners:
                    rr.add("error", UNIQUE_CONFLICT, key[0] if len(key) == 1 else None, None,
                           f"{', '.join(key)} already used by {self.t.name} "
                           f"{', '.join(str(owners[0].get(c)) for c in pk)}")
                    break


def validate_rows(target: TargetTable, mapping: Mapping, reference: ReferenceData,
                  rows: list[dict[str, str | None]], day_first: bool | None = None) -> ValidationResult:
    return Validator(target, mapping, reference, day_first).validate(rows)


def staging_errors(row: RowResult) -> list[dict]:
    """JSON-safe issue list for stg.<Table>_stg.errors_json."""
    def safe(v: Any) -> Any:
        if isinstance(v, (list, tuple)):
            return [safe(x) for x in v]
        return v if v is None or isinstance(v, (str, int, bool)) else str(v)

    return [{k: safe(v) for k, v in i.items()} for i in row.issues]
