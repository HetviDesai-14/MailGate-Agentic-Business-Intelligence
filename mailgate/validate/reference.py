"""Reference data: the rows already in the target tables, used for lookups, FK checks and duplicates.

SqlReference reads them from SQL Server; MemoryReference holds them in memory (tests, benchmarks).
Both load a table at most once per instance and index it on demand.

Note: whole tables are loaded. That is fine for this MVP (the largest table has 12,000 rows); a
production version would query only the keys a batch needs.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, text

from mailgate.schema.reflect import TargetTable


def norm_key(value: Any) -> str:
    """Comparison key for natural-key lookups: case-insensitive, whitespace-collapsed."""
    return " ".join(str(value).split()).casefold()


def _typed(v: Any) -> Any:
    if isinstance(v, float):
        return Decimal(repr(v))
    if isinstance(v, datetime) and v.hour == v.minute == v.second == v.microsecond == 0:
        return v.date()
    return v


class ReferenceData:
    def __init__(self) -> None:
        self._rows: dict[str, list[dict]] = {}
        self._indexes: dict[tuple[str, tuple[str, ...]], dict] = {}

    def invalidate(self) -> None:
        """Forget cached rows, e.g. after a load changed the tables."""
        self._rows.clear()
        self._indexes.clear()

    # -- subclasses provide this
    def _load(self, table: str) -> list[dict]:
        raise NotImplementedError

    def rows(self, table: str) -> list[dict]:
        if table not in self._rows:
            self._rows[table] = [{k: _typed(v) for k, v in r.items()} for r in self._load(table)]
        return self._rows[table]

    def _index(self, table: str, columns: tuple[str, ...], natural: bool) -> dict:
        key = (table, columns + (("~natural",) if natural else ()))
        if key not in self._indexes:
            idx: dict = defaultdict(list)
            for r in self.rows(table):
                vals = tuple(r.get(c) for c in columns)
                if any(v is None for v in vals):
                    continue
                idx[tuple(norm_key(v) for v in vals) if natural else vals].append(r)
            self._indexes[key] = dict(idx)
        return self._indexes[key]

    def lookup(self, table: str, column: str, raw: str) -> list[dict]:
        """Rows whose `column` equals `raw`, ignoring case and extra whitespace."""
        return self._index(table, (column,), natural=True).get((norm_key(raw),), [])

    def has_value(self, table: str, column: str, value: Any) -> bool:
        return (value,) in self._index(table, (column,), natural=False)

    def find(self, table: str, columns: tuple[str, ...], values: tuple) -> list[dict]:
        return self._index(table, columns, natural=False).get(tuple(values), [])

    def distinct_values(self, table: str, column: str) -> list[str]:
        return sorted({str(r[column]) for r in self.rows(table) if r.get(column) is not None})


class MemoryReference(ReferenceData):
    def __init__(self, tables: dict[str, list[dict]]) -> None:
        super().__init__()
        self.tables = tables

    def _load(self, table: str) -> list[dict]:
        return self.tables.get(table, [])

    @classmethod
    def from_synthetic(cls) -> "MemoryReference":
        """The seeded reference data, exactly as scripts/seed_automotive.py loads it."""
        from mailgate.synthetic.reference import COLUMNS, generate

        data = generate(12000)
        return cls({t: [dict(zip([c.strip() for c in COLUMNS[t].split(",")], row, strict=True)) for row in rows]
                    for t, rows in data.items()})


class SqlReference(ReferenceData):
    def __init__(self, engine: Engine, targets: dict[str, TargetTable]) -> None:
        super().__init__()
        self.engine = engine
        self.targets = targets

    def _load(self, table: str) -> list[dict]:
        t = self.targets.get(table)
        if t is None:
            return []
        cols = [c.name for c in t.data_columns]
        sql = "SELECT " + ", ".join(f"[{c}]" for c in cols) + f" FROM {t.qualified}"
        with self.engine.connect() as conn:
            return [dict(zip(cols, r, strict=True)) for r in conn.execute(text(sql))]
