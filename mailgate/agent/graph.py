"""The ingestion agent as a LangGraph state machine. One graph thread per email.

    START -> ingest -> analyse -> stage -> review (pause for a human) -> decide -> finish -> END
               |          |                  ^                            |
               |          |                  +------ still pending -------+
               +----------+-----> finish  (duplicate, irrelevant, or nothing to stage)

- Persistent state: every step is checkpointed (SQLite), so a crash or restart resumes the thread.
- Human in the loop: `review` calls interrupt(); the thread waits until a reviewer resumes it.
  Approvals are checked against the exact staged content (version + content hash).
- Bounded retries: I/O nodes retry transient database/network errors 3 times with backoff.
  Steps are idempotent, so a retry never duplicates anything.
- Audit + permissions: every side effect is a registered tool call, checked against
  config/permissions.yaml and written to the audit log; every node run is logged too.
- State holds only small JSON values (ids, hashes, summaries). Email bytes stay in the raw store
  and are re-read by hash, so the checkpoint never contains message content.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, interrupt
from sqlalchemy.exc import InterfaceError, OperationalError

from mailgate.extract.models import MessageExtraction
from mailgate.extract.router import extract_message
from mailgate.guard import scan
from mailgate.ingest.idempotency import IngestResult, Ledger, RawStore, register_attachments
from mailgate.ingest.models import MailItem, parse_eml
from mailgate.mapping.base import TablePlan, TablePlanner, sender_key, template_key
from mailgate.preprocess.normalize import clean_table
from mailgate.schema.reflect import TargetTable
from mailgate.staging.mapping import Mapping, apply_mapping, staged_hash
from mailgate.validate.engine import staging_errors, validate_rows
from mailgate.validate.reference import ReferenceData

from .audit import AuditEntry, AuditLog
from .stores import ApprovalError, ControlStore, StagingStore
from .tools import AGENT, ToolContext, ToolRegistry

FINAL_MESSAGE_STATUSES = {"DONE", "IRRELEVANT", "DUPLICATE", "FAILED", "REVIEW"}


class IngestState(TypedDict, total=False):
    thread_id: str
    mailbox: str
    external_id: str | None
    raw_sha256: str
    message: dict  # db_id, sender, subject
    status: str  # PROCESSING | DUPLICATE | IRRELEVANT | REVIEW | DONE
    notes: list[str]
    new_attachments: list[str]  # sha256 of attachments seen for the first time
    duplicate_attachments: list[str]  # file names of attachments already received in another email
    guard: dict  # suspected, summary, findings
    dismissed: bool  # a human dismissed a security-only review
    plans: list[dict]
    batches: list[dict]
    decision: dict  # last resume value from the reviewer


@dataclass
class Services:
    ledger: Ledger
    raw_store: RawStore
    control: ControlStore
    staging: StagingStore
    targets: dict[str, TargetTable]
    reference: ReferenceData
    planner: TablePlanner
    audit: AuditLog
    max_attachment_bytes: int = 20 * 1024 * 1024
    mark_processed: Callable[[str | None], None] | None = None
    tools: ToolRegistry = field(init=False)

    def __post_init__(self) -> None:
        self.tools = ToolRegistry(self.audit)
        _register_tools(self)


def is_transient(e: Exception) -> bool:
    return isinstance(e, (OperationalError, InterfaceError, ConnectionError, TimeoutError))


RETRY = RetryPolicy(max_attempts=3, initial_interval=0.5, backoff_factor=2.0, retry_on=is_transient)


# ------------------------------------------------------------------ tools (the only side effects)


def _register_tools(s: Services) -> None:
    def ingest_message(item: MailItem) -> IngestResult:
        msg_id, is_new = s.ledger.register_message(item)
        if not is_new and s.control.message_status(msg_id) in FINAL_MESSAGE_STATUSES:
            return IngestResult(item, msg_id, duplicate_message=True)
        res = IngestResult(item, msg_id)  # new, or our own earlier attempt that did not finish
        register_attachments(res, s.ledger, s.raw_store, s.max_attachment_bytes)
        return res

    def write_staging(target: TargetTable, batch_id: str, rows: list[dict], source_rows: list[int]) -> int:
        s.staging.ensure(target)
        return s.staging.write(target, batch_id, rows, source_rows)

    def validate_batch(target: TargetTable, mapping: Mapping, batch_id: str) -> dict:
        staged = s.staging.read(target, batch_id)
        res = validate_rows(target, mapping, s.reference, [r.values for r in staged])
        s.staging.set_status(target, batch_id, {rr.row_num: (rr.status, staging_errors(rr)) for rr in res.rows})
        return {"counts": res.counts, "issues": res.issue_counts(), "batch_issues": res.batch_issues,
                "content_hash": staged_hash(s.staging.read(target, batch_id), mapping)}

    def publish_version(batch_id: str, content_hash: str, mapping: Mapping, comment: str) -> int:
        version = s.control.add_version(batch_id, content_hash=content_hash, mapping=mapping, created_by=AGENT,
                                        comment=comment)
        s.control.set_batch_status(batch_id, "PENDING_REVIEW")
        return version

    def record_decision(batch_id: str, action: str, reviewer: str, version: int | None = None,
                        content_hash: str | None = None, comment: str | None = None) -> None:
        if action == "approve":
            s.control.approve(batch_id, version=version or 0, content_hash=content_hash or "", reviewer=reviewer)
        else:
            s.control.reject(batch_id, reviewer=reviewer, comment=comment)

    def save_mapping(sender: str, headers: list[str], mapping: Mapping, reviewer: str) -> int:
        return s.control.save_mapping(sender_key=sender_key(sender), template_key=template_key(headers),
                                      mapping=mapping, confirmed_by=reviewer)

    t = s.tools
    t.register("ingest_message", ingest_message)
    t.register("extract_tables", lambda item, shas: extract_message(
        item, [a for a in item.attachments if a.sha256 in set(shas)]))
    t.register("scan_injection", scan)
    t.register("plan_table", lambda table, sender, thread_id: s.planner.plan(table, sender=sender, thread_id=thread_id))
    t.register("write_staging", write_staging)
    t.register("validate_batch", validate_batch)
    t.register("create_review", lambda **kw: s.control.create_batch(**kw))
    t.register("publish_version", publish_version)
    t.register("set_message_status", lambda message_db_id, status, **kw: s.control.set_message_status(
        message_db_id, status, **kw))
    t.register("record_decision", record_decision)
    t.register("save_mapping", save_mapping)
    t.register("mark_processed", lambda external_id: s.mark_processed(external_id) if s.mark_processed else None)


# ------------------------------------------------------------------ graph


def build_graph(s: Services, checkpointer: Any):  # noqa: ANN201, C901
    def ctx(state: IngestState, node: str, actor: str = AGENT) -> ToolContext:
        return ToolContext(state.get("thread_id"), node, actor)

    def load_item(state: IngestState) -> MailItem:
        return parse_eml(s.raw_store.get(state["raw_sha256"]), state.get("mailbox", "local"), state.get("external_id"))

    def extraction(state: IngestState, node: str) -> tuple[MailItem, MessageExtraction]:
        item = load_item(state)
        return item, s.tools.call(ctx(state, node), "extract_tables", item=item, shas=state.get("new_attachments", []))

    # -- nodes --------------------------------------------------------------

    def ingest(state: IngestState) -> dict:
        item = load_item(state)
        res: IngestResult = s.tools.call(ctx(state, "ingest"), "ingest_message", item=item)
        message = {"db_id": res.message_db_id, "sender": item.sender, "subject": item.subject}
        if res.duplicate_message:  # db_id None: the first copy's status must not be touched
            return {"message": {**message, "db_id": None}, "status": "DUPLICATE",
                    "notes": ["message already processed"]}
        s.tools.call(ctx(state, "ingest"), "set_message_status", message_db_id=res.message_db_id,
                     status="PROCESSING", thread_id=state["thread_id"])
        notes = [f"rejected {a.filename}: {why}" for a, why in res.rejected]
        dups = [a.filename for a, rec in res.attachments if rec.is_duplicate]
        if dups:
            notes.append(f"already received earlier, not processed again: {', '.join(dups)}")
        return {"message": message, "status": "PROCESSING", "notes": notes,
                "new_attachments": [a.sha256 for a in res.new_attachments], "duplicate_attachments": dups}

    def analyse(state: IngestState) -> dict:
        item, ex = extraction(state, "analyse")
        report = s.tools.call(ctx(state, "analyse"), "scan_injection", extraction=ex)
        guard = {"suspected": report.injection_suspected, "summary": report.summary(),
                 "findings": [{"location": f.location, "pattern": f.pattern} for f in report.findings][:20]}
        notes = list(state.get("notes", [])) + [f"skipped {name}: {why}" for name, why in ex.skipped]
        plans = []
        for i, table in enumerate(ex.tables):
            clean = clean_table(table)
            plan = _saved_plan(s, item.sender, clean.headers) or s.tools.call(
                ctx(state, "analyse"), "plan_table", table=clean, sender=item.sender, thread_id=state["thread_id"])
            plans.append({"table_index": i, "source_ref": table.source_ref,
                          "attachment_sha256": table.attachment_sha256, "headers": clean.headers,
                          "target_table": plan.target_table,
                          "mapping": plan.mapping.model_dump() if plan.mapping else None,
                          "confidence": plan.confidence, "origin": plan.origin, "reasons": plan.reasons,
                          "uncertain_columns": plan.uncertain_columns})
        relevant = [p for p in plans if p["target_table"]]
        status = "PROCESSING"
        if not relevant:
            if guard["suspected"]:  # checked first: a duplicate attachment must not hide an injection attempt
                status, why = "REVIEW", "no data to stage, but possible prompt injection: needs a human look"
                s.tools.call(ctx(state, "analyse"), "set_message_status", message_db_id=state["message"]["db_id"],
                             status="REVIEW", injection=True)
            elif not ex.tables and state.get("duplicate_attachments"):
                status, why = "DUPLICATE", "only attachments that were already received"
            elif not ex.tables:
                status, why = "IRRELEVANT", "no table found (free-text extraction is not built yet)"
            else:
                status, why = "IRRELEVANT", "tables found, but none belongs to a target table"
            notes.append(why)
        return {"guard": guard, "plans": plans, "status": status, "notes": notes}

    def stage(state: IngestState) -> dict:
        item, ex = extraction(state, "stage")
        msg = state["message"]
        batches = []
        for p in state["plans"]:
            if not p["target_table"]:
                continue
            table = ex.tables[p["table_index"]]
            assert table.source_ref == p["source_ref"], "extraction is not deterministic"
            clean = clean_table(table)
            mapping = Mapping.model_validate(p["mapping"])
            target = s.targets[p["target_table"]]
            problems = mapping.check_against(target, clean.headers)
            source = p["attachment_sha256"] or item.body_sha256
            batch_key = hashlib.sha256(
                f"{source}|{p['source_ref']}|{target.name}|{mapping.fingerprint()}".encode()).hexdigest()
            c = ctx(state, "stage")
            batch_id = s.tools.call(c, "create_review", batch_key=batch_key, message_db_id=msg["db_id"],
                                    attachment_sha256=p["attachment_sha256"], source_ref=p["source_ref"],
                                    target_table=target.name, mapping_version=mapping.version)
            s.tools.call(c, "write_staging", target=target, batch_id=batch_id,
                         rows=apply_mapping(clean, mapping), source_rows=clean.source_row_numbers)
            summary = s.tools.call(c, "validate_batch", target=target, mapping=mapping, batch_id=batch_id)
            comment = f"mapping by {p['origin']} (confidence {p['confidence']})"
            version = s.tools.call(c, "publish_version", batch_id=batch_id, content_hash=summary["content_hash"],
                                   mapping=mapping, comment=comment)
            batches.append({"batch_id": batch_id, "target_table": target.name, "source_ref": p["source_ref"],
                            "version": version, "content_hash": summary["content_hash"], "status": "PENDING_REVIEW",
                            "counts": summary["counts"], "issues": summary["issues"],
                            "batch_issues": summary["batch_issues"], "mapping_problems": problems,
                            "mapping": p["mapping"], "headers": p["headers"], "origin": p["origin"],
                            "confidence": p["confidence"], "uncertain_columns": p["uncertain_columns"],
                            "transforms": clean.transforms})
        s.tools.call(ctx(state, "stage"), "set_message_status", message_db_id=msg["db_id"], status="REVIEW",
                     injection=state["guard"]["suspected"])
        return {"batches": batches, "status": "REVIEW"}

    def review(state: IngestState) -> dict:
        # Nothing before interrupt() may have side effects: the node re-runs when resumed.
        pending = [b for b in state.get("batches", []) if b["status"] == "PENDING_REVIEW"]
        decision = interrupt({
            "thread_id": state["thread_id"], "subject": state["message"]["subject"],
            "sender": state["message"]["sender"], "guard": state.get("guard", {}),
            "notes": state.get("notes", []),
            "batches": [{k: b[k] for k in ("batch_id", "target_table", "source_ref", "version", "content_hash",
                                           "counts", "issues", "batch_issues", "mapping_problems", "origin",
                                           "confidence", "uncertain_columns")} for b in pending],
            "how_to_answer": {"reviewer": "your name", "acknowledge_injection": "true if guard.suspected",
                              "decisions": [{"batch_id": "...", "action": "approve | reject",
                                             "version": "n", "content_hash": "as shown", "comment": "optional"}]},
        })
        return {"decision": decision if isinstance(decision, dict) else {}}

    def decide(state: IngestState) -> dict:
        d = state.get("decision") or {}
        reviewer = str(d.get("reviewer") or "").strip()
        notes = list(state.get("notes", []))
        batches = [dict(b) for b in state.get("batches", [])]
        if not reviewer or reviewer == AGENT:
            return {"notes": notes + ["decision ignored: a named human reviewer is required"], "batches": batches}
        c = ctx(state, "decide", actor=reviewer)
        if state.get("guard", {}).get("suspected") and not d.get("acknowledge_injection"):
            return {"notes": notes + ["decision ignored: possible prompt injection must be acknowledged first"],
                    "batches": batches}
        if not batches:
            if d.get("dismiss"):
                return {"notes": notes + [f"security review dismissed by {reviewer}"], "dismissed": True,
                        "decision": {}}
            return {"notes": notes + ["no decision: answer with dismiss = true"], "decision": {}}
        by_id = {x.get("batch_id"): x for x in d.get("decisions") or []}
        for b in batches:
            x = by_id.get(b["batch_id"])
            if b["status"] != "PENDING_REVIEW" or not x:
                continue
            action = x.get("action")
            try:
                if action == "approve":
                    target = s.targets[b["target_table"]]
                    mapping = Mapping.model_validate(b["mapping"])
                    current = staged_hash(s.staging.read(target, b["batch_id"]), mapping)
                    if current != b["content_hash"]:
                        raise ApprovalError("staged rows changed since review")
                    s.tools.call(c, "record_decision", batch_id=b["batch_id"], action="approve", reviewer=reviewer,
                                 version=int(x.get("version", 0)), content_hash=str(x.get("content_hash", "")))
                    s.tools.call(c, "save_mapping", sender=state["message"]["sender"], headers=b["headers"],
                                 mapping=mapping, reviewer=reviewer)
                    b["status"] = "APPROVED"
                elif action == "reject":
                    s.tools.call(c, "record_decision", batch_id=b["batch_id"], action="reject", reviewer=reviewer,
                                 comment=x.get("comment"))
                    b["status"] = "REJECTED"
                else:
                    notes.append(f"unknown action {action!r} for batch {b['batch_id']}")
            except ApprovalError as e:
                notes.append(f"approval of {b['batch_id']} refused: {e}")
        return {"batches": batches, "notes": notes, "decision": {}}

    def finish(state: IngestState) -> dict:
        status = state.get("status", "DONE")
        msg_id = state.get("message", {}).get("db_id")
        if msg_id is None:  # the same email arriving again: nothing to change
            return {"status": status}
        if state.get("batches") or status == "REVIEW":  # all batches decided / security review dismissed
            status = "DONE"
        s.tools.call(ctx(state, "finish"), "set_message_status", message_db_id=msg_id, status=status,
                     injection=state.get("guard", {}).get("suspected"))
        s.tools.call(ctx(state, "finish"), "mark_processed", external_id=state.get("external_id"))
        return {"status": status}

    # -- routing ------------------------------------------------------------

    def after_ingest(state: IngestState) -> str:
        return "finish" if state["status"] == "DUPLICATE" else "analyse"

    def after_analyse(state: IngestState) -> str:
        if state["status"] == "REVIEW":
            return "review"  # security-only review
        return "stage" if state["status"] == "PROCESSING" else "finish"

    def after_decide(state: IngestState) -> str:
        pending = [b for b in state.get("batches", []) if b["status"] == "PENDING_REVIEW"]
        if pending or (not state.get("batches") and not state.get("dismissed")):
            return "review"
        return "finish"

    g = StateGraph(IngestState)
    g.add_node("ingest", _audited(s, "ingest", ingest), retry_policy=RETRY)
    g.add_node("analyse", _audited(s, "analyse", analyse), retry_policy=RETRY)
    g.add_node("stage", _audited(s, "stage", stage), retry_policy=RETRY)
    g.add_node("review", _audited(s, "review", review))
    g.add_node("decide", _audited(s, "decide", decide), retry_policy=RETRY)
    g.add_node("finish", _audited(s, "finish", finish), retry_policy=RETRY)
    g.add_edge(START, "ingest")
    g.add_conditional_edges("ingest", after_ingest, ["analyse", "finish"])
    g.add_conditional_edges("analyse", after_analyse, ["stage", "review", "finish"])
    g.add_edge("stage", "review")
    g.add_edge("review", "decide")
    g.add_conditional_edges("decide", after_decide, ["review", "finish"])
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer)


def _saved_plan(s: Services, sender: str, headers: list[str]) -> TablePlan | None:
    """A mapping a human confirmed earlier for this sender and layout is reused as-is, if still valid."""
    saved = s.control.find_mapping(sender_key=sender_key(sender), template_key=template_key(headers))
    if saved is None or saved.target_table not in s.targets:
        return None
    if saved.check_against(s.targets[saved.target_table], headers):
        return None  # the target changed since; plan again
    return TablePlan(saved.target_table, saved, 1.0, "saved", [f"mapping v{saved.version} confirmed earlier"])


def _audited(s: Services, name: str, fn: Callable[[IngestState], dict]) -> Callable[[IngestState], dict]:
    def run(state: IngestState) -> dict:
        t0 = time.perf_counter()
        try:
            out = fn(state)
        except GraphInterrupt:
            s.audit.record(AuditEntry(state.get("thread_id"), name, None, AGENT, "node", "paused",
                                      int((time.perf_counter() - t0) * 1000), detail="waiting for a human"))
            raise
        except Exception as e:
            s.audit.record(AuditEntry(state.get("thread_id"), name, None, AGENT, "node", "error",
                                      int((time.perf_counter() - t0) * 1000), detail=f"{type(e).__name__}: {e}"))
            raise
        s.audit.record(AuditEntry(state.get("thread_id"), name, None, AGENT, "node", "ok",
                                  int((time.perf_counter() - t0) * 1000), detail=out.get("status")))
        return out

    run.__name__ = name
    return run
