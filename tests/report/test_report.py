"""Days 14-16: the report generation agent, from profile to a verified Power BI project."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.agent.tools import PermissionDenied, ToolContext
from mailgate.bench.truth import TruthPlanner
from mailgate.llm.factory import MemoryLlmLog, RoleConfig, StructuredLLM
from mailgate.powerbi.verify import verify_project
from mailgate.report.build import report, semantic_model
from mailgate.report.check import check_spec
from mailgate.report.dax import Evaluator, render
from mailgate.report.designer import LlmDesigner, RulesDesigner, candidates, describe
from mailgate.report.factory import memory_report_agent
from mailgate.report.layout import GAP, H, W, layout
from mailgate.report.profile import profile_dataset, words
from mailgate.report.spec import FieldSpec, PageSpec, VisualSpec
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference
from tests.llm.fakes import FakeChat

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "tests" / "fixtures" / "dbo_schema.json"


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def seeded():
    return MemoryReference.from_synthetic()


@pytest.fixture(scope="module")
def profile(targets, seeded):
    return profile_dataset(targets, seeded)


def _fresh(seeded):
    return MemoryReference({t: list(rows) for t, rows in seeded.tables.items()})


def _digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(folder).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def test_words_split_names():
    assert words("SalePrice") == ["sale", "price"] and words("VIN") == ["vin"] and words("Target_Month") == ["target", "month"]


def test_profile_finds_facts_targets_dimensions_and_labels_from_schema_and_data(profile):
    facts = {t.name for t in profile.facts}
    assert facts == {"Sale", "RegionalTarget"}
    assert profile.table("RegionalTarget").is_target and not profile.table("Sale").is_target
    sale = profile.table("Sale")
    assert sale.column("SaleID").role == "key" and sale.column("DealershipID").role == "fk"
    assert sale.column("SalePrice").role == "measure" and sale.column("SalePrice").money
    assert sale.column("PaymentType").role == "dimension"
    assert profile.table("Region").label.name == "RegionName"
    assert profile.table("Vehicle").column("VIN").role == "identifier"  # fixed-length code: never charted
    assert profile.table("Vehicle").column("ModelYear").role == "attribute"
    assert profile.table("Customer").column("Email").role == "identifier"
    assert profile.date_min == "2023-01-01" and profile.date_max == "2025-12-31"
    assert "Region" in profile.reachable("Sale")  # via Dealership


def test_profile_digest_changes_with_the_data(targets, seeded, profile):
    ref = _fresh(seeded)
    assert profile_dataset(targets, ref).digest == profile.digest
    ref.tables["Region"] = ref.tables["Region"] + [{"RegionID": 99, "RegionName": "Test", "Country": "X"}]
    ref.invalidate()
    assert profile_dataset(targets, ref).digest != profile.digest


def test_rules_design_is_checked_and_complete(profile):
    spec = RulesDesigner().design(profile, "MailGate_Report")
    res = check_spec(spec, profile)
    assert res.ok and res.dropped == []
    assert [p.name for p in res.spec.pages] == ["Overview", "Targets", "Breakdown"]
    cards = [v.title for v in res.spec.pages[0].visuals if v.kind == "card"]
    assert cards == ["Total Sale Price", "Sale Count", "Avg Sale Price", "Sale Price YoY %", "Revenue Attainment %"]
    kinds = {v.kind for p in res.spec.pages for v in p.visuals}
    assert {"slicer", "card", "line", "column", "bar", "donut", "table"} <= kinds
    names = [m.name for m in res.spec.measures]
    assert len(names) == len(set(names))


def test_dax_comes_from_templates(profile):
    spec = RulesDesigner().design(profile, "R")
    dax = {m.name: render(m, spec) for m in spec.measures}
    assert dax["Total Sale Price"] == "SUM('Sale'[SalePrice])"
    assert dax["Sale Count"] == "COUNTROWS('Sale')"
    assert dax["Sale Price PY"] == "CALCULATE([Total Sale Price], SAMEPERIODLASTYEAR('Date'[Date]))"
    assert dax["Sale Price YoY %"] == "DIVIDE([Total Sale Price] - [Sale Price PY], [Sale Price PY])"
    assert dax["Revenue Attainment %"] == "DIVIDE([Total Sale Price], [Total Target Revenue])"


def test_python_evaluation_matches_the_data(profile, seeded):
    spec = RulesDesigner().design(profile, "R")
    ev = Evaluator(spec, {"Sale": "SaleDate", "RegionalTarget": "TargetMonth"})
    rows = seeded.tables
    total = sum(Decimal(str(r["SalePrice"])) for r in rows["Sale"])
    target = sum(Decimal(str(r["TargetRevenue"])) for r in rows["RegionalTarget"])
    assert ev.value("Sale.total.SalePrice", rows) == total
    assert ev.value("Sale.count", rows) == len(rows["Sale"])
    assert ev.value("RegionalTarget.attain.TargetRevenue", rows) == total / target
    y25 = sum(Decimal(str(r["SalePrice"])) for r in rows["Sale"] if r["SaleDate"].year == 2025)
    y24 = sum(Decimal(str(r["SalePrice"])) for r in rows["Sale"] if r["SaleDate"].year == 2024)
    assert ev.value("Sale.yoy.SalePrice", rows, year=2025) == (y25 - y24) / y24
    assert ev.value("Sale.yoy.SalePrice", rows) is None  # needs an explicit year in Python
    assert ev.value("Sale.total.SalePrice", {"Sale": []}) is None  # blank, like DAX


def test_check_drops_what_does_not_fit_and_refuses_a_report_without_kpis(profile):
    spec = RulesDesigner().design(profile, "R")
    bad = [
        VisualSpec(kind="bar", title="cities", category=FieldSpec(table="Customer", column="City"), measures=["Sale.count"]),
        VisualSpec(kind="column", title="ghost", category=FieldSpec(table="Sale", column="Nope"), measures=["Sale.count"]),
        VisualSpec(kind="line", title="no dates", category=FieldSpec(table="Sale", column="PaymentType"), measures=["Sale.count"]),
        VisualSpec(kind="card", title="two", measures=["Sale.count", "Sale.total.SalePrice"]),
        VisualSpec(kind="column", title="unknown measure", category=FieldSpec(table="Sale", column="PaymentType"), measures=["x"]),
        VisualSpec(kind="donut", title="too many", category=FieldSpec(table="Dealership", column="DealershipName"), measures=["Sale.count"]),
    ]
    spec.pages[0].visuals += bad
    res = check_spec(spec, profile)
    assert len(res.dropped) == len(bad) and res.ok
    no_cards = spec.model_copy(update={"pages": [PageSpec(name="X", visuals=[v for v in spec.pages[0].visuals if v.kind != "card"])]})
    assert not check_spec(no_cards, profile).ok


@pytest.mark.parametrize("n_charts", [0, 1, 2, 3, 4])
@pytest.mark.parametrize("slicer", [True, False])
@pytest.mark.parametrize("n_cards", [0, 3, 5])
def test_layout_stays_on_the_canvas_without_overlaps(n_charts, slicer, n_cards):
    cat = FieldSpec(table="T", column="C")
    vs = ([VisualSpec(kind="slicer", title="s", category=cat)] if slicer else []) \
        + [VisualSpec(kind="card", title=f"k{i}", measures=["m"]) for i in range(n_cards)] \
        + [VisualSpec(kind="column", title=f"c{i}", category=cat, measures=["m"]) for i in range(n_charts)]
    boxes = [b for _, b in layout(PageSpec(name="p", visuals=vs))]
    assert len(boxes) == len(vs)
    for b in boxes:
        assert b.x >= 0 and b.y >= 0 and b.x + b.w <= W + 1e-6 and b.y + b.h <= H + 1e-6 and b.w > 50 and b.h > 50
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert a.x + a.w + GAP / 2 <= b.x or b.x + b.w + GAP / 2 <= a.x or a.y + a.h + GAP / 2 <= b.y or b.y + b.h + GAP / 2 <= a.y


def test_generated_project_verifies_is_deterministic_and_uses_only_desktop_proven_visuals(profile, tmp_path):
    spec = check_spec(RulesDesigner().design(profile, "MailGate_Report"), profile).spec
    paths = []
    for i in range(2):
        from mailgate.powerbi.project import write_project
        paths.append(write_project(semantic_model(spec, profile, "localhost", "MailGate"), report(spec), tmp_path / str(i)))
    res = verify_project(paths[0])
    assert res.ok, res.errors
    assert _digest(paths[0].parent) == _digest(paths[1].parent)
    used = {json.loads(p.read_text(encoding="utf-8"))["visual"]["visualType"]
            for p in paths[0].parent.rglob("visual.json")}
    # every visual type was opened and rendered in Power BI Desktop in the PoC (docs/poc_findings.md)
    assert used <= {"card", "lineChart", "clusteredColumnChart", "clusteredBarChart", "donutChart", "tableEx", "slicer"}


def _fake_designer(answer):
    llm = StructuredLLM(RoleConfig("report_designer", "ollama", "fake", {"max_attempts": 1}), MemoryLlmLog(),
                        FakeChat(answer))
    return LlmDesigner(llm)


def test_llm_designer_choices_are_used_but_only_from_the_candidates(profile):
    c = candidates(profile)
    seen = {}

    def answer(schema, messages):
        seen["data"] = messages[-1].content
        return {"kpis": ["Sale.count", "RegionalTarget.attain.TargetRevenue"], "overview": ["trend", "top.Dealership.DealershipName"],
                "extra": ["count.Vehicle.Segment"]}

    d = _fake_designer(answer)
    spec = d.design(profile, "R")
    assert not d.last_used_fallback and spec.designer == "ollama:fake"
    cards = [v.title for v in spec.pages[0].visuals if v.kind == "card"]
    assert cards == ["Sale Count", "Revenue Attainment %"]
    assert [v.title for v in spec.pages[0].visuals if v.kind not in ("card", "slicer")] == [
        c.charts["trend"].title, c.charts["top.Dealership.DealershipName"].title]
    assert check_spec(spec, profile).ok
    # the model sees schema metadata and counts only, never row values
    assert "Doyle" not in seen["data"] and "@" not in seen["data"] and describe(profile, c) in seen["data"]

    invented = _fake_designer(lambda *_: {"kpis": ["DROP TABLE"], "overview": ["trend"], "extra": []})
    assert invented.design(profile, "R").designer == "rules" and invented.last_used_fallback
    down = _fake_designer(lambda *_: ConnectionError("refused"))
    assert down.design(profile, "R").designer == "rules"


def test_report_agent_runs_once_per_dataset_version(targets, seeded, tmp_path):
    ref = _fresh(seeded)
    agent = memory_report_agent(targets, ref, tmp_path / "reports", InMemorySaver())
    first = agent.run()
    assert first["verified"] and first["recorded"] and first["errors"] == []
    pbip = Path(first["output_path"])
    assert pbip.exists() and (pbip.parent / "spec.json").exists()
    assert pbip.parent.name.startswith(first["dataset_version"][:12])
    again = agent.run()
    assert again["skipped"] and again["output_path"] == first["output_path"]
    ref.tables["Region"] = ref.tables["Region"] + [{"RegionID": 99, "RegionName": "Test", "Country": "X"}]
    third = agent.run()
    assert third["dataset_version"] != first["dataset_version"] and third["output_path"] != first["output_path"]
    assert len(agent.s.artifacts.items) == 2
    tools = [e.tool for e in agent.s.audit.entries if e.tool]
    assert {"profile_dataset", "design_report", "write_report", "record_report"} <= set(tools)


def test_report_tools_follow_the_permission_file(targets, seeded, tmp_path):
    agent = memory_report_agent(targets, _fresh(seeded), tmp_path, InMemorySaver())
    from mailgate.agent.tools import ToolRegistry
    reg = ToolRegistry(agent.s.audit)
    reg.register("write_report", lambda **_: None)
    with pytest.raises(PermissionDenied):
        reg.call(ToolContext("t", "design"), "write_report")


def test_an_approved_load_triggers_a_new_report(targets, seeded, labels, mailbox_dir, tmp_path):
    ref = _fresh(seeded)
    s = memory_services(targets, ref, TruthPlanner(labels), tmp_path / "raw")
    reporter = memory_report_agent(targets, ref, tmp_path / "reports", InMemorySaver())
    agent = Agent(s, InMemorySaver(), reporter)
    before = profile_dataset(targets, ref).digest
    name = next(n for n, m in sorted(labels.items()) if m["kind"] == "data" and m["format"] == "csv"
                and not m.get("injection") and m["target_table"] == "Sale")
    thread = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    assert "report" not in agent.summary(thread)
    out = agent.approve_all(thread, "Test Reviewer")
    assert out["batches"][0]["status"] == "LOADED"
    assert out["report"]["verified"] and out["report"]["dataset_version"] != before
    assert verify_project(Path(out["report"]["output_path"])).ok


@pytest.mark.parametrize("name", ["automotive_no_targets", "retail"])
def test_other_schemas_get_a_complete_verified_report(name, tmp_path):
    from mailgate.bench.datasets import DATASETS
    from mailgate.powerbi.project import write_project

    t, ref = DATASETS[name]()
    p = profile_dataset(t, ref)
    res = check_spec(RulesDesigner().design(p, "MailGate_Report"), p)
    assert res.ok and res.dropped == []
    assert "Targets" not in [pg.name for pg in res.spec.pages]
    assert not any(m.template == "attainment" for m in res.spec.measures)
    assert verify_project(write_project(semantic_model(res.spec, p, "localhost", "x"), report(res.spec), tmp_path)).ok
    if name == "retail":
        assert [f.name for f in p.facts] == ["Orders"]
        assert [v.title for v in res.spec.pages[0].visuals if v.kind == "card"][:2] == ["Total Amount", "Orders Count"]
