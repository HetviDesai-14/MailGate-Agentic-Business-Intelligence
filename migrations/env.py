"""Alembic environment: MailGate control (mg) and staging (stg) schemas on SQL Server."""
from __future__ import annotations

from alembic import context

from mailgate.db.engine import make_engine

VERSION_SCHEMA = "mg"


def run_migrations_online() -> None:
    engine = make_engine()
    with engine.connect() as connection:
        # The version table lives in mg, so mg must exist before Alembic creates that table.
        connection.exec_driver_sql("IF SCHEMA_ID(N'mg') IS NULL EXEC(N'CREATE SCHEMA mg')")
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema=VERSION_SCHEMA,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline mode is not supported; run against a database.")
run_migrations_online()
