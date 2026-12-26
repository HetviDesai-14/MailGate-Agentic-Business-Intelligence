"""Reflect target tables from SQL Server: columns, types, keys, foreign keys and CHECK constraints.

Nothing about the target schema is hard-coded in MailGate; adding a column or a constraint in the
database changes staging and validation automatically.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from sqlalchemy import Engine, inspect, text, types as sat
from sqlalchemy.dialects import mssql

Kind = Literal["int", "decimal", "float", "date", "datetime", "text", "bool", "uuid", "other"]
LINEAGE_PREFIX = "_mg_"


@dataclass(frozen=True)
class Bound:
    op: Literal[">", ">=", "<", "<="]
    value: Decimal


@dataclass
class TargetColumn:
    name: str
    sql_type: str
    kind: Kind
    nullable: bool
    has_default: bool = False
    max_length: int | None = None
    precision: int | None = None
    scale: int | None = None
    is_pk: bool = False
    enum_values: tuple[str, ...] | None = None  # from CHECK (col IN (...))
    bounds: list[Bound] = field(default_factory=list)  # from CHECK (col > n) etc.
    first_of_month: bool = False  # from CHECK (DAY(col) = 1)

    @property
    def is_lineage(self) -> bool:
        return self.name.startswith(LINEAGE_PREFIX)

    @property
    def required(self) -> bool:
        return not self.nullable and not self.has_default


@dataclass(frozen=True)
class ForeignKey:
    name: str
    columns: tuple[str, ...]
    ref_schema: str
    ref_table: str
    ref_columns: tuple[str, ...]


@dataclass(frozen=True)
class CheckConstraint:
    name: str
    column: str | None
    definition: str
    understood: bool  # False -> enforced by the database only (reported, not pre-validated)


@dataclass
class TargetTable:
    schema: str
    name: str
    columns: list[TargetColumn]
    primary_key: tuple[str, ...]
    unique: list[tuple[str, ...]]
    foreign_keys: list[ForeignKey]
    checks: list[CheckConstraint]

    @property
    def qualified(self) -> str:
        return f"[{self.schema}].[{self.name}]"

    @property
    def data_columns(self) -> list[TargetColumn]:
        """Columns a source file can supply (lineage columns are written by the loader)."""
        return [c for c in self.columns if not c.is_lineage]

    def column(self, name: str) -> TargetColumn | None:
        return next((c for c in self.columns if c.name.lower() == name.lower()), None)

    def fk_for(self, column: str) -> ForeignKey | None:
        return next((fk for fk in self.foreign_keys if fk.columns == (column,)), None)


# ------------------------------------------------------------------ type mapping


def kind_of(t: sat.TypeEngine) -> Kind:
    if isinstance(t, mssql.UNIQUEIDENTIFIER):
        return "uuid"
    if isinstance(t, sat.Boolean):
        return "bool"
    if isinstance(t, sat.Integer):
        return "int"
    if isinstance(t, sat.Float):
        return "float"
    if isinstance(t, sat.Numeric):
        return "decimal"
    if isinstance(t, sat.DateTime):
        return "datetime"
    if isinstance(t, sat.Date):
        return "date"
    if isinstance(t, sat.String):
        return "text"
    return "other"


# ------------------------------------------------------------------ CHECK parsing

_ENUM_TERM = re.compile(r"\[(\w+)\]\s*=\s*N?'((?:[^']|'')*)'")
_BOUND = re.compile(r"^\(?\[(\w+)\]\s*(>=|<=|>|<)\s*\(*\s*(-?\d+(?:\.\d+)?)\s*\)*\)?$")
_DAY1 = re.compile(r"^\(?\s*datepart\s*\(\s*day\s*,\s*\[(\w+)\]\s*\)\s*=\s*\(?1\)?\s*\)?$", re.IGNORECASE)


def parse_check(definition: str) -> tuple[str, str, object] | None:
    """Return (column, kind, payload) for checks MailGate can pre-validate, else None.

    SQL Server stores `col IN ('a','b')` as `([col]='b' OR [col]='a')`.
    """
    d = definition.strip()
    inner = d[1:-1] if d.startswith("(") and d.endswith(")") else d
    terms = [t.strip().strip("()") for t in re.split(r"\s+OR\s+", inner, flags=re.IGNORECASE)]
    matches = [_ENUM_TERM.fullmatch(t) for t in terms]
    if terms and all(matches):
        cols = {m.group(1) for m in matches}
        if len(cols) == 1:
            return cols.pop(), "enum", tuple(sorted(m.group(2).replace("''", "'") for m in matches))
    m = _BOUND.match(d)
    if m:
        return m.group(1), "bound", Bound(m.group(2), Decimal(m.group(3)))  # type: ignore[arg-type]
    m = _DAY1.match(d)
    if m:
        return m.group(1), "first_of_month", True
    return None


# ------------------------------------------------------------------ reflection


def _checks(engine: Engine, schema: str, table: str) -> list[tuple[str, str | None, str]]:
    sql = text("""
        SELECT cc.name, COL_NAME(cc.parent_object_id, cc.parent_column_id), cc.definition
        FROM sys.check_constraints cc
        WHERE cc.parent_object_id = OBJECT_ID(:obj)
        ORDER BY cc.name""")
    with engine.connect() as conn:
        return [(r[0], r[1], r[2]) for r in conn.execute(sql, {"obj": f"{schema}.{table}"})]


def _unique_keys(engine: Engine, schema: str, table: str) -> list[tuple[str, ...]]:
    """Unique constraints and unique indexes, excluding the primary key (SQLAlchemy's mssql dialect
    does not implement get_unique_constraints)."""
    sql = text("""
        SELECT i.name, c.name
        FROM sys.indexes i
        JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
        JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE i.object_id = OBJECT_ID(:obj) AND i.is_unique = 1 AND i.is_primary_key = 0
          AND ic.is_included_column = 0
        ORDER BY i.name, ic.key_ordinal""")
    keys: dict[str, list[str]] = {}
    with engine.connect() as conn:
        for idx, col in conn.execute(sql, {"obj": f"{schema}.{table}"}):
            keys.setdefault(idx, []).append(col)
    return [tuple(v) for _, v in sorted(keys.items())]


def reflect_table(engine: Engine, name: str, schema: str = "dbo") -> TargetTable:
    insp = inspect(engine)
    pk = tuple(insp.get_pk_constraint(name, schema=schema).get("constrained_columns") or ())
    cols = []
    for c in insp.get_columns(name, schema=schema):
        t = c["type"]
        cols.append(TargetColumn(
            name=c["name"], sql_type=str(t), kind=kind_of(t), nullable=bool(c["nullable"]),
            has_default=c.get("default") is not None or bool(c.get("identity")),  # DEFAULT or IDENTITY
            max_length=getattr(t, "length", None) if isinstance(t, sat.String) else None,
            precision=getattr(t, "precision", None) if isinstance(t, sat.Numeric) else None,
            scale=getattr(t, "scale", None) if isinstance(t, sat.Numeric) else None,
            is_pk=c["name"] in pk,
        ))
    unique = _unique_keys(engine, schema, name)
    fks = [ForeignKey(fk.get("name") or "", tuple(fk["constrained_columns"]), fk.get("referred_schema") or schema,
                      fk["referred_table"], tuple(fk["referred_columns"]))
           for fk in insp.get_foreign_keys(name, schema=schema)]
    checks = []
    by_name = {c.name: c for c in cols}
    for cname, col, definition in _checks(engine, schema, name):
        parsed = parse_check(definition)
        if parsed and parsed[0] in by_name:
            target, kind, payload = parsed
            tc = by_name[target]
            if kind == "enum":
                tc.enum_values = payload  # type: ignore[assignment]
            elif kind == "bound":
                tc.bounds.append(payload)  # type: ignore[arg-type]
            elif kind == "first_of_month":
                tc.first_of_month = True
        checks.append(CheckConstraint(cname, col, definition, parsed is not None))
    return TargetTable(schema, name, cols, pk, unique, fks, checks)


def reflect_schema(engine: Engine, schema: str = "dbo") -> dict[str, TargetTable]:
    return {n: reflect_table(engine, n, schema) for n in inspect(engine).get_table_names(schema=schema)}
