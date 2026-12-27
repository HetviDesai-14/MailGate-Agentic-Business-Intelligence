"""Run the ingestion graph over a mailbox, list what waits for review, and apply human decisions."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from mailgate.ingest.mailbox import Mailbox
from mailgate.ingest.models import parse_eml

from .audit import AuditEntry
from .graph import Services, build_graph


def sqlite_checkpointer(state_dir: Path) -> SqliteSaver:
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(Path(state_dir) / "checkpoints.sqlite"), check_same_thread=False))


class Agent:
    def __init__(self, services: Services, checkpointer: Any) -> None:
        self.s = services
        self.graph = build_graph(services, checkpointer)

    @staticmethod
    def config(thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_id}}

    # ------------------------------------------------------------ processing

    def submit(self, mailbox: str, external_id: str | None, raw: bytes) -> dict:
        """Process one raw email. Each email is one graph thread, keyed by its Message-ID hash."""
        sha = self.s.raw_store.put_bytes(raw)
        thread = parse_eml(raw, mailbox, external_id).message_id_hash
        cfg = self.config(thread)
        if self.graph.get_state(cfg).values:
            return {**self.summary(thread), "skipped": "already started (use retry for failed threads)"}
        try:
            self.graph.invoke({"thread_id": thread, "mailbox": mailbox, "external_id": external_id,
                               "raw_sha256": sha, "notes": []}, cfg)
        except Exception as e:  # noqa: BLE001 - dead letter: record and keep going with the next email
            self._dead_letter(thread, e)
        return self.summary(thread)

    def run(self, mailbox: Mailbox, limit: int | None = None) -> list[dict]:
        out = []
        for n, (ext_id, raw) in enumerate(mailbox.fetch_raw()):
            if limit is not None and n >= limit:
                break
            out.append({"external_id": ext_id, **self.submit(mailbox.name, ext_id, raw)})
        return out

    def retry(self, thread_id: str) -> dict:
        """Continue a failed thread from its last checkpoint (completed steps are not repeated)."""
        try:
            self.graph.invoke(None, self.config(thread_id))
        except Exception as e:  # noqa: BLE001
            self._dead_letter(thread_id, e)
        return self.summary(thread_id)

    def _dead_letter(self, thread_id: str, e: Exception) -> None:
        values = self.graph.get_state(self.config(thread_id)).values
        msg_id = (values.get("message") or {}).get("db_id")
        if msg_id is not None:
            self.s.control.set_message_status(msg_id, "FAILED")
        self.s.audit.record(AuditEntry(thread_id, None, None, "agent", "dead_letter", "error",
                                       detail=f"{type(e).__name__}: {str(e)[:1000]}"))

    # ------------------------------------------------------------ review

    def waiting(self, thread_id: str) -> dict | None:
        """The review payload if this thread is paused for a human, else None."""
        snap = self.graph.get_state(self.config(thread_id))
        interrupts = list(getattr(snap, "interrupts", ()) or ())
        if not interrupts:
            interrupts = [i for t in snap.tasks for i in (t.interrupts or ())]
        return interrupts[0].value if interrupts else None

    def pending(self) -> list[dict]:
        return [p for t in self.s.control.threads_in_review() if (p := self.waiting(t)) is not None]

    def resume(self, thread_id: str, decision: dict) -> dict:
        if self.waiting(thread_id) is None:
            raise ValueError(f"thread {thread_id} is not waiting for review")
        try:
            self.graph.invoke(Command(resume=decision), self.config(thread_id))
        except Exception as e:  # noqa: BLE001
            self._dead_letter(thread_id, e)
        return self.summary(thread_id)

    def _decide_all(self, thread_id: str, reviewer: str, action: str, acknowledge_injection: bool,
                    batch_ids: list[str] | None, comment: str | None = None) -> dict:
        payload = self.waiting(thread_id)
        if payload is None:
            raise ValueError(f"thread {thread_id} is not waiting for review")
        decisions = []
        for b in payload["batches"]:
            if batch_ids is not None and b["batch_id"] not in batch_ids:
                continue
            d = {"batch_id": b["batch_id"], "action": action, "comment": comment}
            if action == "approve":  # approve exactly what the reviewer was shown
                d.update(version=b["version"], content_hash=b["content_hash"])
            decisions.append(d)
        return self.resume(thread_id, {"reviewer": reviewer, "acknowledge_injection": acknowledge_injection,
                                       "decisions": decisions, "dismiss": action == "dismiss"})

    def approve_all(self, thread_id: str, reviewer: str, acknowledge_injection: bool = False,
                    batch_ids: list[str] | None = None) -> dict:
        return self._decide_all(thread_id, reviewer, "approve", acknowledge_injection, batch_ids)

    def reject_all(self, thread_id: str, reviewer: str, comment: str, acknowledge_injection: bool = False,
                   batch_ids: list[str] | None = None) -> dict:
        return self._decide_all(thread_id, reviewer, "reject", acknowledge_injection, batch_ids, comment)

    def dismiss(self, thread_id: str, reviewer: str) -> dict:
        """Close a security-only review (possible injection, nothing staged)."""
        return self._decide_all(thread_id, reviewer, "dismiss", True, None)

    def summary(self, thread_id: str) -> dict:
        snap = self.graph.get_state(self.config(thread_id))
        v = snap.values or {}
        return {"thread_id": thread_id, "status": v.get("status"),
                "waiting_for_review": "review" in snap.next, "next": list(snap.next),
                "injection_suspected": (v.get("guard") or {}).get("suspected", False),
                "batches": [{"batch_id": b["batch_id"], "table": b["target_table"], "status": b["status"],
                             **{k: b["counts"][k] for k in ("rows", "VALID", "WARNING", "ERROR")}}
                            for b in v.get("batches", [])],
                "notes": v.get("notes", [])}
