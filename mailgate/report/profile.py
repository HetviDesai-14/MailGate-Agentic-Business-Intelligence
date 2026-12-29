"""Deterministic profile of the target tables: what each table and column is, from schema and data.

Nothing here is specific to the automotive data. The roles come from the reflected schema (keys,
foreign keys, types, constraints) and from the rows (row counts, distinct values, ranges):

  key         the table's single-column primary key
  fk          a column with a foreign key (relationship, hidden in the report)
  date        date / datetime
  measure     a number that is meaningful to add up or average
  attribute   a number that labels rather than measures (a year, a code)
  dimension   text with few distinct values: good for slicers, axes and legends
  label       the text that names a row of the table (unique per row): good for top-N lists
  identifier  other high-cardinality text (codes, e-mail addresses): not charted

A *fact* table has foreign keys, at least one measure and a date, and nothing refers to it.
A *target* fact holds planned values (its name or columns say target / budget / plan / goal / quota).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from mailgate.schema.reflect import TargetTable
from mailgate.validate.reference import ReferenceData

Role = Literal["key", "fk", "date", "measure", "attribute", "dimension", "label", "identifier"]
TARGET_WORDS = {"target", "targets", "budget", "plan", "planned", "goal", "quota", "forecast"}
LABEL_WORDS = {"name", "title", "label", "model", "description"}
ATTRIBUTE_WORDS = {"year", "id", "no", "number", "code", "zip", "postcode", "phone"}
COUNT_WORDS = {"units", "unit", "count", "quantity", "qty", "volume", "number"}
MONEY_WORDS = {"price", "revenue", "amount", "cost", "value", "sales", "msrp", "rrp", "discount", "rebate",
               "margin", "profit", "fee", "total", "spend", "income"}
MAX_DIMENSION = 50  # distinct values: more than this is not a useful axis or slicer


def words(name: str) -> list[str]:
    """'SalePrice' -> ['sale', 'price'];  'TargetMonth' -> ['target', 'month'];  'VIN' -> ['vin']."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]


def label_of(name: str) -> str:
    """'SalePrice' -> 'Sale Price'; 'VIN' -> 'VIN'."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return " ".join(spaced.replace("_", " ").split())


@dataclass
class ColumnProfile:
    name: str
    kind: str
    role: Role
    distinct: int
    nulls: int
    minimum: str | None = None
    maximum: str | None = None
    total: float | None = None
    money: bool = False
    count_like: bool = False
    fk_table: str | None = None


@dataclass
class TableProfile:
    name: str
    rows: int
    columns: list[ColumnProfile]
    is_fact: bool = False
    is_target: bool = False
    fks: dict[str, str] = field(default_factory=dict)  # column -> referenced table
    referenced_by: list[str] = field(default_factory=list)

    def column(self, name: str) -> ColumnProfile | None:
        return next((c for c in self.columns if c.name == name), None)

    def by_role(self, *roles: str) -> list[ColumnProfile]:
        return [c for c in self.columns if c.role in roles]

    @property
    def label(self) -> ColumnProfile | None:
        return next(iter(self.by_role("label")), None)


@dataclass
class DatasetProfile:
    tables: dict[str, TableProfile]
    digest: str  # changes whenever any row of any table changes: the dataset version
    date_min: str | None = None  # over the date columns of the fact tables
    date_max: str | None = None

    def table(self, name: str) -> TableProfile:
        return self.tables[name]

    @property
    def facts(self) -> list[TableProfile]:
        return [t for t in self.tables.values() if t.is_fact]

    def reachable(self, start: str) -> dict[str, list[str]]:
        """Tables reachable from `start` along foreign keys (many -> one), with the path taken."""
        out, todo = {start: [start]}, [start]
        while todo:
            t = todo.pop(0)
            for ref in self.tables[t].fks.values():
                if ref in self.tables and ref not in out:
                    out[ref] = out[t] + [ref]
                    todo.append(ref)
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, default=str)


def _text(v: object) -> str:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    return str(v)


def _digest(targets: dict[str, TargetTable], reference: ReferenceData) -> str:
    h = hashlib.sha256()
    for name in sorted(targets):
        cols = sorted(c.name for c in targets[name].data_columns)
        h.update(f"\x00{name}\x00{','.join(cols)}\x00".encode())
        lines = sorted("\x1f".join(_text(r.get(c)) for c in cols) for r in reference.rows(name))
        for line in lines:
            h.update(line.encode())
            h.update(b"\x1e")
    return h.hexdigest()


def _column(t: TargetTable, c, rows: list[dict]) -> ColumnProfile:  # noqa: ANN001, C901
    values = [r.get(c.name) for r in rows]
    present = [v for v in values if v is not None and v != ""]
    distinct = len({_text(v) for v in present})
    w = set(words(c.name))
    fk = t.fk_for(c.name)
    p = ColumnProfile(c.name, c.kind, "identifier", distinct, len(values) - len(present))
    if present and c.kind in ("int", "decimal", "float", "date", "datetime"):
        p.minimum, p.maximum = _text(min(present)), _text(max(present))
    if t.primary_key == (c.name,):
        p.role = "key"
    elif fk is not None:
        p.role, p.fk_table = "fk", fk.ref_table
    elif c.kind in ("date", "datetime"):
        p.role = "date"
    elif c.kind in ("decimal", "float") or (c.kind == "int" and not (w & ATTRIBUTE_WORDS)):
        p.role = "measure"
        p.total = float(sum(Decimal(str(v)) for v in present)) if present else 0.0
        p.money = c.kind in ("decimal", "float") and (bool(w & MONEY_WORDS) or (c.scale == 2))
        p.count_like = c.kind == "int" and bool(w & COUNT_WORDS)
    elif c.kind == "int":
        p.role = "attribute"
    elif c.kind == "text":
        unique = bool(present) and distinct == len(present)
        lengths = {len(str(v)) for v in present}
        if unique and len(lengths) > 1 and not any("@" in str(v) for v in present[:50]):
            p.role = "label"  # unique, free-form text (fixed-length codes such as a VIN stay identifiers)
        elif 1 < distinct <= MAX_DIMENSION and distinct < max(2, len(present)):
            p.role = "dimension"
    return p


def profile_dataset(targets: dict[str, TargetTable], reference: ReferenceData) -> DatasetProfile:
    tables: dict[str, TableProfile] = {}
    for name in sorted(targets):
        t = targets[name]
        rows = reference.rows(name)
        cols = [_column(t, c, rows) for c in t.data_columns]
        labels = [c for c in cols if c.role == "label"]
        if len(labels) > 1:  # one label per table: prefer a "name"-like column, then the shortest values
            best = min(labels, key=lambda c: (not (set(words(c.name)) & LABEL_WORDS), c.name))
            for c in labels:
                if c is not best:
                    c.role = "identifier"
        tables[name] = TableProfile(name, len(rows), cols, fks={c.name: c.fk_table for c in cols if c.fk_table})
    for tp in tables.values():
        for ref in tp.fks.values():
            if ref in tables and tp.name not in tables[ref].referenced_by:
                tables[ref].referenced_by.append(tp.name)
    for tp in tables.values():
        tp.referenced_by.sort()
        tp.is_fact = bool(tp.fks) and bool(tp.by_role("measure")) and bool(tp.by_role("date")) and not tp.referenced_by
        tp.is_target = tp.is_fact and bool(TARGET_WORDS & (set(words(tp.name)) | {w for c in tp.columns for w in words(c.name)}))
    dates = [v for tp in tables.values() if tp.is_fact for c in tp.by_role("date") for v in (c.minimum, c.maximum) if v]
    return DatasetProfile(tables, _digest(targets, reference), min(dates)[:10] if dates else None,
                          max(dates)[:10] if dates else None)
