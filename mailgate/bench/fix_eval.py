"""Score correction suggestions against the planted errors in the synthetic mailbox.

    python -m mailgate.bench.fix_eval --fixer rules|llm

Uses the ground-truth mapping (so this measures suggestions alone). For each planted error the true
value is known from labels.json, so a suggestion can be checked: correct, wrong, or none offered.
Most planted errors ("TBD", "Credit Card", a negative price, a closed dealership) have no knowable
right answer in the email; for those, offering nothing is the correct behaviour.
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
from mailgate.preprocess.normalize import clean_table
from mailgate.schema import snapshot
from mailgate.staging.mapping import apply_mapping
from mailgate.validate.engine import validate_rows
from mailgate.validate.reference import MemoryReference
from mailgate.validate.suggest import FixSuggester

from .truth import labelled_table, load_labels, truth_mapping

ROOT = Path(__file__).resolve().parents[2]


def _matches_truth(suggestion: str, want: object, cm, target, reference) -> bool:  # noqa: ANN001
    if cm is not None and cm.how == "lookup":
        fk = target.fk_for(cm.target)
        key = fk.ref_columns[0] if fk else cm.target
        return any(h.get(key) == want for h in reference.lookup(cm.lookup_table, cm.lookup_column, suggestion))
    return str(want) == suggestion


def evaluate(mailbox_dir: Path, targets: dict, reference: MemoryReference, fixer=None) -> dict:  # noqa: ANN001
    labels = load_labels(mailbox_dir)
    by_type: dict[str, Counter] = {}
    examples = []
    t0 = time.perf_counter()
    for item in LocalMailbox(mailbox_dir).fetch():
        lab = labels[item.external_id]
        if lab["kind"] != "data" or lab["format"] == "body_prose":
            continue
        ds = lab["datasets"][0]
        table = labelled_table(extract_message(item).tables, ds)
        if table is None or not ds["expected_errors"]:
            continue
        clean = clean_table(table)
        target = targets[lab["target_table"]]
        mapping = truth_mapping(ds, lab["target_table"])
        rows = apply_mapping(clean, mapping)
        res = validate_rows(target, mapping, reference, rows)
        FixSuggester(target, mapping, reference, fixer).suggest(rows, res, item.external_id)
        src_to_row = {s: i for i, s in enumerate(clean.source_row_numbers)}
        by_target = {c.target: c for c in mapping.columns}
        for e in ds["expected_errors"]:
            c = by_type.setdefault(e["type"], Counter())
            c["planted"] += 1
            rr = res.rows[src_to_row[e["row"]]] if e["row"] in src_to_row else None
            issue = next((i for i in (rr.issues if rr else []) if i["type"] == e["type"]
                          and i.get("column") == e["column"]), None)
            if issue is None or "suggestion" not in issue:
                c["none_offered"] += 1
                continue
            want = ds["truth"][e["row"]].get(e["column"])
            ok = _matches_truth(issue["suggestion"], want, by_target.get(e["column"]), target, reference)
            c["correct" if ok else "wrong"] += 1
            c[f"by_{issue['suggestion_origin']}"] += 1
            examples.append({"file": item.external_id, "column": e["column"], "value": issue["value"],
                             "suggested": issue["suggestion"], "origin": issue["suggestion_origin"],
                             "truth": str(want), "correct": ok})
    total = sum(by_type.values(), Counter())
    return {"planted_errors": total["planted"], "suggestions": total["correct"] + total["wrong"],
            "correct": total["correct"], "wrong": total["wrong"], "none_offered": total["none_offered"],
            "per_type": {t: dict(c) for t, c in sorted(by_type.items())},
            "seconds": round(time.perf_counter() - t0, 1), "examples": examples}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mailbox", type=Path, default=ROOT / "data" / "mailbox")
    ap.add_argument("--fixer", choices=["rules", "llm"], default="rules")
    args = ap.parse_args()
    targets = snapshot.load(ROOT / "tests" / "fixtures" / "dbo_schema.json")
    log = MemoryLlmLog()
    fixer = structured_llm("fixer", log) if args.fixer == "llm" else None
    result = evaluate(args.mailbox, targets, MemoryReference.from_synthetic(), fixer)
    if log.calls:
        lat = sorted(c.latency_ms for c in log.calls)
        result["llm"] = {"model": f"{log.calls[0].provider}:{log.calls[0].model}", "calls": len(log.calls),
                         "valid_answers": sum(c.parse_ok for c in log.calls), "median_latency_ms": lat[len(lat) // 2]}
    out = ROOT / "data" / "bench" / f"fixes_{args.fixer}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "examples"}, indent=1))
    for x in result["examples"]:
        print(x)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
