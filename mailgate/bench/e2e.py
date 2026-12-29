"""End-to-end benchmark: the whole synthetic mailbox through the real agent, then one report.

    python -m mailgate.bench.e2e --planner rules|llm [--mailbox data/mailbox]

It runs in memory (no SQL Server writes) with the real matcher (rules, or rules + local model). The
reviewer is a scripted *eval-only* stand-in, "eval-bot", that approves every batch exactly as shown
and never edits: the worst case for data quality, so wrong values that a person would have caught
are counted, not hidden. (The approval gate itself refuses the name "agent"; eval-bot exists only here.)

Measured:
- per-email processing time (p50 / p95) and approve-to-loaded time
- table classification and column-mapping accuracy against labels.json
- human intervention rate: emails whose review shows anything to act on (error rows, columns the
  rules or the model were unsure of, a mapping problem, a possible injection) versus emails that only need a glance
- loaded values: equal to the ground truth, wrong, and planted-error rows held back
- the report generated after the last load: time, verification
Writes data/bench/e2e_<planner>.json. Manual baselines are not measured here (see docs/manual_baseline.csv).
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from mailgate.extract.models import ExtractedTable
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.llm.factory import MemoryLlmLog
from mailgate.preprocess.normalize import clean_table
from mailgate.settings import Settings

from .datasets import automotive
from .truth import load_labels, truth_mapping

ROOT = Path(__file__).resolve().parents[2]
EVAL_REVIEWER = "eval-bot"


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 3)


def _cleaned(headers: list[str]) -> tuple[str, ...]:
    return tuple(clean_table(ExtractedTable("attachment", "x", headers, [["x"] * len(headers)])).headers)


def evaluate(planner: str, mailbox_dir: Path) -> dict:  # noqa: C901, PLR0915
    from mailgate.agent.factory import default_planner, memory_services, model_helpers
    from mailgate.agent.runner import Agent
    from mailgate.report.factory import memory_report_agent

    labels = load_labels(mailbox_dir)
    targets, ref = automotive()
    settings = Settings(planner=planner, llm_fixer=False)
    log = MemoryLlmLog()
    raw = Path(tempfile.mkdtemp(prefix="mailgate-e2e-"))
    s = memory_services(targets, ref, default_planner(targets, ref, settings, log), raw / "raw",
                        **model_helpers(targets, settings, log))
    agent = Agent(s, InMemorySaver())

    t_all = time.perf_counter()
    per_email, outcomes, threads, outcome_of = [], {}, {}, {}
    for ext_id, data in LocalMailbox(mailbox_dir).fetch_raw():
        t0 = time.perf_counter()
        r = agent.submit("local", ext_id, data)
        per_email.append(time.perf_counter() - t0)
        key = "review" if r["waiting_for_review"] else (r["status"] or "none").lower()
        outcomes[key] = outcomes.get(key, 0) + 1
        threads[r["thread_id"]] = ext_id
        outcome_of[ext_id] = key

    by_headers = {}
    for lab in labels.values():
        for ds in lab["datasets"]:
            if ds.get("columns"):
                by_headers[_cleaned([c["source"] for c in ds["columns"]])] = (lab["target_table"], ds)

    cls_ok = cls_n = map_ok = map_n = attention = clean = 0
    reasons: dict[str, int] = {}
    approve_times = []
    flagged_batches: set[str] = set()  # batches the review page marks for a closer look
    for p in agent.pending():
        need = []
        if p["guard"].get("suspected"):
            need.append("possible injection")
        for b in p["batches"]:
            hit = by_headers.get(tuple(b.get("headers") or []))
            label_table = labels[threads[p["thread_id"]]]["target_table"]
            cls_n += 1
            cls_ok += b["target_table"] == label_table
            if hit:
                want = {(c.source, c.target, c.how, c.lookup_table, c.lookup_column)
                        for c in truth_mapping(hit[1], hit[0]).columns}
                got = {(c["source"], c["target"], c.get("how", "direct"), c.get("lookup_table"), c.get("lookup_column"))
                       for c in (b.get("mapping") or {}).get("columns", [])}
                map_n += 1
                map_ok += got == want and b["target_table"] == hit[0]
            if b["counts"].get("ERROR"):
                need.append("error rows")
            if b.get("uncertain_columns"):
                need.append("uncertain columns")
                flagged_batches.add(b["batch_id"])
            if b.get("mapping_problems"):
                need.append("mapping problem")
                flagged_batches.add(b["batch_id"])
        if need:
            attention += 1
            for n in set(need):
                reasons[n] = reasons.get(n, 0) + 1
        else:
            clean += 1
        t0 = time.perf_counter()
        if p["batches"]:
            agent.approve_all(p["thread_id"], EVAL_REVIEWER, acknowledge_injection=p["guard"].get("suspected", False))
        else:
            agent.dismiss(p["thread_id"], EVAL_REVIEWER)
        approve_times.append(time.perf_counter() - t0)
    ingest_seconds = time.perf_counter() - t_all

    # loaded values against the ground truth
    truth = {}
    for m in labels.values():
        for ds in m["datasets"]:
            if m.get("target_table"):
                pk = targets[m["target_table"]].primary_key[0]
                for row in ds["truth"]:
                    truth[(m["target_table"], str(row[pk]))] = row
    by_pk = {(t, str(r[targets[t].primary_key[0]])): r for t, rows in ref.tables.items() for r in rows}
    right = wrong = wrong_unflagged = rows_not_in_truth = 0
    wrong_examples = []
    for lin in s.loader.lineage:
        key = (lin["target_table"], lin["target_pk"])
        if key not in truth:
            rows_not_in_truth += 1
            continue
        got, want = by_pk[key], truth[key]
        for col, v in want.items():
            if col.startswith("_") or col not in got:
                continue
            expect = Decimal(repr(v)) if isinstance(v, float) else v
            have = got[col].isoformat() if isinstance(got[col], date) else got[col]
            if have == expect:
                right += 1
            else:
                wrong += 1
                wrong_unflagged += lin["batch_id"] not in flagged_batches
                if len(wrong_examples) < 10:
                    wrong_examples.append({"table": key[0], "pk": key[1], "column": col, "loaded": str(have),
                                           "truth": str(expect)})
    results = list(s.loader.ledger.values())

    # one report after the last load (in production it runs after every load)
    with tempfile.TemporaryDirectory() as tmp:
        t0 = time.perf_counter()
        rep = memory_report_agent(targets, ref, Path(tmp), InMemorySaver()).run()
        report_seconds = time.perf_counter() - t0

    reviews = attention + clean
    data_missed = sorted(e for e, k in outcome_of.items() if k == "irrelevant" and labels[e].get("target_table"))
    calls = log.calls
    return {
        "planner": planner, "reviewer": f"{EVAL_REVIEWER} (approves everything as shown; eval only)",
        "emails": sum(outcomes.values()), "outcomes": outcomes,
        "seconds": {"ingest_and_review_total": round(ingest_seconds, 1),
                    "per_email_p50": _pct(per_email, 0.5), "per_email_p95": _pct(per_email, 0.95), "per_email_max": round(max(per_email), 2),
                    "approve_to_loaded_p50": _pct(approve_times, 0.5), "approve_to_loaded_p95": _pct(approve_times, 0.95),
                    "report": round(report_seconds, 2)},
        "classification": {"batches": cls_n, "correct": cls_ok, "accuracy": round(cls_ok / cls_n, 3) if cls_n else None,
                           "data_emails_treated_as_irrelevant": len(data_missed)},
        "mapping": {"batches_with_labels": map_n, "exactly_right": map_ok,
                    "accuracy": round(map_ok / map_n, 3) if map_n else None},
        "intervention": {"reviews": reviews, "need_attention": attention, "glance_only": clean,
                         "rate": round(attention / reviews, 3) if reviews else None, "reasons": reasons},
        "load": {"batches_loaded": sum(1 for b in s.control.batches.values() if b.status == "LOADED"),
                 "rows_inserted": sum(r.inserted for r in results),
                 "error_rows_held_back": sum(r.skipped_error for r in results),
                 "values_checked": right + wrong, "values_equal_truth": right, "values_wrong": wrong,
                 "values_wrong_in_unflagged_batches": wrong_unflagged,
                 "rows_not_in_truth": rows_not_in_truth, "wrong_examples": wrong_examples},
        "report": {"verified": rep["verified"], "designer": rep["designer"], "errors": len(rep["errors"] or [])},
        "llm": {"calls": len(calls), "valid": sum(1 for c in calls if c.parse_ok),
                "median_latency_ms": sorted(c.latency_ms for c in calls)[len(calls) // 2] if calls else None,
                "by_role": {r: sum(1 for c in calls if c.role == r) for r in sorted({c.role for c in calls})}},
    }


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m mailgate.bench.e2e")
    ap.add_argument("--planner", choices=["rules", "llm"], default="rules")
    ap.add_argument("--mailbox", type=Path, default=ROOT / "data" / "mailbox")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    res = evaluate(args.planner, args.mailbox)
    out = args.out or ROOT / "data" / "bench" / f"e2e_{args.planner}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
