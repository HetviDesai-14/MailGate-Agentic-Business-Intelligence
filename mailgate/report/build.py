"""Turn a checked ReportSpec into the SemanticModel + Report objects the PBIP writers serialise.

The model plan is deterministic: every profiled table, relationships from the foreign keys, keys
hidden, formats from the column types, a generated Date table over the facts' date range, and one
active date relationship per fact table (further date columns of a fact get inactive ones).
"""
from __future__ import annotations

import json
from pathlib import Path

from mailgate.powerbi.model import Column, FieldRef, Measure, Page, Relationship, Report, SemanticModel, Sort, Table, Visual

from .dax import DATE_TABLE, FORMAT_STRINGS, render
from .layout import layout
from .profile import DatasetProfile, TableProfile
from .spec import ReportSpec, VisualSpec

THEME_FILE = Path(__file__).resolve().parents[2] / "config" / "theme.json"
VISUAL_TYPES = {"card": "card", "line": "lineChart", "column": "clusteredColumnChart", "bar": "clusteredBarChart",
                "donut": "donutChart", "table": "tableEx", "slicer": "slicer"}
TYPES = {"int": "int64", "decimal": "double", "float": "double", "date": "dateTime", "datetime": "dateTime",
         "text": "string", "bool": "boolean", "uuid": "string"}


def _columns(t: TableProfile) -> list[Column]:
    out = []
    for c in t.columns:
        dtype = TYPES.get(c.kind, "string")
        if c.role in ("key", "fk"):
            out.append(Column(c.name, dtype, source_column=c.name, hidden=True, format_string="0"))
        elif c.role == "date":
            out.append(Column(c.name, "dateTime", source_column=c.name, format_string="Short Date"))
        elif c.role == "measure":
            fmt = FORMAT_STRINGS["currency"] if c.money else ("#,0" if c.kind == "int" else "#,0.00")
            out.append(Column(c.name, dtype, source_column=c.name, format_string=fmt, summarize_by="sum"))
        elif c.role == "attribute":
            out.append(Column(c.name, dtype, source_column=c.name, format_string="0"))
        else:
            out.append(Column(c.name, dtype, source_column=c.name))
    return out


def _date_table(p: DatasetProfile) -> Table:
    y0, y1 = int(p.date_min[:4]), int(p.date_max[:4])
    return Table(DATE_TABLE, [
        Column("Date", "dateTime", source_column="Date", is_key=True, format_string="Short Date"),
        Column("Year", "int64", expression=f"YEAR('{DATE_TABLE}'[Date])", format_string="0"),
        Column("Month Number", "int64", expression=f"MONTH('{DATE_TABLE}'[Date])", format_string="0", hidden=True),
        Column("Month", "string", expression=f"FORMAT('{DATE_TABLE}'[Date], \"MMM\")", sort_by_column="Month Number"),
        Column("Year-Month", "string", expression=f"FORMAT('{DATE_TABLE}'[Date], \"yyyy-MM\")"),
    ], calculated_expression=f"CALENDAR(DATE({y0}, 1, 1), DATE({y1}, 12, 31))", data_category="Time")


def semantic_model(spec: ReportSpec, p: DatasetProfile, server: str, database: str) -> SemanticModel:
    tables = []
    for name, t in p.tables.items():
        ms = [Measure(m.name, render(m, spec), FORMAT_STRINGS[m.format], m.folder) for m in spec.measures if m.table == name]
        tables.append(Table(name, _columns(t), measures=ms))
    rels = [Relationship(t.name, col, ref, p.table(ref).by_role("key")[0].name)
            for t in p.tables.values() for col, ref in sorted(t.fks.items())
            if ref in p.tables and p.table(ref).by_role("key")]
    if p.date_min:
        tables.append(_date_table(p))
        for f in p.facts:
            for i, c in enumerate(f.by_role("date")):
                rels.append(Relationship(f.name, c.name, DATE_TABLE, "Date", active=i == 0))
    return SemanticModel(spec.name, tables, rels, server=server, database=database)


def _ref(spec: ReportSpec, mid: str) -> FieldRef:
    m = spec.measure(mid)
    return FieldRef(m.table, m.name, "measure")


def _visual(spec: ReportSpec, v: VisualSpec, box) -> Visual:  # noqa: ANN001
    cat = [FieldRef(v.category.table, v.category.column)] if v.category else []
    ms = [_ref(spec, mid) for mid in v.measures]
    if v.kind == "card":
        roles = {"Values": ms}
    elif v.kind == "slicer":
        roles = {"Values": cat}
    elif v.kind == "table":
        roles = {"Values": cat + ms}
    else:
        roles = {"Category": cat, "Y": ms}
    sort = Sort(ms[0]) if v.sort_desc and ms else None
    return Visual(VISUAL_TYPES[v.kind], roles, title=v.title, x=round(box.x, 1), y=round(box.y, 1),
                  width=round(box.w, 1), height=round(box.h, 1), sort=sort)


def report(spec: ReportSpec) -> Report:
    theme = json.loads(THEME_FILE.read_text(encoding="utf-8")) if THEME_FILE.exists() else None
    pages = [Page(pg.name, [_visual(spec, v, box) for v, box in layout(pg)]) for pg in spec.pages]
    return Report(spec.name, pages, theme=theme)
