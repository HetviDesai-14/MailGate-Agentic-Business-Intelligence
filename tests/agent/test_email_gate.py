"""First approval: an email waits in Email Review, and nothing is extracted, mapped, validated or
staged until a named person approves it. The second approval (Data Review) is unchanged."""
from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent, sqlite_checkpointer
from mailgate.bench.truth import TruthPlanner
from mailgate.schema import snapshot
from mailgate.triage import EmailClassifier
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"
R = "Test Reviewer"
BEFORE_APPROVAL = {"ingest_message", "scan_injection", "classify_email", "set_message_status"}


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def _seeded():
    return MemoryReference.from_synthetic()


@pytest.fixture
def make(targets, _seeded, labels, tmp_path):
    def build(checkpointer=None, raw="raw"):
        ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
        s = memory_services(targets, ref, TruthPlanner(labels), tmp_path / raw,
                            email_classifier=EmailClassifier(targets))
        return Agent(s, checkpointer or InMemorySaver()), s
    return build


def _first(labels, where=None, **want):
    """First email whose labels match; where="body" also requires an injection planted in that place."""
    return next(n for n, m in sorted(labels.items())
                if all(m.get(k) == v for k, v in want.items())
                and (where is None or (m["injection"] or {}).get("location") == where))


def _tools(s, thread):
    return {e.tool for e in s.audit.entries if e.thread_id == thread and e.tool}


def test_email_waits_and_nothing_is_extracted_before_approval(make, mailbox_dir, labels):
    agent, s = make()
    name = _first(labels, kind="data", format="csv", injection=None)
    r = agent.submit("local", name, (mailbox_dir / name).read_bytes())
    assert r["stage"] == "email" and r["classification"]["label"] == "Relevant"
    p = agent.waiting(r["thread_id"])
    assert p["stage"] == "email" and p["sender"] and p["attachments"] and p["preview"] is not None
    assert _tools(s, r["thread_id"]) <= BEFORE_APPROVAL  # no extract_tables, plan_table, write_staging, ...
    assert not any(s.staging.tables.values())
    assert agent.pending("email") and not agent.pending("data")


def test_approve_leads_to_data_review_then_load(make, mailbox_dir, labels):
    agent, s = make()
    name = _first(labels, kind="data", format="xlsx", injection=None)
    t = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    r = agent.approve_email(t, R)
    assert r["stage"] == "data" and r["batches"] and {"extract_tables", "write_staging"} <= _tools(s, t)
    with pytest.raises(ValueError, match="not waiting at email review"):
        agent.approve_email(t, R)
    r = agent.approve_all(t, R)
    assert r["status"] == "DONE" and all(b["status"] == "LOADED" for b in r["batches"])


def test_reject_closes_the_email_without_extracting(make, mailbox_dir, labels):
    agent, s = make()
    name = _first(labels, kind="irrelevant", injection=None)
    t = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    r = agent.reject_email(t, R, "not a report")
    assert r["status"] == "IRRELEVANT" and r["stage"] is None and not r["batches"]
    assert "rejected at email review by Test Reviewer: not a report" in r["notes"]
    assert _tools(s, t) <= BEFORE_APPROVAL | {"mark_processed"}


def test_irrelevant_emails_also_wait_so_they_can_be_recovered(make, mailbox_dir, labels):
    agent, _ = make()
    name = _first(labels, kind="irrelevant", injection=None)
    t = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    assert agent.waiting(t)["label"] in ("Irrelevant", "Uncertain")
    assert agent.approve_email(t, R)["status"] in ("IRRELEVANT", "DONE")  # processed anyway: nothing to stage


def test_the_agent_cannot_approve_and_data_actions_are_refused_at_email_stage(make, mailbox_dir, labels):
    agent, _ = make()
    name = _first(labels, kind="data", format="json", injection=None)
    t = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    r = agent.approve_email(t, "agent")
    assert r["stage"] == "email" and "a named human reviewer is required" in r["notes"][-1]
    with pytest.raises(ValueError, match="email review"):
        agent.approve_all(t, R)


def test_possible_injection_must_be_acknowledged(make, mailbox_dir, labels):
    agent, _ = make()
    name = _first(labels, "body", kind="data")
    t = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    assert agent.waiting(t)["guard"]["suspected"]
    r = agent.approve_email(t, R)
    assert r["stage"] == "email" and "must be acknowledged" in r["notes"][-1]
    assert agent.approve_email(t, R, acknowledge_injection=True)["stage"] in ("data", None)


def test_pending_email_review_survives_a_restart(make, mailbox_dir, labels, tmp_path):
    name = _first(labels, kind="data", format="csv", injection=None)
    agent, s = make(sqlite_checkpointer(tmp_path / "state"))
    t = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    # a new process: new checkpointer connection and a new Agent over the same stores
    again = Agent(s, sqlite_checkpointer(tmp_path / "state"))
    assert again.waiting(t)["stage"] == "email"
    assert again.approve_email(t, R)["stage"] == "data"


def test_a_forwarded_copy_is_a_duplicate_without_review(make, mailbox_dir, labels):
    agent, s = make()
    fwd = next(n for n, m in sorted(labels.items()) if m["kind"] == "forward" and not m["injection"])
    original = next(n for n, m in labels.items() if m["message_id"] == labels[fwd]["duplicate_of"])
    first = agent.submit("local", original, (mailbox_dir / original).read_bytes())
    assert first["stage"] == "email"  # the original still waits: its attachments are known from ingest
    r = agent.submit("local", fwd, (mailbox_dir / fwd).read_bytes())
    assert r["status"] == "DUPLICATE" and r["stage"] is None
    assert "classify_email" not in _tools(s, r["thread_id"])
    assert [p["thread_id"] for p in agent.pending("email")] == [first["thread_id"]]


def test_without_a_classifier_emails_go_straight_to_data_review(targets, _seeded, labels, mailbox_dir, tmp_path):
    ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
    agent = Agent(memory_services(targets, ref, TruthPlanner(labels), tmp_path / "raw"), InMemorySaver())
    name = _first(labels, kind="data", format="csv", injection=None)
    r = agent.submit("local", name, (mailbox_dir / name).read_bytes())
    assert r["stage"] == "data" and r["batches"] and r["classification"] is None
