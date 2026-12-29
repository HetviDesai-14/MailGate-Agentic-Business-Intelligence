"""Day 11: correction suggestions: only from closed candidate sets, verified, never applied."""
from __future__ import annotations

from pathlib import Path

import pytest

from mailgate.bench.fix_eval import evaluate
from mailgate.llm.factory import MemoryLlmLog, RoleConfig, StructuredLLM
from mailgate.schema import snapshot
from mailgate.staging.mapping import ColumnMap, Mapping
from mailgate.validate.engine import validate_rows
from mailgate.validate.reference import MemoryReference
from mailgate.validate.suggest import FixSuggester, date_convention
from tests.llm.fakes import FakeChat

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def ref():
    return MemoryReference.from_synthetic()


SALE = Mapping(target_table="Sale", columns=[
    ColumnMap(source="a", target="SaleID"), ColumnMap(source="b", target="SaleDate"),
    ColumnMap(source="c", target="DealershipID", how="lookup", lookup_table="Dealership",
              lookup_column="DealershipName"),
    ColumnMap(source="d", target="CustomerID"), ColumnMap(source="e", target="VehicleID"),
    ColumnMap(source="f", target="SalePrice"), ColumnMap(source="g", target="PaymentType")])


def _row(ref, **kw):
    return {"SaleID": "900001", "SaleDate": "2026-03-22", "DealershipID": ref.rows("Dealership")[0]["DealershipName"],
            "CustomerID": "5", "VehicleID": "7", "SalePrice": "1000.00", "PaymentType": "Cash", **kw}


def _issue(res, col):
    return next(i for i in res.rows[0].issues if i.get("column") == col and i["severity"] == "error")


def test_date_convention_needs_agreement():
    assert date_convention(["25/03/2026", "01/02/2026"]) is True
    assert date_convention(["03/25/2026", "01/02/2026"]) is False
    assert date_convention(["25/03/2026", "03/25/2026"]) is None
    assert date_convention(["2026-03-25"]) is None


def test_ambiguous_date_uses_the_columns_own_convention(targets, ref):
    rows = [_row(ref, SaleDate="03/02/2026"), _row(ref, SaleID="900002", SaleDate="25/02/2026")]
    res = validate_rows(targets["Sale"], SALE, ref, rows)
    FixSuggester(targets["Sale"], SALE, ref).suggest(rows, res)
    i = _issue(res, "SaleDate")
    assert (i["suggestion"], i["suggestion_origin"]) == ("2026-02-03", "rules")
    assert sorted(i["candidates"]) == ["2026-02-03", "2026-03-02"]
    assert rows[0]["SaleDate"] == "03/02/2026"  # nothing is applied


def test_no_evidence_means_candidates_but_no_suggestion(targets, ref):
    rows = [_row(ref, SaleDate="03/02/2026")]
    res = validate_rows(targets["Sale"], SALE, ref, rows)
    FixSuggester(targets["Sale"], SALE, ref).suggest(rows, res)
    i = _issue(res, "SaleDate")
    assert "suggestion" not in i and len(i["candidates"]) == 2


def test_unknown_values_get_no_suggestion(targets, ref):
    rows = [_row(ref, PaymentType="Spaceship", DealershipID="Lakeside Motors (closed)", SalePrice="TBD")]
    res = validate_rows(targets["Sale"], SALE, ref, rows)
    FixSuggester(targets["Sale"], SALE, ref).suggest(rows, res)
    assert not any("suggestion" in i for i in res.rows[0].issues)


def test_close_spelling_of_an_allowed_value_is_suggested(targets, ref):
    rows = [_row(ref, PaymentType="Lese")]
    res = validate_rows(targets["Sale"], SALE, ref, rows)
    FixSuggester(targets["Sale"], SALE, ref).suggest(rows, res)
    assert _issue(res, "PaymentType")["suggestion"] == "Lease"


def _fixer(answer):  # noqa: ANN001, ANN202
    return StructuredLLM(RoleConfig("fixer", "ollama", "fake", {"max_attempts": 1}), MemoryLlmLog(), FakeChat(answer))


def test_model_may_only_pick_a_candidate_and_it_is_verified(targets, ref):
    rows = [_row(ref, PaymentType="Spaceship", SaleDate="03/02/2026")]
    res = validate_rows(targets["Sale"], SALE, ref, rows)
    outside = _fixer(lambda *_: {"choices": [{"item": "r0:PaymentType", "value": "Bitcoin"}]})
    FixSuggester(targets["Sale"], SALE, ref, outside).suggest(rows, res)
    assert "suggestion" not in _issue(res, "PaymentType")  # not a candidate: rejected by the schema

    res = validate_rows(targets["Sale"], SALE, ref, rows)
    ok = _fixer(lambda *_: {"choices": [{"item": "r0:SaleDate", "value": "2026-03-02"},
                                        {"item": "r0:PaymentType", "value": None}]})
    FixSuggester(targets["Sale"], SALE, ref, ok).suggest(rows, res)
    assert (_issue(res, "SaleDate")["suggestion"], _issue(res, "SaleDate")["suggestion_origin"]) == ("2026-03-02", "llm")
    assert "suggestion" not in _issue(res, "PaymentType")


def test_rules_on_the_synthetic_mailbox_are_never_wrong(mailbox_dir, targets, ref):
    """Measured: 5 suggestions, all correct (first-of-month dates); none for the 98 errors whose
    right value is not in the email. A wrong suggestion would be worse than none."""
    r = evaluate(mailbox_dir, targets, ref)
    assert r["wrong"] == 0 and r["correct"] >= 5
