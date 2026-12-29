"""Load an approved batch into its target table: once, completely or not at all, with lineage.

Gate (checked again here, whatever the caller already checked):
- the batch is APPROVED, by a named reviewer, for a recorded version and content hash;
- the staged rows hash to exactly that content hash (nothing changed after approval);
- validation run again now, against the current database, agrees with what was approved: a row
  that was loadable when approved must still be loadable (the database may have changed since).

Load (one transaction per batch; any error rolls everything back):
- rows marked ERROR or EXCLUDED are never loaded;
- a row identical to one already in the table is counted as unchanged, not written again;
- every written row carries _mg_batch_id / _mg_source_row, and gets an mg.lineage record back to
  its staging row, attachment, email, approval version and the fixes applied to it;
- mg.load_ledger is unique per (batch, approval version), so loading the same approval twice is a
  no-op that returns the first result.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from sqlalchemy import Engine, text

from mailgate.agent.stores import BatchRecord, ControlStore, StagingStore
from mailgate.schema.reflect import TargetTable
from mailgate.staging import repo
from mailgate.staging.mapping import Mapping, staged_hash
from mailgate.validate.engine import ALREADY_IN_DB, validate_rows
from mailgate.validate.reference import ReferenceData

LOADABLE = ("VALID", "WARNING")


class LoadError(RuntimeError):
    """The batch must not be loaded as it is. Not retried: a human has to look."""


@dataclass
class LoadResult:
    batch_id: str
    approval_version: int
    inserted: int = 0
    unchanged: int = 0
    skipped_error: int = 0
    skipped_excluded: int = 0
    already_loaded: bool = False
    keys: list[str] = field(default_factory=list)  # target primary keys written

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("keys")
        return d


@dataclass
class PreparedRow:
    staging_row: int
    source_row: int | None
    values: dict[str, Any]
    transforms: dict


def insert_columns(target: TargetTable, values: dict) -> tuple[str, ...]:
    return tuple(c.name for c in target.data_columns
                 if c.name in values and not (values[c.name] is None and c.has_default))


def pk_text(target: TargetTable, values: dict) -> str:
    return "|".join(str(values[c]) for c in target.primary_key)


def prepare(target: TargetTable, mapping: Mapping, reference: ReferenceData, batch: BatchRecord,
            staged: list[repo.StagedRow], edits: list[dict] | None = None,
            table_transforms: list[str] | None = None) -> tuple[list[PreparedRow], LoadResult]:
    """Check the gate and work out exactly which rows to write. Raises LoadError."""
    if batch.status != "APPROVED":
        raise LoadError(f"batch is {batch.status}, not APPROVED")
    if not batch.approved_by or batch.approved_by == "agent" or batch.approved_version is None:
        raise LoadError("approval is incomplete (reviewer and version are required)")
    if staged_hash(staged, mapping) != batch.approved_content_hash:
        raise LoadError("staged rows differ from the approved version")
    reference.invalidate()
    result = validate_rows(target, mapping, reference, [r.values for r in staged])
    out = LoadResult(batch.id, batch.approved_version)
    edits_by_row: dict[int, list[dict]] = {}
    for e in edits or []:
        edits_by_row.setdefault(int(e["row"]), []).append(e)
    rows: list[PreparedRow] = []
    for st, rr in zip(staged, result.rows, strict=True):
        if st.status == "EXCLUDED":
            out.skipped_excluded += 1
            continue
        if st.status not in LOADABLE:
            out.skipped_error += 1
            continue
        if rr.status == "ERROR":
            why = "; ".join(f"{i.get('column') or 'row'}: {i['detail']}" for i in rr.errors)[:300]
            raise LoadError(f"row {st.row_num} is no longer valid ({why}); the database changed since "
                            "approval, so the batch needs another review")
        if any(i["type"] == ALREADY_IN_DB for i in rr.issues):
            out.unchanged += 1
            continue
        rows.append(PreparedRow(st.row_num, st.source_row, rr.values, {
            "fixes": [{k: (v if isinstance(v, (str, int, float, bool)) or v is None else str(v)) for k, v in i.items()}
                      for i in rr.issues if i["severity"] == "fix"],
            "reviewer_edits": edits_by_row.get(st.row_num, []),
            "table_transforms": table_transforms or [],
            "mapping_version": mapping.version}))
    keys = [pk_text(target, r.values) for r in rows]
    if len(set(keys)) != len(keys):
        raise LoadError("two rows of the batch have the same primary key")
    return rows, out


class Loader(Protocol):
    def load(self, batch_id: str, target: TargetTable, mapping: Mapping, *, edits: list[dict] | None = None,
             table_transforms: list[str] | None = None) -> LoadResult: ...


# ------------------------------------------------------------------ in memory (tests, benchmarks)


class MemoryLoader:
    """Writes into a MemoryReference's tables, so later validation sees the loaded rows."""

    def __init__(self, control: ControlStore, staging: StagingStore, reference: Any) -> None:
        self.control = control
        self.staging = staging
        self.reference = reference
        self.ledger: dict[tuple[str, int], LoadResult] = {}
        self.lineage: list[dict] = []

    def load(self, batch_id, target, mapping, *, edits=None, table_transforms=None):  # noqa: ANN001, ANN201
        batch = self.control.get_batch(batch_id)
        if batch.approved_version is not None and (batch_id, batch.approved_version) in self.ledger:
            return LoadResult(**{**self.ledger[(batch_id, batch.approved_version)].as_dict(), "already_loaded": True})
        rows, res = prepare(target, mapping, self.reference, batch, self.staging.read(target, batch_id), edits,
                            table_transforms)
        existing = {pk_text(target, r) for r in self.reference.tables.get(target.name, [])}
        if any(pk_text(target, r.values) in existing for r in rows):
            raise LoadError("a primary key of the batch already exists in the target table")
        table = self.reference.tables.setdefault(target.name, [])
        for r in rows:
            table.append(dict(r.values))
            self.lineage.append({"target_table": target.name, "target_pk": pk_text(target, r.values),
                                 "batch_id": batch_id, "approval_version": batch.approved_version,
                                 "staging_row": r.staging_row, "attachment_sha256": batch.attachment_sha256,
                                 "message_id": batch.message_db_id, "transforms": r.transforms})
        res.inserted, res.keys = len(rows), [pk_text(target, r.values) for r in rows]
        self.reference.invalidate()
        self.ledger[(batch_id, batch.approved_version)] = res
        self.control.set_batch_status(batch_id, "LOADED")
        return res


# ------------------------------------------------------------------ SQL Server


class SqlLoader:
    def __init__(self, engine: Engine, control: ControlStore, staging: StagingStore, reference: ReferenceData) -> None:
        self.engine = engine
        self.control = control
        self.staging = staging
        self.reference = reference

    def load(self, batch_id, target, mapping, *, edits=None, table_transforms=None):  # noqa: ANN001, ANN201, C901
        bid = uuid.UUID(batch_id)
        with self.engine.begin() as conn:
            # Lock the batch row for the whole transaction: two loaders cannot both pass the gate.
            locked = conn.execute(text(
                "SELECT status, approved_version FROM mg.review_batch WITH (UPDLOCK, HOLDLOCK) WHERE id = :b"),
                {"b": batch_id}).one()
            done = conn.execute(text(
                "SELECT rows_inserted, rows_unchanged FROM mg.load_ledger WHERE batch_id = :b AND approval_version = :v"),
                {"b": batch_id, "v": locked[1]}).first() if locked[1] is not None else None
            if done is not None:
                return LoadResult(batch_id, int(locked[1]), int(done[0]), int(done[1]), already_loaded=True)
            batch = self.control.get_batch(batch_id)
            rows, res = prepare(target, mapping, self.reference, batch, self.staging.read(target, batch_id), edits,
                                table_transforms)
            q = repo._q  # noqa: SLF001 - same bracket quoting as staging
            if rows:
                pk = target.primary_key
                where = " AND ".join(f"{q(c)} = ?" for c in pk)
                probe = f"SELECT 1 FROM {target.qualified} WITH (UPDLOCK, HOLDLOCK) WHERE {where}"
                for r in rows:
                    if conn.exec_driver_sql(probe, tuple(r.values[c] for c in pk)).first():
                        raise LoadError(f"{target.name} {pk_text(target, r.values)} was added by someone else "
                                        "after approval")
                groups: dict[tuple[str, ...], list[PreparedRow]] = {}
                for r in rows:  # an empty value of a column with a default is left out, so the default applies
                    groups.setdefault(insert_columns(target, r.values), []).append(r)
                for cols, group in groups.items():
                    insert = (f"INSERT INTO {target.qualified} (" + ", ".join(q(c) for c in cols)
                              + ", [_mg_batch_id], [_mg_source_row]) VALUES (" + ", ".join("?" * (len(cols) + 2)) + ")")
                    conn.exec_driver_sql(insert, [tuple(r.values[c] for c in cols) + (str(bid), r.source_row)
                                                  for r in group])
                conn.execute(text(
                    "INSERT INTO mg.lineage (target_table, target_pk, batch_id, approval_version, staging_row, "
                    "attachment_sha256, message_id, transforms_json) VALUES (:t, :pk, :b, :v, :s, :a, :m, :x)"),
                    [{"t": target.name, "pk": pk_text(target, r.values)[:200], "b": batch_id,
                      "v": batch.approved_version, "s": r.staging_row, "a": batch.attachment_sha256,
                      "m": batch.message_db_id, "x": json.dumps(r.transforms, default=str)} for r in rows])
            res.inserted, res.keys = len(rows), [pk_text(target, r.values) for r in rows]
            conn.execute(text(
                "INSERT INTO mg.load_ledger (batch_id, approval_version, content_hash, rows_inserted, rows_updated, "
                "rows_unchanged) VALUES (:b, :v, :h, :i, 0, :u)"),
                {"b": batch_id, "v": batch.approved_version, "h": batch.approved_content_hash, "i": res.inserted,
                 "u": res.unchanged})
            conn.execute(text("UPDATE mg.review_batch SET status = N'LOADED', updated_at = SYSUTCDATETIME() "
                              "WHERE id = :b AND status = N'APPROVED'"), {"b": batch_id})
        self.reference.invalidate()
        return res
