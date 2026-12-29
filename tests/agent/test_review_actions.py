"""Day 12: what a reviewer can do before approving: edit cells, accept suggestions, exclude rows, remap."""
from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.bench.truth import TruthPlanner
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"
R = "Test Reviewer"


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def _seeded():
    return MemoryReference.from_synthetic()


@pytest.fixture
def setup(targets, _seeded, labels, tmp_path):
    ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
    s = memory_services(targets, ref, TruthPlanner(labels), tmp_path / "raw")
    return Agent(s, InMemorySaver()), s, ref


def _with_error(labels, etype, column=None, fmt=None):
    for name, m in sorted(labels.items()):
        if m["kind"] != "data" or m.get("injection") or (fmt and m["format"] != fmt):
            continue
        for e in m["datasets"][0]["expected_errors"]:
            if e["type"] == etype and (column is None or e["column"] == column):
                return name, e
    raise LookupError(etype)


def _submit(agent, mailbox_dir, name):
    r = agent.submit("local", name, (mailbox_dir / name).read_bytes())
    return r["thread_id"], agent.waiting(r["thread_id"])["batches"][0]


def _error_row(s, batch, column):
    target = s.targets[batch["target_table"]]
    for r in s.staging.read(target, batch["batch_id"]):
        if any(i["severity"] == "error" and i.get("column") == column for i in r.errors):
            return r
    raise LookupError(column)


def test_edit_creates_a_new_version_and_only_that_version_can_be_approved(setup, mailbox_dir, labels):
    agent, s, ref = setup
    name, err = _with_error(labels, "check_violation", "PaymentType")
    thread, b1 = _submit(agent, mailbox_dir, name)
    row = _error_row(s, b1, "PaymentType")
    errors_before = b1["counts"]["ERROR"]

    out = agent.resume(thread, {"reviewer": R, "decisions": [{"batch_id": b1["batch_id"], "action": "edit",
                                "version": b1["version"], "edits": [{"row": row.row_num, "column": "PaymentType",
                                                                     "value": "Lease"}]}]})
    assert out["waiting_for_review"]
    b2 = agent.waiting(thread)["batches"][0]
    assert b2["version"] == b1["version"] + 1 and b2["content_hash"] != b1["content_hash"]
    assert b2["counts"]["ERROR"] == errors_before - 1
    assert b2["edits"][0] == {"row": row.row_num, "column": "PaymentType", "from": row.values["PaymentType"],
                              "to": "Lease", "by": R, "on_version": b1["version"]}
    assert s.control.get_batch(b1["batch_id"]).versions[b2["version"]]["created_by"] == R

    stale = agent.resume(thread, {"reviewer": R, "decisions": [{**b1, "action": "approve"}]})  # old version
    assert stale["waiting_for_review"] and any("refused" in n for n in stale["notes"])

    done = agent.approve_all(thread, R)
    assert done["batches"][0]["status"] == "LOADED"
    pk = s.targets[b1["target_table"]].primary_key[0]
    lineage = next(x for x in s.loader.lineage if x["staging_row"] == row.row_num)
    assert lineage["transforms"]["reviewer_edits"][0]["to"] == "Lease"
    loaded = next(r for r in ref.tables[b1["target_table"]] if str(r[pk]) == lineage["target_pk"])
    assert loaded["PaymentType"] == "Lease"


def test_excluded_rows_are_not_loaded_and_can_be_included_again(setup, mailbox_dir, labels):
    agent, s, ref = setup
    name, _ = _with_error(labels, "missing_required", fmt="csv")
    thread, b = _submit(agent, mailbox_dir, name)
    agent.resume(thread, {"reviewer": R, "decisions": [{"batch_id": b["batch_id"], "action": "edit",
                          "version": b["version"], "exclude": [0, 1]}]})
    b = agent.waiting(thread)["batches"][0]
    assert b["excluded"] == [0, 1] and b["counts"]["EXCLUDED"] == 2
    agent.resume(thread, {"reviewer": R, "decisions": [{"batch_id": b["batch_id"], "action": "edit",
                          "version": b["version"], "include": [1]}]})
    b = agent.waiting(thread)["batches"][0]
    assert b["excluded"] == [0]
    done = agent.approve_all(thread, R)
    assert done["batches"][0]["load"]["skipped_excluded"] == 1
    assert 0 not in {x["staging_row"] for x in s.loader.lineage}


def test_accepting_a_suggestion_is_an_edit_by_the_reviewer(setup, mailbox_dir, labels):
    agent, s, _ = setup
    name, err = _with_error(labels, "ambiguous_date", "TargetMonth")
    thread, b = _submit(agent, mailbox_dir, name)
    row = _error_row(s, b, "TargetMonth")
    issue = next(i for i in row.errors if i.get("column") == "TargetMonth")
    assert issue["suggestion_origin"] == "rules" and len(issue["candidates"]) == 2
    assert b["counts"]["suggestions"] >= 1
    assert row.values["TargetMonth"] != issue["suggestion"]  # shown, never applied by MailGate itself

    agent.resume(thread, {"reviewer": R, "decisions": [{"batch_id": b["batch_id"], "action": "edit",
                          "version": b["version"], "edits": [{"row": row.row_num, "column": "TargetMonth",
                          "value": issue["suggestion"], "suggestion_origin": "rules"}]}]})
    b2 = agent.waiting(thread)["batches"][0]
    assert b2["edits"][0]["accepted_suggestion"] == "rules"
    fixed = next(r for r in s.staging.read(s.targets[b["target_table"]], b["batch_id"]) if r.row_num == row.row_num)
    assert not any(i.get("column") == "TargetMonth" and i["severity"] == "error" for i in fixed.errors)


def test_remap_restages_from_the_source_with_the_reviewers_mapping(setup, mailbox_dir, labels):
    agent, s, _ = setup
    name = next(n for n, m in sorted(labels.items()) if m["kind"] == "data" and m["format"] == "csv"
                and m["target_table"] == "Sale" and not m.get("injection"))
    thread, b = _submit(agent, mailbox_dir, name)
    mapping = dict(b["mapping"])
    cols = [c for c in mapping["columns"] if c["target"] != "DiscountAmount"]  # DiscountAmount is optional
    out = agent.resume(thread, {"reviewer": R, "decisions": [{"batch_id": b["batch_id"], "action": "remap",
                                "version": b["version"], "mapping": {**mapping, "columns": cols}}]})
    assert out["waiting_for_review"], out["notes"]
    b2 = agent.waiting(thread)["batches"][0]
    assert b2["version"] == b["version"] + 1 and b2["origin"] == "human"
    staged = s.staging.read(s.targets["Sale"], b["batch_id"])
    assert all(r.values["DiscountAmount"] is None for r in staged)

    bad = {**mapping, "columns": [c for c in mapping["columns"] if c["target"] != "SaleID"]}  # SaleID is required
    out = agent.resume(thread, {"reviewer": R, "decisions": [{"batch_id": b["batch_id"], "action": "remap",
                                "version": b2["version"], "mapping": bad}]})
    assert any("required column 'SaleID'" in n for n in out["notes"])


def test_edits_need_a_named_reviewer_and_the_current_version(setup, mailbox_dir, labels):
    agent, s, _ = setup
    name, _ = _with_error(labels, "check_violation", "PaymentType")
    thread, b = _submit(agent, mailbox_dir, name)
    edit = {"batch_id": b["batch_id"], "action": "edit", "version": b["version"],
            "edits": [{"row": 0, "column": "PaymentType", "value": "Cash"}]}
    out = agent.resume(thread, {"reviewer": "agent", "decisions": [edit]})
    assert any("named human reviewer" in n for n in out["notes"])
    out = agent.resume(thread, {"reviewer": R, "decisions": [{**edit, "version": b["version"] + 5}]})
    assert any("current version" in n for n in out["notes"])
    out = agent.resume(thread, {"reviewer": R, "decisions": [{**edit, "edits": [{"row": 0, "column": "Nope",
                                                                                 "value": "x"}]}]})
    assert any("no staged cell" in n for n in out["notes"])
    assert agent.waiting(thread)["batches"][0]["version"] == b["version"]  # nothing changed
