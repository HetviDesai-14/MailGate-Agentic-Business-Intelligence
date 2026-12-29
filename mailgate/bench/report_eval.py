"""Score the report generation agent on three datasets and two designers.

    python -m mailgate.bench.report_eval [--designer rules|llm|both]

For each dataset: time to a verified .pbip, schema-valid files, unresolved field references (from
the verifier), measures dropped by the spec check, and KPI coverage: how many KPIs of a hand-written
reference list (below) appear as headline cards. Writes data/bench/report.json.

The reference lists were written by the project for its own synthetic datasets. They describe what
a person building the report would put on top; they are not an industry standard.
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from mailgate.llm.factory import MemoryLlmLog

from .datasets import DATASETS

ROOT = Path(__file__).resolve().parents[2]
# (template, table, column or first argument's column) of the KPIs a person would put on top
REFERENCE_KPIS = {
    "automotive": [("sum", "Sale", "SalePrice"), ("count", "Sale", None), ("average", "Sale", "SalePrice"),
                   ("yoy_pct", "Sale", None), ("attainment", "RegionalTarget", "TargetRevenue")],
    "automotive_no_targets": [("sum", "Sale", "SalePrice"), ("count", "Sale", None), ("average", "Sale", "SalePrice"),
                              ("yoy_pct", "Sale", None), ("ratio", "Sale", "DiscountAmount")],
    "retail": [("sum", "Orders", "Amount"), ("count", "Orders", None), ("average", "Orders", "Amount"),
               ("yoy_pct", "Orders", None), ("sum", "Orders", "Quantity")],
}


def _covered(spec, ref: list[tuple]) -> int:  # noqa: ANN001
    cards = [spec.measure(v.measures[0]) for p in spec.pages[:1] for v in p.visuals if v.kind == "card"]
    hit = 0
    for tmpl, table, column in ref:
        for m in cards:
            if m.template != tmpl or m.table != table:
                continue
            col = m.column if m.template in ("sum", "average") else (m.id.split(".")[-1] if m.template in ("ratio", "attainment") else None)
            if column is None or col == column:
                hit += 1
                break
    return hit


def evaluate(designer_kind: str) -> dict:
    from mailgate.report.factory import make_designer, memory_report_agent
    from mailgate.report.spec import ReportSpec

    log = MemoryLlmLog()
    out = {"designer": designer_kind, "datasets": {}}
    for name, make in DATASETS.items():
        targets, ref = make()
        with tempfile.TemporaryDirectory() as tmp:
            agent = memory_report_agent(targets, ref, Path(tmp), InMemorySaver(), designer=make_designer(designer_kind, llm_log=log))
            t0 = time.perf_counter()
            r = agent.run()
            seconds = time.perf_counter() - t0
            spec = ReportSpec.model_validate_json(agent.graph.get_state(
                {"configurable": {"thread_id": r["thread_id"]}}).values["spec_json"])
            files = sum(1 for _ in Path(r["output_path"]).parent.rglob("*") if _.is_file())
        out["datasets"][name] = {
            "verified": r["verified"], "verify_errors": len(r["errors"] or []),
            "unresolved_refs": sum("unknown" in e or "not found" in e for e in (r["errors"] or [])),
            "dropped_by_check": len(r["dropped"] or []), "designer_used": r["designer"],
            "fell_back_to_rules": any("rules designed" in n for n in r["notes"] or []),
            "pages": len(spec.pages), "visuals": sum(len(p.visuals) for p in spec.pages), "measures": len(spec.measures),
            "kpi_coverage": f"{_covered(spec, REFERENCE_KPIS[name])}/{len(REFERENCE_KPIS[name])}",
            "files": files, "seconds": round(seconds, 2), "seconds_by_step": r["seconds"],
        }
    calls = log.calls
    out["llm"] = {"calls": len(calls), "valid": sum(1 for c in calls if c.parse_ok),
                  "median_latency_ms": sorted(c.latency_ms for c in calls)[len(calls) // 2] if calls else None}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m mailgate.bench.report_eval")
    ap.add_argument("--designer", choices=["rules", "llm", "both"], default="both")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "bench" / "report.json")
    args = ap.parse_args()
    kinds = ["rules", "llm"] if args.designer == "both" else [args.designer]
    result = {k: evaluate(k) for k in kinds}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
