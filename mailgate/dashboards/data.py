"""Compute every card, chart and table of a ReportSpec in plain Python (no Streamlit needed).

Measures come from the same template catalog as the DAX (mailgate.report.dax.Evaluator). Filters
follow the foreign keys like Power BI relationships: a category or slicer on Region filters Sale
through Dealership, and RegionalTarget directly. A table that cannot reach the category is not
filtered by it, which is also what Power BI does.

Time intelligence (previous year, YoY %) needs an explicit year here: the latest year in the data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from mailgate.report.dax import DATE_TABLE, Evaluator
from mailgate.report.profile import DatasetProfile
from mailgate.report.spec import FieldSpec, ReportSpec, VisualSpec

ALL = object()  # "this table is not filtered by that field"


def _month(v: object) -> str | None:
    if isinstance(v, date):
        return f"{v.year:04d}-{v.month:02d}"
    if isinstance(v, str) and len(v) >= 7:
        return v[:7]
    return None


@dataclass
class Cell:
    title: str
    value: Decimal | None
    format: str
    note: str = ""


@dataclass
class Chart:
    kind: str
    title: str
    category: str
    series: list[str]  # measure names
    rows: list[dict]  # [{category: value, <measure name>: value, ...}]
    formats: dict[str, str] = field(default_factory=dict)


class DashboardData:
    def __init__(self, spec: ReportSpec, profile: DatasetProfile, rows: dict[str, list[dict]]) -> None:
        self.spec, self.p, self.rows = spec, profile, rows
        self.date_col = {f.name: f.by_role("date")[0].name for f in profile.facts if f.by_role("date")}
        self.ev = Evaluator(spec, self.date_col)
        self._index: dict[str, dict] = {}
        years = [r[self.date_col[t]].year for t in self.date_col if t in rows for r in rows[t]
                 if isinstance(r.get(self.date_col[t]), date) and not profile.table(t).is_target]
        self.year = max(years) if years else None

    # -------------------------------------------------------------- filtering along foreign keys

    def _by_key(self, table: str) -> dict:
        if table not in self._index:
            key = self.p.table(table).by_role("key")
            self._index[table] = {r[key[0].name]: r for r in self.rows.get(table, [])} if key else {}
        return self._index[table]

    def value_of(self, table: str, row: dict, f: FieldSpec) -> object:
        """The value of field f for a row of `table`, following foreign keys; ALL if unreachable."""
        if f.table == DATE_TABLE:
            dc = self.date_col.get(table)
            return ALL if dc is None else _month(row.get(dc))
        path = self.p.reachable(table).get(f.table)
        if path is None:
            return ALL
        cur, r = table, row
        for nxt in path[1:]:
            fk = next((c for c, ref in self.p.table(cur).fks.items() if ref == nxt), None)
            r = self._by_key(nxt).get(r.get(fk)) if fk else None
            if r is None:
                return None
            cur = nxt
        return r.get(f.column)

    def filtered(self, f: FieldSpec | None, value: object, rows: dict[str, list[dict]] | None = None) -> dict:
        rows = self.rows if rows is None else rows
        if f is None or value is None:
            return rows
        out = {}
        for t, rs in rows.items():
            sample = self.value_of(t, rs[0], f) if rs else None
            out[t] = rs if sample is ALL else [r for r in rs if self.value_of(t, r, f) == value]
        return out

    def categories(self, f: FieldSpec) -> list:
        if f.table == DATE_TABLE:
            months = {_month(r.get(dc)) for t, dc in self.date_col.items() for r in self.rows.get(t, [])}
            return sorted(m for m in months if m)
        return sorted({r.get(f.column) for r in self.rows.get(f.table, []) if r.get(f.column) is not None},
                      key=lambda v: str(v))

    # -------------------------------------------------------------- visuals

    def _value(self, mid: str, rows: dict) -> Decimal | None:
        m = self.spec.measure(mid)
        timed = m.template in ("previous_year", "yoy_pct")
        return self.ev.value(mid, rows, self.year if timed else None)

    def card(self, v: VisualSpec, rows: dict | None = None) -> Cell:
        m = self.spec.measure(v.measures[0])
        note = f"{self.year} vs {self.year - 1}" if m.template in ("previous_year", "yoy_pct") and self.year else ""
        return Cell(v.title, self._value(m.id, rows if rows is not None else self.rows), m.format, note)

    def chart(self, v: VisualSpec, rows: dict | None = None) -> Chart:
        rows = rows if rows is not None else self.rows
        names = [self.spec.measure(mid).name for mid in v.measures]
        groups: dict[str, dict | None] = {}  # table -> {category: rows}, or None if the field does not filter it
        for t, rs in rows.items():
            if rs and self.value_of(t, rs[0], v.category) is ALL:
                groups[t] = None
                continue
            g: dict = {}
            for r in rs:
                g.setdefault(self.value_of(t, r, v.category), []).append(r)
            groups[t] = g
        out = []
        for cat in self.categories(v.category):
            sub = {t: (rows[t] if g is None else g.get(cat, [])) for t, g in groups.items()}
            out.append({v.category.column: cat, **{n: self._value(mid, sub) for mid, n in zip(v.measures, names, strict=True)}})
        if v.sort_desc and names:
            out.sort(key=lambda r: (r[names[0]] is None, -(r[names[0]] or 0)))
        return Chart(v.kind, v.title, v.category.column, names, out,
                     {self.spec.measure(mid).name: self.spec.measure(mid).format for mid in v.measures})
