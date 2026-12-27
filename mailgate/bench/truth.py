"""Helpers that turn labels.json entries into the objects the pipeline uses (evaluation only)."""
from __future__ import annotations

import json
from pathlib import Path

from mailgate.extract.models import ExtractedTable
from mailgate.staging.mapping import ColumnMap, Mapping


def load_labels(mailbox_dir: Path) -> dict[str, dict]:
    doc = json.loads((Path(mailbox_dir) / "labels.json").read_text(encoding="utf-8"))
    return {m["file"]: m for m in doc["messages"]}


def truth_mapping(ds: dict, table: str) -> Mapping:
    cols = []
    for c in ds["columns"]:
        if c["target"] is None:
            continue
        lk = c.get("lookup") or {}
        cols.append(ColumnMap(source=c["source"], target=c["target"], how=c["how"], origin="ground_truth",
                              lookup_table=lk.get("table"), lookup_column=lk.get("match_column")))
    return Mapping(target_table=table, columns=cols,
                   unmapped_sources=[c["source"] for c in ds["columns"] if c["target"] is None])


class TruthPlanner:
    """Plans tables from the labels (evaluation only): isolates the agent from matcher quality."""

    def __init__(self, labels: dict[str, dict]) -> None:
        from mailgate.preprocess.normalize import clean_table

        self.by_headers: dict[tuple[str, ...], tuple[str, dict]] = {}
        for lab in labels.values():
            for ds in lab["datasets"]:
                if ds.get("columns"):  # key by the headers as cleaning will produce them (e.g. Notes_2)
                    raw = [c["source"] for c in ds["columns"]]
                    cleaned = clean_table(ExtractedTable("attachment", "x", raw, [["x"] * len(raw)])).headers
                    self.by_headers[tuple(cleaned)] = (lab["target_table"], ds)

    def plan(self, table, *, sender, thread_id=None):  # noqa: ANN001, ANN201, ARG002
        from mailgate.mapping.base import TablePlan

        hit = self.by_headers.get(tuple(table.headers))
        if hit is None:
            return TablePlan(None, None, 1.0, "ground_truth", ["not a labelled dataset"])
        name, ds = hit
        return TablePlan(name, truth_mapping(ds, name), 1.0, "ground_truth")


def labelled_table(tables: list[ExtractedTable], ds: dict) -> ExtractedTable | None:
    """The extracted table that matches a labelled dataset (by its exact headers)."""
    want = [c["source"] for c in ds["columns"]]
    hits = [t for t in tables if [h.strip() for h in t.headers] == want]
    return hits[0] if len(hits) == 1 else None
