"""Helper steps for scripts/demo.ps1 (kept in a file: PowerShell 5.1 mangles quotes in inline `python -c` code).

    python scripts/demo_steps.py reset --database MailGateDemo
        empties MailGate's control tables (mg.*) and drops the staging tables (stg.*) in that database;
        refuses unless --database names the database the settings point at

    python scripts/demo_steps.py approve-all --reviewer "Your Name"
        Email Review: approves Relevant and Uncertain emails for processing and rejects Irrelevant ones.
        Data Review: approves every waiting batch exactly as shown, under that name. Emails flagged as
        possible prompt injection are rejected at either stage, and reviews with nothing staged are
        dismissed. Approved emails reach Data Review at once, so one run handles both stages.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import text

from mailgate.settings import get_settings

# children before parents (foreign keys between the control tables)
CONTROL_TABLES = ("report_artifact", "metrics", "llm_call_log", "audit_log", "lineage", "load_ledger", "column_mapping",
                  "review_version", "review_batch", "message_attachment", "attachment", "mail_message")


def reset(database: str) -> int:
    from mailgate.db.engine import make_engine

    s = get_settings()
    if s.sql_database != database:
        print(f"refusing: settings point at {s.sql_database!r}, not {database!r}", file=sys.stderr)
        return 2
    engine = make_engine(s)
    with engine.begin() as c:
        if c.execute(text("SELECT DB_NAME()")).scalar() != database:
            print("refusing: connected to a different database", file=sys.stderr)
            return 2
        if c.execute(text("SELECT SCHEMA_ID('mg')")).scalar() is not None:
            for t in CONTROL_TABLES:
                c.execute(text(f"IF OBJECT_ID('mg.{t}') IS NOT NULL DELETE FROM mg.[{t}]"))
        names = [r[0] for r in c.execute(text("SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('stg')"))]
        for name in names:
            c.execute(text(f"DROP TABLE stg.[{name.replace(']', ']]')}]"))
    print(f"cleared the control tables and {len(names)} staging tables in {database}")
    return 0


def approve_all(reviewer: str) -> int:
    from mailgate.agent.factory import sql_agent

    agent = sql_agent()
    decided = 0
    for p in agent.pending("email"):
        t = p["thread_id"]
        if p["guard"].get("suspected") or p["label"] == "Irrelevant":
            r = agent.reject_email(t, reviewer, "demo: possible prompt injection" if p["guard"].get("suspected")
                                   else "demo: classified irrelevant")
        else:
            r = agent.approve_email(t, reviewer)
        decided += 1
        print(t[:12], "email", p["label"], "->", r["stage"] or r["status"])
    pending = agent.pending("data")
    for p in pending:
        t = p["thread_id"]
        if not p["batches"]:
            r = agent.dismiss(t, reviewer)
        elif p["guard"].get("suspected"):
            r = agent.reject_all(t, reviewer, "demo: possible prompt injection, not loaded", acknowledge_injection=True)
        else:
            r = agent.approve_all(t, reviewer)
        print(t[:12], [(b["table"], b["status"], (b.get("load") or {}).get("inserted")) for b in r["batches"]])
    print(f"{decided} emails and {len(pending)} data reviews decided as {reviewer!r}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("reset").add_argument("--database", required=True)
    sub.add_parser("approve-all").add_argument("--reviewer", required=True)
    args = ap.parse_args()
    if args.cmd == "reset":
        return reset(args.database)
    if not args.reviewer.strip():
        print("a reviewer name is required", file=sys.stderr)
        return 2
    return approve_all(args.reviewer.strip())


if __name__ == "__main__":
    raise SystemExit(main())
