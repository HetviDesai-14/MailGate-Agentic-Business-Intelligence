"""The interface between the agent and whatever decides table + column mapping."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import Protocol

from mailgate.preprocess.normalize import CleanTable
from mailgate.staging.mapping import Mapping


@dataclass
class TablePlan:
    target_table: str | None  # None: the table belongs to no target (irrelevant)
    mapping: Mapping | None
    confidence: float  # 0..1, how sure the planner is about table AND mapping
    origin: str  # saved | rules | llm | rules+llm | ground_truth
    reasons: list[str] = field(default_factory=list)
    uncertain_columns: list[str] = field(default_factory=list)  # shown to the reviewer


class TablePlanner(Protocol):
    def plan(self, table: CleanTable, *, sender: str, thread_id: str | None = None) -> TablePlan: ...


def sender_key(sender: str) -> str:
    """Stable key for a sender: the lower-cased address (display names change, addresses rarely do)."""
    return (parseaddr(sender)[1] or sender).strip().lower()


def template_key(headers: list[str]) -> str:
    """Fingerprint of a source layout: the set of normalised headers (column order often varies)."""
    return hashlib.sha256("|".join(sorted(" ".join(h.split()).casefold() for h in headers)).encode()).hexdigest()
