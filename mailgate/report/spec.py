"""ReportSpec: what the designer decides, independent of Power BI or Streamlit.

The designer (rules or a model) only chooses measures from the template catalog and visuals from a
fixed list of kinds, bound to fields of the profiled tables. Code renders DAX, layout and files.
"""
from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, Field

Template = Literal["sum", "count", "average", "distinct_count", "ratio", "previous_year", "yoy_pct", "attainment"]
VisualKind = Literal["card", "line", "column", "bar", "donut", "table", "slicer"]
Format = Literal["currency", "integer", "percent", "decimal"]


class FieldSpec(BaseModel):
    table: str
    column: str


class MeasureSpec(BaseModel):
    id: str  # stable id, e.g. "Sale.total.SalePrice"
    name: str  # display name, unique in the model
    table: str  # home table
    template: Template
    column: str | None = None  # sum / average / distinct_count
    args: list[str] = Field(default_factory=list)  # measure ids for ratio / previous_year / yoy_pct / attainment
    format: Format = "decimal"
    folder: str = "KPIs"


class VisualSpec(BaseModel):
    kind: VisualKind
    title: str
    category: FieldSpec | None = None  # axis / legend / slicer field / first table column
    measures: list[str] = Field(default_factory=list)  # measure ids
    sort_desc: bool = False  # sort by the first measure, largest first


class PageSpec(BaseModel):
    name: str
    visuals: list[VisualSpec]


class ReportSpec(BaseModel):
    name: str
    dataset_version: str
    designer: str  # "rules" or "<provider>:<model>"
    measures: list[MeasureSpec]
    pages: list[PageSpec]

    def measure(self, mid: str) -> MeasureSpec | None:
        return next((m for m in self.measures if m.id == mid), None)

    def spec_hash(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()
