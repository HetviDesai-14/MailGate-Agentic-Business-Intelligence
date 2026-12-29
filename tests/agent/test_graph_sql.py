"""Days 9 and 13: the agent end to end on SQL Server (mg control, stg staging, dbo load). Cleans up after itself."""
from __future__ import annotations

import re
import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text

from mailgate.agent.audit import SqlAudit
from mailgate.agent.graph import Services
from mailgate.agent.runner import Agent
from mailgate.agent.stores import SqlControl, SqlStaging
from mailgate.bench.truth import TruthPlanner
from mailgate.ingest.idempotency import RawStore, SqlLedger
from mailgate.load.loader import SqlLoader
from mailgate.schema.reflect import reflect_schema
from mailgate.schema.topo import load_order
from mailgate.staging.mapping import Mapping
from mailgate.staging.repo import STAGING_SCHEMA
from mailgate.validate.reference import SqlReference

pytestmark = pytest.mark.sqlserver


def _unique_copy(raw: bytes, tag: str) -> bytes:
    """Same email with a unique Message-ID, so the test never collides with real runs."""
    return re.sub(rb"Message-ID: <synthetic-", f"Message-ID: <pytest-{tag}-".encode(), raw, count=1)


def _services(sql_engine, labels, tmp_path, *, load: bool) -> Services:  # noqa: ANN001
    targets = reflect_schema(sql_engine)
    control, staging, reference = SqlControl(sql_engine), SqlStaging(sql_engine), SqlReference(sql_engine, targets)
    return Services(ledger=SqlLedger(sql_engine), raw_store=RawStore(tmp_path / "raw"), control=control,
                    staging=staging, targets=targets, reference=reference, planner=TruthPlanner(labels),
                    audit=SqlAudit(sql_engine),
                    loader=SqlLoader(sql_engine, control, staging, reference) if load else None)


def test_agent_on_sql_server(sql_engine, mailbox_dir, labels, tmp_path):
    s = _services(sql_engine, labels, tmp_path, load=False)
    agent = Agent(s, InMemorySaver())
    tag = uuid.uuid4().hex[:12]
    names = [n for n, m in sorted(labels.items()) if m["kind"] == "data" and m["format"] in ("csv", "xlsx")][:3]
    threads = []
    try:
        for n in names:
            r = agent.submit("local", n, _unique_copy((mailbox_dir / n).read_bytes(), tag))
            assert r["status"] == "REVIEW", r
            threads.append(r["thread_id"])
        assert set(threads) <= set(s.control.threads_in_review())

        first = agent.waiting(threads[0])["batches"][0]
        assert agent.approve_all(threads[0], "Test Reviewer", acknowledge_injection=True)["status"] == "DONE"
        assert agent.reject_all(threads[1], "Test Reviewer", "test", acknowledge_injection=True)["status"] == "DONE"
        with sql_engine.connect() as conn:
            b = conn.execute(text("SELECT status, approved_by, approved_version, approved_content_hash "
                                  "FROM mg.review_batch WHERE id = :b"), {"b": first["batch_id"]}).one()
            assert tuple(b) == ("APPROVED", "Test Reviewer", first["version"], first["content_hash"])
            staged = conn.execute(text(f"SELECT COUNT(*) FROM {STAGING_SCHEMA}.{first['target_table']}_stg "
                                       "WHERE batch_id = :b"), {"b": first["batch_id"]}).scalar()
            assert staged == first["counts"]["rows"]
            n_audit = conn.execute(text("SELECT COUNT(*) FROM mg.audit_log WHERE thread_id = :t"),
                                   {"t": threads[0]}).scalar()
            assert n_audit > 10
            # The database itself refuses an approval with no approver:
            with pytest.raises(Exception):
                with sql_engine.begin() as c2:
                    c2.execute(text("UPDATE mg.review_batch SET status = N'APPROVED', approved_by = NULL "
                                    "WHERE id = :b"), {"b": first["batch_id"]})
    finally:
        _cleanup(sql_engine, tag, threads)


def test_approved_batches_load_into_dbo_once_with_lineage(sql_engine, mailbox_dir, labels, tmp_path):
    s = _services(sql_engine, labels, tmp_path, load=True)
    agent = Agent(s, InMemorySaver())
    tag = uuid.uuid4().hex[:12]
    names = [n for n, m in sorted(labels.items())
             if m["kind"] == "data" and not m.get("injection") and m["format"] in ("csv", "xlsx")][:3]
    threads = []
    with sql_engine.connect() as conn:
        before = {t: conn.execute(text(f"SELECT COUNT(*) FROM dbo.[{t}]")).scalar() for t in s.targets}
    try:
        loaded = []
        for n in names:
            r = agent.submit("local", n, _unique_copy((mailbox_dir / n).read_bytes(), tag))
            threads.append(r["thread_id"])
            shown = agent.waiting(r["thread_id"])["batches"][0]
            done = agent.approve_all(r["thread_id"], "Test Reviewer")
            assert done["status"] == "DONE", done
            b = done["batches"][0]
            assert b["status"] == "LOADED", b
            assert b["load"]["inserted"] == shown["counts"]["VALID"] + shown["counts"]["WARNING"] - b["load"]["unchanged"]
            loaded.append((shown, b))
        assert sum(b["load"]["inserted"] for _, b in loaded) > 0

        with sql_engine.connect() as conn:
            for shown, b in loaded:
                table, bid = shown["target_table"], shown["batch_id"]
                in_dbo = conn.execute(text(f"SELECT COUNT(*) FROM dbo.[{table}] WHERE _mg_batch_id = :b"),
                                      {"b": bid}).scalar()
                lineage = conn.execute(text("SELECT COUNT(*), MIN(approval_version), MAX(approval_version) "
                                            "FROM mg.lineage WHERE batch_id = :b"), {"b": bid}).one()
                ledger = conn.execute(text("SELECT approval_version, content_hash, rows_inserted FROM mg.load_ledger "
                                           "WHERE batch_id = :b"), {"b": bid}).all()
                assert in_dbo == b["load"]["inserted"] == lineage[0]
                if lineage[0]:
                    assert lineage[1] == lineage[2] == shown["version"]
                assert [tuple(x) for x in ledger] == [(shown["version"], shown["content_hash"], in_dbo)]

        # Replaying a load changes nothing: the ledger answers "already loaded".
        shown, b = loaded[0]
        target = s.targets[shown["target_table"]]
        again = s.loader.load(shown["batch_id"], target, Mapping.model_validate(shown["mapping"]))
        assert again.already_loaded and again.inserted == b["load"]["inserted"]
        with sql_engine.connect() as conn:
            assert conn.execute(text(f"SELECT COUNT(*) FROM dbo.[{target.name}] WHERE _mg_batch_id = :b"),
                                {"b": shown["batch_id"]}).scalar() == b["load"]["inserted"]
    finally:
        _cleanup(sql_engine, tag, threads)
    with sql_engine.connect() as conn:
        after = {t: conn.execute(text(f"SELECT COUNT(*) FROM dbo.[{t}]")).scalar() for t in s.targets}
    assert after == before


def _cleanup(engine, tag: str, threads: list[str]) -> None:  # noqa: ANN001
    with engine.begin() as conn:
        msg_ids = [r[0] for r in conn.execute(text("SELECT id FROM mg.mail_message WHERE message_id LIKE :p"),
                                              {"p": f"<pytest-{tag}-%"})]
        if not msg_ids:
            return
        ids = ",".join(str(int(i)) for i in msg_ids)
        batches = conn.execute(text(f"SELECT id, target_table FROM mg.review_batch WHERE message_id IN ({ids})")).all()
        order = load_order(reflect_schema(engine))
        for bid, table in sorted(batches, key=lambda x: -order.index(x[1])):  # children before parents
            conn.execute(text(f"DELETE FROM dbo.[{table}] WHERE _mg_batch_id = :b"), {"b": bid})
            conn.execute(text("DELETE FROM mg.lineage WHERE batch_id = :b"), {"b": bid})
            conn.execute(text("DELETE FROM mg.load_ledger WHERE batch_id = :b"), {"b": bid})
        for bid, table in batches:
            conn.execute(text(f"DELETE FROM {STAGING_SCHEMA}.[{table}_stg] WHERE batch_id = :b"), {"b": bid})
            conn.execute(text("DELETE FROM mg.review_version WHERE batch_id = :b"), {"b": bid})
        conn.execute(text(f"DELETE FROM mg.review_batch WHERE message_id IN ({ids})"))
        conn.execute(text("DELETE FROM mg.column_mapping WHERE confirmed_by = N'Test Reviewer' AND confirmed_at > "
                          "DATEADD(hour, -1, SYSUTCDATETIME())"))
        for t in threads:
            conn.execute(text("DELETE FROM mg.audit_log WHERE thread_id = :t"), {"t": t})
        conn.execute(text(f"DELETE FROM mg.message_attachment WHERE message_id IN ({ids})"))
        conn.execute(text(f"DELETE FROM mg.attachment WHERE first_seen_message_id IN ({ids})"))
        conn.execute(text(f"DELETE FROM mg.mail_message WHERE id IN ({ids})"))
