"""Score free-text extraction on the labelled mailbox.

    python -m mailgate.bench.freetext_eval [--mailbox data/mailbox]

For every email whose body holds records in sentences (format body_prose) the extracted table goes
through the normal path (planner -> mapping -> validation) and the typed values are compared with
the ground truth. Irrelevant emails are run too: anything extracted from them is a false positive.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

from mailgate.extract.freetext import FreeTextExtractor, looks_like_records
from mailgate.ingest.mailbox import LocalMailbox
from mailgate.llm.factory import MemoryLlmLog, structured_llm
from mailgate.mapping.matcher import RulesLlmPlanner
from mailgate.preprocess.normalize import clean_table
from mailgate.schema import snapshot
from mailgate.staging.mapping import apply_mapping
from mailgate.validate.engine import validate_rows
from mailgate.validate.reference import MemoryReference

from .truth import load_labels

ROOT = Path(__file__).resolve().parents[2]


def _same(got: object, want: object) -> bool:
    if isinstance(got, Decimal) and isinstance(want, (int, float)):
        return got == Decimal(repr(want))
    if isinstance(got, date) and isinstance(want, str):
        return got.isoformat() == want
    return got == want


def evaluate(mailbox_dir: Path, extractor: FreeTextExtractor, planner: RulesLlmPlanner, targets: dict,
             reference: MemoryReference) -> dict:
    labels = load_labels(mailbox_dir)
    out = {"prose_emails": 0, "rows_expected": 0, "rows_extracted": 0, "rows_fully_correct": 0,
           "cells_expected": 0, "cells_correct": 0, "values_dropped_not_in_text": 0,
           "irrelevant_emails": 0, "irrelevant_reaching_model": 0, "irrelevant_extracted": 0, "details": []}
    t0 = time.perf_counter()
    for item in LocalMailbox(mailbox_dir).fetch():
        lab = labels[item.external_id]
        if lab["kind"] == "irrelevant":
            out["irrelevant_emails"] += 1
            out["irrelevant_reaching_model"] += looks_like_records(item.body_text)
            res = extractor.extract(item.body_text, thread_id=item.external_id)
            out["irrelevant_extracted"] += res.table is not None
            continue
        if lab.get("format") != "body_prose":
            continue
        out["prose_emails"] += 1
        truth = lab["datasets"][0]["truth"]
        out["rows_expected"] += len(truth)
        out["cells_expected"] += sum(len(t) for t in truth)
        res = extractor.extract(item.body_text, thread_id=item.external_id)
        out["values_dropped_not_in_text"] += len(res.dropped)
        detail = {"file": item.external_id, "reason": res.reason, "dropped": res.dropped}
        if res.table is None:
            out["details"].append(detail)
            continue
        clean = clean_table(res.table)
        plan = planner.plan(clean, sender=item.sender)
        detail["target_table"] = plan.target_table
        if plan.mapping is None:
            out["details"].append(detail)
            continue
        result = validate_rows(targets[plan.target_table], plan.mapping, reference, apply_mapping(clean, plan.mapping))
        out["rows_extracted"] += len(result.rows)
        for rr, want in zip(result.rows, truth):
            ok = [c for c in want if _same(rr.values.get(c), want[c])]
            out["cells_correct"] += len(ok)
            out["rows_fully_correct"] += len(ok) == len(want)
        detail["row_status"] = [rr.status for rr in result.rows]
        out["details"].append(detail)
    out["seconds"] = round(time.perf_counter() - t0, 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mailbox", type=Path, default=ROOT / "data" / "mailbox")
    args = ap.parse_args()
    targets = snapshot.load(ROOT / "tests" / "fixtures" / "dbo_schema.json")
    reference = MemoryReference.from_synthetic()
    log = MemoryLlmLog()
    extractor = FreeTextExtractor(targets, structured_llm("classifier", log), structured_llm("extractor", log))
    result = evaluate(args.mailbox, extractor, RulesLlmPlanner(targets, reference), targets, reference)
    if log.calls:
        lat = sorted(c.latency_ms for c in log.calls)
        result["llm"] = {"model": f"{log.calls[0].provider}:{log.calls[0].model}", "calls": len(log.calls),
                         "valid_answers": sum(c.parse_ok for c in log.calls), "median_latency_ms": lat[len(lat) // 2]}
    out = ROOT / "data" / "bench" / "freetext.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "details"}, indent=1))
    for d in result["details"]:
        print(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
