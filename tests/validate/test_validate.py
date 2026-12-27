"""Day 8: validation engine."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from mailgate.bench.validation_eval import evaluate
from mailgate.schema import snapshot
from mailgate.staging.mapping import ColumnMap, Mapping
from mailgate.validate.engine import validate_rows
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def ref():
    return MemoryReference.from_synthetic()


SALE_MAP = Mapping(target_table="Sale", columns=[
    ColumnMap(source="id", target="SaleID"), ColumnMap(source="d", target="SaleDate"),
    ColumnMap(source="dealer", target="DealershipID", how="lookup", lookup_table="Dealership",
              lookup_column="DealershipName"),
    ColumnMap(source="cust", target="CustomerID"),
    ColumnMap(source="vin", target="VehicleID", how="lookup", lookup_table="Vehicle", lookup_column="VIN"),
    ColumnMap(source="price", target="SalePrice"), ColumnMap(source="disc", target="DiscountAmount"),
    ColumnMap(source="pay", target="PaymentType"),
])


@pytest.fixture(scope="module")
def good_sale(ref):
    dealer = ref.rows("Dealership")[0]
    vehicle = ref.rows("Vehicle")[0]
    return {"SaleID": "900001", "SaleDate": "22 Mar 2026", "DealershipID": dealer["DealershipName"],
            "CustomerID": "17", "VehicleID": vehicle["VIN"], "SalePrice": "$41,200.00",
            "DiscountAmount": "0", "PaymentType": "Loan"}


def _one(targets, ref, row, mapping=SALE_MAP, table="Sale", **kw):
    return validate_rows(targets[table], mapping, ref, [row], **kw).rows[0]


def test_clean_row_is_valid_with_typed_values_and_recorded_lookups(targets, ref, good_sale):
    r = _one(targets, ref, good_sale)
    assert r.status == "VALID", r.issues
    assert r.values["SaleDate"] == date(2026, 3, 22) and r.values["SalePrice"] == Decimal("41200.00")
    assert r.values["DealershipID"] == ref.rows("Dealership")[0]["DealershipID"]
    assert {i["type"] for i in r.issues} == {"lookup"}  # name -> id is shown as a fix, not hidden


def test_case_and_spacing_are_verified_reformats_not_errors(targets, ref, good_sale):
    row = dict(good_sale, PaymentType="LOAN", DealershipID=good_sale["DealershipID"].lower())
    r = _one(targets, ref, row)
    assert r.status == "VALID"
    fixes = {i["type"]: i for i in r.issues if i["severity"] == "fix"}
    assert fixes["case_normalised"]["to"] == "Loan"


@pytest.mark.parametrize("change,issue", [
    ({"SaleDate": "03/02/2026"}, "ambiguous_date"),
    ({"SaleDate": "TBD"}, "invalid_value"),
    ({"SalePrice": "-500.00"}, "check_violation"),
    ({"SalePrice": "n/a"}, "invalid_value"),
    ({"SalePrice": "100.123"}, "invalid_value"),  # would need rounding
    ({"PaymentType": "Credit Card"}, "check_violation"),
    ({"CustomerID": "999999"}, "fk_unresolved"),
    ({"DealershipID": "Lakeside Motors (closed)"}, "fk_unresolved"),
    ({"SaleID": ""}, "missing_required"),
    ({"SaleID": "1"}, "conflicts_with_db"),  # seeded sale 1 has other values
])
def test_bad_values_become_issues_never_guesses(targets, ref, good_sale, change, issue):
    r = _one(targets, ref, dict(good_sale, **change))
    assert r.status == "ERROR"
    assert issue in {i["type"] for i in r.errors}
    col = next(iter(change))
    if issue != "conflicts_with_db":
        assert r.values.get(col) is None  # no invented value for that column


def test_day_first_only_when_convention_is_known(targets, ref, good_sale):
    r = _one(targets, ref, dict(good_sale, SaleDate="03/02/2026"), day_first=True)
    assert r.status == "VALID" and r.values["SaleDate"] == date(2026, 2, 3)


def test_unresolved_lookup_offers_a_suggestion_but_does_not_apply_it(targets, ref, good_sale):
    name = good_sale["DealershipID"]
    r = _one(targets, ref, dict(good_sale, DealershipID=name[:-1]))
    err = next(i for i in r.errors if i["type"] == "fk_unresolved")
    assert err["suggestion"] == name and "DealershipID" not in r.values


def test_empty_not_null_column_with_default_is_a_warning(targets, ref, good_sale):
    r = _one(targets, ref, dict(good_sale, DiscountAmount=""))
    assert r.status == "WARNING"
    assert [i["type"] for i in r.issues if i["severity"] == "warning"] == ["missing_required"]
    assert r.values["DiscountAmount"] is None  # left for the human; the default is not filled in here


def test_duplicates_in_batch_and_against_the_database(targets, ref, good_sale):
    seeded = ref.rows("Sale")[5]
    same_as_db = {"SaleID": str(seeded["SaleID"]), "SaleDate": seeded["SaleDate"].isoformat(),
                  "DealershipID": next(d["DealershipName"] for d in ref.rows("Dealership")
                                       if d["DealershipID"] == seeded["DealershipID"]),
                  "CustomerID": str(seeded["CustomerID"]),
                  "VehicleID": next(v["VIN"] for v in ref.rows("Vehicle") if v["VehicleID"] == seeded["VehicleID"]),
                  "SalePrice": str(seeded["SalePrice"]), "DiscountAmount": str(seeded["DiscountAmount"]),
                  "PaymentType": seeded["PaymentType"]}
    res = validate_rows(targets["Sale"], SALE_MAP, ref, [good_sale, dict(good_sale), same_as_db])
    assert [r.status for r in res.rows] == ["VALID", "ERROR", "WARNING"]
    assert res.rows[1].errors[0]["detail"].endswith("(exact copy)")
    assert res.rows[2].issues[-1]["type"] == "already_in_db"


def test_unique_key_conflict_with_existing_row(targets, ref):
    v = ref.rows("Vehicle")[0]
    mapping = Mapping(target_table="Vehicle", columns=[ColumnMap(source=c, target=c) for c in
                      ("VehicleID", "VIN", "Model", "Segment", "FuelType", "ModelYear", "MSRP")])
    row = {"VehicleID": "777777", "VIN": v["VIN"], "Model": "Aster", "Segment": "suv", "FuelType": "Petrol",
           "ModelYear": "2026", "MSRP": "20000"}
    r = validate_rows(targets["Vehicle"], mapping, ref, [row]).rows[0]
    assert [i["type"] for i in r.errors] == ["unique_conflict"]


def test_first_of_month_rule(targets, ref):
    mapping = Mapping(target_table="RegionalTarget", columns=[
        ColumnMap(source="a", target="TargetID"),
        ColumnMap(source="b", target="RegionID", how="lookup", lookup_table="Region", lookup_column="RegionName"),
        ColumnMap(source="c", target="TargetMonth"), ColumnMap(source="d", target="TargetUnits"),
        ColumnMap(source="e", target="TargetRevenue")])
    row = {"TargetID": "5000", "RegionID": "north", "TargetMonth": "2027-01-15", "TargetUnits": "80",
           "TargetRevenue": "2900000"}
    r = validate_rows(targets["RegionalTarget"], mapping, ref, [row]).rows[0]
    assert [i["type"] for i in r.errors] == ["check_violation"]


def test_unmapped_required_column_blocks_every_row(targets, ref, good_sale):
    m = Mapping(target_table="Sale", columns=[c for c in SALE_MAP.columns if c.target != "SaleDate"])
    res = validate_rows(targets["Sale"], m, ref, [good_sale])
    assert res.batch_issues[0]["column"] == "SaleDate" and res.rows[0].status == "ERROR"


def test_every_planted_error_is_found_with_no_false_alarms(mailbox_dir, targets, ref):
    """Measured with the ground-truth mapping, so this scores validation alone."""
    result = evaluate(mailbox_dir, targets, ref)
    assert result["planted_errors"] == 103 and result["datasets"] == 121
    assert result["missed"] == 0, result["misses"]
    assert result["false_alarms"] == 0, result["false_alarm_examples"]
    assert result["clean_rows_wrongly_rejected"] == 0


@pytest.mark.sqlserver
def test_schema_snapshot_matches_live_database(sql_engine, targets):
    from mailgate.schema.reflect import reflect_schema

    assert snapshot.to_dict(reflect_schema(sql_engine)) == snapshot.to_dict(targets), \
        "schema changed: regenerate with python -m mailgate.schema.snapshot tests/fixtures/dbo_schema.json"
