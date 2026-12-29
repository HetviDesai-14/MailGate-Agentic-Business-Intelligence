"""Day 12: the review web UI drives the same agent actions as the CLI, safely."""
from __future__ import annotations

from email import message_from_bytes
from email.policy import default as default_policy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.bench.truth import TruthPlanner
from mailgate.review.app import create_app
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
def ui(targets, _seeded, labels, tmp_path):
    ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
    s = memory_services(targets, ref, TruthPlanner(labels), tmp_path / "raw")
    agent = Agent(s, InMemorySaver())
    client = TestClient(create_app(agent), base_url="http://127.0.0.1")
    return agent, s, client


def _with_error(labels, etype, column):
    for name, m in sorted(labels.items()):
        if m["kind"] != "data" or m.get("injection"):
            continue
        if any(e["type"] == etype and e["column"] == column for e in m["datasets"][0]["expected_errors"]):
            return name
    raise LookupError(etype)


def _login(client, thread=None):
    client.get(f"/t/{thread}" if thread else "/")
    r = client.post("/reviewer", data={"csrf": client.cookies["mg_csrf"], "name": R}, follow_redirects=False)
    assert r.status_code == 303
    return client.cookies["mg_csrf"]


def _batch(agent, thread):
    return agent.waiting(thread)["batches"][0]


def test_pages_carry_security_headers_and_refuse_other_hosts(ui):
    _, _, client = ui
    r = client.get("/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script-src" not in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    assert "<script" not in r.text
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400  # DNS-rebinding guard
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404
    assert client.get("/t/not-a-thread").status_code == 404


def test_actions_need_a_matching_form_token_and_a_reviewer_name(ui, mailbox_dir, labels):
    agent, _, client = ui
    name = _with_error(labels, "check_violation", "PaymentType")
    thread = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    b = _batch(agent, thread)
    form = {"batch_id": b["batch_id"], "action": "approve", "version": b["version"], "content_hash": b["content_hash"]}

    client.get(f"/t/{thread}")
    assert client.post(f"/t/{thread}/decide", data={**form, "csrf": "forged"}).status_code == 403
    assert client.post(f"/t/{thread}/decide", data={**form, "csrf": client.cookies["mg_csrf"]}).status_code == 400
    assert client.post("/reviewer", data={"csrf": client.cookies["mg_csrf"], "name": "agent"}).status_code == 400
    assert agent.waiting(thread) is not None  # nothing was decided


def test_review_fix_approve_and_load_through_the_ui(ui, mailbox_dir, labels):
    agent, s, client = ui
    name = _with_error(labels, "check_violation", "PaymentType")
    thread = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    b1 = _batch(agent, thread)
    csrf = _login(client, thread)

    index = client.get("/")
    assert f"/t/{thread}" in index.text
    page = client.get(f"/t/{thread}")
    assert page.status_code == 200 and "Sale" in page.text and "CHECK_VIOLATION" in page.text.upper()

    target = s.targets["Sale"]
    row = next(r for r in s.staging.read(target, b1["batch_id"])
               if any(i.get("column") == "PaymentType" and i["severity"] == "error" for i in r.errors))
    r = client.post(f"/t/{thread}/edit", follow_redirects=False,
                    data={"csrf": csrf, "batch_id": b1["batch_id"], "version": b1["version"], "row": row.row_num,
                          "column": "PaymentType", "value": "Lease"})
    assert r.status_code == 303 and r.headers["location"] == f"/t/{thread}"
    b2 = _batch(agent, thread)
    assert b2["version"] == b1["version"] + 1 and b2["counts"]["ERROR"] == b1["counts"]["ERROR"] - 1
    assert b2["edits"][-1]["by"] == R

    # a form rendered for the old version cannot approve the new content
    client.post(f"/t/{thread}/decide", data={"csrf": csrf, "batch_id": b1["batch_id"], "action": "approve",
                                            "version": b1["version"], "content_hash": b1["content_hash"]})
    assert agent.waiting(thread) is not None

    client.post(f"/t/{thread}/decide", data={"csrf": csrf, "batch_id": b2["batch_id"], "action": "approve",
                                            "version": b2["version"], "content_hash": b2["content_hash"]})
    assert agent.waiting(thread) is None
    done = agent.summary(thread)["batches"][0]
    assert done["status"] == "LOADED" and done["load"]["inserted"] == b2["counts"]["VALID"] + b2["counts"]["WARNING"]
    assert "LOADED" in client.get(f"/t/{thread}").text
    assert client.post(f"/t/{thread}/decide", data={"csrf": csrf, "batch_id": b2["batch_id"], "action": "approve",
                                                   "version": b2["version"]}).status_code == 409


def test_exclude_and_reject_through_the_ui(ui, mailbox_dir, labels):
    agent, s, client = ui
    name = _with_error(labels, "check_violation", "PaymentType")
    thread = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    b1 = _batch(agent, thread)
    csrf = _login(client, thread)
    client.post(f"/t/{thread}/exclude", data={"csrf": csrf, "batch_id": b1["batch_id"], "version": b1["version"],
                                             "row": 0})
    b2 = _batch(agent, thread)
    assert b2["version"] == b1["version"] + 1 and b2["counts"]["EXCLUDED"] == 1
    client.post(f"/t/{thread}/decide", data={"csrf": csrf, "batch_id": b2["batch_id"], "action": "reject",
                                            "version": b2["version"], "comment": "wrong month"})
    assert agent.waiting(thread) is None
    assert agent.summary(thread)["batches"][0]["status"] == "REJECTED"


def test_remap_form_restages_with_the_chosen_columns(ui, mailbox_dir, labels):
    agent, s, client = ui
    name = _with_error(labels, "check_violation", "PaymentType")
    thread = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    b1 = _batch(agent, thread)
    csrf = _login(client, thread)
    form = {"csrf": csrf, "batch_id": b1["batch_id"], "version": b1["version"]}
    for cm in b1["mapping"]["columns"]:
        if cm["target"] == "Email":  # optional column: drop it from the mapping
            continue
        form[f"src__{cm['target']}"] = cm["source"]
        form[f"how__{cm['target']}"] = ("direct" if cm.get("how") != "lookup"
                                         else f"lookup:{cm['lookup_table']}.{cm['lookup_column']}")
    client.post(f"/t/{thread}/remap", data=form)
    b2 = _batch(agent, thread)
    assert b2["version"] == b1["version"] + 1 and b2["origin"] == "human"
    assert {c["target"] for c in b2["mapping"]["columns"]} == {c["target"] for c in b1["mapping"]["columns"]} - {"Email"}


def test_hostile_email_text_is_escaped_and_the_warning_is_shown(ui, mailbox_dir, labels):
    agent, _, client = ui
    name = next(n for n, m in sorted(labels.items()) if m.get("injection") and m["kind"] == "data")
    raw = (mailbox_dir / name).read_bytes()
    msg = message_from_bytes(raw, policy=default_policy)
    msg.replace_header("Subject", '<script>alert("x")</script> ' + str(msg["Subject"]))
    del msg["Message-ID"]
    msg["Message-ID"] = "<ui-escape-test@mailgate.test>"
    thread = agent.submit("local", "ui-escape.eml", msg.as_bytes())["thread_id"]
    _login(client, thread)
    page = client.get(f"/t/{thread}")
    assert "Possible prompt injection" in page.text
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text


def test_a_crafted_remap_cannot_look_up_an_unrelated_table(ui, mailbox_dir, labels):
    agent, _, client = ui
    name = _with_error(labels, "check_violation", "PaymentType")
    thread = agent.submit("local", name, (mailbox_dir / name).read_bytes())["thread_id"]
    b1 = _batch(agent, thread)
    csrf = _login(client, thread)
    form = {"csrf": csrf, "batch_id": b1["batch_id"], "version": b1["version"]}
    for cm in b1["mapping"]["columns"]:
        form[f"src__{cm['target']}"] = cm["source"]
        form[f"how__{cm['target']}"] = "direct"
    form["how__DealershipID"] = "lookup:Customer.FullName"  # not the column's foreign key
    client.post(f"/t/{thread}/remap", data=form)
    b2 = _batch(agent, thread)
    assert b2["version"] == b1["version"] and b2["content_hash"] == b1["content_hash"]
    assert any("cannot be looked up" in n for n in agent.summary(thread)["notes"])
    assert client.post(f"/t/{thread}/remap", data={"csrf": csrf, "batch_id": b1["batch_id"]}).status_code == 400
