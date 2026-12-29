"""Generate a Power BI project from the current SQL Server tables (the agent also does this after each load).

    python -m mailgate.report generate [--designer llm|rules]   profile -> design -> check -> write -> verify
    python -m mailgate.report latest                            the most recently generated report

Open the printed .pbip in Power BI Desktop, sign in to SQL Server when asked, then click Refresh.
"""
from __future__ import annotations

import argparse
import json


def main() -> int:
    from mailgate.agent.audit import SqlAudit
    from mailgate.agent.runner import sqlite_checkpointer
    from mailgate.db.engine import make_engine
    from mailgate.schema.reflect import reflect_schema
    from mailgate.settings import get_settings
    from mailgate.validate.reference import SqlReference

    from .factory import sql_report_agent
    from .store import SqlArtifacts

    ap = argparse.ArgumentParser(prog="python -m mailgate.report")
    sub = ap.add_subparsers(dest="cmd", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--designer", choices=["llm", "rules"])
    sub.add_parser("latest")
    args = ap.parse_args()

    s = get_settings()
    engine = make_engine(s)
    if args.cmd == "latest":
        a = SqlArtifacts(engine).latest()
        print(json.dumps(None if a is None else {"output_path": a.output_path, "designer": a.designer,
                                                 "verified": a.verified, "dataset_version": a.dataset_version},
                         indent=1))
        return 0
    targets = reflect_schema(engine)
    agent = sql_report_agent(targets, SqlReference(engine, targets), SqlAudit(engine), sqlite_checkpointer(s.state_dir),
                             s, args.designer)
    out = agent.run()
    print(json.dumps(out, indent=1, default=str))
    return 0 if out.get("verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
