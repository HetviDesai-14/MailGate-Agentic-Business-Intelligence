"""Audit log: one entry per tool call and per node run (who, what, outcome, how long)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from sqlalchemy import Engine, text


@dataclass
class AuditEntry:
    thread_id: str | None
    node: str | None
    tool: str | None
    actor: str
    action: str
    outcome: str  # ok | error | denied | skipped
    duration_ms: int | None = None
    args_hash: str | None = None
    detail: str | None = None


def args_hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()


class AuditLog(Protocol):
    def record(self, entry: AuditEntry) -> None: ...


class MemoryAudit:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)

    def for_thread(self, thread_id: str) -> list[dict]:
        return [asdict(e) for e in self.entries if e.thread_id == thread_id]


class SqlAudit:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def record(self, entry: AuditEntry) -> None:
        with self.engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mg.audit_log (thread_id, node, tool, actor, action, args_hash, outcome, duration_ms, "
                "detail) VALUES (:thread_id, :node, :tool, :actor, :action, :args_hash, :outcome, :duration_ms, "
                ":detail)"), {**asdict(entry), "detail": (entry.detail or "")[:4000] or None})
