"""Score the validator against the planted errors in the synthetic mailbox.

The ground-truth column mapping is used on purpose, so this measures validation alone (the matcher
is scored separately in mapping_eval).

    python -m mailgate.bench.validation_eval --mailbox data/mailbox [--live]

--live validates against SQL Server (schema and reference rows) instead of the snapshot and the
in-memory copy of the seeded data.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from mailgate.extract.router import extract_message
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.preprocess.normalize import clean_table
from mailgate.schema import snapshot
from mailgate.staging.mapping import apply_mapping
from mailgate.validate.engine import DUPLICATE_IN_BATCH, validate_rows
from mailgate.validate.reference import MemoryReference, SqlReference

from .truth import labelled_table, load_labels, truth_mapping

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "tests" / "fixtures" / "dbo_schema.json"


def evaluate(mailbox_dir: Path, targets: dict, reference) -> dict:  # noqa: ANN001
    labels = load_labels(mailbox_dir)
    tp, fn, fp = Counter(), Counter(), Counter()
    misses, false_alarms = [], []
    rows_total = rows_flagged_ok = rows_clean = rows_clean_flagged = datasets = 0
    for item in LocalMailbox(mailbox_dir).fetch():
        lab = labels[item.external_id]
        if lab["kind"] != "data" or lab["format"] == "body_prose":
            continue
        ds = lab["datasets"][0]
        table = labelled_table(extract_message(item).tables, ds)
        if table is None:
            misses.append((item.external_id, "table not extracted"))
            continue
        datasets += 1
        clean = clean_table(table)
        mapping = truth_mapping(ds, lab["target_table"])
        res = validate_rows(targets[lab["target_table"]], mapping, reference, apply_mapping(clean, mapping))

        expected = {(e["row"], None if e["type"] == DUPLICATE_IN_BATCH else e["column"], e["type"])
                    for e in ds["expected_errors"]}
        # A planted duplicate copies its source row, including an error planted on that row earlier;
        # flagging the same error on the copy is correct, so it counts neither way.
        copies = {e["row"]: e["duplicate_of_row"] for e in ds["expected_errors"] if e["type"] == DUPLICATE_IN_BATCH}
        inherited = {(r, c, t) for r, src in copies.items() for (er, c, t) in expected if er == src and c}

        predicted = set()
        for rr in res.rows:
            src = clean.source_row_numbers[rr.row_num]
            for i in rr.issues:
                if i["severity"] == "fix":
                    continue
                predicted.add((src, None if i["type"] == DUPLICATE_IN_BATCH else i["column"], i["type"]))
        for key in expected & predicted:
            tp[key[2]] += 1
        for key in expected - predicted:
            fn[key[2]] += 1
            misses.append((item.external_id, key))
        for key in predicted - expected - inherited:
            fp[key[2]] += 1
            false_alarms.append((item.external_id, key))

        bad_rows = {r for r, _, _ in expected} | {r for r, _, _ in inherited}
        for rr in res.rows:
            src = clean.source_row_numbers[rr.row_num]
            rows_total += 1
            if src in bad_rows:
                rows_flagged_ok += rr.status == "ERROR"
            else:
                rows_clean += 1
                rows_clean_flagged += rr.status == "ERROR"

    types = sorted(set(tp) | set(fn) | set(fp))
    per_type = {t: {"tp": tp[t], "fn": fn[t], "fp": fp[t],
                    "precision": round(tp[t] / (tp[t] + fp[t]), 3) if tp[t] + fp[t] else None,
                    "recall": round(tp[t] / (tp[t] + fn[t]), 3) if tp[t] + fn[t] else None} for t in types}
    t_tp, t_fn, t_fp = sum(tp.values()), sum(fn.values()), sum(fp.values())
    return {
        "datasets": datasets, "rows": rows_total,
        "planted_errors": t_tp + t_fn,
        "detected": t_tp, "missed": t_fn, "false_alarms": t_fp,
        "precision": round(t_tp / (t_tp + t_fp), 3) if t_tp + t_fp else None,
        "recall": round(t_tp / (t_tp + t_fn), 3) if t_tp + t_fn else None,
        "error_rows_flagged": rows_flagged_ok, "clean_rows": rows_clean,
        "clean_rows_wrongly_rejected": rows_clean_flagged,
        "per_type": per_type, "misses": misses[:50], "false_alarm_examples": false_alarms[:50],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mailbox", type=Path, default=ROOT / "data" / "mailbox")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "bench" / "validation.json")
    args = ap.parse_args()
    if args.live:
        from mailgate.db.engine import make_engine
        from mailgate.schema.reflect import reflect_schema

        engine = make_engine()
        targets = reflect_schema(engine)
        reference = SqlReference(engine, targets)
    else:
        targets = snapshot.load(SNAPSHOT)
        reference = MemoryReference.from_synthetic()
    result = evaluate(args.mailbox, targets, reference)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("misses", "false_alarm_examples")},
                     indent=1, default=str))
    for m in result["misses"][:15]:
        print("MISS", m)
    for f in result["false_alarm_examples"][:15]:
        print("FALSE", f)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
