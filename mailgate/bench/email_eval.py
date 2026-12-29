"""Email classification benchmark: Relevant / Irrelevant / Uncertain against the synthetic labels.

    python -m mailgate.bench.email_eval --classifier rules    rules only (unclear emails stay Uncertain)
    python -m mailgate.bench.email_eval --classifier llm      rules first, the local model for the rest
    python -m mailgate.bench.email_eval --classifier model    the model for every email (measures the
                                                              model alone, as for unfamiliar email)

Ground truth: labels.json kind "data" -> Relevant, "irrelevant" -> Irrelevant. Forwarded copies are
left out (duplicate detection handles them before classification).

The most important number is relevant recall: a data email classified Irrelevant would be pushed to
the bottom of Email Review. Uncertain is not an error, it means a person looks closer.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from mailgate.bench.truth import load_labels
from mailgate.ingest.models import parse_eml
from mailgate.llm.factory import MemoryLlmLog, structured_llm
from mailgate.schema import snapshot
from mailgate.settings import ROOT, get_settings
from mailgate.triage import EmailClassifier

SNAPSHOT = ROOT / "tests" / "fixtures" / "dbo_schema.json"
TRUTH = {"data": "Relevant", "irrelevant": "Irrelevant"}


def evaluate(classifier: str, mailbox_dir: Path) -> dict:
    labels = load_labels(mailbox_dir)
    targets = snapshot.load(SNAPSHOT)
    log = MemoryLlmLog()
    llm = structured_llm("email_classifier", log, get_settings().models_file) if classifier != "rules" else None
    c = EmailClassifier(targets, llm, rules_first=classifier != "model")
    rows, t0 = [], time.perf_counter()
    for name, m in sorted(labels.items()):
        if m["kind"] not in TRUTH:
            continue
        item = parse_eml((mailbox_dir / name).read_bytes(), "local", name)
        t1 = time.perf_counter()
        r = c.classify(item)
        rows.append({"file": name, "truth": TRUTH[m["kind"]], "label": r["label"], "by": r["by"],
                     "reason": r["reason"], "seconds": round(time.perf_counter() - t1, 3)})
    total = time.perf_counter() - t0
    relevant = [r for r in rows if r["truth"] == "Relevant"]
    irrelevant = [r for r in rows if r["truth"] == "Irrelevant"]
    decided = [r for r in rows if r["label"] != "Uncertain"]
    said_irrelevant = [r for r in rows if r["label"] == "Irrelevant"]
    matrix: dict[str, dict[str, int]] = {}
    for r in rows:
        matrix.setdefault(r["truth"], {}).setdefault(r["label"], 0)
        matrix[r["truth"]][r["label"]] += 1
    calls = log.calls
    return {
        "classifier": classifier, "emails": len(rows), "relevant": len(relevant), "irrelevant": len(irrelevant),
        "matrix": matrix,
        "correct": sum(r["label"] == r["truth"] for r in rows),
        "uncertain": len(rows) - len(decided),
        "accuracy_all": round(sum(r["label"] == r["truth"] for r in rows) / len(rows), 3),
        "accuracy_decided": round(sum(r["label"] == r["truth"] for r in decided) / len(decided), 3) if decided else None,
        "relevant_marked_irrelevant": sum(r["label"] == "Irrelevant" for r in relevant),
        "relevant_recall": round(sum(r["label"] == "Relevant" for r in relevant) / len(relevant), 3),
        "irrelevant_precision": (round(sum(r["truth"] == "Irrelevant" for r in said_irrelevant) / len(said_irrelevant), 3)
                                 if said_irrelevant else None),
        "decided_by": {k: sum(r["by"] == k for r in rows) for k in sorted({r["by"] for r in rows})},
        "seconds": {"total": round(total, 1), "rules_median": _median([r["seconds"] for r in rows if r["by"] == "rules"])},
        "llm": {"calls": len(calls), "valid": sum(1 for x in calls if x.parse_ok),
                "median_latency_ms": sorted(x.latency_ms for x in calls)[len(calls) // 2] if calls else None},
        "not_right": [r for r in rows if r["label"] != r["truth"]][:30],
    }


def _median(xs: list[float]) -> float | None:
    return sorted(xs)[len(xs) // 2] if xs else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--classifier", choices=["rules", "llm", "model"], default="rules")
    ap.add_argument("--mailbox", type=Path, default=ROOT / "data" / "mailbox")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    res = evaluate(args.classifier, args.mailbox)
    out = args.out or ROOT / "data" / "bench" / f"email_{args.classifier}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "not_right"}, indent=1))
    for r in res["not_right"]:
        print(f"  {r['file']:<40} truth {r['truth']:<10} got {r['label']:<10} ({r['by']}) {r['reason']}")
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
