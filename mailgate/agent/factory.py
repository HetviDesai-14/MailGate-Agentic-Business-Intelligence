"""Build the agent's services: SQL Server-backed for real runs, in-memory for tests."""
from __future__ import annotations

from pathlib import Path

from mailgate.ingest.idempotency import MemoryLedger, RawStore, SqlLedger
from mailgate.ingest.mailbox import get_mailbox
from mailgate.llm.factory import LlmLog
from mailgate.mapping.base import TablePlanner
from mailgate.schema.reflect import TargetTable
from mailgate.settings import Settings, get_settings
from mailgate.validate.reference import ReferenceData

from .audit import MemoryAudit, SqlAudit
from .graph import Services
from .stores import MemoryControl, MemoryStaging, SqlControl, SqlStaging


def default_planner(targets: dict[str, TargetTable], reference: ReferenceData,
                    settings: Settings | None = None, llm_log: LlmLog | None = None) -> TablePlanner:
    """The planner named by settings.planner. Model calls are logged to llm_log."""
    from mailgate.llm.factory import MemoryLlmLog, structured_llm
    from mailgate.mapping.exact import ExactNamePlanner
    from mailgate.mapping.matcher import RulesLlmPlanner

    s = settings or get_settings()
    if s.planner == "exact":
        return ExactNamePlanner(targets)
    if s.planner == "rules":
        return RulesLlmPlanner(targets, reference)
    if s.planner != "llm":
        raise ValueError(f"unknown planner {s.planner!r}: use llm, rules or exact")
    log = llm_log or MemoryLlmLog()
    return RulesLlmPlanner(targets, reference, structured_llm("classifier", log, s.models_file),
                           structured_llm("mapper", log, s.models_file))


def sql_services(settings: Settings | None = None, planner: TablePlanner | None = None) -> Services:
    from mailgate.db.engine import make_engine
    from mailgate.llm.factory import SqlLlmLog
    from mailgate.schema.reflect import reflect_schema
    from mailgate.validate.reference import SqlReference

    s = settings or get_settings()
    engine = make_engine(s)
    targets = reflect_schema(engine)
    reference = SqlReference(engine, targets)
    mailbox = get_mailbox(s)
    return Services(ledger=SqlLedger(engine), raw_store=RawStore(s.raw_store_dir), control=SqlControl(engine),
                    staging=SqlStaging(engine), targets=targets, reference=reference,
                    planner=planner or default_planner(targets, reference, s, SqlLlmLog(engine)),
                    audit=SqlAudit(engine),
                    max_attachment_bytes=s.max_attachment_bytes, mark_processed=mailbox.mark_processed_id)


def memory_services(targets: dict[str, TargetTable], reference: ReferenceData, planner: TablePlanner,
                    raw_root: Path) -> Services:
    return Services(ledger=MemoryLedger(), raw_store=RawStore(raw_root), control=MemoryControl(),
                    staging=MemoryStaging(), targets=targets, reference=reference, planner=planner,
                    audit=MemoryAudit())
