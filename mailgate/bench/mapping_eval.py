"""Score table classification and column mapping against the synthetic mailbox's labels.

    python -m mailgate.bench.mapping_eval --planner exact|rules|llm [--limit N]

  exact  baseline: headers must equal column names
  rules  value- and name-based rules, no model
  llm    rules first, the local LLM (config/models.yaml) for what the rules are unsure about

Every extracted table is scored, including tables that belong to no target (office-supply invoices,
summary sheets): for those the right answer is "none". Forwarded copies are skipped (duplicates).
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from mailgate.extract.router import extract_message
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.llm.factory import MemoryLlmLog, structured_llm
from mailgate.mapping.exact import ExactNamePlanner
from mailgate.mapping.matcher import RulesLlmPlanner
from mailgate.preprocess.normalize import clean_table, normalize_header
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference

from .truth import TruthPlanner, load_labels

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "tests" / "fixtures" / "dbo_schema.json"


def make_planner(kind: str, targets: dict, reference, log: MemoryLlmLog | None = None):  # noqa: ANN001, ANN201
    if kind == "exact":
        return ExactNamePlanner(targets)
    if kind == "rules":
        return RulesLlmPlanner(targets, reference)
    assert log is not None
    return RulesLlmPlanner(targets, reference, structured_llm("classifier", log), structured_llm("mapper", log))


def evaluate(mailbox_dir: Path, planner, limit: int | None = None) -> dict:  # noqa: ANN001
    labels = load_labels(mailbox_dir)
    truth = TruthPlanner(labels)
    cls = Counter()
    confusion: Counter = Counter()
    exp_cols = pred_cols = correct_cols = 0
    tables_fully_right = tables_scored = 0
    errors: list = []
    t0 = time.perf_counter()
    n_msgs = 0
    for item in LocalMailbox(mailbox_dir).fetch():
        lab = labels[item.external_id]
        if lab["kind"] == "forward":
            continue
        n_msgs += 1
        if limit is not None and n_msgs > limit:
            break
        for t in extract_message(item).tables:
            clean = clean_table(t)
            expected = truth.plan(clean, sender=item.sender)
            got = planner.plan(clean, sender=item.sender)
            ok = got.target_table == expected.target_table
            cls["correct" if ok else "wrong"] += 1
            confusion[(expected.target_table or "none", got.target_table or "none")] += 1
            if not ok:
                errors.append((item.external_id, "table", expected.target_table, got.target_table))
            if not ok or expected.mapping is None:
                continue
            want = {c.target: (normalize_header(c.source), c.how, c.lookup_table, c.lookup_column)
                    for c in expected.mapping.columns}
            have = {c.target: (c.source, c.how, c.lookup_table, c.lookup_column)
                    for c in (got.mapping.columns if got.mapping else [])}
            right = sum(1 for k, v in have.items() if want.get(k) == v)
            exp_cols += len(want)
            pred_cols += len(have)
            correct_cols += right
            tables_scored += 1
            tables_fully_right += want == have
            for k in set(want) | set(have):
                if want.get(k) != have.get(k):
                    errors.append((item.external_id, k, want.get(k), have.get(k)))
    total = sum(cls.values())
    return {
        "tables": total, "classification_accuracy": round(cls["correct"] / total, 3) if total else None,
        "mapping_precision": round(correct_cols / pred_cols, 3) if pred_cols else None,
        "mapping_recall": round(correct_cols / exp_cols, 3) if exp_cols else None,
        "tables_with_fully_correct_mapping": f"{tables_fully_right}/{tables_scored}",
        "seconds": round(time.perf_counter() - t0, 1),
        "confusion": {f"{a} -> {b}": n for (a, b), n in sorted(confusion.items())},
        "errors": errors[:200],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--planner", choices=["exact", "rules", "llm"], default="rules")
    ap.add_argument("--mailbox", type=Path, default=ROOT / "data" / "mailbox")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    targets = snapshot.load(SNAPSHOT)
    log = MemoryLlmLog()
    planner = make_planner(args.planner, targets, MemoryReference.from_synthetic(), log)
    result = evaluate(args.mailbox, planner, args.limit)
    if log.calls:
        ok = [c for c in log.calls if c.parse_ok]
        result["llm"] = {"model": f"{log.calls[0].provider}:{log.calls[0].model}", "calls": len(log.calls),
                         "valid_answers": len(ok),
                         "median_latency_ms": sorted(c.latency_ms for c in log.calls)[len(log.calls) // 2]}
    out = ROOT / "data" / "bench" / f"mapping_{args.planner}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "errors"}, indent=1, default=str))
    for e in result["errors"][:25]:
        print("ERR", e)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
