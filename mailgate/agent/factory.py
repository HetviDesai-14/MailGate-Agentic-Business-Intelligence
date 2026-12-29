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


def model_helpers(targets: dict[str, TargetTable], settings: Settings, log: LlmLog) -> dict:
    """Free-text extractor and correction fixer, only when the LLM planner is configured."""
    if settings.planner != "llm":
        return {}
    from mailgate.extract.freetext import FreeTextExtractor
    from mailgate.llm.factory import structured_llm

    return {"freetext": FreeTextExtractor(targets, structured_llm("classifier", log, settings.models_file),
                                          structured_llm("extractor", log, settings.models_file)),
            "fixer": structured_llm("fixer", log, settings.models_file) if settings.llm_fixer else None}


def email_classifier(targets: dict[str, TargetTable], settings: Settings, log: LlmLog):  # noqa: ANN201
    """The email classifier for the first approval gate, or None when settings.email_review is off."""
    if not settings.email_review:
        return None
    from mailgate.llm.factory import structured_llm
    from mailgate.triage import EmailClassifier

    if settings.email_classifier not in ("llm", "rules"):
        raise ValueError(f"unknown email classifier {settings.email_classifier!r}: use llm or rules")
    llm = structured_llm("email_classifier", log, settings.models_file) if settings.email_classifier == "llm" else None
    return EmailClassifier(targets, llm)


def sql_services(settings: Settings | None = None, planner: TablePlanner | None = None) -> Services:
    from mailgate.db.engine import make_engine
    from mailgate.llm.factory import SqlLlmLog
    from mailgate.schema.reflect import reflect_schema
    from mailgate.validate.reference import SqlReference

    from mailgate.load.loader import SqlLoader

    s = settings or get_settings()
    engine = make_engine(s)
    targets = reflect_schema(engine)
    reference = SqlReference(engine, targets)
    mailbox = get_mailbox(s)
    control, staging, log = SqlControl(engine), SqlStaging(engine), SqlLlmLog(engine)
    return Services(ledger=SqlLedger(engine), raw_store=RawStore(s.raw_store_dir), control=control,
                    staging=staging, targets=targets, reference=reference,
                    planner=planner or default_planner(targets, reference, s, log),
                    audit=SqlAudit(engine), max_attachment_bytes=s.max_attachment_bytes,
                    mark_processed=mailbox.mark_processed_id,
                    loader=SqlLoader(engine, control, staging, reference),
                    email_classifier=email_classifier(targets, s, log), **model_helpers(targets, s, log))


def memory_services(targets: dict[str, TargetTable], reference: ReferenceData, planner: TablePlanner,
                    raw_root: Path, *, load: bool = True, **extra) -> Services:  # noqa: ANN003
    """In-memory services (tests, benchmarks). With load=True approved batches are written into the
    MemoryReference, so later emails are validated against them."""
    from mailgate.load.loader import MemoryLoader

    control, staging = MemoryControl(), MemoryStaging()
    loader = MemoryLoader(control, staging, reference) if load else None
    return Services(ledger=MemoryLedger(), raw_store=RawStore(raw_root), control=control, staging=staging,
                    targets=targets, reference=reference, planner=planner, audit=MemoryAudit(), loader=loader,
                    **extra)


def sql_agent(settings: Settings | None = None):  # noqa: ANN201
    """The ingestion agent on SQL Server, with the report agent run after each load (if enabled)."""
    from mailgate.report.factory import sql_report_agent

    from .runner import Agent, sqlite_checkpointer

    s = settings or get_settings()
    services = sql_services(s)
    checkpointer = sqlite_checkpointer(s.state_dir)
    reporter = (sql_report_agent(services.targets, services.reference, services.audit, checkpointer, s)
                if s.report_on_load else None)
    return Agent(services, checkpointer, reporter)
