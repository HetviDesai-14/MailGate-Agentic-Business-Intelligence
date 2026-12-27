"""Day 9: the agent end to end on SQL Server (mg control tables + stg staging). Cleans up after itself."""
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
from mailgate.schema.reflect import reflect_schema
from mailgate.staging.repo import STAGING_SCHEMA
from mailgate.validate.reference import SqlReference

pytestmark = pytest.mark.sqlserver


def _unique_copy(raw: bytes, tag: str) -> bytes:
    """Same email with a unique Message-ID, so the test never collides with real runs."""
    return re.sub(rb"Message-ID: <synthetic-", f"Message-ID: <pytest-{tag}-".encode(), raw, count=1)


def test_agent_on_sql_server(sql_engine, mailbox_dir, labels, tmp_path):
    targets = reflect_schema(sql_engine)
    s = Services(ledger=SqlLedger(sql_engine), raw_store=RawStore(tmp_path / "raw"), control=SqlControl(sql_engine),
                 staging=SqlStaging(sql_engine), targets=targets, reference=SqlReference(sql_engine, targets),
                 planner=TruthPlanner(labels), audit=SqlAudit(sql_engine))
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


def _cleanup(engine, tag: str, threads: list[str]) -> None:  # noqa: ANN001
    with engine.begin() as conn:
        msg_ids = [r[0] for r in conn.execute(text("SELECT id FROM mg.mail_message WHERE message_id LIKE :p"),
                                              {"p": f"<pytest-{tag}-%"})]
        if not msg_ids:
            return
        ids = ",".join(str(int(i)) for i in msg_ids)
        batches = conn.execute(text(f"SELECT id, target_table FROM mg.review_batch WHERE message_id IN ({ids})")).all()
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
