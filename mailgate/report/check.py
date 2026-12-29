"""Validate a ReportSpec against the profile before any file is written.

Problems are repaired by dropping the offending visual or measure; what was dropped is reported.
A spec that ends with no KPI card is refused.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .designer import TREND
from .profile import DatasetProfile
from .spec import ReportSpec

MAX_CATEGORIES = {"bar": 30, "column": 30, "donut": 8, "slicer": 50, "table": 200}
ROLES_NEED_MEASURE = {"card", "line", "column", "bar", "donut", "table"}


@dataclass
class SpecCheck:
    spec: ReportSpec
    dropped: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return any(v.kind == "card" for p in self.spec.pages for v in p.visuals)


def check_spec(spec: ReportSpec, p: DatasetProfile) -> SpecCheck:
    dropped: list[str] = []
    measures: dict = {}
    reasons: dict[str, str] = {}
    pending = list(spec.measures)
    changed = True
    while changed:  # dependencies may appear in any order: accept a measure once its arguments are accepted
        changed = False
        for m in list(pending):
            why = _problem(m, p, measures)
            if why is None:
                measures[m.id] = m
                pending.remove(m)
                changed = True
            else:
                reasons[m.id] = why
    for m in pending:
        dropped.append(f"measure {m.name}: {reasons[m.id]}")
    measures = {m.id: measures[m.id] for m in spec.measures if m.id in measures}
    names = [m.name for m in measures.values()]
    if len(names) != len(set(names)):
        raise ValueError("measure names must be unique")
    return _check_pages(spec, p, measures, dropped)


def _problem(m, p: DatasetProfile, accepted: dict) -> str | None:  # noqa: ANN001
    why = None
    if m.table not in p.tables:
        why = f"unknown table {m.table}"
    elif m.template in ("sum", "average", "distinct_count"):
        c = p.table(m.table).column(m.column or "")
        if c is None:
            why = f"unknown column {m.table}.{m.column}"
        elif m.template != "distinct_count" and c.role != "measure":
            why = f"{m.column} is not a number to add up"
    elif m.template in ("ratio", "attainment", "yoy_pct", "previous_year"):
        need = 1 if m.template == "previous_year" else 2
        if len(m.args) != need or any(a not in accepted for a in m.args):
            why = "depends on a missing measure"
        elif m.template == "previous_year" and not p.date_min:
            why = "no dates for time intelligence"
    return why


def _check_pages(spec: ReportSpec, p: DatasetProfile, measures: dict, dropped: list[str]) -> SpecCheck:  # noqa: C901
    pages = []
    for page in spec.pages:
        keep = []
        for v in page.visuals:
            why = None
            if v.kind in ROLES_NEED_MEASURE and not v.measures:
                why = "no measure"
            elif any(mid not in measures for mid in v.measures):
                why = "uses a dropped or unknown measure"
            elif v.kind == "card" and len(v.measures) != 1:
                why = "a card shows exactly one measure"
            elif v.kind != "card" and v.category is None:
                why = "no category field"
            elif v.category is not None:
                if v.category == TREND:
                    if not p.date_min:
                        why = "no dates for a trend"
                    elif v.kind != "line":
                        why = "the date axis is for line charts"
                elif v.category.table not in p.tables or p.table(v.category.table).column(v.category.column) is None:
                    why = f"unknown field {v.category.table}.{v.category.column}"
                else:
                    c = p.table(v.category.table).column(v.category.column)
                    if c.role in ("key", "fk", "measure", "identifier"):
                        why = f"{c.name} is not a category"
                    elif c.distinct > MAX_CATEGORIES.get(v.kind, 30):
                        why = f"{c.distinct} categories is too many for a {v.kind}"
                    elif v.kind == "line":
                        why = "line charts need the date axis"
            if why:
                dropped.append(f"{page.name} / {v.title}: {why}")
            else:
                keep.append(v)
        if any(v.kind != "slicer" for v in keep):
            pages.append(page.model_copy(update={"visuals": keep}))
    used = {mid for pg in pages for v in pg.visuals for mid in v.measures}
    need, todo = set(used), list(used)
    while todo:
        for dep in measures[todo.pop()].args:
            if dep not in need:
                need.add(dep)
                todo.append(dep)
    out = spec.model_copy(update={"measures": [m for m in measures.values() if m.id in need], "pages": pages})
    return SpecCheck(out, dropped)
