"""`python -m mailgate.agent watch --every 60`: check the mailbox again and again, without extra infrastructure.

Each cycle runs the agent over the mailbox once. Emails already taken in are skipped (one graph thread
per email), so a cycle only does work for new mail. Emails waiting for a human do not block the loop:
their threads wait in the checkpoint store until someone decides in the review website.

- A failing cycle (database or network down) is printed and counted; the next cycle waits longer
  (up to 5 times the interval) and the loop carries on.
- Ctrl+C (or SIGTERM) asks the loop to stop: the email being processed is finished first, then it exits.
  A second Ctrl+C stops at once.
"""
from __future__ import annotations

import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from mailgate.ingest.mailbox import Mailbox

from .runner import Agent

MAX_BACKOFF = 5


@dataclass
class WatchStats:
    cycles: int = 0
    new: int = 0
    already_known: int = 0
    duplicates: int = 0
    errors: int = 0
    last_error: str | None = None
    statuses: dict[str, int] = field(default_factory=dict)


class StopFlag:
    """Set by Ctrl+C / SIGTERM; a second Ctrl+C raises KeyboardInterrupt as usual."""

    def __init__(self) -> None:
        self.stop = False

    def __call__(self) -> bool:
        return self.stop

    def install(self) -> None:
        def handler(signum, frame):  # noqa: ANN001, ARG001
            if self.stop:
                raise KeyboardInterrupt
            self.stop = True
            print("\nstopping after the current email (Ctrl+C again to stop now) ...", flush=True)

        signal.signal(signal.SIGINT, handler)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, handler)


def run_cycle(agent: Agent, mailbox: Mailbox, stats: WatchStats, should_stop: Callable[[], bool]) -> list[dict]:
    results = agent.run(mailbox, should_stop=should_stop)
    for r in results:
        if r.get("skipped"):
            stats.already_known += 1
            continue
        status = r.get("status") or "-"
        if status == "DUPLICATE":
            stats.duplicates += 1
        else:
            stats.new += 1
        stats.statuses[status] = stats.statuses.get(status, 0) + 1
    return results


def watch(agent: Agent, mailbox: Mailbox, every: float = 60, cycles: int | None = None,
          should_stop: Callable[[], bool] | None = None, sleep: Callable[[float], None] = time.sleep,
          out: Callable[[str], None] = print) -> WatchStats:
    stats = WatchStats()
    stop = should_stop or (lambda: False)
    failures = 0
    out(f"watching the {mailbox.name} mailbox every {every:g} s (Ctrl+C to stop)")
    while not stop() and (cycles is None or stats.cycles < cycles):
        stats.cycles += 1
        line = f"[{datetime.now():%H:%M:%S}] cycle {stats.cycles}: "
        try:
            results = run_cycle(agent, mailbox, stats, stop)
            failures = 0
            fresh = [r for r in results if not r.get("skipped")]
            dups = sum(1 for r in fresh if r.get("status") == "DUPLICATE")
            emails, data = len(agent.pending("email")), len(agent.pending("data"))
            line += (f"{len(fresh) - dups} new, {dups} duplicates, {len(results) - len(fresh)} already known | waiting: "
                     f"Email Review {emails}, Data Review {data} | totals: {stats.new} new, "
                     f"{stats.duplicates} duplicates, {stats.errors} errors")
        except Exception as e:  # noqa: BLE001 - keep watching; the next cycle retries
            failures += 1
            stats.errors += 1
            stats.last_error = f"{type(e).__name__}: {str(e)[:300]}"
            line += f"failed ({stats.last_error}); retrying"
        out(line)
        if stop() or (cycles is not None and stats.cycles >= cycles):
            break
        wait = every * min(2 ** failures, MAX_BACKOFF) if failures else every
        remaining = wait
        while remaining > 0 and not stop():  # in 1 s steps, so a stop request is noticed quickly
            step = min(1.0, remaining)
            sleep(step)
            remaining -= step
    out(f"stopped after {stats.cycles} cycle(s): {stats.new} new, {stats.duplicates} duplicates, "
        f"{stats.errors} errors")
    return stats
