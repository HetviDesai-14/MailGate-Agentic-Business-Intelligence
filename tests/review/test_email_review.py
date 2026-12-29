"""The Email Review section of the review website: approve or reject emails before any extraction."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.bench.truth import TruthPlanner
from mailgate.review.app import create_app
from mailgate.schema import snapshot
from mailgate.triage import EmailClassifier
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
def ui(targets, _seeded, labels, tmp_path):
    ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
    s = memory_services(targets, ref, TruthPlanner(labels), tmp_path / "raw", email_classifier=EmailClassifier(targets))
    agent = Agent(s, InMemorySaver())
    return agent, TestClient(create_app(agent), base_url="http://127.0.0.1")


def _login(client):
    client.get("/")
    r = client.post("/reviewer", data={"csrf": client.cookies["mg_csrf"], "name": R}, follow_redirects=False)
    assert r.status_code == 303
    return client.cookies["mg_csrf"]


def _submit(agent, mailbox_dir, labels, n, kind="data", where=None):
    names = [f for f, m in sorted(labels.items()) if m["kind"] == kind
             and ((m["injection"] or {}).get("location") == where if where else not m["injection"])][:n]
    return [agent.submit("local", f, (mailbox_dir / f).read_bytes())["thread_id"] for f in names]


def test_both_sections_are_listed(ui, mailbox_dir, labels):
    agent, client = ui
    data_ts = _submit(agent, mailbox_dir, labels, 2)
    other = _submit(agent, mailbox_dir, labels, 1, kind="irrelevant")
    page = client.get("/").text
    assert "Email Review" in page and "Data Review" in page
    assert all(t in page for t in data_ts + other)
    assert "Approve selected for processing" in page and "Classified as irrelevant" in page
    detail = client.get(f"/t/{data_ts[0]}").text
    assert "Relevant" in detail and "Approve for processing" in detail and "Attachments" in detail


def test_single_approve_moves_the_email_to_data_review(ui, mailbox_dir, labels):
    agent, client = ui
    (t,) = _submit(agent, mailbox_dir, labels, 1)
    csrf = _login(client)
    r = client.post(f"/t/{t}/email", data={"csrf": csrf, "action": "approve"}, follow_redirects=False)
    assert r.status_code == 303 and agent.waiting(t)["stage"] == "data"
    r = client.post(f"/t/{t}/email", data={"csrf": csrf, "action": "approve"}, follow_redirects=False)
    assert r.status_code == 409  # no longer at Email Review


def test_bulk_approve_and_reject(ui, mailbox_dir, labels):
    agent, client = ui
    ts = _submit(agent, mailbox_dir, labels, 3)
    (junk,) = _submit(agent, mailbox_dir, labels, 1, kind="irrelevant")
    csrf = _login(client)
    r = client.post("/emails/bulk", data={"csrf": csrf, "action": "approve", "thread": ts}, follow_redirects=False)
    assert r.headers["location"] == "/?done=3&skipped=0"
    assert all(agent.waiting(t)["stage"] == "data" for t in ts)
    r = client.post("/emails/bulk", data={"csrf": csrf, "action": "reject", "thread": [junk]}, follow_redirects=False)
    assert r.headers["location"] == "/?done=1&skipped=0"
    assert agent.summary(junk)["status"] == "IRRELEVANT"


def test_bulk_approve_skips_a_possible_injection(ui, mailbox_dir, labels):
    agent, client = ui
    (t,) = _submit(agent, mailbox_dir, labels, 1, where="body")
    csrf = _login(client)
    r = client.post("/emails/bulk", data={"csrf": csrf, "action": "approve", "thread": [t]}, follow_redirects=False)
    assert r.headers["location"] == "/?done=0&skipped=1" and agent.waiting(t)["stage"] == "email"
    r = client.post(f"/t/{t}/email", data={"csrf": csrf, "action": "approve", "ack": "true"}, follow_redirects=False)
    assert r.status_code == 303 and agent.waiting(t)["stage"] == "data"


def test_new_routes_need_the_form_token_and_a_known_action(ui, mailbox_dir, labels):
    agent, client = ui
    (t,) = _submit(agent, mailbox_dir, labels, 1)
    csrf = _login(client)
    assert client.post(f"/t/{t}/email", data={"csrf": "wrong", "action": "approve"}).status_code == 403
    assert client.post("/emails/bulk", data={"csrf": "wrong", "action": "approve", "thread": [t]}).status_code == 403
    assert client.post(f"/t/{t}/email", data={"csrf": csrf, "action": "load"}).status_code == 400
    assert client.post("/emails/bulk", data={"csrf": csrf, "action": "approve", "thread": ["../x"]}).status_code == 404
    assert agent.waiting(t)["stage"] == "email"
