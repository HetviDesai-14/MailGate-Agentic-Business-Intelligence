"""Start the review UI against SQL Server and the agent's checkpoints.

    python -m mailgate.review [--host 127.0.0.1] [--port 8000]

Binding to anything other than 127.0.0.1 exposes business data and approval buttons to the network:
only do that behind a reverse proxy with real authentication.
"""
from __future__ import annotations

import argparse


def main() -> int:
    import uvicorn

    from mailgate.agent.factory import sql_agent
    from mailgate.settings import get_settings

    from .app import create_app

    ap = argparse.ArgumentParser(prog="python -m mailgate.review")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    settings = get_settings()
    agent = sql_agent(settings)
    hosts = ["127.0.0.1", "localhost"] + ([args.host] if args.host not in ("127.0.0.1", "localhost") else [])
    print(f"MailGate review: http://{args.host}:{args.port}/")
    uvicorn.run(create_app(agent, allowed_hosts=hosts), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
