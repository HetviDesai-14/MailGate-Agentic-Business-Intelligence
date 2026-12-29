"""The watch loop: new mail each cycle, known mail skipped, failures counted, a clean stop."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.agent.watch import StopFlag, watch
from mailgate.bench.truth import TruthPlanner
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.schema import snapshot
from mailgate.triage import EmailClassifier
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


@pytest.fixture(scope="module")
def _seeded():
    return MemoryReference.from_synthetic()


@pytest.fixture
def agent(targets, _seeded, labels, tmp_path):
    ref = MemoryReference({t: list(rows) for t, rows in _seeded.tables.items()})
    s = memory_services(targets, ref, TruthPlanner(labels), tmp_path / "raw", email_classifier=EmailClassifier(targets))
    return Agent(s, InMemorySaver())


def _pick(labels, n):
    return [f for f, m in sorted(labels.items()) if m["kind"] == "data" and not m["injection"]][:n]


class FlakyMailbox(LocalMailbox):
    """Fails on the cycles listed, like a dropped network or database connection."""

    def __init__(self, folder: Path, fail_on: set[int]) -> None:
        super().__init__(folder)
        self.calls, self.fail_on = 0, fail_on

    def fetch_raw(self):
        self.calls += 1
        if self.calls in self.fail_on:
            raise ConnectionError("mail server not reachable")
        yield from super().fetch_raw()


def test_new_mail_is_picked_up_and_known_mail_is_skipped(agent, mailbox_dir, labels, tmp_path):
    box = tmp_path / "inbox"
    box.mkdir()
    first, second = _pick(labels, 2)
    shutil.copy(mailbox_dir / first, box)
    lines: list[str] = []
    slept: list[float] = []

    def sleep(s):  # the second email arrives while the loop waits
        slept.append(s)
        if len(slept) == 1:
            shutil.copy(mailbox_dir / second, box)

    stats = watch(agent, LocalMailbox(box), every=2, cycles=3, sleep=sleep, out=lines.append)
    assert (stats.cycles, stats.new, stats.already_known, stats.errors) == (3, 2, 3, 0)
    assert sum(slept) == 4  # two waits of 2 s, in 1 s steps
    assert "cycle 1: 1 new, 0 duplicates, 0 already known | waiting: Email Review 1, Data Review 0" in lines[1]
    assert "cycle 2: 1 new, 0 duplicates, 1 already known | waiting: Email Review 2" in lines[2]
    assert lines[-1].startswith("stopped after 3 cycle(s): 2 new")
    assert len(agent.pending("email")) == 2  # emails waiting for a person do not block the loop


def test_a_failing_cycle_is_counted_and_the_loop_carries_on(agent, mailbox_dir, labels, tmp_path):
    box = tmp_path / "inbox"
    box.mkdir()
    shutil.copy(mailbox_dir / _pick(labels, 1)[0], box)
    lines: list[str] = []
    slept: list[float] = []
    stats = watch(agent, FlakyMailbox(box, fail_on={1}), every=1, cycles=2, sleep=slept.append, out=lines.append)
    assert (stats.errors, stats.new) == (1, 1)
    assert "ConnectionError: mail server not reachable" in stats.last_error and "retrying" in lines[1]
    assert sum(slept) == 2  # backs off: twice the interval after one failure


def test_stop_request_ends_the_loop_cleanly(agent, mailbox_dir, labels, tmp_path):
    box = tmp_path / "inbox"
    box.mkdir()
    for f in _pick(labels, 3):
        shutil.copy(mailbox_dir / f, box)
    flag = StopFlag()
    seen = {"n": 0}

    class OneThenStop(LocalMailbox):
        def fetch_raw(self):
            for item in super().fetch_raw():
                seen["n"] += 1
                yield item
                flag.stop = True  # Ctrl+C while the first email is being handled

    lines: list[str] = []
    stats = watch(agent, OneThenStop(box), every=60, should_stop=flag, sleep=lambda s: None, out=lines.append)
    assert stats.cycles == 1 and stats.new == 1  # the current email was finished, the rest left for later
    assert lines[-1].startswith("stopped after 1 cycle(s)")
