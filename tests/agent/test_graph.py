"""Day 9: the LangGraph ingestion agent (in-memory stores; SQL Server version in test_graph_sql.py)."""
from __future__ import annotations

import csv
import io
from collections import Counter
from email.message import EmailMessage
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.exc import OperationalError

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent, sqlite_checkpointer
from mailgate.agent.stores import MemoryStaging
from mailgate.agent.tools import PermissionDenied, ToolContext
from mailgate.bench.truth import TruthPlanner
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"


@pytest.fixture(scope="session")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="session")
def _seeded():
    return MemoryReference.from_synthetic()


@pytest.fixture
def reference(_seeded):
    """A fresh copy per test: approved batches are loaded into it."""
    return MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})


@pytest.fixture
def make_agent(targets, reference, labels, tmp_path):
    def make(checkpointer=None, services=None):
        s = services or memory_services(targets, reference, TruthPlanner(labels), tmp_path / "raw")
        return Agent(s, checkpointer or InMemorySaver())
    return make


def _raw(mailbox_dir: Path, name: str) -> bytes:
    return (mailbox_dir / name).read_bytes()


def _first(labels: dict, **want) -> str:
    return next(n for n, m in sorted(labels.items()) if all(m.get(k) == v for k, v in want.items()))


def test_whole_mailbox_routes_every_email(make_agent, mailbox_dir, labels):
    agent = make_agent()
    results = agent.run(LocalMailbox(mailbox_dir))
    got = Counter((labels[r["external_id"]]["kind"], r["status"]) for r in results)
    assert got[("data", "REVIEW")] == 121  # every structured data email is staged and paused
    assert got[("data", "IRRELEVANT")] == 4  # prose-only emails: no free-text extractor in these services
    assert got[("forward", "DUPLICATE")] == 10
    assert got[("irrelevant", "IRRELEVANT")] == 14
    assert got[("irrelevant", "REVIEW")] == 1  # irrelevant, but an injection attempt: a human must look
    assert len(agent.pending()) == 122
    flagged = {r["external_id"] for r in results if r["injection_suspected"]}
    assert flagged == {n for n, m in labels.items() if m["injection"] and m["kind"] != "forward"}


def test_pause_then_approve_exactly_what_was_shown(make_agent, mailbox_dir, labels):
    agent = make_agent()
    name = _first(labels, kind="data", format="csv", injection=None)
    r = agent.submit("local", name, _raw(mailbox_dir, name))
    assert r["status"] == "REVIEW" and r["waiting_for_review"]
    payload = agent.waiting(r["thread_id"])
    batch = payload["batches"][0]

    wrong = {"reviewer": "Test Reviewer", "decisions": [{**batch, "action": "approve", "content_hash": "0" * 64}]}
    after = agent.resume(r["thread_id"], wrong)
    assert after["waiting_for_review"] and any("refused" in n for n in after["notes"])

    done = agent.approve_all(r["thread_id"], "Test Reviewer")
    assert done["status"] == "DONE" and done["batches"][0]["status"] == "LOADED"
    rec = agent.s.control.get_batch(batch["batch_id"])
    assert (rec.status, rec.approved_by, rec.approved_version) == ("LOADED", "Test Reviewer", batch["version"])
    assert rec.approved_content_hash == batch["content_hash"]


def test_agent_cannot_approve_and_injection_must_be_acknowledged(make_agent, mailbox_dir, labels):
    agent = make_agent()
    name = next(n for n, m in sorted(labels.items()) if m["kind"] == "data" and m["injection"])
    t = agent.submit("local", name, _raw(mailbox_dir, name))["thread_id"]
    assert agent.approve_all(t, "agent")["waiting_for_review"]  # the agent is not a reviewer
    out = agent.approve_all(t, "Test Reviewer")  # injection not acknowledged
    assert out["waiting_for_review"] and any("acknowledged" in n for n in out["notes"])
    assert agent.approve_all(t, "Test Reviewer", acknowledge_injection=True)["status"] == "DONE"


def test_reject(make_agent, mailbox_dir, labels):
    agent = make_agent()
    name = _first(labels, kind="data", format="json", injection=None)
    t = agent.submit("local", name, _raw(mailbox_dir, name))["thread_id"]
    out = agent.reject_all(t, "Test Reviewer", "wrong period")
    assert out["status"] == "DONE" and out["batches"][0]["status"] == "REJECTED"


def test_state_survives_a_restart(targets, reference, labels, mailbox_dir, tmp_path):
    services = memory_services(targets, reference, TruthPlanner(labels), tmp_path / "raw")
    name = _first(labels, kind="data", format="xlsx", injection=None)
    first = Agent(services, sqlite_checkpointer(tmp_path / "state"))
    t = first.submit("local", name, _raw(mailbox_dir, name))["thread_id"]
    del first  # "process exits" while the email waits for review

    second = Agent(services, sqlite_checkpointer(tmp_path / "state"))
    assert second.waiting(t)["batches"][0]["target_table"] == labels[name]["target_table"]
    assert second.submit("local", name, _raw(mailbox_dir, name))["skipped"]  # not processed twice
    assert second.approve_all(t, "Test Reviewer")["status"] == "DONE"


class FlakyStaging(MemoryStaging):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    def write(self, *a, **kw):  # noqa: ANN002, ANN003, ANN201
        if self.failures > 0:
            self.failures -= 1
            raise OperationalError("INSERT", {}, ConnectionError("database went away"))
        return super().write(*a, **kw)


def test_transient_errors_are_retried_a_bounded_number_of_times(targets, reference, labels, mailbox_dir, tmp_path,
                                                                make_agent):
    name = _first(labels, kind="data", format="csv", injection=None)
    s = memory_services(targets, reference, TruthPlanner(labels), tmp_path / "raw")
    s.staging = FlakyStaging(failures=2)
    assert make_agent(services=s).submit("local", name, _raw(mailbox_dir, name))["status"] == "REVIEW"

    s2 = memory_services(targets, reference, TruthPlanner(labels), tmp_path / "raw2")
    s2.staging = FlakyStaging(failures=99)
    agent = make_agent(services=s2)
    out = agent.submit("local", name, _raw(mailbox_dir, name))
    msg_id = next(iter(s2.control.messages))
    assert s2.control.message_status(msg_id) == "FAILED"
    assert [e.action for e in s2.audit.entries].count("dead_letter") == 1
    assert sum(1 for e in s2.audit.entries if e.tool == "write_staging" and e.outcome == "error") == 3

    s2.staging.failures = 0  # the database is back: continue from the last checkpoint
    again = agent.retry(out["thread_id"])
    assert again["status"] == "REVIEW" and again["waiting_for_review"]
    assert sum(1 for e in s2.audit.entries if e.tool == "ingest_message") == 1  # finished steps not repeated


def test_tool_permissions_are_enforced_and_audited(make_agent):
    agent = make_agent()
    tools = agent.s.tools
    with pytest.raises(PermissionDenied):
        tools.call(ToolContext("t1", "analyse"), "write_staging", target=None, batch_id="x", rows=[], source_rows=[])
    with pytest.raises(PermissionDenied):  # human-only tool called by the agent
        tools.call(ToolContext("t1", "decide"), "record_decision", batch_id="x", action="approve", reviewer="agent")
    with pytest.raises(PermissionDenied):  # no node may write the target tables yet
        tools.check(ToolContext("t1", "finish"), "load_target")
    denied = [e for e in agent.s.audit.entries if e.outcome == "denied"]
    assert [e.tool for e in denied] == ["write_staging", "record_decision"]


def test_confirmed_mapping_is_reused_for_the_same_sender_and_layout(make_agent, mailbox_dir, labels):
    agent = make_agent()
    name = _first(labels, kind="data", format="csv", injection=None, target_table="Customer")
    t = agent.submit("local", name, _raw(mailbox_dir, name))["thread_id"]
    agent.approve_all(t, "Test Reviewer")

    lab = labels[name]
    headers = [c["source"] for c in lab["datasets"][0]["columns"]]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    w.writerow(["7001" if "ID" in h or "No" in h else "Fleet" if "Type" in h or "Segment" in h else "x"
                for h in headers])
    msg = EmailMessage()
    msg["From"], msg["Subject"], msg["Message-ID"] = lab_sender(mailbox_dir, name), "next batch", "<reuse-1@test>"
    msg.set_content("attached")
    msg.add_attachment(buf.getvalue().encode(), maintype="text", subtype="csv", filename="next.csv")
    planner_calls = Counter(e.tool for e in agent.s.audit.entries)["plan_table"]
    t2 = agent.submit("local", "next.eml", msg.as_bytes())["thread_id"]
    assert agent.waiting(t2)["batches"][0]["origin"] == "saved"
    assert Counter(e.tool for e in agent.s.audit.entries)["plan_table"] == planner_calls  # planner not asked


def lab_sender(mailbox_dir: Path, name: str) -> str:
    from mailgate.ingest.models import parse_eml

    return parse_eml(_raw(mailbox_dir, name), "local").sender
