"""Source-column -> target-column mappings and their application to a cleaned table."""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from mailgate.preprocess.normalize import CleanTable
from mailgate.schema.reflect import TargetTable


class ColumnMap(BaseModel):
    source: str
    target: str
    how: Literal["direct", "lookup"] = "direct"
    lookup_table: str | None = None  # e.g. Dealership
    lookup_column: str | None = None  # e.g. DealershipName (natural key matched against source values)
    origin: Literal["saved", "fuzzy", "llm", "human", "ground_truth"] = "human"

    @model_validator(mode="after")
    def _lookup_complete(self) -> "ColumnMap":
        if self.how == "lookup" and not (self.lookup_table and self.lookup_column):
            raise ValueError("lookup mappings need lookup_table and lookup_column")
        return self


class Mapping(BaseModel):
    target_table: str
    columns: list[ColumnMap]
    unmapped_sources: list[str] = Field(default_factory=list)
    version: int = 1

    def check_against(self, target: TargetTable, source_headers: list[str],
                      tables: dict[str, TargetTable] | None = None) -> list[str]:
        """Structural problems (empty list == usable). Missing required columns are problems too.

        A lookup must follow the column's own foreign key; with `tables`, the matched column must exist."""
        problems = []
        lower_sources = {h.lower() for h in source_headers}
        seen_targets = set()
        for c in self.columns:
            if c.source.lower() not in lower_sources:
                problems.append(f"source column {c.source!r} not in table")
            if target.column(c.target) is None or target.column(c.target).is_lineage:  # type: ignore[union-attr]
                problems.append(f"target column {c.target!r} not in {target.name}")
            if c.how == "lookup":
                fk = target.fk_for(target.column(c.target).name) if target.column(c.target) else None
                if fk is None or fk.ref_table.lower() != (c.lookup_table or "").lower():
                    problems.append(f"{c.target!r} cannot be looked up in {c.lookup_table!r}")
                elif tables is not None and (tables.get(fk.ref_table) is None
                                             or tables[fk.ref_table].column(c.lookup_column or "") is None):
                    problems.append(f"{c.lookup_table}.{c.lookup_column} does not exist")
            if c.target.lower() in seen_targets:
                problems.append(f"target column {c.target!r} mapped twice")
            seen_targets.add(c.target.lower())
        for col in target.data_columns:
            if col.required and col.name.lower() not in seen_targets:
                problems.append(f"required column {col.name!r} is not mapped")
        return problems

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json(exclude={"version"}).encode()).hexdigest()


def apply_mapping(table: CleanTable, mapping: Mapping) -> list[dict[str, str]]:
    """Return one {target column: raw source string} per row. Lookup columns keep the raw natural
    key (e.g. dealer name); validation resolves it. Unmapped source columns are dropped."""
    index = {h.lower(): i for i, h in enumerate(table.headers)}
    cols = [(c.target, index[c.source.lower()]) for c in mapping.columns if c.source.lower() in index]
    return [{target: row[i] for target, i in cols} for row in table.rows]


def staged_hash(staged: list, mapping: Mapping) -> str:
    """Hash of a staged batch as the reviewer sees it: every row's values AND its status.

    A row's status decides whether it would be loaded (ERROR/EXCLUDED rows never are), so changing
    a status after approval must invalidate the approval just like changing a value."""
    return content_hash([{**r.values, "__row": r.row_num, "__status": r.status} for r in staged], mapping)


def content_hash(rows: list[dict[str, str | None]], mapping: Mapping) -> str:
    """Hash of exactly what a reviewer approves: the staged values and the mapping."""
    canonical = json.dumps({"mapping": json.loads(mapping.model_dump_json(exclude={"version"})),
                            "rows": [sorted(r.items()) for r in rows]},
                           sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
