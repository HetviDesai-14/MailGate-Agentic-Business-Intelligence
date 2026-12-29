"""The report generation agent as a LangGraph graph: profile -> design -> check -> write -> verify -> record.

One thread per dataset version (the profile digest), so the same data never produces a second
report, and a crash resumes from the last finished step. Every side effect goes through the tool
registry (config/permissions.yaml) and is audited, like the ingestion agent.

The output folder is keyed by the dataset version and the designer:
    <reports_dir>/<dataset version[:12]>-<designer>/MailGate_Report.pbip   (+ spec.json)
Same data + same designer -> byte-identical files.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from mailgate.agent.audit import AuditEntry, AuditLog
from mailgate.agent.tools import ToolContext, ToolRegistry
from mailgate.powerbi.project import write_project
from mailgate.powerbi.verify import verify_project
from mailgate.schema.reflect import TargetTable
from mailgate.validate.reference import ReferenceData

from .build import report, semantic_model
from .check import check_spec
from .designer import LlmDesigner, RulesDesigner
from .profile import DatasetProfile, profile_dataset
from .spec import ReportSpec
from .store import Artifact, ArtifactStore

REPORT_NAME = "MailGate_Report"
RETRY = RetryPolicy(max_attempts=3)


class ReportState(TypedDict, total=False):
    thread_id: str
    dataset_version: str
    designer: str
    spec_json: str
    dropped: list[str]
    output_path: str
    verified: bool
    errors: list[str]
    recorded: bool
    seconds: dict[str, float]
    notes: list[str]


@dataclass
class ReportServices:
    targets: dict[str, TargetTable]
    reference: ReferenceData
    artifacts: ArtifactStore
    audit: AuditLog
    reports_dir: Path
    server: str
    database: str
    designer: RulesDesigner | LlmDesigner = field(default_factory=RulesDesigner)
    _profiles: dict[str, DatasetProfile] = field(default_factory=dict)


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "-", name).strip("-")[:40] or "designer"


def build_report_graph(s: ReportServices, checkpointer: Any) -> Any:  # noqa: C901
    reg = ToolRegistry(s.audit)

    def profile_tool() -> DatasetProfile:
        s.reference.invalidate()  # always the current tables
        p = profile_dataset(s.targets, s.reference)
        s._profiles[p.digest] = p
        return p

    def profile_of(digest: str) -> DatasetProfile:
        p = s._profiles.get(digest) or profile_tool()
        if p.digest != digest:
            raise RuntimeError("the tables changed during report generation; it will run again after the next load")
        return p

    def design_tool(profile: DatasetProfile, thread_id: str) -> ReportSpec:
        if isinstance(s.designer, LlmDesigner):
            return s.designer.design(profile, REPORT_NAME, thread_id)
        return s.designer.design(profile, REPORT_NAME)

    def write_tool(spec: ReportSpec, profile: DatasetProfile) -> str:
        folder = s.reports_dir / f"{profile.digest[:12]}-{_slug(spec.designer)}"
        pbip = write_project(semantic_model(spec, profile, s.server, s.database), report(spec), folder)
        (folder / "spec.json").write_text(json.dumps(json.loads(spec.model_dump_json()), indent=2, sort_keys=True) + "\n",
                                          encoding="utf-8")
        return str(pbip)

    reg.register("profile_dataset", profile_tool)
    reg.register("design_report", design_tool)
    reg.register("write_report", write_tool)
    reg.register("record_report", s.artifacts.record)

    def ctx(state: ReportState, node: str) -> ToolContext:
        return ToolContext(state.get("thread_id"), node)

    def timed(state: ReportState, key: str, t0: float) -> dict[str, float]:
        return {**(state.get("seconds") or {}), key: round(time.perf_counter() - t0, 3)}

    def profile(state: ReportState) -> dict:
        t0 = time.perf_counter()
        p = reg.call(ctx(state, "profile"), "profile_dataset")
        return {"dataset_version": p.digest, "seconds": timed(state, "profile", t0)}

    def design(state: ReportState) -> dict:
        t0 = time.perf_counter()
        p = profile_of(state["dataset_version"])
        spec = reg.call(ctx(state, "design"), "design_report", profile=p, thread_id=state.get("thread_id"))
        notes = list(state.get("notes", []))
        if isinstance(s.designer, LlmDesigner) and s.designer.last_used_fallback:
            notes.append(f"{s.designer.name} gave no usable answer: the rules designed the report")
        return {"spec_json": spec.model_dump_json(), "designer": spec.designer, "notes": notes,
                "seconds": timed(state, "design", t0)}

    def check(state: ReportState) -> dict:
        p = profile_of(state["dataset_version"])
        res = check_spec(ReportSpec.model_validate_json(state["spec_json"]), p)
        if not res.ok:
            raise ValueError("the report has no KPI card after checking: " + "; ".join(res.dropped))
        return {"spec_json": res.spec.model_dump_json(), "dropped": res.dropped}

    def write(state: ReportState) -> dict:
        t0 = time.perf_counter()
        p = profile_of(state["dataset_version"])
        path = reg.call(ctx(state, "write"), "write_report", spec=ReportSpec.model_validate_json(state["spec_json"]),
                        profile=p)
        return {"output_path": path, "seconds": timed(state, "write", t0)}

    def verify(state: ReportState) -> dict:
        res = verify_project(Path(state["output_path"]))
        return {"verified": res.ok, "errors": res.errors[:50]}

    def record(state: ReportState) -> dict:
        spec = ReportSpec.model_validate_json(state["spec_json"])
        new = reg.call(ctx(state, "record"), "record_report",
                       a=Artifact(state["dataset_version"], spec.spec_hash(), spec.designer, state["spec_json"],
                                  state["output_path"], bool(state.get("verified"))))
        if not state.get("verified"):
            s.audit.record(AuditEntry(state.get("thread_id"), "verify", None, "agent", "report_unverified", "error",
                                      detail="; ".join(state.get("errors") or [])[:1000]))
        return {"recorded": new}

    g = StateGraph(ReportState)
    for name, fn in (("profile", profile), ("design", design), ("check", check), ("write", write),
                     ("verify", verify), ("record", record)):
        g.add_node(name, fn, retry_policy=RETRY if name in ("profile", "write", "record") else None)
    g.add_edge(START, "profile")
    for a, b in (("profile", "design"), ("design", "check"), ("check", "write"), ("write", "verify"),
                 ("verify", "record")):
        g.add_edge(a, b)
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer)


class ReportAgent:
    """Generates a report for the current data. Safe to call after every load: same data, no new report."""

    def __init__(self, services: ReportServices, checkpointer: Any) -> None:
        self.s = services
        self.graph = build_report_graph(services, checkpointer)

    def run(self) -> dict:
        t0 = time.perf_counter()
        self.s.reference.invalidate()
        p = profile_dataset(self.s.targets, self.s.reference)
        self.s._profiles[p.digest] = p
        thread = f"report-{p.digest[:24]}-{_slug(self.s.designer.name)}"
        cfg = {"configurable": {"thread_id": thread}}
        snap = self.graph.get_state(cfg)
        if snap.values and not snap.next:
            return {**self._summary(snap.values), "skipped": "a report for this data already exists"}
        self.graph.invoke(None if snap.next else {"thread_id": thread, "notes": []}, cfg)
        out = self._summary(self.graph.get_state(cfg).values)
        out["seconds_total"] = round(time.perf_counter() - t0, 3)
        return out

    @staticmethod
    def _summary(v: dict) -> dict:
        return {k: v.get(k) for k in ("thread_id", "dataset_version", "designer", "output_path", "verified",
                                      "errors", "dropped", "recorded", "seconds", "notes")}
