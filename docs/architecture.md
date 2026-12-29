# MailGate architecture

MailGate has two LangGraph agents that share one SQLite checkpoint store, one tool registry with a permission file, and one audit log:

1. the **ingestion agent**: one graph thread per email, from the mailbox to the SQL Server tables, with two human approval steps (Email Review before extraction, Data Review before loading);
2. the **report agent**: one graph thread per dataset version, from the loaded tables to a new Power BI project (and the same design as a Streamlit dashboard).

The report agent starts automatically after a load that inserted new rows. A plain polling loop (`python -m mailgate.agent watch`) feeds new mail to the ingestion agent; it needs no extra infrastructure.

## Overview

```mermaid
flowchart LR
  subgraph IN[Ingestion agent: one thread per email]
    W[watch loop] --> MB[Mailbox<br/>Gmail label or authorized inbox,<br/>or local .eml]
    MB --> ING[ingest<br/>Message-ID / SHA-256 ledger]
    ING -- seen before --> FIN[finish]
    ING --> CL[classify<br/>guard on subject + body,<br/>Relevant / Irrelevant / Uncertain]
    CL --> ER{{email_review<br/>interrupt 1: a named person}}
    ER --> ED[email_decide]
    ED -- reject --> FIN
    ED -- approve --> AN[analyse<br/>extract tables, injection guard,<br/>classify + map columns]
    AN -- no table --> FT[free-text reader<br/>LLM copies, code checks verbatim]
    FT --> ST
    AN --> ST[stage<br/>staging rows, validate,<br/>suggestions, version 1]
    ST --> RV{{review<br/>interrupt 2: a named person}}
    RV --> DC[decide<br/>approve / reject / edit / remap]
    DC -- edit or remap: new version --> RV
    DC -- approved --> LD[load<br/>one transaction, re-check approval,<br/>re-validate, lineage + ledger]
    LD --> FIN
  end
  LD --> DB[(SQL Server dbo)]
  subgraph RP[Report agent: one thread per dataset version]
    PR[profile<br/>facts, dimensions, measures] --> DS[design<br/>rules or LLM picks candidates]
    DS --> CK[check spec] --> WR[write PBIP<br/>TMDL + DAX + PBIR] --> VF[verify<br/>schemas + references] --> RC[record]
  end
  LD -. after new rows .-> PR
  DB --> PR
  WR --> OUT[/.pbip for Power BI Desktop/]
  CK --> SL[Streamlit fallback<br/>same spec, same measures]
  UI[Review web UI<br/>127.0.0.1<br/>Email Review + Data Review] <--> RV
  UI <--> ER
```

## Where the LLM is used, and how it is limited

| Role | Decides | Can answer with | Checked by code |
|---|---|---|---|
| `email_classifier` | whether an email the rules could not sort carries data for the target tables | Relevant, Irrelevant or Uncertain, with a short reason | only sorts the Email Review list; a person approves every email; a failure gives Uncertain |
| `classifier` | which table a dataset belongs to | a real table name or "none" | the values must fit the table |
| `mapper` | which source column fills a target column the rules are unsure of | a real header name | the values must fit the column; the column is flagged for the reviewer |
| `extractor` | rows written as sentences | one form per row, one field per column | each value must appear as a whole value in the text, or it is dropped |
| `fixer` (off by default) | a correction for an issue | one of the candidate values | the row must pass validation with it; a reviewer must accept it |
| `report_designer` | which KPIs and charts to show, in which order | candidate ids only | the spec checker; DAX, titles and layout come from code |

Every role returns structured output validated by Pydantic. Nothing is repaired: an answer that does not fit is dropped and the rules or the reviewer carry on. No role has tools. Email content is passed only inside `<untrusted_data>` delimiters it cannot close. The report designer sees only schema metadata and counts, never row values or email text. Providers and models are set per role in `config/models.yaml` (Ollama by default; OpenAI or Anthropic are optional extras).

## Safety properties and where they are enforced

| Property | Enforced in |
|---|---|
| Nothing is extracted before a person picks the email | `email_review` node (`interrupt`) and `email_decide` (named reviewer; an email flagged by the guard needs an acknowledgement, and is never approved in bulk) |
| A human approves before production tables change | `review` node (`interrupt`), `decide` (named reviewer, current version, content hash), `mg.review_batch` CHECK constraint, `load/loader.py` (re-check inside the transaction) |
| Approve exactly what was shown | content hash of staged values + row statuses + mapping (`staging/mapping.py`), versions in `mg.review_version` |
| The same email or attachment is never processed twice | `mg.mail_message` / `mg.attachment` unique keys, `ingest/idempotency.py` |
| A batch is never loaded twice | `mg.load_ledger` unique (batch, approval version) |
| All or nothing | one transaction per batch in `SqlLoader.load` |
| Every loaded row is traceable | `_mg_batch_id`, `_mg_source_row`, `mg.lineage` (email, attachment hash, staging row, approval version, fixes, edits, transforms) |
| No invented values | validator (one reading or an issue), verbatim check for free text, closed candidate lists for suggestions, template-only DAX |
| Email text cannot steer the agent | `guard.py` (flags injection attempts, forces an acknowledged review), fenced prompts, no tools for models |
| The agent can only do what the permission file allows | `agent/tools.py` + `config/permissions.yaml`; every call (and every denial) audited in `mg.audit_log` |
| The review UI is not reachable from the network | 127.0.0.1 bind, Host allowlist, CSRF tokens, no JavaScript, CSP (`review/app.py`) |

## Data stores

| Store | Holds |
|---|---|
| `dbo.*` | the business tables (Region, Dealership, Customer, Vehicle, Sale, RegionalTarget) |
| `stg.<Table>_stg` | staged rows of each batch, all text, with row status and issues |
| `mg.*` | messages, attachments, review batches and versions, saved mappings, load ledger, lineage, audit log, LLM call log, metrics, report artifacts |
| `data/raw/` | raw emails and attachments by SHA-256 (git-ignored) |
| `data/state/checkpoints.sqlite` | LangGraph checkpoints of both agents, including emails waiting at either review (git-ignored) |
| `output/reports/<dataset version>-<designer>/` | generated Power BI projects and their `spec.json` (git-ignored) |

## Not built (see the README roadmap)

Publishing to the Power BI service, a separate SQL login for the loader, SSO for the review UI, automatic re-review when the database changed after approval, a live DAX check against a running Desktop, OCR for scanned PDFs, and a value-range plausibility check for columns the model mapped (today these are flagged for the reviewer, but nothing stops an approval that ignores the flag; see the evaluation report).
