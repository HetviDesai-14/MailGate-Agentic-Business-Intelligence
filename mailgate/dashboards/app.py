"""Streamlit dashboard rendered from a ReportSpec (the fallback when Power BI is not available).

    streamlit run mailgate/dashboards/app.py

Configuration (environment variables):
    MAILGATE_DASHBOARD_SPEC     path to a spec.json (default: the newest one under the reports folder)
    MAILGATE_DASHBOARD_SOURCE   sql (default: the SQL Server in .env) | synthetic (seeded data, no database)

The page shows the same KPIs, charts and tables as the generated Power BI report, computed in Python
from the same measure templates. It only reads data. Streamlit binds to localhost by default here
(see .streamlit/config.toml); do not expose it without authentication.
"""
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import streamlit as st

from mailgate.dashboards.data import DashboardData
from mailgate.report.profile import label_of, profile_dataset
from mailgate.report.spec import ReportSpec
from mailgate.settings import get_settings


def fmt(v: Decimal | None, kind: str) -> str:
    if v is None:
        return "–"
    if kind == "currency":
        return f"${v:,.0f}"
    if kind == "percent":
        return f"{v * 100:.1f}%"
    if kind == "integer":
        return f"{v:,.0f}"
    return f"{v:,.2f}"


def plain(v: object) -> object:
    return float(v) if isinstance(v, Decimal) else v


def newest_spec() -> Path | None:
    specs = sorted(Path(get_settings().reports_dir).glob("*/spec.json"), key=lambda p: p.stat().st_mtime)
    return specs[-1] if specs else None


@st.cache_resource
def load(spec_path: str, source: str):  # noqa: ANN201
    spec = ReportSpec.model_validate_json(Path(spec_path).read_text(encoding="utf-8"))
    if source == "synthetic":
        from mailgate.schema import snapshot
        from mailgate.validate.reference import MemoryReference

        targets = snapshot.load(Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "dbo_schema.json")
        ref = MemoryReference.from_synthetic()
    else:
        from mailgate.db.engine import make_engine
        from mailgate.schema.reflect import reflect_schema
        from mailgate.validate.reference import SqlReference

        engine = make_engine(get_settings())
        targets = reflect_schema(engine)
        ref = SqlReference(engine, targets)
    profile = profile_dataset(targets, ref)
    return spec, profile, {t: ref.rows(t) for t in targets}


def render_chart(c, height: int = 320) -> None:  # noqa: ANN001
    data = [{k: plain(v) for k, v in r.items()} for r in c.rows]
    st.markdown(f"**{c.title}**")
    if not data:
        st.caption("no data")
        return
    if c.kind == "table":
        st.dataframe(data, hide_index=True, use_container_width=True)
        return
    if c.kind == "donut":
        st.vega_lite_chart({"data": {"values": data}, "mark": {"type": "arc", "innerRadius": 60},
                            "encoding": {"theta": {"field": c.series[0], "type": "quantitative"},
                                         "color": {"field": c.category, "type": "nominal"}}},
                           use_container_width=True)
        return
    long = [{c.category: r[c.category], "measure": s, "value": r[s]} for r in data for s in c.series]
    mark = {"line": "line", "column": "bar", "bar": "bar"}[c.kind]
    x = {"field": c.category, "type": "ordinal", "sort": None}
    y = {"field": "value", "type": "quantitative", "title": ", ".join(c.series)}
    enc = {"x": y, "y": x} if c.kind == "bar" else {"x": x, "y": y}
    enc["color"] = {"field": "measure", "type": "nominal"}
    if c.kind == "column" and len(c.series) > 1:
        enc["xOffset"] = {"field": "measure"}
    st.vega_lite_chart({"data": {"values": long}, "mark": {"type": mark, "tooltip": True}, "encoding": enc,
                        "height": height}, use_container_width=True)


def main() -> None:
    st.set_page_config(page_title="MailGate dashboard", layout="wide")
    spec_path = os.environ.get("MAILGATE_DASHBOARD_SPEC") or (str(newest_spec()) if newest_spec() else "")
    if not spec_path or not Path(spec_path).exists():
        st.error("No report spec found. Approve a batch (or run python -m mailgate.report generate) first.")
        return
    spec, profile, rows = load(spec_path, os.environ.get("MAILGATE_DASHBOARD_SOURCE", "sql"))
    d = DashboardData(spec, profile, rows)
    st.title(spec.name.replace("_", " "))
    st.caption(f"Dataset version {spec.dataset_version[:12]} · designed by {spec.designer} · "
               "the same report spec as the generated Power BI project")
    tabs = st.tabs([p.name for p in spec.pages])
    for tab, page in zip(tabs, spec.pages, strict=True):
        with tab:
            slicer = next((v for v in page.visuals if v.kind == "slicer"), None)
            filtered = rows
            if slicer:
                options = ["All"] + [str(c) for c in d.categories(slicer.category)]
                pick = st.selectbox(label_of(slicer.category.column), options, key=f"slicer-{page.name}")
                if pick != "All":
                    value = next(c for c in d.categories(slicer.category) if str(c) == pick)
                    filtered = d.filtered(slicer.category, value)
            cards = [v for v in page.visuals if v.kind == "card"]
            if cards:
                for col, v in zip(st.columns(len(cards)), cards, strict=True):
                    cell = d.card(v, filtered)
                    col.metric(cell.title, fmt(cell.value, cell.format), help=cell.note or None)
            charts = [v for v in page.visuals if v.kind not in ("card", "slicer")]
            for i in range(0, len(charts), 2):
                cols = st.columns(2) if len(charts) - i > 1 else [st.container()]
                for col, v in zip(cols, charts[i:i + 2], strict=False):
                    with col:
                        render_chart(d.chart(v, filtered))


main()
