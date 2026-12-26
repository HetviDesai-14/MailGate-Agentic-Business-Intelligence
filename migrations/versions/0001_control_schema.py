"""Control (mg) and staging (stg) schemas.

mg holds MailGate's own state: ingested mail and attachments (idempotency), review batches with
versioned approvals, saved column mappings, the load ledger, row lineage, audit log, LLM call log,
pipeline metrics and generated report artifacts. stg holds per-target staging tables, which are
created at runtime from the reflected target table.

Revision ID: 0001
Revises:
Create Date: 2026-12-26
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mssql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

S = "mg"
NOW = sa.text("SYSUTCDATETIME()")
SHA = sa.CHAR(64)

BATCH_STATUSES = ("EXTRACTED", "VALIDATED", "PENDING_REVIEW", "APPROVED", "REJECTED", "LOADED", "FAILED")
MESSAGE_STATUSES = ("NEW", "PROCESSING", "REVIEW", "DONE", "IRRELEVANT", "DUPLICATE", "FAILED")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"N'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.execute("IF SCHEMA_ID(N'stg') IS NULL EXEC(N'CREATE SCHEMA stg')")

    op.create_table(
        "mail_message",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("message_id_hash", SHA, nullable=False, unique=True),  # SHA-256 of normalised Message-ID
        sa.Column("message_id", sa.Unicode(1000), nullable=False),
        sa.Column("mailbox", sa.Unicode(20), nullable=False),
        sa.Column("external_id", sa.Unicode(200)),  # e.g. Gmail message id
        sa.Column("sender", sa.Unicode(320)),
        sa.Column("subject", sa.Unicode(1000)),
        sa.Column("received_at", mssql.DATETIME2),
        sa.Column("body_sha256", SHA),
        sa.Column("status", sa.Unicode(20), nullable=False, server_default=sa.text("N'NEW'")),
        sa.Column("injection_suspected", sa.Boolean, nullable=False, server_default=sa.text("0")),
        sa.Column("thread_id", sa.Unicode(200)),  # LangGraph thread
        sa.Column("created_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.CheckConstraint(_in("status", MESSAGE_STATUSES), name="CK_mail_message_status"),
        schema=S,
    )

    op.create_table(
        "attachment",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("sha256", SHA, nullable=False, unique=True),
        sa.Column("content_type", sa.Unicode(200)),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("storage_path", sa.Unicode(500), nullable=False),
        sa.Column("first_seen_message_id", sa.BigInteger, sa.ForeignKey(f"{S}.mail_message.id"), nullable=False),
        sa.Column("created_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        schema=S,
    )

    op.create_table(  # one attachment (by content) can arrive in many messages, e.g. forwards
        "message_attachment",
        sa.Column("message_id", sa.BigInteger, sa.ForeignKey(f"{S}.mail_message.id"), primary_key=True),
        sa.Column("position", sa.Integer, primary_key=True),
        sa.Column("attachment_id", sa.BigInteger, sa.ForeignKey(f"{S}.attachment.id"), nullable=False),
        sa.Column("filename", sa.Unicode(400)),
        sa.Column("is_duplicate", sa.Boolean, nullable=False, server_default=sa.text("0")),
        schema=S,
    )

    op.create_table(
        "review_batch",
        sa.Column("id", mssql.UNIQUEIDENTIFIER, primary_key=True),
        sa.Column("batch_key", SHA, nullable=False, unique=True),  # sha(attachment + table + mapping version)
        sa.Column("message_id", sa.BigInteger, sa.ForeignKey(f"{S}.mail_message.id"), nullable=False),
        sa.Column("attachment_id", sa.BigInteger, sa.ForeignKey(f"{S}.attachment.id")),  # NULL for body tables
        sa.Column("source_ref", sa.Unicode(400), nullable=False),  # sheet/table within the source
        sa.Column("target_table", sa.Unicode(128), nullable=False),
        sa.Column("mapping_version", sa.Integer, nullable=False),
        sa.Column("status", sa.Unicode(20), nullable=False, server_default=sa.text("N'EXTRACTED'")),
        sa.Column("current_version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("approved_version", sa.Integer),
        sa.Column("approved_content_hash", SHA),
        sa.Column("approved_by", sa.Unicode(200)),
        sa.Column("approved_at", mssql.DATETIME2),
        sa.Column("error", sa.UnicodeText),
        sa.Column("created_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.Column("updated_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.CheckConstraint(_in("status", BATCH_STATUSES), name="CK_review_batch_status"),
        # An approval is only meaningful with who, which version and what content.
        sa.CheckConstraint(
            "status NOT IN (N'APPROVED', N'LOADED') OR "
            "(approved_by IS NOT NULL AND approved_version IS NOT NULL AND approved_content_hash IS NOT NULL)",
            name="CK_review_batch_approval_complete",
        ),
        schema=S,
    )

    op.create_table(
        "review_version",
        sa.Column("batch_id", mssql.UNIQUEIDENTIFIER, sa.ForeignKey(f"{S}.review_batch.id"), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("content_hash", SHA, nullable=False),  # staged rows + mapping
        sa.Column("mapping_json", sa.UnicodeText, nullable=False),
        sa.Column("created_by", sa.Unicode(200), nullable=False),  # "agent" or reviewer
        sa.Column("comment", sa.UnicodeText),
        sa.Column("created_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        schema=S,
    )

    op.create_table(
        "column_mapping",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("sender_key", sa.Unicode(320), nullable=False),
        sa.Column("template_key", SHA, nullable=False),  # hash of the normalised header signature
        sa.Column("target_table", sa.Unicode(128), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("mapping_json", sa.UnicodeText, nullable=False),
        sa.Column("confirmed_by", sa.Unicode(200), nullable=False),
        sa.Column("confirmed_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.UniqueConstraint("sender_key", "template_key", "target_table", "version", name="UQ_column_mapping"),
        schema=S,
    )

    op.create_table(
        "load_ledger",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("batch_id", mssql.UNIQUEIDENTIFIER, sa.ForeignKey(f"{S}.review_batch.id"), nullable=False),
        sa.Column("approval_version", sa.Integer, nullable=False),
        sa.Column("content_hash", SHA, nullable=False),
        sa.Column("rows_inserted", sa.Integer, nullable=False),
        sa.Column("rows_updated", sa.Integer, nullable=False),
        sa.Column("rows_unchanged", sa.Integer, nullable=False),
        sa.Column("loaded_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.UniqueConstraint("batch_id", "approval_version", name="UQ_load_ledger_batch_version"),
        schema=S,
    )

    op.create_table(
        "lineage",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("target_table", sa.Unicode(128), nullable=False),
        sa.Column("target_pk", sa.Unicode(200), nullable=False),
        sa.Column("batch_id", mssql.UNIQUEIDENTIFIER, sa.ForeignKey(f"{S}.review_batch.id"), nullable=False),
        sa.Column("approval_version", sa.Integer, nullable=False),
        sa.Column("staging_row", sa.Integer, nullable=False),
        sa.Column("attachment_sha256", SHA),
        sa.Column("message_id", sa.BigInteger, sa.ForeignKey(f"{S}.mail_message.id"), nullable=False),
        sa.Column("transforms_json", sa.UnicodeText),  # applied transforms/fixes and their source
        sa.Column("loaded_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.Index("IX_lineage_target", "target_table", "target_pk"),
        schema=S,
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("ts", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.Column("thread_id", sa.Unicode(200)),
        sa.Column("node", sa.Unicode(100)),
        sa.Column("tool", sa.Unicode(100)),
        sa.Column("actor", sa.Unicode(200), nullable=False),
        sa.Column("action", sa.Unicode(100), nullable=False),
        sa.Column("args_hash", SHA),
        sa.Column("outcome", sa.Unicode(20), nullable=False),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("detail", sa.UnicodeText),
        sa.Index("IX_audit_log_thread", "thread_id", "ts"),
        schema=S,
    )

    op.create_table(
        "llm_call_log",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("ts", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.Column("thread_id", sa.Unicode(200)),
        sa.Column("role", sa.Unicode(50), nullable=False),
        sa.Column("provider", sa.Unicode(50), nullable=False),
        sa.Column("model", sa.Unicode(200), nullable=False),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("parse_ok", sa.Boolean, nullable=False),
        sa.Column("error", sa.UnicodeText),
        schema=S,
    )

    op.create_table(
        "metrics",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("thread_id", sa.Unicode(200)),
        sa.Column("stage", sa.Unicode(100), nullable=False),
        sa.Column("started_at", mssql.DATETIME2, nullable=False),
        sa.Column("ended_at", mssql.DATETIME2),
        sa.Column("outcome", sa.Unicode(20)),
        sa.Column("detail", sa.UnicodeText),
        sa.Index("IX_metrics_thread", "thread_id", "stage"),
        schema=S,
    )

    op.create_table(
        "report_artifact",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("dataset_version", SHA, nullable=False),
        sa.Column("spec_hash", SHA, nullable=False),
        sa.Column("designer", sa.Unicode(50), nullable=False),  # rules | ollama:<model> | ...
        sa.Column("spec_json", sa.UnicodeText, nullable=False),
        sa.Column("output_path", sa.Unicode(500), nullable=False),
        sa.Column("verified", sa.Boolean, nullable=False),
        sa.Column("created_at", mssql.DATETIME2, nullable=False, server_default=NOW),
        sa.UniqueConstraint("dataset_version", "spec_hash", name="UQ_report_artifact"),
        schema=S,
    )


def downgrade() -> None:
    for table in ("report_artifact", "metrics", "llm_call_log", "audit_log", "lineage", "load_ledger",
                  "column_mapping", "review_version", "review_batch", "message_attachment", "attachment",
                  "mail_message"):
        op.drop_table(table, schema=S)
    op.execute("IF SCHEMA_ID(N'stg') IS NOT NULL AND NOT EXISTS "
               "(SELECT 1 FROM sys.objects WHERE schema_id = SCHEMA_ID(N'stg')) EXEC(N'DROP SCHEMA stg')")
