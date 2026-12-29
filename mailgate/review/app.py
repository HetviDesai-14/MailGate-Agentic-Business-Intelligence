"""Review web UI: what a human sees and decides before anything reaches the target tables.

Every action is a resume of the agent's LangGraph thread (Agent.resume), exactly like the CLI, so
the same rules apply: a named reviewer, the current version, the exact content hash, permissions
and the audit log. The UI itself never writes to the database.

Security (it shows content from untrusted emails and changes business data):
- binds to 127.0.0.1 by default and only answers for allowed Host names (DNS-rebinding guard);
- every POST needs a CSRF token that matches a SameSite=Strict cookie;
- all email content is HTML-escaped by the templates; the pages run no JavaScript and the Content
  Security Policy forbids scripts, frames and outside resources;
- the reviewer's name is an attribution, not authentication: put SSO in front for shared use.
"""
from __future__ import annotations

import hmac
import re
import secrets
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from mailgate.agent.runner import Agent

HERE = Path(__file__).resolve().parent
THREAD = re.compile(r"[0-9a-f]{64}")
CSRF_COOKIE, REVIEWER_COOKIE = "mg_csrf", "mg_reviewer"
SHOW_VALID = 15  # clean rows shown per batch; rows with problems are always shown
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def create_app(agent: Agent, *, allowed_hosts: list[str] | None = None) -> FastAPI:
    app = FastAPI(title="MailGate review", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts or ["127.0.0.1", "localhost"])
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    lock = threading.Lock()  # one decision at a time: the checkpointer and the stores are shared
    s = agent.s

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # noqa: ANN001, ANN202
        response: Response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    def page(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        token = request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(32)
        resp = templates.TemplateResponse(request, name, {"csrf": token,
                                                          "reviewer": request.cookies.get(REVIEWER_COOKIE, ""), **ctx})
        resp.set_cookie(CSRF_COOKIE, token, httponly=True, samesite="strict")
        return resp

    def check(request: Request, csrf: str) -> str:
        cookie = request.cookies.get(CSRF_COOKIE, "")
        if not cookie or not hmac.compare_digest(cookie, csrf):
            raise HTTPException(403, "missing or wrong form token: reload the page")
        reviewer = request.cookies.get(REVIEWER_COOKIE, "").strip()
        if not reviewer:
            raise HTTPException(400, "enter your name first")
        return reviewer

    def thread_id(t: str) -> str:
        if not THREAD.fullmatch(t):
            raise HTTPException(404)
        return t

    def resume(t: str, reviewer: str, decisions: list[dict], ack: bool, **extra: Any) -> RedirectResponse:
        with lock:
            if agent.waiting(t) is None:
                raise HTTPException(409, "this email is no longer waiting for review")
            agent.resume(t, {"reviewer": reviewer, "acknowledge_injection": ack, "decisions": decisions, **extra})
        return RedirectResponse(f"/t/{t}", status_code=303)

    # ------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, done: int | None = None, skipped: int = 0) -> HTMLResponse:
        with lock:
            pending = agent.pending()
        emails = [p for p in pending if p.get("stage") == "email"]
        data = [p for p in pending if p.get("stage") != "email"]
        for p in data:
            p["errors"] = sum((b.get("counts") or {}).get("ERROR", 0) for b in p.get("batches", []))
        order = {"Relevant": 0, "Uncertain": 1}
        relevant = sorted((p for p in emails if p.get("label") != "Irrelevant"),
                          key=lambda p: (order.get(p.get("label"), 2), p.get("date") or ""))
        irrelevant = [p for p in emails if p.get("label") == "Irrelevant"]
        return page(request, "index.html", emails=relevant, irrelevant=irrelevant, pending=data, done=done,
                    skipped=skipped, latest=_latest_report(agent))

    @app.get("/t/{t}", response_class=HTMLResponse)
    def thread(request: Request, t: str) -> HTMLResponse:
        t = thread_id(t)
        with lock:
            payload = agent.waiting(t)
            summary = agent.summary(t)
            batches = [_view(s, b) for b in (payload or {}).get("batches", [])]
        if summary["status"] is None:
            raise HTTPException(404)
        return page(request, "thread.html", t=t, payload=payload, summary=summary, batches=batches,
                    notes=summary["notes"][-12:], latest=_latest_report(agent))

    # ------------------------------------------------------------ actions

    @app.post("/reviewer")
    def set_reviewer(request: Request, csrf: str = Form(...), name: str = Form(...),
                     back: str = Form("/")) -> RedirectResponse:
        cookie = request.cookies.get(CSRF_COOKIE, "")
        if not cookie or not hmac.compare_digest(cookie, csrf):
            raise HTTPException(403, "missing or wrong form token: reload the page")
        name = " ".join(name.split())[:100]
        if not name or name.lower() == "agent":
            raise HTTPException(400, "enter your own name")
        resp = RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/", status_code=303)
        resp.set_cookie(REVIEWER_COOKIE, name, httponly=True, samesite="strict")
        return resp

    @app.post("/t/{t}/decide")
    def decide(request: Request, t: str, csrf: str = Form(...), batch_id: str = Form(...), action: str = Form(...),
               version: int = Form(...), content_hash: str = Form(""), comment: str = Form(""),
               ack: bool = Form(False)) -> RedirectResponse:
        reviewer = check(request, csrf)
        if action not in ("approve", "reject"):
            raise HTTPException(400, "unknown action")
        return resume(thread_id(t), reviewer, [{"batch_id": batch_id, "action": action, "version": version,
                                                "content_hash": content_hash, "comment": comment or None}], ack)

    @app.post("/t/{t}/edit")
    def edit(request: Request, t: str, csrf: str = Form(...), batch_id: str = Form(...), version: int = Form(...),
             row: int = Form(...), column: str = Form(...), value: str = Form(""),
             suggestion_origin: str = Form(""), ack: bool = Form(False)) -> RedirectResponse:
        reviewer = check(request, csrf)
        e = {"row": row, "column": column, "value": value}
        if suggestion_origin in ("rules", "llm"):
            e["suggestion_origin"] = suggestion_origin
        return resume(thread_id(t), reviewer, [{"batch_id": batch_id, "action": "edit", "version": version,
                                                "edits": [e]}], ack)

    @app.post("/t/{t}/exclude")
    def exclude(request: Request, t: str, csrf: str = Form(...), batch_id: str = Form(...),
                version: int = Form(...), row: int = Form(...), mode: str = Form("exclude"),
                ack: bool = Form(False)) -> RedirectResponse:
        reviewer = check(request, csrf)
        key = "include" if mode == "include" else "exclude"
        return resume(thread_id(t), reviewer, [{"batch_id": batch_id, "action": "edit", "version": version,
                                                key: [row]}], ack)

    @app.post("/t/{t}/remap")
    async def remap(request: Request, t: str) -> RedirectResponse:
        form = await request.form()
        reviewer = check(request, str(form.get("csrf", "")))
        t = thread_id(t)
        batch_id, version = str(form.get("batch_id", "")), str(form.get("version", ""))
        if not version.isdigit():
            raise HTTPException(400, "missing version")
        with lock:
            payload = agent.waiting(t) or {}
        b = next((x for x in payload.get("batches", []) if x["batch_id"] == batch_id), None)
        if b is None:
            raise HTTPException(409, "batch is not waiting for review")
        target = s.targets[b["target_table"]]
        columns = []
        for col in target.data_columns:
            src = str(form.get(f"src__{col.name}", ""))
            if not src:
                continue
            how = str(form.get(f"how__{col.name}", "direct"))
            cm = {"source": src, "target": col.name, "origin": "human"}
            if how.startswith("lookup:"):
                table, _, match = how.removeprefix("lookup:").partition(".")
                cm.update(how="lookup", lookup_table=table, lookup_column=match)
            columns.append(cm)
        mapping = {"target_table": target.name, "columns": columns,
                   "unmapped_sources": [h for h in b["headers"] if h not in {c["source"] for c in columns}]}
        return resume(t, reviewer, [{"batch_id": batch_id, "action": "remap", "version": int(version),
                                     "mapping": mapping}], form.get("ack") == "true")

    def email_decision(t: str, reviewer: str, action: str, comment: str, ack: bool) -> bool:
        """Apply one Email Review decision; False if the email is no longer waiting there."""
        payload = agent.waiting(t)
        if payload is None or payload.get("stage") != "email":
            return False
        if action == "approve":
            agent.approve_email(t, reviewer, acknowledge_injection=ack)
        else:
            agent.reject_email(t, reviewer, comment or None)
        return True

    @app.post("/t/{t}/email")
    def email(request: Request, t: str, csrf: str = Form(...), action: str = Form(...), comment: str = Form(""),
              ack: bool = Form(False)) -> RedirectResponse:
        reviewer = check(request, csrf)
        if action not in ("approve", "reject"):
            raise HTTPException(400, "unknown action")
        t = thread_id(t)
        with lock:
            if not email_decision(t, reviewer, action, comment[:500], ack):
                raise HTTPException(409, "this email is no longer waiting at Email Review")
        return RedirectResponse(f"/t/{t}", status_code=303)

    @app.post("/emails/bulk")
    async def emails_bulk(request: Request) -> RedirectResponse:
        form = await request.form()
        reviewer = check(request, str(form.get("csrf", "")))
        action = str(form.get("action", ""))
        if action not in ("approve", "reject"):
            raise HTTPException(400, "unknown action")
        threads = [str(x) for x in form.getlist("thread")][:500]
        done = skipped = 0
        with lock:
            for t in threads:
                payload = agent.waiting(thread_id(t)) or {}
                # a possible injection is never approved in bulk: the reviewer must open it and confirm
                if action == "approve" and (payload.get("guard") or {}).get("suspected"):
                    skipped += 1
                elif email_decision(t, reviewer, action, "", False):
                    done += 1
                else:
                    skipped += 1
        return RedirectResponse(f"/?done={done}&skipped={skipped}", status_code=303)

    @app.post("/t/{t}/dismiss")
    def dismiss(request: Request, t: str, csrf: str = Form(...)) -> RedirectResponse:
        reviewer = check(request, csrf)
        return resume(thread_id(t), reviewer, [], True, dismiss=True)

    return app


def _latest_report(agent: Agent) -> dict | None:
    """The newest generated Power BI project, if the report agent is on."""
    rep = getattr(agent, "reporter", None)
    try:
        a = rep.s.artifacts.latest() if rep is not None else None
    except Exception:  # noqa: BLE001 - the review page must work even if this lookup fails
        return None
    return None if a is None else {"path": a.output_path, "verified": a.verified, "designer": a.designer}


def _view(s, b: dict) -> dict:  # noqa: ANN001
    """Everything the page needs for one batch: rows with their issues, the mapping, remap options."""
    target = s.targets[b["target_table"]]
    mapping = b.get("mapping") or {"columns": []}
    by_target = {c["target"]: c for c in mapping["columns"]}
    columns = [c.name for c in target.data_columns if c.name in by_target]
    staged = s.staging.read(target, b["batch_id"])
    rows = []
    for r in staged:
        issues: dict[str, list[dict]] = {}
        for i in r.errors:
            issues.setdefault(i.get("column") or "_row", []).append(i)
        rows.append({"n": r.row_num, "source_row": r.source_row, "status": r.status, "values": r.values,
                     "issues": issues})
    rows.sort(key=lambda r: ({"ERROR": 0, "WARNING": 1, "EXCLUDED": 2}.get(r["status"], 3), r["n"]))
    remap = []
    for col in target.data_columns:
        fk = target.fk_for(col.name)
        hows = ["direct"]
        if fk is not None:
            ref = s.targets.get(fk.ref_table)
            hows += [f"lookup:{fk.ref_table}.{c.name}" for c in (ref.data_columns if ref else []) if c.kind == "text"]
        cur = by_target.get(col.name)
        cur_how = "direct" if not cur or cur.get("how") != "lookup" else f"lookup:{cur['lookup_table']}.{cur['lookup_column']}"
        remap.append({"name": col.name, "required": col.required, "source": cur["source"] if cur else "",
                      "how": cur_how, "hows": hows, "uncertain": col.name in (b.get("uncertain_columns") or [])})
    loadable = sum(1 for r in staged if r.status in ("VALID", "WARNING"))
    clean = [r for r in rows if r["status"] == "VALID"]
    shown = [r for r in rows if r["status"] != "VALID"] + clean[:SHOW_VALID]
    return {**b, "columns": columns, "by_target": by_target, "rows": shown, "hidden": len(rows) - len(shown),
            "remap": remap, "loadable": loadable}
