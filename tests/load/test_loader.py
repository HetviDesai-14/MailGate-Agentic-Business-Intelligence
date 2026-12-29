"""Day 13: loading approved batches (in memory; the SQL Server path is in tests/agent/test_graph_sql.py)."""
from __future__ import annotations

import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.agent.stores import MemoryControl, MemoryStaging
from mailgate.bench.truth import TruthPlanner
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.load.loader import LoadError, MemoryLoader, insert_columns
from mailgate.schema import snapshot
from mailgate.staging.mapping import ColumnMap, Mapping, staged_hash
from mailgate.validate.engine import validate_rows
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"
MAP = Mapping(target_table="Sale", columns=[ColumnMap(source=c, target=c) for c in (
    "SaleID", "SaleDate", "DealershipID", "CustomerID", "VehicleID", "SalePrice", "DiscountAmount", "PaymentType")])


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def _seeded():
    return MemoryReference.from_synthetic()


@pytest.fixture
def ref(_seeded):
    return MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})


def _rows(n=3, start=900_001):
    return [{"SaleID": str(start + i), "SaleDate": "2026-03-0" + str(i + 1), "DealershipID": "1", "CustomerID": "2",
             "VehicleID": "3", "SalePrice": "30000.00", "DiscountAmount": "0", "PaymentType": "Cash"} for i in range(n)]


def _approved(targets, ref, rows, approve=True):
    """A staged, validated and (optionally) approved batch, made directly through the stores."""
    control, staging = MemoryControl(), MemoryStaging()
    t = targets["Sale"]
    bid = control.create_batch(batch_key="k", message_db_id=1, attachment_sha256=None, source_ref="x",
                               target_table="Sale", mapping_version=1)
    staging.write(t, bid, rows, list(range(len(rows))))
    res = validate_rows(t, MAP, ref, rows)
    staging.set_status(t, bid, {r.row_num: (r.status, []) for r in res.rows})
    h = staged_hash(staging.read(t, bid), MAP)
    v = control.add_version(bid, content_hash=h, mapping=MAP, created_by="agent")
    control.set_batch_status(bid, "PENDING_REVIEW")
    if approve:
        control.approve(bid, version=v, content_hash=h, reviewer="Test Reviewer")
    return control, staging, bid


def test_approved_batch_is_loaded_once_with_lineage(targets, ref):
    control, staging, bid = _approved(targets, ref, _rows())
    loader = MemoryLoader(control, staging, ref)
    res = loader.load(bid, targets["Sale"], MAP)
    assert (res.inserted, res.unchanged, res.already_loaded) == (3, 0, False)
    assert control.get_batch(bid).status == "LOADED"
    loaded = [r for r in ref.tables["Sale"] if r["SaleID"] >= 900_001]
    assert [r["SalePrice"] for r in loaded] == [Decimal("30000.00")] * 3 and loaded[0]["SaleDate"] == date(2026, 3, 1)
    assert [x["target_pk"] for x in loader.lineage] == ["900001", "900002", "900003"]
    assert loader.lineage[0]["approval_version"] == 1 and loader.lineage[0]["staging_row"] == 0

    again = loader.load(bid, targets["Sale"], MAP)  # a replay changes nothing
    assert again.already_loaded and len([r for r in ref.tables["Sale"] if r["SaleID"] >= 900_001]) == 3


def test_unapproved_batch_is_refused(targets, ref):
    control, staging, bid = _approved(targets, ref, _rows(), approve=False)
    with pytest.raises(LoadError, match="not APPROVED"):
        MemoryLoader(control, staging, ref).load(bid, targets["Sale"], MAP)


def test_rows_changed_after_approval_are_refused(targets, ref):
    control, staging, bid = _approved(targets, ref, _rows())
    staging.tables[("Sale", bid)][0].values["SalePrice"] = "1.00"  # tampering after the approval
    with pytest.raises(LoadError, match="differ from the approved version"):
        MemoryLoader(control, staging, ref).load(bid, targets["Sale"], MAP)
    assert not [r for r in ref.tables["Sale"] if r["SaleID"] >= 900_001]


def test_database_changed_since_approval_needs_a_new_review(targets, ref):
    control, staging, bid = _approved(targets, ref, _rows())
    ref.tables["Sale"].append({**ref.tables["Sale"][0], "SaleID": 900_002})  # someone else added it meanwhile
    ref.invalidate()
    with pytest.raises(LoadError, match="no longer valid"):
        MemoryLoader(control, staging, ref).load(bid, targets["Sale"], MAP)
    assert len([r for r in ref.tables["Sale"] if r["SaleID"] >= 900_001]) == 1  # nothing of the batch written


def test_error_and_excluded_rows_are_never_loaded(targets, ref):
    rows = _rows(4)
    rows[1]["PaymentType"] = "Spaceship"  # ERROR
    control, staging, bid = _approved(targets, ref, rows, approve=False)
    t = targets["Sale"]
    staging.tables[("Sale", bid)][2].status = "EXCLUDED"
    h = staged_hash(staging.read(t, bid), MAP)
    v = control.add_version(bid, content_hash=h, mapping=MAP, created_by="Test Reviewer")
    control.approve(bid, version=v, content_hash=h, reviewer="Test Reviewer")
    res = MemoryLoader(control, staging, ref).load(bid, t, MAP)
    assert (res.inserted, res.skipped_error, res.skipped_excluded) == (2, 1, 1)
    assert sorted(r["SaleID"] for r in ref.tables["Sale"] if r["SaleID"] >= 900_001) == [900_001, 900_004]


def test_empty_value_of_a_column_with_a_default_is_left_to_the_database(targets):
    t = targets["Sale"]
    defaulted = [c.name for c in t.data_columns if c.has_default]
    assert defaulted, "the Sale table has a column with a default"
    values = {c.name: 1 for c in t.data_columns}
    values[defaulted[0]] = None
    assert defaulted[0] not in insert_columns(t, values)


def test_whole_mailbox_loaded_values_equal_the_ground_truth(targets, _seeded, labels, mailbox_dir):
    """Every value written to the target tables, for every approved email, is the true value."""
    ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
    s = memory_services(targets, ref, TruthPlanner(labels), Path(tempfile.mkdtemp()))
    agent = Agent(s, InMemorySaver())
    agent.run(LocalMailbox(mailbox_dir))
    for p in agent.pending():
        if p["batches"]:
            agent.approve_all(p["thread_id"], "Test Reviewer", acknowledge_injection=p["guard"]["suspected"])
        else:
            agent.dismiss(p["thread_id"], "Test Reviewer")
    assert {b.status for b in s.control.batches.values()} == {"LOADED"}
    results = list(s.loader.ledger.values())
    assert sum(r.inserted for r in results) == 1990  # every clean row
    assert sum(r.skipped_error for r in results) == 103  # every row with a planted error is held back

    truth = {}
    for m in labels.values():
        for ds in m["datasets"]:
            pk = targets[m["target_table"]].primary_key[0] if m.get("target_table") else None
            for row in ds["truth"]:
                truth[(m["target_table"], str(row[pk]))] = row
    by_pk = {(t, str(r[targets[t].primary_key[0]])): r for t, rows in ref.tables.items() for r in rows}
    checked = 0
    for lin in s.loader.lineage:
        got, want = by_pk[(lin["target_table"], lin["target_pk"])], truth[(lin["target_table"], lin["target_pk"])]
        for col, v in want.items():
            if col.startswith("_") or col not in got:  # columns the sender left out are not loaded at all
                continue
            expect = Decimal(repr(v)) if isinstance(v, float) else v
            assert (got[col].isoformat() if isinstance(got[col], date) else got[col]) == expect, (lin, col)
            checked += 1
    assert checked > 14_000
