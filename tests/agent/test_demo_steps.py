"""The demo's bulk approval: clean data is approved, possible injections are rejected, nothing-staged reviews dismissed."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

import mailgate.agent.factory as factory
from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.bench.truth import TruthPlanner
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "tests" / "fixtures" / "dbo_schema.json"


def _demo_steps():
    spec = importlib.util.spec_from_file_location("demo_steps", ROOT / "scripts" / "demo_steps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_bulk_approval_rejects_possible_injections(monkeypatch, mailbox_dir, labels, tmp_path):
    targets = snapshot.load(SNAPSHOT)
    agent = Agent(memory_services(targets, MemoryReference.from_synthetic(), TruthPlanner(labels), tmp_path / "raw"),
                  InMemorySaver())
    monkeypatch.setattr(factory, "sql_agent", lambda settings=None: agent)

    clean = next(n for n, m in sorted(labels.items()) if m["kind"] == "data" and not m["injection"])
    injected = next(n for n, m in sorted(labels.items()) if m["kind"] == "data" and m["injection"])
    only_injection = next(n for n, m in sorted(labels.items()) if m["kind"] == "irrelevant" and m["injection"])
    threads = {n: agent.submit("local", n, (mailbox_dir / n).read_bytes())["thread_id"]
               for n in (clean, injected, only_injection)}

    assert _demo_steps().approve_all("Test Reviewer") == 0

    status = {n: [b["status"] for b in agent.summary(t)["batches"]] for n, t in threads.items()}
    assert status[clean] == ["LOADED"]
    assert status[injected] and set(status[injected]) == {"REJECTED"}
    assert status[only_injection] == []
    assert agent.pending() == []


def test_reset_refuses_a_database_the_settings_do_not_point_at(monkeypatch, capsys):
    monkeypatch.setenv("MAILGATE_SQL_DATABASE", "MailGateDemo")
    assert _demo_steps().reset("MailGate") == 2
    assert "refusing" in capsys.readouterr().err
