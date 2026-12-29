"""Run the ingestion graph over a mailbox, list what waits for review, and apply human decisions."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from collections.abc import Callable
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
    def __init__(self, services: Services, checkpointer: Any, reporter: Any = None) -> None:
        """reporter: an object with run() (mailgate.report.graph.ReportAgent), called after a load."""
        self.s = services
        self.graph = build_graph(services, checkpointer)
        self.reporter = reporter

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
        return self._after(thread)

    def run(self, mailbox: Mailbox, limit: int | None = None,
            should_stop: Callable[[], bool] | None = None) -> list[dict]:
        """Process the mailbox once. should_stop is checked between emails (graceful shutdown)."""
        out = []
        for n, (ext_id, raw) in enumerate(mailbox.fetch_raw()):
            if (limit is not None and n >= limit) or (should_stop is not None and should_stop()):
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

    def pending(self, stage: str | None = None) -> list[dict]:
        """Threads waiting for a human: stage "email" (approve for processing) or "data" (approve rows)."""
        out = [p for t in self.s.control.threads_in_review() if (p := self.waiting(t)) is not None]
        return [p for p in out if stage is None or p.get("stage", "data") == stage]

    def _email_decision(self, thread_id: str, decision: dict) -> dict:
        payload = self.waiting(thread_id)
        if payload is None or payload.get("stage") != "email":
            raise ValueError(f"thread {thread_id} is not waiting at email review")
        return self.resume(thread_id, decision)

    def approve_email(self, thread_id: str, reviewer: str, acknowledge_injection: bool = False) -> dict:
        """First approval: allow this email to be extracted, mapped, validated and staged."""
        return self._email_decision(thread_id, {"reviewer": reviewer, "action": "approve",
                                                "acknowledge_injection": acknowledge_injection})

    def reject_email(self, thread_id: str, reviewer: str, comment: str | None = None) -> dict:
        """Close the email without extracting anything (status IRRELEVANT)."""
        return self._email_decision(thread_id, {"reviewer": reviewer, "action": "reject", "comment": comment})

    def resume(self, thread_id: str, decision: dict) -> dict:
        if self.waiting(thread_id) is None:
            raise ValueError(f"thread {thread_id} is not waiting for review")
        try:
            self.graph.invoke(Command(resume=decision), self.config(thread_id))
        except Exception as e:  # noqa: BLE001
            self._dead_letter(thread_id, e)
        return self._after(thread_id)

    def _after(self, thread_id: str) -> dict:
        """After a step that loaded new rows, generate a report for the new data (never blocks ingestion)."""
        out = self.summary(thread_id)
        new_rows = any(b["status"] == "LOADED" and (b.get("load") or {}).get("inserted") and
                       not (b.get("load") or {}).get("already_loaded") for b in out["batches"])
        if self.reporter is None or not new_rows or out["waiting_for_review"]:
            return out
        try:
            out["report"] = self.reporter.run()
        except Exception as e:  # noqa: BLE001 - the data is loaded either way; the report can be re-run
            self.s.audit.record(AuditEntry(thread_id, "report", None, "agent", "report_failed", "error",
                                           detail=f"{type(e).__name__}: {str(e)[:1000]}"))
            out["report"] = {"error": f"{type(e).__name__}: {e}"}
        return out

    def _decide_all(self, thread_id: str, reviewer: str, action: str, acknowledge_injection: bool,
                    batch_ids: list[str] | None, comment: str | None = None) -> dict:
        payload = self.waiting(thread_id)
        if payload is None:
            raise ValueError(f"thread {thread_id} is not waiting for review")
        if payload.get("stage") == "email":
            raise ValueError(f"thread {thread_id} is waiting at email review: use approve_email / reject_email")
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
        stage = "email" if "email_review" in snap.next else "data" if "review" in snap.next else None
        return {"thread_id": thread_id, "status": v.get("status"),
                "waiting_for_review": stage is not None, "stage": stage, "next": list(snap.next),
                "injection_suspected": bool((v.get("guard") or {}).get("suspected")
                                            or ((v.get("email") or {}).get("guard") or {}).get("suspected")),
                "classification": {k: (v.get("email") or {}).get(k) for k in ("label", "reason", "by")}
                                  if v.get("email") else None,
                "batches": [{"batch_id": b["batch_id"], "table": b["target_table"], "status": b["status"],
                             "version": b.get("version"),
                             **{k: b["counts"].get(k, 0) for k in ("rows", "VALID", "WARNING", "ERROR", "EXCLUDED")},
                             "load": b.get("load"), "error": b.get("error")}
                            for b in v.get("batches", [])],
                "notes": v.get("notes", [])}
