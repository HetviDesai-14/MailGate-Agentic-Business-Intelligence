"""Generate the Power BI proof-of-concept projects and verify them.

Usage:
    python -m poc.generate_poc --step A            # output/poc/A/MailGate_POC_A.pbip
    python -m poc.generate_poc --step B --server "localhost\\SQLEXPRESS"
    python -m poc.generate_poc --step all --check-determinism

Then open the .pbip in Power BI Desktop, enter SQL credentials when asked, and click Refresh.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
from pathlib import Path

from mailgate.powerbi.project import write_project
from mailgate.powerbi.verify import verify_project
from poc.automotive import step_a, step_b

ROOT = Path(__file__).resolve().parents[1]
STEPS = {"A": step_a, "B": step_b}


def tree_digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(folder).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def generate(step: str, server: str, database: str, out_root: Path) -> Path:
    model, report = STEPS[step](server, database)
    return write_project(model, report, out_root / step)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--step", choices=["A", "B", "all"], default="all")
    ap.add_argument("--server", default=os.environ.get("MAILGATE_SQL_SERVER", "localhost"))
    ap.add_argument("--database", default=os.environ.get("MAILGATE_SQL_DATABASE", "MailGate"))
    ap.add_argument("--out", type=Path, default=ROOT / "output" / "poc")
    ap.add_argument("--check-determinism", action="store_true", help="generate twice and compare bytes")
    args = ap.parse_args()

    failed = False
    for step in (["A", "B"] if args.step == "all" else [args.step]):
        pbip = generate(step, args.server, args.database, args.out)
        res = verify_project(pbip)
        status = "OK" if res.ok else "FAILED"
        print(f"[{step}] {pbip}  verify: {status} ({res.files_checked} files, {len(res.errors)} errors)")
        for e in res.errors:
            print("     ", e)
        failed |= not res.ok
        if args.check_determinism:
            with tempfile.TemporaryDirectory() as tmp:
                again = generate(step, args.server, args.database, Path(tmp))
                same = tree_digest(pbip.parent) == tree_digest(again.parent)
                print(f"[{step}] deterministic: {'yes' if same else 'NO'}")
                failed |= not same
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
