"""Idempotent ingestion: each message is processed once, each attachment (by SHA-256) stored once.

- A message whose normalised Message-ID was already registered is skipped.
- An attachment whose bytes were already seen (e.g. a forwarded copy) is linked to the new message
  but flagged as a duplicate, so it is never staged or loaded twice.
- Raw bytes live in a content-addressed store (data/raw/ab/cd/<sha256>), written once.

Uniqueness is ultimately enforced by UNIQUE constraints in the mg schema; the SQL ledger treats a
constraint violation from a concurrent run as "already registered".
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from .models import MailItem, RawAttachment


@dataclass(frozen=True)
class AttachmentRecord:
    id: int
    sha256: str
    is_duplicate: bool
    storage_path: str


@dataclass
class IngestResult:
    item: MailItem
    message_db_id: int | None  # None when the message itself was a duplicate
    duplicate_message: bool = False
    attachments: list[tuple[RawAttachment, AttachmentRecord]] = field(default_factory=list)
    rejected: list[tuple[RawAttachment, str]] = field(default_factory=list)

    @property
    def new_attachments(self) -> list[RawAttachment]:
        return [a for a, rec in self.attachments if not rec.is_duplicate]

    @property
    def only_duplicate_attachments(self) -> bool:
        return bool(self.attachments) and not self.new_attachments


class RawStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path_for(self, sha256: str) -> Path:
        return self.root / sha256[:2] / sha256[2:4] / sha256

    def put(self, att: RawAttachment) -> str:
        path = self.path_for(att.sha256)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(att.data)
            tmp.replace(path)
        return path.relative_to(self.root).as_posix()

    def get(self, sha256: str) -> bytes:
        return self.path_for(sha256).read_bytes()


class Ledger(Protocol):
    def register_message(self, item: MailItem) -> tuple[int, bool]:
        """Return (message db id, is_new)."""

    def register_attachment(self, message_db_id: int, position: int, att: RawAttachment,
                            storage_path: str) -> AttachmentRecord: ...


class MemoryLedger:
    """In-process ledger for tests and dry runs."""

    def __init__(self) -> None:
        self.messages: dict[str, int] = {}
        self.attachments: dict[str, AttachmentRecord] = {}
        self.links: list[tuple[int, int, int, bool]] = []

    def register_message(self, item: MailItem) -> tuple[int, bool]:
        if item.message_id_hash in self.messages:
            return self.messages[item.message_id_hash], False
        mid = len(self.messages) + 1
        self.messages[item.message_id_hash] = mid
        return mid, True

    def register_attachment(self, message_db_id: int, position: int, att: RawAttachment,
                            storage_path: str) -> AttachmentRecord:
        existing = self.attachments.get(att.sha256)
        if existing:
            rec = AttachmentRecord(existing.id, att.sha256, True, existing.storage_path)
        else:
            rec = AttachmentRecord(len(self.attachments) + 1, att.sha256, False, storage_path)
            self.attachments[att.sha256] = rec
        self.links.append((message_db_id, position, rec.id, rec.is_duplicate))
        return rec


class SqlLedger:
    """Ledger backed by mg.mail_message / mg.attachment / mg.message_attachment."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def register_message(self, item: MailItem) -> tuple[int, bool]:
        find = text("SELECT id FROM mg.mail_message WHERE message_id_hash = :h")
        with self.engine.begin() as conn:
            row = conn.execute(find, {"h": item.message_id_hash}).first()
            if row:
                return int(row[0]), False
        try:
            with self.engine.begin() as conn:
                new_id = conn.execute(text(
                    "INSERT INTO mg.mail_message (message_id_hash, message_id, mailbox, external_id, sender, subject, "
                    "received_at, body_sha256) OUTPUT INSERTED.id VALUES (:h, :mid, :mb, :ext, :snd, :subj, :rcv, :body)"
                ), {"h": item.message_id_hash, "mid": item.message_id[:1000], "mb": item.mailbox,
                    "ext": item.external_id, "snd": item.sender[:320], "subj": item.subject[:1000],
                    "rcv": item.received_at.replace(tzinfo=None) if item.received_at else None,
                    "body": item.body_sha256}).scalar_one()
                return int(new_id), True
        except IntegrityError:  # registered concurrently
            with self.engine.begin() as conn:
                return int(conn.execute(find, {"h": item.message_id_hash}).scalar_one()), False

    def register_attachment(self, message_db_id: int, position: int, att: RawAttachment,
                            storage_path: str) -> AttachmentRecord:
        find = text("SELECT id, storage_path FROM mg.attachment WHERE sha256 = :s")
        with self.engine.begin() as conn:
            row = conn.execute(find, {"s": att.sha256}).first()
            duplicate = row is not None
            if row is None:
                try:
                    with conn.begin_nested():
                        att_id = conn.execute(text(
                            "INSERT INTO mg.attachment (sha256, content_type, size_bytes, storage_path, "
                            "first_seen_message_id) OUTPUT INSERTED.id VALUES (:s, :ct, :n, :p, :m)"
                        ), {"s": att.sha256, "ct": att.content_type[:200], "n": att.size, "p": storage_path,
                            "m": message_db_id}).scalar_one()
                        path = storage_path
                except IntegrityError:
                    row = conn.execute(find, {"s": att.sha256}).first()
                    duplicate = True
            if row is not None:
                att_id, path = row[0], row[1]
            exists = conn.execute(text(
                "SELECT 1 FROM mg.message_attachment WHERE message_id = :m AND position = :p"),
                {"m": message_db_id, "p": position}).first()
            if not exists:
                conn.execute(text(
                    "INSERT INTO mg.message_attachment (message_id, position, attachment_id, filename, is_duplicate) "
                    "VALUES (:m, :p, :a, :f, :d)"),
                    {"m": message_db_id, "p": position, "a": att_id, "f": att.filename[:400], "d": duplicate})
            return AttachmentRecord(int(att_id), att.sha256, duplicate, path)


def ingest(items: Iterable[MailItem], ledger: Ledger, store: RawStore,
           max_attachment_bytes: int = 20 * 1024 * 1024) -> list[IngestResult]:
    results = []
    for item in items:
        msg_id, is_new = ledger.register_message(item)
        if not is_new:
            results.append(IngestResult(item, None, duplicate_message=True))
            continue
        res = IngestResult(item, msg_id)
        for pos, att in enumerate(item.attachments):
            if att.size > max_attachment_bytes:
                res.rejected.append((att, f"attachment larger than {max_attachment_bytes} bytes"))
                continue
            if att.size == 0:
                res.rejected.append((att, "empty attachment"))
                continue
            res.attachments.append((att, ledger.register_attachment(msg_id, pos, att, store.put(att))))
        results.append(res)
    return results
