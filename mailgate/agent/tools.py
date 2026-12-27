"""Tool registry with configurable permissions.

Every side effect the agent can cause goes through ToolRegistry.call(), which
1. checks config/permissions.yaml: is this node allowed to call this tool?
2. checks human-only tools are called on behalf of a human, never by the agent itself;
3. times the call and writes an audit entry (ok / error / denied), then returns or re-raises.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .audit import AuditEntry, AuditLog, args_hash

DEFAULT_PERMISSIONS = Path(__file__).resolve().parents[2] / "config" / "permissions.yaml"
AGENT = "agent"


class PermissionDenied(PermissionError):
    pass


@dataclass(frozen=True)
class ToolRule:
    nodes: tuple[str, ...]
    effect: str
    requires_human: bool = False
    requires_approval: bool = False


@dataclass(frozen=True)
class ToolContext:
    thread_id: str | None
    node: str
    actor: str = AGENT  # "agent", or the reviewer's name for human decisions


def load_permissions(path: Path = DEFAULT_PERMISSIONS) -> dict[str, ToolRule]:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return {name: ToolRule(tuple(r.get("nodes") or ()), r["effect"], bool(r.get("requires_human")),
                           bool(r.get("requires_approval")))
            for name, r in (doc.get("tools") or {}).items()}


class ToolRegistry:
    def __init__(self, audit: AuditLog, rules: dict[str, ToolRule] | None = None) -> None:
        self.audit = audit
        self.rules = rules if rules is not None else load_permissions()
        self._tools: dict[str, Callable[..., Any]] = {}

    def register(self, name: str, fn: Callable[..., Any]) -> None:
        if name not in self.rules:
            raise PermissionDenied(f"tool {name!r} has no rule in permissions.yaml")
        self._tools[name] = fn

    def check(self, ctx: ToolContext, name: str) -> ToolRule:
        rule = self.rules.get(name)
        if rule is None or name not in self._tools:
            raise PermissionDenied(f"unknown tool {name!r}")
        if ctx.node not in rule.nodes:
            raise PermissionDenied(f"node {ctx.node!r} may not call {name!r}")
        if rule.requires_human and (not ctx.actor or ctx.actor == AGENT):
            raise PermissionDenied(f"{name!r} needs a human decision")
        return rule

    def call(self, ctx: ToolContext, name: str, /, **kwargs: Any) -> Any:
        h = args_hash(kwargs)
        try:
            self.check(ctx, name)
        except PermissionDenied as e:
            self.audit.record(AuditEntry(ctx.thread_id, ctx.node, name, ctx.actor, "tool_call", "denied",
                                         args_hash=h, detail=str(e)))
            raise
        t0 = time.perf_counter()
        try:
            out = self._tools[name](**kwargs)
        except Exception as e:
            self.audit.record(AuditEntry(ctx.thread_id, ctx.node, name, ctx.actor, "tool_call", "error",
                                         int((time.perf_counter() - t0) * 1000), h, f"{type(e).__name__}: {e}"))
            raise
        self.audit.record(AuditEntry(ctx.thread_id, ctx.node, name, ctx.actor, "tool_call", "ok",
                                     int((time.perf_counter() - t0) * 1000), h))
        return out
