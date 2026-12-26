"""Shared fixtures: a freshly generated synthetic mailbox and an optional live SQL Server."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mailgate.synthetic.emails import write_mailbox


@pytest.fixture(scope="session")
def mailbox_dir(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("mailbox")
    write_mailbox(out)
    return out


@pytest.fixture(scope="session")
def labels(mailbox_dir) -> dict[str, dict]:
    doc = json.loads((mailbox_dir / "labels.json").read_text(encoding="utf-8"))
    return {m["file"]: m for m in doc["messages"]}


@pytest.fixture(scope="session")
def sql_engine():
    """Engine for MAILGATE_SQL_SERVER (default localhost\\SQLEXPRESS); tests skip if unreachable."""
    os.environ.setdefault("MAILGATE_SQL_SERVER", r"localhost\SQLEXPRESS")
    from sqlalchemy import text

    from mailgate.db.engine import make_engine
    from mailgate.settings import Settings

    try:
        engine = make_engine(Settings())
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM mg.alembic_version"))
            conn.execute(text("SELECT TOP 1 1 FROM dbo.Sale"))
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"SQL Server with migrated+seeded MailGate DB not available: {type(e).__name__}")
    return engine
