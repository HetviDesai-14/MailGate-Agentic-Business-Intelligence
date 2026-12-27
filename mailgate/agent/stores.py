"""Control and staging stores used by the agent, each with an in-memory and a SQL Server version.

ControlStore owns mg.mail_message status, mg.review_batch / mg.review_version (versioned approvals)
and mg.column_mapping (mappings a human confirmed). StagingStore wraps stg.<Table>_stg.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from mailgate.schema.reflect import TargetTable
from mailgate.staging import repo
from mailgate.staging.mapping import Mapping


class ApprovalError(ValueError):
    """An approval that does not match exactly what is staged and pending."""


@dataclass
class BatchRecord:
    id: str
    batch_key: str
    message_db_id: int
    attachment_sha256: str | None
    source_ref: str
    target_table: str
    mapping_version: int
    status: str = "EXTRACTED"
    current_version: int = 0
    versions: dict[int, dict] = field(default_factory=dict)  # version -> {content_hash, mapping_json, ...}
    approved_version: int | None = None
    approved_content_hash: str | None = None
    approved_by: str | None = None
    error: str | None = None


class ControlStore(Protocol):
    def set_message_status(self, message_db_id: int, status: str, *, injection: bool | None = None,
                           thread_id: str | None = None) -> None: ...
    def message_status(self, message_db_id: int) -> str | None: ...
    def threads_in_review(self) -> list[str]: ...
    def create_batch(self, *, batch_key: str, message_db_id: int, attachment_sha256: str | None,
                     source_ref: str, target_table: str, mapping_version: int) -> str: ...
    def add_version(self, batch_id: str, *, content_hash: str, mapping: Mapping, created_by: str,
                    comment: str | None = None) -> int: ...
    def set_batch_status(self, batch_id: str, status: str, error: str | None = None) -> None: ...
    def approve(self, batch_id: str, *, version: int, content_hash: str, reviewer: str) -> None: ...
    def reject(self, batch_id: str, *, reviewer: str, comment: str | None = None) -> None: ...
    def get_batch(self, batch_id: str) -> BatchRecord: ...
    def save_mapping(self, *, sender_key: str, template_key: str, mapping: Mapping, confirmed_by: str) -> int: ...
    def find_mapping(self, *, sender_key: str, template_key: str) -> Mapping | None: ...


class MemoryControl:
    def __init__(self) -> None:
        self.messages: dict[int, dict] = {}
        self.batches: dict[str, BatchRecord] = {}
        self.mappings: dict[tuple[str, str], list[Mapping]] = {}

    def set_message_status(self, message_db_id, status, *, injection=None, thread_id=None):  # noqa: ANN001, ANN201
        m = self.messages.setdefault(message_db_id, {})
        m["status"] = status
        if injection is not None:
            m["injection_suspected"] = injection
        if thread_id is not None:
            m["thread_id"] = thread_id

    def message_status(self, message_db_id):  # noqa: ANN001, ANN201
        return self.messages.get(message_db_id, {}).get("status")

    def threads_in_review(self):  # noqa: ANN201
        return sorted(m["thread_id"] for m in self.messages.values()
                      if m.get("status") == "REVIEW" and m.get("thread_id"))

    def create_batch(self, *, batch_key, message_db_id, attachment_sha256, source_ref, target_table,  # noqa: ANN001, ANN201
                     mapping_version):
        for b in self.batches.values():
            if b.batch_key == batch_key:
                return b.id
        bid = str(uuid.uuid4())
        self.batches[bid] = BatchRecord(bid, batch_key, message_db_id, attachment_sha256, source_ref,
                                        target_table, mapping_version)
        return bid

    def add_version(self, batch_id, *, content_hash, mapping, created_by, comment=None):  # noqa: ANN001, ANN201
        b = self.batches[batch_id]
        if b.versions and b.versions[b.current_version]["content_hash"] == content_hash:
            return b.current_version  # re-run after a crash: same content, same version
        b.current_version += 1
        b.versions[b.current_version] = {"content_hash": content_hash, "mapping_json": mapping.model_dump_json(),
                                         "created_by": created_by, "comment": comment}
        return b.current_version

    def set_batch_status(self, batch_id, status, error=None):  # noqa: ANN001, ANN201
        self.batches[batch_id].status = status
        self.batches[batch_id].error = error

    def approve(self, batch_id, *, version, content_hash, reviewer):  # noqa: ANN001, ANN201
        b = self.batches[batch_id]
        _check_approval(b.status, b.current_version, b.versions.get(version, {}).get("content_hash"),
                        version, content_hash, reviewer)
        b.status, b.approved_version, b.approved_content_hash, b.approved_by = "APPROVED", version, content_hash, reviewer

    def reject(self, batch_id, *, reviewer, comment=None):  # noqa: ANN001, ANN201
        b = self.batches[batch_id]
        if b.status != "PENDING_REVIEW":
            raise ApprovalError(f"batch is {b.status}, not PENDING_REVIEW")
        b.status, b.error = "REJECTED", f"rejected by {reviewer}" + (f": {comment}" if comment else "")

    def get_batch(self, batch_id):  # noqa: ANN001, ANN201
        return self.batches[batch_id]

    def save_mapping(self, *, sender_key, template_key, mapping, confirmed_by):  # noqa: ANN001, ANN201, ARG002
        versions = self.mappings.setdefault((sender_key, template_key), [])
        versions.append(mapping.model_copy(update={"version": len(versions) + 1}))
        return len(versions)

    def find_mapping(self, *, sender_key, template_key):  # noqa: ANN001, ANN201
        versions = self.mappings.get((sender_key, template_key))
        return versions[-1] if versions else None


def _check_approval(status: str, current: int, stored_hash: str | None, version: int, content_hash: str,
                    reviewer: str) -> None:
    if not reviewer or reviewer == "agent":
        raise ApprovalError("an approval needs a named human reviewer")
    if status != "PENDING_REVIEW":
        raise ApprovalError(f"batch is {status}, not PENDING_REVIEW")
    if version != current:
        raise ApprovalError(f"version {version} is not the current version {current}")
    if stored_hash != content_hash:
        raise ApprovalError("content hash does not match the staged version")


class SqlControl:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def set_message_status(self, message_db_id, status, *, injection=None, thread_id=None):  # noqa: ANN001, ANN201
        sets, params = ["status = :s"], {"s": status, "id": message_db_id}
        if injection is not None:
            sets.append("injection_suspected = :inj")
            params["inj"] = bool(injection)
        if thread_id is not None:
            sets.append("thread_id = :t")
            params["t"] = thread_id
        with self.engine.begin() as conn:
            conn.execute(text(f"UPDATE mg.mail_message SET {', '.join(sets)} WHERE id = :id"), params)

    def message_status(self, message_db_id):  # noqa: ANN001, ANN201
        with self.engine.connect() as conn:
            return conn.execute(text("SELECT status FROM mg.mail_message WHERE id = :id"),
                                {"id": message_db_id}).scalar()

    def threads_in_review(self):  # noqa: ANN201
        with self.engine.connect() as conn:
            return [r[0] for r in conn.execute(text(
                "SELECT thread_id FROM mg.mail_message WHERE status = N'REVIEW' AND thread_id IS NOT NULL "
                "ORDER BY id"))]

    def create_batch(self, *, batch_key, message_db_id, attachment_sha256, source_ref, target_table,  # noqa: ANN001, ANN201
                     mapping_version):
        find = text("SELECT id FROM mg.review_batch WHERE batch_key = :k")
        with self.engine.begin() as conn:
            row = conn.execute(find, {"k": batch_key}).first()
            if row:
                return str(row[0]).lower()
        bid = str(uuid.uuid4())
        try:
            with self.engine.begin() as conn:
                att = None
                if attachment_sha256:
                    att = conn.execute(text("SELECT id FROM mg.attachment WHERE sha256 = :s"),
                                       {"s": attachment_sha256}).scalar()
                conn.execute(text(
                    "INSERT INTO mg.review_batch (id, batch_key, message_id, attachment_id, source_ref, target_table, "
                    "mapping_version, status, current_version) VALUES (:id, :k, :m, :a, :r, :t, :v, N'EXTRACTED', 0)"),
                    {"id": bid, "k": batch_key, "m": message_db_id, "a": att, "r": source_ref[:400],
                     "t": target_table, "v": mapping_version})
            return bid
        except IntegrityError:
            with self.engine.begin() as conn:
                return str(conn.execute(find, {"k": batch_key}).scalar_one()).lower()

    def add_version(self, batch_id, *, content_hash, mapping, created_by, comment=None):  # noqa: ANN001, ANN201
        with self.engine.begin() as conn:
            cur = conn.execute(text(
                "SELECT b.current_version, v.content_hash FROM mg.review_batch b WITH (UPDLOCK) "
                "LEFT JOIN mg.review_version v ON v.batch_id = b.id AND v.version = b.current_version "
                "WHERE b.id = :b"), {"b": batch_id}).one()
            if cur[1] == content_hash:
                return int(cur[0])
            version = int(cur[0]) + 1
            conn.execute(text(
                "INSERT INTO mg.review_version (batch_id, version, content_hash, mapping_json, created_by, comment) "
                "VALUES (:b, :v, :h, :m, :c, :x)"),
                {"b": batch_id, "v": version, "h": content_hash, "m": mapping.model_dump_json(), "c": created_by,
                 "x": comment})
            conn.execute(text("UPDATE mg.review_batch SET current_version = :v, updated_at = SYSUTCDATETIME() "
                              "WHERE id = :b"), {"b": batch_id, "v": version})
            return version

    def set_batch_status(self, batch_id, status, error=None):  # noqa: ANN001, ANN201
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE mg.review_batch SET status = :s, error = :e, updated_at = SYSUTCDATETIME() "
                              "WHERE id = :b"), {"s": status, "e": error, "b": batch_id})

    def approve(self, batch_id, *, version, content_hash, reviewer):  # noqa: ANN001, ANN201
        with self.engine.begin() as conn:
            b = conn.execute(text("SELECT status, current_version FROM mg.review_batch WITH (UPDLOCK) WHERE id = :b"),
                             {"b": batch_id}).one()
            stored = conn.execute(text("SELECT content_hash FROM mg.review_version WHERE batch_id = :b AND version = :v"),
                                  {"b": batch_id, "v": version}).scalar()
            _check_approval(b[0], int(b[1]), stored, version, content_hash, reviewer)
            conn.execute(text(
                "UPDATE mg.review_batch SET status = N'APPROVED', approved_version = :v, approved_content_hash = :h, "
                "approved_by = :r, approved_at = SYSUTCDATETIME(), updated_at = SYSUTCDATETIME() WHERE id = :b"),
                {"v": version, "h": content_hash, "r": reviewer[:200], "b": batch_id})

    def reject(self, batch_id, *, reviewer, comment=None):  # noqa: ANN001, ANN201
        with self.engine.begin() as conn:
            n = conn.execute(text(
                "UPDATE mg.review_batch SET status = N'REJECTED', error = :e, updated_at = SYSUTCDATETIME() "
                "WHERE id = :b AND status = N'PENDING_REVIEW'"),
                {"b": batch_id, "e": f"rejected by {reviewer}" + (f": {comment}" if comment else "")}).rowcount
        if n != 1:
            raise ApprovalError("batch is not PENDING_REVIEW")

    def get_batch(self, batch_id):  # noqa: ANN001, ANN201
        with self.engine.connect() as conn:
            r = conn.execute(text(
                "SELECT b.id, b.batch_key, b.message_id, a.sha256, b.source_ref, b.target_table, b.mapping_version, "
                "b.status, b.current_version, b.approved_version, b.approved_content_hash, b.approved_by, b.error "
                "FROM mg.review_batch b LEFT JOIN mg.attachment a ON a.id = b.attachment_id WHERE b.id = :b"),
                {"b": batch_id}).one()
            versions = {int(v[0]): {"content_hash": v[1], "mapping_json": v[2], "created_by": v[3], "comment": v[4]}
                        for v in conn.execute(text(
                            "SELECT version, content_hash, mapping_json, created_by, comment FROM mg.review_version "
                            "WHERE batch_id = :b"), {"b": batch_id})}
        return BatchRecord(str(r[0]).lower(), r[1], int(r[2]), r[3], r[4], r[5], int(r[6]), r[7], int(r[8]), versions,
                           r[9], r[10], r[11], r[12])

    def save_mapping(self, *, sender_key, template_key, mapping, confirmed_by):  # noqa: ANN001, ANN201
        with self.engine.begin() as conn:
            v = int(conn.execute(text(
                "SELECT ISNULL(MAX(version), 0) + 1 FROM mg.column_mapping WITH (UPDLOCK) "
                "WHERE sender_key = :s AND template_key = :t AND target_table = :tt"),
                {"s": sender_key, "t": template_key, "tt": mapping.target_table}).scalar_one())
            conn.execute(text(
                "INSERT INTO mg.column_mapping (sender_key, template_key, target_table, version, mapping_json, "
                "confirmed_by) VALUES (:s, :t, :tt, :v, :m, :c)"),
                {"s": sender_key[:320], "t": template_key, "tt": mapping.target_table, "v": v,
                 "m": mapping.model_copy(update={"version": v}).model_dump_json(), "c": confirmed_by[:200]})
            return v

    def find_mapping(self, *, sender_key, template_key):  # noqa: ANN001, ANN201
        with self.engine.connect() as conn:
            r = conn.execute(text(
                "SELECT TOP 1 mapping_json FROM mg.column_mapping WHERE sender_key = :s AND template_key = :t "
                "ORDER BY confirmed_at DESC, version DESC"), {"s": sender_key, "t": template_key}).scalar()
        return Mapping.model_validate_json(r) if r else None


# ------------------------------------------------------------------ staging


class StagingStore(Protocol):
    def ensure(self, target: TargetTable) -> None: ...
    def write(self, target: TargetTable, batch_id: str, rows: list[dict], source_rows: list[int]) -> int: ...
    def read(self, target: TargetTable, batch_id: str) -> list[repo.StagedRow]: ...
    def set_status(self, target: TargetTable, batch_id: str, statuses: dict[int, tuple[str, list[dict]]]) -> None: ...


class MemoryStaging:
    def __init__(self) -> None:
        self.tables: dict[tuple[str, str], list[repo.StagedRow]] = {}

    def ensure(self, target):  # noqa: ANN001, ANN201, ARG002
        return None

    def write(self, target, batch_id, rows, source_rows):  # noqa: ANN001, ANN201
        cols = [c.name for c in target.data_columns]
        self.tables[(target.name, batch_id)] = [
            repo.StagedRow(i, source_rows[i], "NEW", [], {c: (r.get(c) or None) for c in cols})
            for i, r in enumerate(rows)]
        return len(rows)

    def read(self, target, batch_id):  # noqa: ANN001, ANN201
        return [repo.StagedRow(r.row_num, r.source_row, r.status, list(r.errors), dict(r.values))
                for r in self.tables.get((target.name, batch_id), [])]

    def set_status(self, target, batch_id, statuses):  # noqa: ANN001, ANN201
        for r in self.tables[(target.name, batch_id)]:
            if r.row_num in statuses:
                r.status, r.errors = statuses[r.row_num][0], json.loads(json.dumps(statuses[r.row_num][1]))


class SqlStaging:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._ensured: set[str] = set()

    def ensure(self, target):  # noqa: ANN001, ANN201
        if target.name not in self._ensured:
            repo.ensure_staging_table(self.engine, target)
            self._ensured.add(target.name)

    def write(self, target, batch_id, rows, source_rows):  # noqa: ANN001, ANN201
        return repo.write_rows(self.engine, target, uuid.UUID(batch_id), rows, source_rows)

    def read(self, target, batch_id):  # noqa: ANN001, ANN201
        return repo.read_rows(self.engine, target, uuid.UUID(batch_id))

    def set_status(self, target, batch_id, statuses):  # noqa: ANN001, ANN201
        repo.set_row_status(self.engine, target, uuid.UUID(batch_id), statuses)
