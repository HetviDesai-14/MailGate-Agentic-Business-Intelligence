"""Day 7: schema reflection, FK load order, mappings and staging tables."""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from mailgate.extract.router import extract_message
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.preprocess.normalize import clean_table
from mailgate.schema.reflect import Bound, ForeignKey, TargetTable, parse_check, reflect_schema
from mailgate.schema.topo import CycleError, load_order
from mailgate.staging import repo
from mailgate.staging.mapping import ColumnMap, Mapping, apply_mapping, content_hash


# ------------------------------------------------------------------ offline


@pytest.mark.parametrize("definition,expected", [
    ("([PaymentType]=N'Lease' OR [PaymentType]=N'Loan' OR [PaymentType]=N'Cash')",
     ("PaymentType", "enum", ("Cash", "Lease", "Loan"))),
    ("([SalePrice]>(0))", ("SalePrice", "bound", Bound(">", Decimal(0)))),
    ("([DiscountAmount]>=(0))", ("DiscountAmount", "bound", Bound(">=", Decimal(0)))),
    ("(datepart(day,[TargetMonth])=(1))", ("TargetMonth", "first_of_month", True)),
    ("([A]=N'x' OR [B]=N'y')", None),  # different columns: not an enum
    ("(len([VIN])=(17))", None),  # not understood -> enforced by the database only
])
def test_parse_check(definition, expected):
    assert parse_check(definition) == expected


def _t(name: str, *refs: str) -> TargetTable:
    return TargetTable("dbo", name, [], ("ID",), [], [ForeignKey("", ("x",), "dbo", r, ("ID",)) for r in refs], [])


def test_load_order_and_cycles():
    tables = {"Sale": _t("Sale", "Dealership", "Vehicle"), "Dealership": _t("Dealership", "Region"),
              "Region": _t("Region"), "Vehicle": _t("Vehicle"), "Emp": _t("Emp", "Emp")}
    order = load_order(tables)
    assert order.index("Region") < order.index("Dealership") < order.index("Sale")
    assert order.index("Vehicle") < order.index("Sale")
    with pytest.raises(CycleError):
        load_order({"A": _t("A", "B"), "B": _t("B", "A")})


# ------------------------------------------------------------------ live SQL Server


@pytest.fixture(scope="module")
def targets(sql_engine):
    return reflect_schema(sql_engine)


@pytest.mark.sqlserver
def test_reflection_reads_constraints(targets):
    sale = targets["Sale"]
    assert sale.primary_key == ("SaleID",)
    assert {fk.ref_table for fk in sale.foreign_keys} == {"Customer", "Dealership", "Vehicle"}
    assert sale.column("PaymentType").enum_values == ("Cash", "Lease", "Loan")
    assert sale.column("SalePrice").bounds == [Bound(">", Decimal(0))]
    assert not sale.column("DiscountAmount").required  # has DEFAULT 0
    assert all(not c.is_lineage for c in sale.data_columns)
    assert targets["RegionalTarget"].column("TargetMonth").first_of_month
    assert ("RegionID", "TargetMonth") in targets["RegionalTarget"].unique
    assert ("VIN",) in targets["Vehicle"].unique
    assert all(c.understood for t in targets.values() for c in t.checks)


def _ground_truth_mapping(ds: dict, table: str) -> Mapping:
    cols = []
    for c in ds["columns"]:
        if c["target"] is None:
            continue
        lk = c.get("lookup") or {}
        cols.append(ColumnMap(source=c["source"], target=c["target"], how=c["how"], origin="ground_truth",
                              lookup_table=lk.get("table"), lookup_column=lk.get("match_column")))
    return Mapping(target_table=table, columns=cols,
                   unmapped_sources=[c["source"] for c in ds["columns"] if c["target"] is None])


@pytest.mark.sqlserver
def test_stage_real_mailbox_dataset_roundtrip(sql_engine, targets, mailbox_dir, labels):
    name, lab = next((n, m) for n, m in sorted(labels.items())
                     if m["kind"] == "data" and m["format"] == "csv" and m["target_table"] == "Sale")
    item = next(i for i in LocalMailbox(mailbox_dir).fetch() if i.external_id == name)
    ds = lab["datasets"][0]
    table = clean_table(next(t for t in extract_message(item).tables
                             if [h.strip() for h in t.headers] == [c["source"] for c in ds["columns"]]))
    mapping = _ground_truth_mapping(ds, "Sale")
    target = targets["Sale"]
    assert mapping.check_against(target, table.headers) == []

    rows = apply_mapping(table, mapping)
    assert len(rows) == ds["rows"]
    repo.ensure_staging_table(sql_engine, target)
    assert repo.ensure_staging_table(sql_engine, target) == []  # idempotent
    batch = uuid.uuid4()
    try:
        assert repo.write_rows(sql_engine, target, batch, rows, table.source_row_numbers) == len(rows)
        staged = repo.read_rows(sql_engine, target, batch)
        assert [{k: v for k, v in s.values.items() if v is not None} for s in staged] == \
               [{k: v for k, v in r.items() if v} for r in rows]
        assert all(s.status == "NEW" for s in staged)
        h1 = content_hash([s.values for s in staged], mapping)

        repo.write_rows(sql_engine, target, batch, rows, table.source_row_numbers)  # re-stage: replace, not append
        staged2 = repo.read_rows(sql_engine, target, batch)
        assert len(staged2) == len(rows) and content_hash([s.values for s in staged2], mapping) == h1

        repo.set_row_status(sql_engine, target, batch, {0: ("ERROR", [{"column": "SaleDate", "type": "invalid"}])})
        assert repo.read_rows(sql_engine, target, batch)[0].status == "ERROR"

        edited = [dict(s.values) for s in staged]
        edited[0]["PaymentType"] = "Cash" if edited[0]["PaymentType"] != "Cash" else "Loan"
        assert content_hash(edited, mapping) != h1, "any edit must change the approval hash"
    finally:
        repo.delete_batch(sql_engine, target, batch)


@pytest.mark.sqlserver
def test_mapping_problems_are_reported(targets):
    m = Mapping(target_table="Sale", columns=[ColumnMap(source="Price", target="SalePrice"),
                                              ColumnMap(source="Price", target="Nope")])
    problems = m.check_against(targets["Sale"], ["Price"])
    assert any("'Nope' not in Sale" in p for p in problems)
    assert any("required column 'SaleID'" in p for p in problems)
    assert not any("DiscountAmount" in p for p in problems)  # has a default
