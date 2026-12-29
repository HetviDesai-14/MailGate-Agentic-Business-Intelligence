"""Build the report agent for real runs (SQL Server) or tests (memory)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mailgate.agent.audit import AuditLog, MemoryAudit
from mailgate.schema.reflect import TargetTable
from mailgate.settings import Settings, get_settings
from mailgate.validate.reference import ReferenceData

from .designer import LlmDesigner, RulesDesigner
from .graph import ReportAgent, ReportServices
from .store import ArtifactStore, MemoryArtifacts


def make_designer(kind: str, settings: Settings | None = None, llm_log: Any = None) -> RulesDesigner | LlmDesigner:
    if kind == "rules":
        return RulesDesigner()
    if kind != "llm":
        raise ValueError(f"unknown report designer {kind!r}: use llm or rules")
    from mailgate.llm.factory import MemoryLlmLog, structured_llm

    s = settings or get_settings()
    return LlmDesigner(structured_llm("report_designer", llm_log or MemoryLlmLog(), s.models_file))


def sql_report_agent(targets: dict[str, TargetTable], reference: ReferenceData, audit: AuditLog, checkpointer: Any,
                     settings: Settings | None = None, designer: str | None = None) -> ReportAgent:
    from mailgate.db.engine import make_engine
    from mailgate.llm.factory import SqlLlmLog

    from .store import SqlArtifacts

    s = settings or get_settings()
    engine = make_engine(s)
    return ReportAgent(ReportServices(targets, reference, SqlArtifacts(engine), audit, Path(s.reports_dir),
                                      s.sql_server, s.sql_database,
                                      make_designer(designer or s.report_designer, s, SqlLlmLog(engine))), checkpointer)


def memory_report_agent(targets: dict[str, TargetTable], reference: ReferenceData, reports_dir: Path,
                        checkpointer: Any, *, designer: RulesDesigner | LlmDesigner | None = None,
                        artifacts: ArtifactStore | None = None, audit: AuditLog | None = None,
                        server: str = "localhost", database: str = "MailGate") -> ReportAgent:
    return ReportAgent(ReportServices(targets, reference, artifacts or MemoryArtifacts(), audit or MemoryAudit(),
                                      Path(reports_dir), server, database, designer or RulesDesigner()), checkpointer)
