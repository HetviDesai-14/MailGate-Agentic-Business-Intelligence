"""Baseline planner: a table matches only if source headers equal target column names.

It ignores case, spaces, underscores and dashes, and nothing else. It is the floor the smarter
planner (rules + local LLM) is measured against, and it lets the agent run without any model.
"""
from __future__ import annotations

import re

from mailgate.preprocess.normalize import CleanTable
from mailgate.schema.reflect import TargetTable
from mailgate.staging.mapping import ColumnMap, Mapping

from .base import TablePlan


def squash(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", name).casefold()


class ExactNamePlanner:
    def __init__(self, targets: dict[str, TargetTable]) -> None:
        self.targets = targets

    def plan(self, table: CleanTable, *, sender: str, thread_id: str | None = None) -> TablePlan:  # noqa: ARG002
        by_name = {squash(h): h for h in table.headers}
        best: tuple[float, str, list[ColumnMap]] | None = None
        for name, t in sorted(self.targets.items()):
            cols = [ColumnMap(source=by_name[squash(c.name)], target=c.name, origin="fuzzy")
                    for c in t.data_columns if squash(c.name) in by_name]
            required = [c.name for c in t.data_columns if c.required]
            if not cols or any(squash(r) not in by_name for r in required):
                continue
            score = len(cols) / len(t.data_columns)
            if best is None or score > best[0]:
                best = (score, name, cols)
        if best is None:
            return TablePlan(None, None, 0.0, "rules", ["no target table has all its required columns by name"])
        score, name, cols = best
        mapped = {c.source for c in cols}
        mapping = Mapping(target_table=name, columns=cols, unmapped_sources=[h for h in table.headers if h not in mapped])
        return TablePlan(name, mapping, round(score, 3), "rules", [f"exact column names matched {len(cols)} columns"])
