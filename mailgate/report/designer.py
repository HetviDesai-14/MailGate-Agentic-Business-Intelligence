"""Dashboard Intelligence: choose KPIs and visuals for the profiled dataset.

1. `candidates()` (deterministic) lists every measure the template catalog can build for the facts,
   and every chart that fits the data (the right field types, a readable number of categories).
2. A designer picks from those candidates:
   - `RulesDesigner`: a fixed ranking. Always available; needs no model.
   - `LlmDesigner`: the report_designer model chooses which KPIs and charts to show and in what
     order. It sees only schema metadata and counts, never row values or email text, and can only
     answer with candidate ids. Anything else is discarded and the rules decide.
Titles, DAX, layout and files are produced by code in every case.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, create_model

from mailgate.llm.factory import StructuredLLM

from .profile import COUNT_WORDS, TARGET_WORDS, DatasetProfile, TableProfile, label_of, words
from .spec import FieldSpec, MeasureSpec, PageSpec, ReportSpec, VisualSpec

TREND = FieldSpec(table="Date", column="Year-Month")
MAX_KPIS, MAX_CHARTS_PER_PAGE = 5, 4
RATE_WORDS = {"discount", "rebate", "cost", "margin", "refund", "return", "returns"}


@dataclass
class Candidates:
    measures: list[MeasureSpec]
    kpis: list[str]  # measure ids, best first
    charts: dict[str, VisualSpec]  # chart id -> visual, best first (dict keeps order)
    target_charts: list[str] = field(default_factory=list)
    slicer: FieldSpec | None = None

    def measure(self, mid: str) -> MeasureSpec:
        return next(m for m in self.measures if m.id == mid)


def _primary(t: TableProfile) -> str | None:
    ms = t.by_role("measure")
    money = [c for c in ms if c.money]
    pool = money or ms
    return max(pool, key=lambda c: (c.total or 0, c.name)).name if pool else None


def _target_label(name: str) -> str:
    kept = [w for w in label_of(name).split() if w.lower() not in TARGET_WORDS]
    return " ".join(kept) or label_of(name)


def candidates(p: DatasetProfile) -> Candidates:  # noqa: C901 - one readable pass over the facts
    measures: list[MeasureSpec] = []
    kpis: list[str] = []
    actuals = sorted((t for t in p.facts if not t.is_target), key=lambda t: (-t.rows, t.name))
    targets = sorted((t for t in p.facts if t.is_target), key=lambda t: t.name)

    def add(m: MeasureSpec) -> str:
        if all(x.id != m.id for x in measures) and all(x.name != m.name for x in measures):
            measures.append(m)
        return m.id

    primary: dict[str, str | None] = {}
    for f in actuals + targets:
        pc = primary[f.name] = _primary(f)
        if not f.is_target:
            cnt = add(MeasureSpec(id=f"{f.name}.count", name=f"{label_of(f.name)} Count", table=f.name,
                                  template="count", format="integer"))
        for c in f.by_role("measure"):
            fmt = "currency" if c.money else ("integer" if c.kind == "int" else "decimal")
            add(MeasureSpec(id=f"{f.name}.total.{c.name}", name=f"Total {label_of(c.name)}", table=f.name,
                            template="sum", column=c.name, format=fmt, folder="Targets" if f.is_target else "KPIs"))
        if f.is_target or pc is None:
            continue
        pcol = f.column(pc)
        total = f"{f.name}.total.{pc}"
        avg = add(MeasureSpec(id=f"{f.name}.avg.{pc}", name=f"Avg {label_of(pc)}", table=f.name,
                              template="average", column=pc, format="currency" if pcol.money else "decimal"))
        py = add(MeasureSpec(id=f"{f.name}.py.{pc}", name=f"{label_of(pc)} PY", table=f.name,
                             template="previous_year", args=[total], format="currency" if pcol.money else "decimal",
                             folder="Time"))
        yoy = add(MeasureSpec(id=f"{f.name}.yoy.{pc}", name=f"{label_of(pc)} YoY %", table=f.name,
                              template="yoy_pct", args=[total, py], format="percent", folder="Time"))
        rates = []
        for c in f.by_role("measure"):
            if c.name != pc and c.money and set(words(c.name)) & RATE_WORDS:
                rates.append(add(MeasureSpec(id=f"{f.name}.rate.{c.name}", name=f"{label_of(c.name)} Rate",
                                             table=f.name, template="ratio",
                                             args=[f"{f.name}.total.{c.name}", total], format="percent")))
        kpis += [total, cnt, avg, yoy]
        # attainment against target facts that share a dimension with this fact
        reach = p.reachable(f.name)
        for t in targets:
            if not set(t.fks.values()) & set(reach):
                continue
            for c in sorted(t.by_role("measure"), key=lambda x: (not x.money, x.name)):  # money first
                actual = total if c.money else (cnt if c.count_like or set(words(c.name)) & COUNT_WORDS else None)
                if actual is None:
                    continue
                kpis.append(add(MeasureSpec(id=f"{t.name}.attain.{c.name}", name=f"{_target_label(c.name)} Attainment %",
                                            table=t.name, template="attainment",
                                            args=[actual, f"{t.name}.total.{c.name}"], format="percent",
                                            folder="Targets")))
        kpis += rates
        # then the totals of the fact's other measures, counts (units, quantity) before money
        others = [c for c in f.by_role("measure") if c.name != pc]
        kpis += [f"{f.name}.total.{c.name}" for c in sorted(others, key=lambda c: (not c.count_like, c.money, c.name))]

    charts: dict[str, VisualSpec] = {}
    target_charts: list[str] = []
    slicer = None
    if actuals:
        f = actuals[0]
        pc = primary[f.name]
        total, cnt = (f"{f.name}.total.{pc}" if pc else None), f"{f.name}.count"
        main = total or cnt
        main_name = next(m.name for m in measures if m.id == main)
        reach = p.reachable(f.name)
        fields = []  # (distinct, table, column, role)
        for tname in reach:
            for c in p.table(tname).columns:
                if c.role in ("dimension", "label") or (c.role == "attribute" and c.distinct <= 12):
                    if 2 <= c.distinct <= 30:
                        fields.append((c.distinct, tname, c.name, c.role))
        fields.sort(key=lambda x: (x[0], x[1], x[2]))
        shared = [x for x in fields if targets and any(x[1] in p.reachable(t.name) for t in targets)]
        pool = shared or fields
        if pool:  # the name column of a small dimension table filters best (Region, Store), then the fewest values
            d, tn, cn, _ = min(pool, key=lambda x: (not (x[3] == "label" and x[0] <= 12), x[0], x[1], x[2]))
            slicer = FieldSpec(table=tn, column=cn)
        if p.date_min:
            charts["trend"] = VisualSpec(kind="line", title=f"{main_name} Trend", category=TREND, measures=[main])
        for d, tn, cn, role in fields:
            fs, lbl = FieldSpec(table=tn, column=cn), label_of(cn)
            if role == "label":
                charts[f"top.{tn}.{cn}"] = VisualSpec(kind="bar", title=f"Top {label_of(tn)} by {main_name}",
                                                      category=fs, measures=[main], sort_desc=True)
            if d <= 12:
                charts[f"count.{tn}.{cn}"] = VisualSpec(kind="column", title=f"{label_of(cnt.split('.')[0])} Count by {lbl}",
                                                        category=fs, measures=[cnt], sort_desc=True)
            if d <= 6:
                charts[f"share.{tn}.{cn}"] = VisualSpec(kind="donut", title=f"Share by {lbl}", category=fs, measures=[cnt])
            if d <= 30 and role != "label":
                cols = [m for m in (main, cnt, f"{f.name}.avg.{pc}" if pc else None) if m]
                charts[f"table.{tn}.{cn}"] = VisualSpec(kind="table", title=f"{lbl} Performance", category=fs,
                                                        measures=cols, sort_desc=True)
        attain = [m for m in measures if m.template == "attainment" and m.args[0] == main]
        if attain and slicer:
            a = attain[0]
            target_total = a.args[1]
            charts["target.vs"] = VisualSpec(kind="column", title=f"{main_name} vs Target by {label_of(slicer.column)}",
                                             category=slicer, measures=[main, target_total])
            charts["target.table"] = VisualSpec(kind="table", title=f"{label_of(slicer.column)} Attainment",
                                                category=slicer, measures=[main, target_total, a.id], sort_desc=True)
            charts["target.trend"] = VisualSpec(kind="line", title=f"{a.name} Trend", category=TREND, measures=[a.id])
            target_charts = ["target.vs", "target.table", "target.trend"]
    return Candidates(measures, list(dict.fromkeys(kpis)), charts, target_charts, slicer)


def _measures_used(c: Candidates, kpis: list[str], visuals: list[VisualSpec]) -> list[MeasureSpec]:
    """The chosen measures plus every measure they depend on, in catalog order."""
    need: set[str] = set(kpis) | {m for v in visuals for m in v.measures}
    todo = list(need)
    while todo:
        for dep in c.measure(todo.pop()).args:
            if dep not in need:
                need.add(dep)
                todo.append(dep)
    return [m for m in c.measures if m.id in need]


def assemble(c: Candidates, p: DatasetProfile, name: str, designer: str, kpis: list[str],
             overview: list[str], extra: list[str]) -> ReportSpec:
    slicer = [VisualSpec(kind="slicer", title=label_of(c.slicer.column), category=c.slicer)] if c.slicer else []
    cards = [VisualSpec(kind="card", title=c.measure(k).name, measures=[k]) for k in kpis[:MAX_KPIS]]
    pages = [PageSpec(name="Overview", visuals=slicer + cards + [c.charts[i] for i in overview[:MAX_CHARTS_PER_PAGE]])]
    if c.target_charts:
        pages.append(PageSpec(name="Targets", visuals=slicer + [c.charts[i] for i in c.target_charts]))
    rest = [i for i in extra if i not in overview and i not in c.target_charts][:MAX_CHARTS_PER_PAGE]
    if rest:
        pages.append(PageSpec(name="Breakdown", visuals=slicer + [c.charts[i] for i in rest]))
    visuals = [v for pg in pages for v in pg.visuals]
    return ReportSpec(name=name, dataset_version=p.digest, designer=designer,
                      measures=_measures_used(c, kpis[:MAX_KPIS], visuals), pages=pages)


class RulesDesigner:
    name = "rules"

    def design(self, p: DatasetProfile, report_name: str) -> ReportSpec:
        c = candidates(p)
        ids = [i for i in c.charts if i not in c.target_charts]
        overview, seen_tables, seen_kinds = [], set(), set()
        for i in ids:  # the trend first, then one chart per kind, preferring tables not shown yet
            v = c.charts[i]
            if len(overview) == MAX_CHARTS_PER_PAGE:
                break
            if v.kind == "table" or v.kind in seen_kinds:
                continue
            if v.category and v.category.table in seen_tables and v.kind != "line":
                continue
            overview.append(i)
            seen_kinds.add(v.kind)
            if v.category:
                seen_tables.add(v.category.table)
        used = {(c.charts[i].category.table, c.charts[i].category.column) for i in overview if c.charts[i].category}
        extra, tables = [], 0
        # breakdown: the largest lists first (top-N bars), then fields not shown yet, at most two tables
        rest = sorted((i for i in ids if i not in overview),
                      key=lambda i: (c.charts[i].kind != "bar", c.charts[i].kind == "table", ids.index(i)))
        for i in rest:
            v = c.charts[i]
            key = (v.category.table, v.category.column) if v.category else None
            if key in used or (v.kind == "table" and tables == 2):
                continue
            extra.append(i)
            used.add(key)
            tables += v.kind == "table"
        return assemble(c, p, report_name, self.name, c.kpis, overview, extra)


# ------------------------------------------------------------------ LLM designer


def describe(p: DatasetProfile, c: Candidates) -> str:
    """What the model sees: schema metadata, counts and the candidate ids. No row values."""
    lines = ["TABLES"]
    for t in p.tables.values():
        kind = "target fact" if t.is_target else ("fact" if t.is_fact else "dimension")
        cols = ", ".join(f"{x.name} ({x.role}, {x.distinct} distinct)" for x in t.columns if x.role not in ("key", "fk"))
        lines.append(f"- {t.name}: {kind}, {t.rows} rows; {cols}")
    lines.append("\nKPI CANDIDATES (id: name)")
    lines += [f"- {k}: {c.measure(k).name}" for k in c.kpis]
    lines.append("\nCHART CANDIDATES (id: kind, title)")
    lines += [f"- {i}: {v.kind}, {v.title}" for i, v in c.charts.items() if i not in c.target_charts]
    return "\n".join(lines)


INSTRUCTION = (
    "You design a business dashboard for the dataset described in the data block. Choose from the "
    "candidate ids only. kpis: up to 5 KPI ids for the headline cards, most important first. overview: up "
    "to 4 chart ids for the first page: start with the trend if there is one, then charts that answer "
    "different questions (different tables or kinds). extra: up to 4 more chart ids for a breakdown page."
)


class LlmDesigner:
    def __init__(self, llm: StructuredLLM, fallback: RulesDesigner | None = None) -> None:
        self.llm = llm
        self.fallback = fallback or RulesDesigner()
        self.name = llm.name
        self.last_used_fallback = False

    def design(self, p: DatasetProfile, report_name: str, thread_id: str | None = None) -> ReportSpec:
        c = candidates(p)
        chart_ids = [i for i in c.charts if i not in c.target_charts]
        self.last_used_fallback = True
        if not c.kpis or not chart_ids:
            return self.fallback.design(p, report_name)
        K = Literal[tuple(c.kpis)]  # type: ignore[valid-type]
        V = Literal[tuple(chart_ids)]  # type: ignore[valid-type]
        Choice = create_model("DashboardChoice", __base__=BaseModel,
                              kpis=(list[K], Field(min_length=1, max_length=MAX_KPIS)),
                              overview=(list[V], Field(min_length=1, max_length=MAX_CHARTS_PER_PAGE)),
                              extra=(list[V], Field(default_factory=list, max_length=MAX_CHARTS_PER_PAGE)))
        out = self.llm.ask(INSTRUCTION, describe(p, c), Choice, thread_id)
        if out is None:
            return self.fallback.design(p, report_name)
        kpis = list(dict.fromkeys(out.kpis))
        overview = list(dict.fromkeys(out.overview))
        extra = [i for i in dict.fromkeys(out.extra) if i not in overview]
        self.last_used_fallback = False
        return assemble(c, p, report_name, self.name, kpis, overview, extra)
