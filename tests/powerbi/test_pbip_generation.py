"""PoC Step C: generated projects are valid, deterministic, and the verifier catches breakage."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mailgate.powerbi.project import write_project
from mailgate.powerbi.verify import verify_project
from poc.automotive import step_a, step_b
from poc.generate_poc import tree_digest


@pytest.fixture(params=["A", "B"])
def project(request, tmp_path) -> Path:
    model, report = (step_a if request.param == "A" else step_b)("localhost", "MailGate")
    return write_project(model, report, tmp_path)


def _visual_files(pbip: Path) -> list[Path]:
    return sorted(pbip.parent.rglob("visual.json"))


def test_generated_project_verifies(project):
    res = verify_project(project)
    assert res.ok, res.errors
    assert res.files_checked >= 8


def test_generation_is_deterministic(tmp_path):
    a = write_project(*step_b("localhost", "MailGate"), tmp_path / "one")
    b = write_project(*step_b("localhost", "MailGate"), tmp_path / "two")
    assert tree_digest(a.parent) == tree_digest(b.parent)


def test_broken_field_reference_is_caught(project):
    vf = _visual_files(project)[0]
    doc = json.loads(vf.read_text(encoding="utf-8"))
    state = next(iter(doc["visual"]["query"]["queryState"].values()))
    field = state["projections"][0]["field"]
    node = field.get("Measure") or field.get("Column")
    node["Property"] = "DoesNotExist"
    vf.write_text(json.dumps(doc), encoding="utf-8")
    res = verify_project(project)
    assert any("DoesNotExist" in e for e in res.errors)


def test_schema_violation_is_caught(project):
    vf = _visual_files(project)[0]
    doc = json.loads(vf.read_text(encoding="utf-8"))
    del doc["position"]["width"]
    doc["visual"]["notAProperty"] = 1
    vf.write_text(json.dumps(doc), encoding="utf-8")
    res = verify_project(project)
    assert any("width" in e for e in res.errors)
    assert any("notAProperty" in e for e in res.errors)


def test_broken_dax_reference_is_caught(tmp_path):
    pbip = write_project(*step_b("localhost", "MailGate"), tmp_path)
    sale = next(pbip.parent.rglob("tables/Sale.tmdl"))
    text = sale.read_text(encoding="utf-8").replace("SUM('Sale'[SalePrice])", "SUM('Sale'[Price])", 1)
    sale.write_text(text, encoding="utf-8")
    res = verify_project(pbip)
    assert any("Sale[Price]" in e for e in res.errors)


def test_broken_relationship_is_caught(tmp_path):
    pbip = write_project(*step_b("localhost", "MailGate"), tmp_path)
    rel = next(pbip.parent.rglob("relationships.tmdl"))
    rel.write_text(rel.read_text(encoding="utf-8").replace("Customer.CustomerID", "Customer.CustID"), encoding="utf-8")
    res = verify_project(pbip)
    assert any("Customer.CustID" in e for e in res.errors)


def test_space_indentation_is_caught(tmp_path):
    pbip = write_project(*step_a("localhost", "MailGate"), tmp_path)
    sale = next(pbip.parent.rglob("tables/Sale.tmdl"))
    sale.write_text(sale.read_text(encoding="utf-8").replace("\tlineageTag", "    lineageTag", 1), encoding="utf-8")
    res = verify_project(pbip)
    assert any("indentation" in e for e in res.errors)
