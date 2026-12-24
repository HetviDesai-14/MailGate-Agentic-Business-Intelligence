"""In-memory description of a semantic model and a report, independent of file formats.

The profiler / designer produce these objects; the TMDL and PBIR writers serialise them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

DataType = Literal["int64", "double", "decimal", "string", "dateTime", "boolean"]
FieldKind = Literal["column", "measure"]


@dataclass(frozen=True)
class Column:
    name: str
    data_type: DataType
    source_column: str | None = None  # SQL column name; None for calculated columns
    expression: str | None = None  # DAX for calculated columns
    hidden: bool = False
    is_key: bool = False
    format_string: str | None = None
    summarize_by: Literal["none", "sum", "average", "count", "min", "max"] = "none"
    sort_by_column: str | None = None
    data_category: str | None = None


@dataclass(frozen=True)
class Measure:
    name: str
    expression: str  # DAX, rendered by code from templates
    format_string: str | None = None
    display_folder: str | None = None
    description: str | None = None


@dataclass
class Table:
    name: str
    columns: list[Column]
    measures: list[Measure] = field(default_factory=list)
    sql_schema: str = "dbo"
    sql_table: str | None = None  # defaults to name
    calculated_expression: str | None = None  # DAX table expression (e.g. Date table)
    data_category: str | None = None  # "Time" marks a date table
    hidden: bool = False

    @property
    def is_calculated(self) -> bool:
        return self.calculated_expression is not None

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)

    def measure(self, name: str) -> Measure | None:
        return next((m for m in self.measures if m.name == name), None)


@dataclass(frozen=True)
class Relationship:
    from_table: str  # many side
    from_column: str
    to_table: str  # one side
    to_column: str
    active: bool = True


@dataclass
class SemanticModel:
    name: str
    tables: list[Table]
    relationships: list[Relationship] = field(default_factory=list)
    server: str = "localhost"
    database: str = "MailGate"
    culture: str = "en-US"

    def table(self, name: str) -> Table | None:
        return next((t for t in self.tables if t.name == name), None)


# ---------------------------------------------------------------- report


@dataclass(frozen=True)
class FieldRef:
    table: str
    name: str
    kind: FieldKind = "column"


@dataclass(frozen=True)
class Sort:
    field: FieldRef
    descending: bool = True


@dataclass
class Visual:
    visual_type: str  # PBIR visualType, e.g. "card", "clusteredColumnChart"
    roles: dict[str, list[FieldRef]]  # role name -> projected fields
    title: str | None = None
    x: float = 0
    y: float = 0
    width: float = 300
    height: float = 200
    sort: Sort | None = None


@dataclass
class Page:
    display_name: str
    visuals: list[Visual]
    width: int = 1280
    height: int = 720


@dataclass
class Report:
    name: str
    pages: list[Page]
    theme: dict | None = None  # custom theme JSON; None -> Desktop default
