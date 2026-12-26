"""Day 5: email parsing, raw store and idempotent ingestion."""
from __future__ import annotations

import uuid
from email.message import EmailMessage

import pytest
from sqlalchemy import text

from mailgate.ingest.idempotency import MemoryLedger, RawStore, SqlLedger, ingest
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.ingest.models import parse_eml


def test_whole_mailbox_ingests_once_and_flags_forwarded_copies(mailbox_dir, labels, tmp_path):
    ledger, store = MemoryLedger(), RawStore(tmp_path / "raw")
    results = ingest(LocalMailbox(mailbox_dir).fetch(), ledger, store)
    assert len(results) == len(labels)
    assert not any(r.duplicate_message for r in results)
    for r in results:
        lab = labels[r.item.external_id]
        if lab["kind"] == "forward":
            assert r.only_duplicate_attachments, r.item.external_id
        elif lab["attachments"]:
            # Originals are new, except a second identical office-supplies invoice (same bytes).
            assert r.new_attachments or lab["kind"] == "irrelevant"
    # Raw bytes are stored once per distinct content.
    distinct = {a["sha256"] for lab in labels.values() for a in lab["attachments"]}
    assert len(list((tmp_path / "raw").rglob("*"))) - len(list((tmp_path / "raw").rglob("*/"))) >= len(distinct)
    assert all(store.get(s) for s in distinct)

    again = ingest(LocalMailbox(mailbox_dir).fetch(), ledger, store)
    assert all(r.duplicate_message for r in again), "re-running must not reprocess anything"


def _eml(message_id: str | None, attachment: bytes | None = None, charset_lie: bool = False) -> bytes:
    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["Subject"] = "test"
    if message_id:
        msg["Message-ID"] = message_id
    msg.set_content("hello")
    if attachment is not None:
        msg.add_attachment(attachment, maintype="text", subtype="csv", filename="x.csv")
    raw = msg.as_bytes()
    return raw.replace(b'charset="utf-8"', b'charset="x-unknown"') if charset_lie else raw


def test_missing_message_id_gets_stable_synthetic_id():
    a = parse_eml(_eml(None), "local")
    b = parse_eml(_eml(None), "local")
    assert a.message_id == b.message_id and a.message_id.startswith("<sha256-")


def test_message_id_normalisation():
    a = parse_eml(_eml("<ABC@Example.COM>"), "local")
    b = parse_eml(_eml(" <abc@example.com> "), "local")
    assert a.message_id_hash == b.message_id_hash


def test_unknown_charset_does_not_crash():
    item = parse_eml(_eml("<x@y>", charset_lie=True), "local")
    assert "hello" in item.body_text


def test_oversized_and_empty_attachments_are_rejected(tmp_path):
    big = parse_eml(_eml("<big@x>", b"a" * 2048), "local")
    empty = parse_eml(_eml("<empty@x>", b""), "local")
    res = ingest([big, empty], MemoryLedger(), RawStore(tmp_path), max_attachment_bytes=1024)
    assert [reason for _, reason in res[0].rejected] == ["attachment larger than 1024 bytes"]
    assert res[1].attachments == [] or res[1].rejected


@pytest.mark.sqlserver
def test_sql_ledger_is_idempotent_and_detects_duplicate_attachments(sql_engine, tmp_path):
    tag = uuid.uuid4().hex
    payload = f"id,value\n1,{tag}\n".encode()
    first = parse_eml(_eml(f"<pytest-{tag}-1@mailgate.test>", payload), "local")
    forward = parse_eml(_eml(f"<pytest-{tag}-2@mailgate.test>", payload), "local")
    ledger = SqlLedger(sql_engine)
    try:
        r1, r2 = ingest([first, forward], ledger, RawStore(tmp_path))
        assert r1.new_attachments and not r2.new_attachments and r2.only_duplicate_attachments
        (again,) = ingest([first], ledger, RawStore(tmp_path))
        assert again.duplicate_message
        with sql_engine.connect() as conn:
            n = conn.execute(text("SELECT COUNT(*) FROM mg.attachment WHERE sha256 = :s"),
                             {"s": first.attachments[0].sha256}).scalar()
        assert n == 1
    finally:
        with sql_engine.begin() as conn:
            ids = [r[0] for r in conn.execute(text(
                "SELECT id FROM mg.mail_message WHERE message_id LIKE :p"), {"p": f"<pytest-{tag}-%"})]
            if ids:
                params = {f"i{n}": v for n, v in enumerate(ids)}
                in_list = ", ".join(f":i{n}" for n in range(len(ids)))
                conn.execute(text(f"DELETE FROM mg.message_attachment WHERE message_id IN ({in_list})"), params)
                conn.execute(text(f"DELETE FROM mg.attachment WHERE first_seen_message_id IN ({in_list})"), params)
                conn.execute(text(f"DELETE FROM mg.mail_message WHERE id IN ({in_list})"), params)
