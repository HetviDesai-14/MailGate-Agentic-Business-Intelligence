"""Command line for the ingestion agent (the review web UI, python -m mailgate.review, does the same).

After an approval loads new rows, the report agent generates a new Power BI project
(MAILGATE_REPORT_ON_LOAD, MAILGATE_REPORT_DESIGNER); its path is printed with the result.

    python -m mailgate.agent run [--limit N]          process the mailbox once (pauses each email for review)
    python -m mailgate.agent watch [--every 60] [--cycles N]   keep checking the mailbox (Ctrl+C stops)
    python -m mailgate.agent pending [--stage email|data]      list emails waiting for a human
    python -m mailgate.agent approve-email THREAD... --reviewer NAME [--ack-injection]
                                                      first approval: allow extraction of these emails
    python -m mailgate.agent reject-email THREAD... --reviewer NAME [--comment TEXT]
    python -m mailgate.agent show THREAD              full review payload as JSON
    python -m mailgate.agent approve THREAD --reviewer NAME [--batch ID ...] [--ack-injection]
    python -m mailgate.agent reject  THREAD --reviewer NAME --comment TEXT [--batch ID ...] [--ack-injection]
    python -m mailgate.agent dismiss THREAD --reviewer NAME   close a security-only review
    python -m mailgate.agent retry THREAD             continue a failed email from its last checkpoint
"""
from __future__ import annotations

import argparse
import json

from mailgate.ingest.mailbox import get_mailbox
from mailgate.settings import get_settings

from .factory import sql_agent


def _print(obj: object) -> None:
    print(json.dumps(obj, indent=1, default=str))


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m mailgate.agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--limit", type=int)
    w = sub.add_parser("watch")
    w.add_argument("--every", type=float, default=60, help="seconds between checks (default 60)")
    w.add_argument("--cycles", type=int, help="stop after this many checks (default: run until Ctrl+C)")
    sub.add_parser("pending").add_argument("--stage", choices=["email", "data"])
    for name in ("approve-email", "reject-email"):
        p = sub.add_parser(name)
        p.add_argument("thread", nargs="+")
        p.add_argument("--reviewer", required=True)
        if name == "approve-email":
            p.add_argument("--ack-injection", action="store_true")
        else:
            p.add_argument("--comment")
    for name in ("show", "retry"):
        sub.add_parser(name).add_argument("thread")
    for name in ("approve", "reject", "dismiss"):
        p = sub.add_parser(name)
        p.add_argument("thread")
        p.add_argument("--reviewer", required=True)
        if name != "dismiss":
            p.add_argument("--batch", action="append")
            p.add_argument("--ack-injection", action="store_true")
        if name == "reject":
            p.add_argument("--comment", required=True)
    args = ap.parse_args()

    settings = get_settings()
    agent = sql_agent(settings)
    if args.cmd == "run":
        for r in agent.run(get_mailbox(settings), args.limit):
            print(f"{r['external_id']:<40} {r['status'] or '-':<11} "
                  f"{'waiting for review' if r['waiting_for_review'] else ''} "
                  + "; ".join(f"{b['table']}: {b['VALID']} valid, {b['WARNING']} warn, {b['ERROR']} error"
                              for b in r["batches"]))
    elif args.cmd == "watch":
        if args.every <= 0:
            ap.error("--every must be positive")
        from .watch import StopFlag, watch

        stop = StopFlag()
        stop.install()
        watch(agent, get_mailbox(settings), every=args.every, cycles=args.cycles, should_stop=stop)
    elif args.cmd in ("approve-email", "reject-email"):
        for t in args.thread:
            try:
                r = (agent.approve_email(t, args.reviewer, args.ack_injection) if args.cmd == "approve-email"
                     else agent.reject_email(t, args.reviewer, args.comment))
                print(f"{t[:12]}  {r['stage'] or r['status']}  {(r['notes'] or [''])[-1]}")
            except ValueError as e:
                print(f"{t[:12]}  not changed: {e}")
    elif args.cmd == "pending":
        for p in agent.pending(args.stage):
            flag = "  [possible prompt injection]" if p["guard"].get("suspected") else ""
            if p.get("stage") == "email":
                print(f"{p['thread_id']}  [email review: {p['label']}]  {(p['subject'] or '')[:60]}{flag}")
                print(f"    from {p['sender']}  {len(p['attachments'])} attachment(s)  reason: {p['reason']}")
                continue
            print(f"{p['thread_id']}  [data review]  {p['subject'][:60]}{flag}")
            for b in p["batches"]:
                c = b["counts"]
                print(f"    {b['batch_id']}  {b['target_table']:<15} v{b['version']}  rows {c['rows']}: "
                      f"{c['VALID']} valid, {c['WARNING']} warning, {c['ERROR']} error  ({b['origin']})")
    elif args.cmd == "show":
        _print(agent.waiting(args.thread) or agent.summary(args.thread))
    elif args.cmd == "retry":
        _print(agent.retry(args.thread))
    elif args.cmd == "approve":
        _print(agent.approve_all(args.thread, args.reviewer, args.ack_injection, args.batch))
    elif args.cmd == "reject":
        _print(agent.reject_all(args.thread, args.reviewer, args.comment, args.ack_injection, args.batch))
    elif args.cmd == "dismiss":
        _print(agent.dismiss(args.thread, args.reviewer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
