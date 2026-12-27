"""Save and load a reflected schema as JSON.

The live database stays the source of truth. A snapshot lets the validator, the matcher and their
tests run without SQL Server, and a test compares the snapshot with the live database so it cannot
silently drift.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from .reflect import Bound, CheckConstraint, ForeignKey, TargetColumn, TargetTable


def to_dict(tables: dict[str, TargetTable]) -> dict:
    def conv(o):  # noqa: ANN001, ANN202
        if isinstance(o, Decimal):
            return str(o)
        if isinstance(o, tuple):
            return [conv(x) for x in o]
        if isinstance(o, list):
            return [conv(x) for x in o]
        if isinstance(o, dict):
            return {k: conv(v) for k, v in o.items()}
        return o

    return {name: conv(asdict(t)) for name, t in sorted(tables.items())}


def from_dict(doc: dict) -> dict[str, TargetTable]:
    out = {}
    for name, t in doc.items():
        cols = []
        for c in t["columns"]:
            c = dict(c)
            c["bounds"] = [Bound(b["op"], Decimal(b["value"])) for b in c["bounds"]]
            c["enum_values"] = tuple(c["enum_values"]) if c["enum_values"] is not None else None
            cols.append(TargetColumn(**c))
        out[name] = TargetTable(
            schema=t["schema"], name=t["name"], columns=cols, primary_key=tuple(t["primary_key"]),
            unique=[tuple(u) for u in t["unique"]],
            foreign_keys=[ForeignKey(f["name"], tuple(f["columns"]), f["ref_schema"], f["ref_table"],
                                     tuple(f["ref_columns"])) for f in t["foreign_keys"]],
            checks=[CheckConstraint(**c) for c in t["checks"]],
        )
    return out


def save(tables: dict[str, TargetTable], path: Path) -> None:
    Path(path).write_text(json.dumps(to_dict(tables), indent=1, sort_keys=True) + "\n", encoding="utf-8")


def load(path: Path) -> dict[str, TargetTable]:
    return from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


if __name__ == "__main__":  # python -m mailgate.schema.snapshot <out.json>
    import sys

    from mailgate.db.engine import make_engine
    from mailgate.schema.reflect import reflect_schema

    save(reflect_schema(make_engine()), Path(sys.argv[1]))
    print(f"wrote {sys.argv[1]}")
