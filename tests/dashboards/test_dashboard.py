"""Day 17: the Streamlit fallback computes the same numbers as the report's measures."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from mailgate.dashboards.data import DashboardData
from mailgate.report.check import check_spec
from mailgate.report.designer import RulesDesigner
from mailgate.report.profile import profile_dataset
from mailgate.report.spec import FieldSpec
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def setup():
    targets = snapshot.load(ROOT / "tests" / "fixtures" / "dbo_schema.json")
    ref = MemoryReference.from_synthetic()
    p = profile_dataset(targets, ref)
    spec = check_spec(RulesDesigner().design(p, "MailGate_Report"), p).spec
    rows = {t: ref.rows(t) for t in targets}
    return spec, p, rows, DashboardData(spec, p, rows)


def _visual(spec, title):
    return next(v for pg in spec.pages for v in pg.visuals if v.title == title)


def test_cards_match_the_data(setup):
    spec, _, rows, d = setup
    total = sum(Decimal(str(r["SalePrice"])) for r in rows["Sale"])
    assert d.card(_visual(spec, "Total Sale Price")).value == total
    assert d.card(_visual(spec, "Sale Count")).value == len(rows["Sale"])
    yoy = d.card(_visual(spec, "Sale Price YoY %"))
    assert d.year == 2025 and yoy.note == "2025 vs 2024" and yoy.value is not None


def test_categories_follow_foreign_keys_and_add_up(setup):
    spec, _, rows, d = setup
    by_region = d.chart(_visual(spec, "Top Region by Total Sale Price"))
    assert len(by_region.rows) == 5
    assert sum(r["Total Sale Price"] for r in by_region.rows) == sum(Decimal(str(r["SalePrice"])) for r in rows["Sale"])
    assert [r["Total Sale Price"] for r in by_region.rows] == sorted((r["Total Sale Price"] for r in by_region.rows), reverse=True)
    trend = d.chart(_visual(spec, "Total Sale Price Trend"))
    assert trend.rows[0]["Year-Month"] == "2023-01" and len(trend.rows) == 36


def test_slicer_filters_both_facts_like_power_bi_relationships(setup):
    spec, _, rows, d = setup
    region = FieldSpec(table="Region", column="RegionName")
    name = rows["Region"][0]["RegionName"]
    rid = rows["Region"][0]["RegionID"]
    dealers = {r["DealershipID"] for r in rows["Dealership"] if r["RegionID"] == rid}
    sub = d.filtered(region, name)
    assert {r["DealershipID"] for r in sub["Sale"]} <= dealers and len(sub["Sale"]) > 0
    assert all(r["RegionID"] == rid for r in sub["RegionalTarget"])
    assert len(sub["Vehicle"]) == len(rows["Vehicle"])  # not reachable from Region: not filtered
    actual = sum(Decimal(str(r["SalePrice"])) for r in sub["Sale"])
    target = sum(Decimal(str(r["TargetRevenue"])) for r in sub["RegionalTarget"])
    assert d.card(_visual(spec, "Revenue Attainment %"), sub).value == actual / target


def test_streamlit_app_renders_every_page(setup, tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    spec = setup[0]
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(json.loads(spec.model_dump_json())), encoding="utf-8")
    monkeypatch.setenv("MAILGATE_DASHBOARD_SPEC", str(path))
    monkeypatch.setenv("MAILGATE_DASHBOARD_SOURCE", "synthetic")
    at = AppTest.from_file(str(ROOT / "mailgate" / "dashboards" / "app.py"), default_timeout=120).run()
    assert not at.exception, at.exception
    assert [t.label for t in at.tabs] == [p.name for p in spec.pages]
    assert [m.label for m in at.metric][:5] == [v.title for v in spec.pages[0].visuals if v.kind == "card"]
    assert at.metric[0].value.startswith("$")
    at.selectbox[0].select(at.selectbox[0].options[1]).run()
    assert not at.exception
