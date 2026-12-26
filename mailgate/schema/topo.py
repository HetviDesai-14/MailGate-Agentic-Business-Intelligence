"""Foreign-key dependency order: parents are loaded before children."""
from __future__ import annotations

from .reflect import TargetTable


class CycleError(ValueError):
    pass


def load_order(tables: dict[str, TargetTable]) -> list[str]:
    """Topological order of table names (deterministic; ties broken alphabetically).

    Self-references are ignored (they do not constrain the order between tables).
    """
    deps = {name: {fk.ref_table for fk in t.foreign_keys if fk.ref_table != name and fk.ref_table in tables}
            for name, t in tables.items()}
    order: list[str] = []
    ready = sorted(n for n, d in deps.items() if not d)
    remaining = {n: set(d) for n, d in deps.items() if d}
    while ready:
        n = ready.pop(0)
        order.append(n)
        for m in sorted(remaining):
            remaining[m].discard(n)
            if not remaining[m]:
                del remaining[m]
                ready.append(m)
        ready.sort()
    if remaining:
        raise CycleError(f"foreign-key cycle among: {sorted(remaining)}")
    return order
