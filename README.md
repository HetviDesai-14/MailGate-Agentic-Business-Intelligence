# MailGate

**A self-hosted agent that turns business reports arriving by email into validated SQL Server data and automatically generated Power BI reports, with a human approval step before anything changes production tables.**

MailGate shows how agentic AI, deterministic data engineering and business intelligence can work together to reduce manual, email-based reporting effort. It runs on your own machine: orchestration in Python and LangGraph, reasoning by a local LLM through Ollama, and no mandatory paid AI API.

> **Status: MVP complete (planned days 1–20). Synthetic data only; not production-hardened.**
> A **watch loop** checks the mailbox every minute. Each new email is sorted as Relevant, Irrelevant or Uncertain (rules first, the local LLM for unclear ones) and **waits in Email Review**: nothing is extracted until a person approves it.
> An approved email goes through extraction, the injection guard, table and column matching (rules first, a local LLM for the gaps), staging and validation, then **waits for a named reviewer** in a local web UI. Only approved rows are loaded into SQL Server, in one transaction, with row-level lineage.
> After each load, a **report agent** profiles the tables, chooses KPIs and charts, and writes a **new Power BI project** (TMDL + DAX + PBIR) that passes offline verification; the same report also runs in a **Streamlit** fallback.
> The Power BI proof of concept was opened and refreshed in Power BI Desktop; projects written by the report agent use the same formats and visual types, and pass the same offline checks, but have not been opened in Desktop yet.
> See [What works today](#what-works-today), the [evaluation report](docs/evaluation_report.md) and the [Roadmap](#roadmap).

---

## The problem

Many teams still receive operational data such as sales exports, dealer reports and regional targets as email attachments in mixed formats (Excel, CSV, PDF, JSON, XML, plain text). Someone re-keys or copy-pastes the data into a database, checks it by eye, and then builds or updates dashboards by hand. This is slow, error-prone and hard to audit.

## The approach

MailGate splits the work into three parts:

| Part | Responsibility | Why |
|---|---|---|
| **Deterministic Python** | Parsing, type casting, schema and foreign-key validation, deduplication, transactional loading, lineage, Power BI file generation | Repeatable, testable and auditable |
| **Local LLM (narrow, structured output only)** | Classifying which table a dataset belongs to, mapping unfamiliar column names, choosing KPIs and visuals | Judgement calls that rules can't make well |
| **Human reviewer** | Approving every batch before it reaches production tables; accepting any uncertain correction | Accountability; the LLM never invents business values |

## Architecture

```mermaid
flowchart LR
  W[Watch loop<br/>every 60 s] --> MB[Mailbox<br/>Gmail or local .eml]
  MB --> IDEM{Seen before?<br/>message-id / SHA-256}
  IDEM -- new --> EC[Classify email<br/>rules, then LLM<br/>metadata + preview only]
  EC --> ER{{Email Review<br/>approval 1}}
  ER -- approve --> EX[Extract<br/>xlsx csv pdf json xml body]
  ER -- reject --> IRR[/Irrelevant, nothing extracted/]
  EX --> GUARD[Prompt-injection guard]
  GUARD --> CL[Classify dataset<br/>rules, then LLM]
  CL --> MAP[Map columns<br/>saved/fuzzy, then LLM]
  MAP --> STG[(Staging tables)]
  STG --> VAL[Validate<br/>types, constraints, FKs, duplicates]
  VAL --> HR{{Data Review<br/>approval 2, versioned}}
  HR -- approve --> LOAD[Transactional load<br/>+ lineage]
  LOAD --> DB[(SQL Server)]
  DB --> PROF[Profile tables<br/>deterministic]
  PROF --> DIA[Report designer<br/>rules, or LLM choosing from candidates]
  DIA --> CHK[Spec check + layout]
  CHK --> PBIP[Power BI project writer<br/>TMDL + DAX + PBIR]
  PBIP --> VER[Offline verification]
  VER --> OUT[/.pbip opens in<br/>Power BI Desktop/]
  CHK --> ST[Streamlit fallback]

  classDef done fill:#d4edda,stroke:#28a745,color:#000;
  class W,EC,ER,IRR,MB,IDEM,EX,GUARD,CL,MAP,STG,VAL,HR,LOAD,DB,PROF,DIA,CHK,PBIP,VER,OUT,ST done;
```

<sub>Everything shown is implemented. More detail, including where the LLM is used and how each safety rule is enforced: [docs/architecture.md](docs/architecture.md).</sub>

### Design principles

- **Human in the loop by construction.** The approval gate is enforced in the LangGraph workflow (`interrupt`, a named reviewer, the current version and its content hash) and in the database (an approved batch must record its approver, version and hash). The loader re-checks status, reviewer, version and content hash inside the load transaction.
- **Untrusted input stays data.** Email and attachment text never enters system prompts. LLM nodes have no tools and return structured output limited to known table and column names.
- **No invented values.** Missing required values stay as validation errors. Automatic fixes are allowed only when code can verify them: a reformat of the same value, or a single exact match in a reference table. Values read from free text must appear verbatim in the email. Other corrections are only suggestions, which a reviewer must accept.
- **Idempotent and traceable.** Attachment hashing, a load ledger, all-or-nothing transactions, and row-level lineage from every loaded row back to its email.
- **Model-independent.** All LLM access goes through one factory configured in YAML. Swapping Ollama for an enterprise-approved cloud model is a config change, not a code change.

## What works today

### ✅ Automatic Power BI project generation (PoC, Desktop-verified)

`mailgate/powerbi/` writes a complete **Power BI Project (`.pbip`)** from a Python description of a model and report:

- **Semantic model in TMDL**: tables with Import-mode Power Query partitions (`Sql.Database` with server and database parameters), a calculated Date table, star-schema relationships, hidden keys, format strings and display folders.
- **DAX measures**: totals, counts, averages, ratios, prior-year and YoY %, and target attainment.
- **Report in PBIR**: pages, cards, line, column, bar and donut charts, tables, slicers, sorting, titles and a custom theme.
- **Deterministic output**: stable IDs derived from the spec, so the same input produces byte-identical files and clean git diffs.
- **Offline verification** (`mailgate/powerbi/verify.py`), run before anyone opens the file:
  - every JSON file is validated against Microsoft's published Fabric/Power BI JSON schemas (vendored in `vendor/fabric-schemas/`)
  - TMDL lint (tab indentation, relationships pointing at real columns)
  - every visual field and sort field exists in the model, with the right kind (column or measure)
  - DAX references resolve and parentheses balance

**Proof of concept (2026-12-24).** Two generated projects were opened in **Power BI Desktop 2.161.851.0** against SQL Server 2022 Express with synthetic automotive data:

| Project | Contents | Result |
|---|---|---|
| A | 1 table, 1 measure, 1 page (card + column chart) | Opened with no errors, refreshed, all visuals rendered |
| B | 7 tables, 7 relationships, 9 DAX measures (incl. YoY % and attainment %), 3 pages, 18 visuals, slicer, theme | Opened with no errors, refreshed, all visuals rendered; slicer, theme and time-intelligence measures worked |

The full checklist, the confirmed format assumptions and the follow-ups are in [docs/poc_findings.md](docs/poc_findings.md).

> The PoC report layouts are hand-specified in `poc/automotive.py`. **Automatic KPI and visual selection** (the Dashboard Intelligence Agent) is planned; it will produce the same `Report` objects that the generator already turns into files.

### ✅ Synthetic automotive dataset

- `sql/001_automotive_schema.sql`: Region, Dealership, Customer, Vehicle, Sale and RegionalTarget, with primary, foreign, unique and check constraints, plus lineage columns.
- `scripts/seed_automotive.py`: fixed-seed generator (Faker) that creates the database and loads 5 regions, 25 dealerships, 2,000 customers, 400 vehicles, 12,000 sales (2023–2025) and 180 monthly regional targets. All names and models are fictional.
- **Synthetic mailbox** (`mailgate/synthetic/`): 150 deterministic `.eml` messages containing new automotive data as xlsx, csv, json, xml, pdf and email-body tables.
  - planted noise: renamed headers, mixed date formats, extra sheets and so on
  - 103 planted validation errors
  - 10 prompt-injection attempts
  - irrelevant mails and forwarded duplicates
  - ground truth for every message in `labels.json`, used by the tests and later by the benchmarks

### ✅ Ingestion foundations

- **Control schema** (Alembic, `migrations/`): message and attachment ledgers with SHA-256 unique keys, review batches and versions (the database refuses an approved batch without an approver, version and content hash), mappings, load ledger, lineage, audit log and metrics.
- **Mailbox adapters** (`mailgate/ingest/`): a local `.eml` folder and Gmail (label-based; the Gmail adapter is written but not yet run against a real account). Ingestion is idempotent: each message and attachment is recorded once, and forwarded copies are flagged as duplicates.
- **Extraction** (`mailgate/extract/`): CSV, XLSX (title-row detection, every sheet), JSON, XML (`defusedxml`), PDF tables across pages, and pipe, TSV and HTML tables in the body. Broken files are skipped and recorded, never fatal.
- **Preprocessing** (`mailgate/preprocess/`): strict date, number and integer parsers that report *ambiguous* or *invalid* instead of guessing, and normalisation that records every transform and keeps source row numbers.
- **Prompt-injection guard** (`mailgate/guard.py`): Unicode sanitisation, hidden-HTML separation, and pattern detection over the body, hidden HTML and every table cell. Any finding forces human review.
- **Schema reflection and staging** (`mailgate/schema/`, `mailgate/staging/`):
  - reads the target tables' types, keys, foreign keys, unique indexes and check constraints from SQL Server and derives the foreign-key load order
  - creates `stg.<Table>_stg` staging tables from that reflection
  - writes, reads and replaces batches
  - computes the content hash used for versioned approval

On the synthetic mailbox, extraction produced exactly the labelled table for 121 of 121 structured data messages. The guard flagged all 11 affected messages with no false positives, but its patterns were tuned on that same data, so this is not a real-world accuracy figure.

### ✅ Validation engine

`mailgate/validate/` checks every staged value against the reflected schema: types, required values, lengths, ranges, decimal precision, check constraints, foreign keys, duplicates inside the batch and conflicts with existing rows.
- A lookup such as a dealership name or a VIN is resolved to its key only when there is exactly one match.
- The only automatic fixes are ones code can verify (letter case of an allowed value, a single exact lookup match), and each is recorded. Anything else becomes an error or warning for the reviewer, with a suggestion where one exists.
- On the synthetic mailbox, with the correct column mapping, it found **103 of 103** planted errors with no false alarms and rejected none of the 1,990 clean rows.

### ✅ Email classification, Email Review and the watch loop

Two human approvals: **Email Review** decides which emails may be processed at all; **Data Review** (below) decides which rows are loaded.
- **Classification** (`mailgate/triage.py`) uses only the sender, subject, date, the first 600 characters of the body and the attachment names, types and sizes. Attachments are not opened before approval.
  - Rules first: a data attachment or rows of values in the body, together with a word from a target table name (sale, vehicle, region …), is **Relevant**; no attachment, no rows of values and no business words is **Irrelevant**.
  - Anything else goes to the local model (role `email_classifier` in `config/models.yaml`), which answers Relevant, Irrelevant or Uncertain with a short reason. The email text is passed as fenced, untrusted data.
  - If the model fails or gives an invalid answer, the email is **Uncertain**. The label only sorts the list; it never approves anything.
- **Email Review** in the review site: Relevant and Uncertain emails first and pre-selected, Irrelevant ones in their own collapsed group so they can still be processed. Approve or reject one email or many at once. An email flagged by the injection guard is never approved in bulk; it must be opened and the warning acknowledged.
- **Watch loop**: `python -m mailgate.agent watch --every 60` checks the mailbox every 60 seconds, skips emails it has already seen, prints one line per cycle, carries on after a failed cycle (waiting longer, up to 5 times the interval), and stops cleanly on Ctrl+C after the current email. Emails waiting for review do not block it.
- **Gmail**: by default MailGate reads only emails carrying the `MailGate/Inbox` label (a Gmail filter decides which). `MAILGATE_GMAIL_SOURCE=inbox` reads every inbox email instead, for a dedicated reporting mailbox only, and is refused unless `MAILGATE_GMAIL_INBOX_AUTHORIZED=true`.
- Turned off with `MAILGATE_EMAIL_REVIEW=false` (emails then go straight to extraction, as before). `MAILGATE_EMAIL_CLASSIFIER=rules` uses the rules without the model.
- Beginner guide: [docs/EMAIL_CLASSIFICATION_AND_APPROVAL.md](docs/EMAIL_CLASSIFICATION_AND_APPROVAL.md).

### ✅ LangGraph agent with human approval

`mailgate/agent/` runs one graph thread per email: ingest → classify → **pause for Email Review** → analyse (extract, guard, plan) → stage and validate → **pause for Data Review** → decide → finish.
- **Persistent state:** checkpoints in SQLite, so a paused review survives a restart.
- **Approval rules:** a named reviewer (never the agent), the current version and the exact content hash the reviewer saw. Messages flagged by the injection guard need an explicit acknowledgement.
- **Tool permissions and audit:** every tool call goes through a registry that enforces `config/permissions.yaml` and writes an audit entry, including denied calls.
- **Errors:** transient database errors are retried at most 3 times with backoff; a message that still fails is marked FAILED and can be retried without repeating finished steps.
- **Learning from review:** a mapping confirmed by a reviewer is saved per sender and header set and reused.
- Command line: `python -m mailgate.agent run | watch | pending | show | approve-email | reject-email | approve | reject | dismiss | retry`.

### ✅ Local LLM for classification and column mapping

- **Model-independent** (`mailgate/llm/`, `config/models.yaml`): each role names a provider and model. The default is a local model through Ollama; OpenAI or Anthropic are optional extras. Switching is a config change.
- **Narrow and checked:** structured output only, validated by Pydantic; invalid output is dropped, never repaired; no tools; email content only inside delimiters it cannot close; every call logged with latency, tokens and validity.
- **Rules first** (`mailgate/mapping/matcher.py`): header similarity plus evidence from the values (allowed values, keys and names that exist in referenced tables, codes, types). The model is asked only when the rules are unsure, may only answer with real table, column and header names, and its answer is used only if the data fits the column. Model-filled columns are flagged for the reviewer.

Measured on the synthetic mailbox (123 extracted tables):

| Planner | Table classification | Column precision | Column recall | Tables fully right |
|---|---|---|---|---|
| Exact column names (baseline) | 0.154 | 1.000 | – | 17/17 |
| Rules only | 0.992 | 0.994 | 0.949 | 87/120 |
| Rules + `qwen3.5:4b` via Ollama (local, 4 GB GPU) | 1.000 | 0.994 | 0.984 | 111/121 |

The model was asked 65 times (all answers valid, median 5.7 s each). These numbers come from the project's own synthetic data, which the rules were developed against, so they show the pieces work together rather than real-world accuracy. Details and remaining misses are in [docs/progress.md](docs/progress.md).

### ✅ Free-text extraction and correction suggestions

- **Free text** (`mailgate/extract/freetext.py`): rows written as sentences in an email body or PDF. A cheap deterministic check comes first, so ordinary emails never reach the model. The local model picks the table (or "none") and copies values into a per-column form. Code keeps a value only if it appears in the source as a **whole value** (so "0" inside "2026" does not count), and keeps the source's own spelling. A value that is not found is dropped and becomes a missing-value error, so the model can never add data. The result then goes through the same matching, staging, validation and review as any spreadsheet.
- **Suggestions** (`mailgate/validate/suggest.py`): built only from closed candidate lists (allowed values, the closest names in a referenced table, the two readings of an ambiguous date). A suggestion is offered only if rules pick it (the one candidate that passes, the column's date convention, or a close spelling) and the row passes validation with it. Suggestions are never applied automatically: accepting one is a recorded reviewer edit. An optional LLM fixer exists, but is **off by default** because it chose wrong too often (see below).

Measured on the synthetic mailbox (`qwen3.5:4b`, local):

| Measure | Result |
|---|---|
| Free-text rows extracted (4 prose emails) | 13 of 13 rows, 104 of 104 values correct, 0 dropped |
| Irrelevant emails that reached the model | 0 of 15 (the deterministic check stopped them) |
| Model calls | 8, all valid, median 38 s each (4 GB GPU) |
| Suggestions, rules only (103 planted errors) | 5 offered, 5 correct, 0 wrong |
| Suggestions, LLM fixer (earlier run, before the current rules) | 15 offered, 9 correct, 6 wrong, so it is off by default |

The four prose emails come from one template, so this shows the checks work, not that free-text reading is accurate on real emails. Most planted errors (missing values, unknown dealers, duplicates) have no checkable correction, so no suggestion is offered for them and the reviewer decides.

### ✅ Review web UI

`python -m mailgate.review` starts a local web UI (FastAPI + Jinja2) at `http://127.0.0.1:8000/`:
- two sections: **Email Review** (emails waiting for the first approval, with classification and reason, approve or reject one or many) and **Data Review** (staged batches waiting for the second approval)
- a page per email with the mapping (uncertain columns flagged), every row with a problem, the issues per cell, suggestion and candidate buttons, cell edits, exclude/include, remapping, approve and reject
- every action calls the same agent actions as the CLI, so the same rules apply: a named reviewer, the current version, the exact content hash, permissions and audit. An edit or remap creates a new version; a form shown for an older version cannot approve it.
- **Security:** binds to 127.0.0.1 and accepts only local Host names, CSRF token on every form, SameSite cookies, all email content escaped, no JavaScript, and a Content Security Policy that forbids scripts, frames and outside resources. The reviewer name is an attribution, not authentication; a shared deployment needs SSO in front.
- The plan named HTMX; plain server-rendered forms were used instead, so the page needs no JavaScript or CDN.

### ✅ Transactional loader with lineage

`mailgate/load/loader.py` is the only code that writes the production tables:
- one transaction per batch, with the batch row locked; parents are loaded before children
- re-checks the approval (status, reviewer, version, and that the staged content still hashes to the approved hash) and **re-validates against the current database**. A row that became invalid since approval stops the load and marks the batch FAILED with the reason.
- skips error rows and rows the reviewer excluded; rows already in the database count as unchanged; empty values are left out so database defaults apply
- writes `_mg_batch_id` and `_mg_source_row` on every row, a `mg.lineage` entry per row (email, attachment hash, staging row, approval version, fixes, reviewer edits, transforms) and a `mg.load_ledger` entry per batch and version. A replay returns "already loaded" and changes nothing.
- Tested on SQL Server: approved batches loaded into `dbo`, row counts equal lineage and ledger counts, the replay changes nothing, and the test removes everything it added. In memory, every one of the 14,558 loaded values from the whole synthetic mailbox equals the ground truth.

### ✅ Report generation agent (Dashboard Intelligence)

`mailgate/report/` runs after every load that inserted new rows (or on demand with `python -m mailgate.report generate`). It is a LangGraph graph, **profile → design → check → write → verify → record**:
- **Profile (deterministic):** reads the loaded tables and gives each column a role (key, foreign key, date, measure, attribute, dimension, label, identifier); finds fact tables and target tables (names or columns saying target, budget, plan, goal or quota). Nothing names the automotive tables, so a different schema works too.
- **Candidates (deterministic):** every measure and chart that fits the data: counts, totals, averages, previous year and YoY %, rates, attainment against targets, a monthly trend, top-N bars, columns, donuts, tables, and one slicer.
- **Design:** the rules designer picks a complete report on its own. The LLM designer may only choose candidate IDs from table names, column roles and counts (never row values or email text); an unusable answer falls back to the rules.
- **Check and layout (deterministic):** every measure and visual must resolve to real fields of the right kind; too many categories, a trend without the date axis, or missing KPIs are dropped or refused. Positions on a 1280 × 720 page are computed by code.
- **Write and verify:** the same writers as the Desktop-verified PoC produce the semantic model (tables, relationships from foreign keys, a Date table, DAX from a template catalog) and the report pages, then the offline checks run (Microsoft's JSON schemas, TMDL structure, field and DAX references).
- **Record:** one report per dataset version (a hash of every row) and designer, in `mg.report_artifact`; re-running on unchanged data does nothing. The review UI shows the latest report's path.
- The LLM never writes DAX or positions; it picks templates and visuals, and code writes the rest.

Measured by `python -m mailgate.bench.report_eval` on three schemas (automotive, automotive without targets, a small retail schema):

| Designer | Projects verified | Unresolved references | Headline KPIs found | Time per report |
|---|---|---|---|---|
| Rules | 3/3 | 0 | 5/5, 5/5, 5/5 | 0.7–1.7 s |
| `qwen3.5:4b` choosing from candidates | 3/3 | 0 | 4/5, 4/5, 5/5 | 13–19 s |

The KPI reference lists were written by the project, not an industry standard.

### ✅ Streamlit fallback

`python -m streamlit run mailgate\dashboards\app.py` shows the newest report spec in the browser, for when Power BI Desktop or a Power BI license is not available: one tab per page, the slicer, KPI cards and charts. Values come from the same measure catalog as the DAX; filters follow foreign keys like Power BI relationships. Streamlit listens on 127.0.0.1 only, with usage statistics off (`.streamlit/config.toml`).

### ✅ Benchmarks and evaluation report

`docs/evaluation_report.md` is written by `python -m mailgate.bench.report_md` from the benchmark results; nothing in it is typed by hand. The end-to-end benchmark runs all 150 synthetic emails through the real agent with an eval-only reviewer that approves everything as shown (the worst case for data quality). See [End-to-end results](#end-to-end-results).

### ✅ Reproducible demo

`.\scripts\demo.ps1` runs the whole flow in its own database (`MailGateDemo`), so your own data is not touched: seed, migrate, ingest, stop for review (or approve under the name you give), then generate the report. Steps and cleanup: [docs/demo.md](docs/demo.md).

### ✅ Tests

240 automated tests:
- Power BI generation, verification and deliberate-breakage cases
- mailbox determinism and label consistency
- idempotent ingestion
- extraction against the labels
- strict parsers
- injection guard
- constraint parsing and load order
- live reflection and staging round-trips
- validation rules and the planted-error benchmark
- the agent graph: review pause and resume, approval rules, restarts, bounded retries, permissions, saved mappings
- the LLM layer and matcher with a fake model (fencing, rejected answers, unreachable model)
- free-text extraction (verbatim and whole-value checks) and correction suggestions
- reviewer actions: edits, exclusions, accepted suggestions, remaps, stale-version refusal
- the loader: load once with lineage, replay, refusal of unapproved, changed or outdated batches, ground-truth equality
- the review web UI: security headers, Host check, CSRF, escaping, and fix → approve → load through the UI
- the report agent: profile roles, dataset version, rules and LLM designers (limited to candidates, with fallback), DAX text and Python values, the spec check, layout without overlaps, verified and byte-identical projects, one report per dataset version, a report after an approved load, two other schemas
- the Streamlit fallback (values, filters through relationships, every page renders) and the evaluation report writer (claims only what was measured)
- the demo's bulk approval (possible injections rejected) and its database guard
- email classification (rules over the labelled mailbox, model verdicts, Uncertain on model failure), the Email Review gate (nothing extracted before approval, approve, reject, restart, injection acknowledgement, gate turned off), the watch loop (new and known mail, a failing cycle, clean stop), the Gmail label and inbox modes with a fake Gmail service, and the Email Review pages

The SQL Server tests and the live Ollama test skip automatically when those services are not reachable, and the SQL Server tests clean up after themselves. All 209 tests of the 20-day MVP passed in a clean copy (only the files git publishes, a new virtual environment, `pip install -e ".[dev,dashboard]"`) with SQL Server and Ollama running; all 240, including the email review tests, pass in the working copy.

## End-to-end results

All 150 synthetic emails through the real agent (`python -m mailgate.bench.e2e`), in memory, with an eval-only reviewer that approves every batch exactly as shown (the worst case for data quality). Full results and the other benchmarks: [docs/evaluation_report.md](docs/evaluation_report.md).

| | Rules only | Rules + local `qwen3.5:4b` |
|---|---|---|
| Table classification | 120/121 | 125/125 |
| Data emails treated as irrelevant | 4 | 0 |
| Column mapping exactly right | 87/121 | 110/121 |
| Reviews needing attention (intervention rate) | 61.5% | 60.3% |
| Rows loaded / held back as errors | 1,623 / 470 | 1,895 / 211 |
| Loaded values wrong | 0 of 11,619 | 76 of 13,852, all in batches flagged for the reviewer |
| Time per email, p50 / p95 | 0.13 s / 0.45 s | 0.29 s / 7.7 s |
| Report after the last load | verified | verified |

- The local model reads the prose emails and fills more columns, so fewer rows are held back. It also mapped a price column and a discount column crosswise in sales data. Those columns were flagged as uncertain on the review page, but an approval that ignores the flag still loads them. A value-range plausibility check is the planned safeguard.
- **Manual versus automated time is not measured yet.** It needs real stopwatch timings in `docs/manual_baseline.csv`. No estimate is given.
- Synthetic data, and the rules were developed on it: these numbers show the pieces work together, not real-world accuracy.

## Quick start

Requirements: Windows, Python 3.12+, SQL Server 2022 (Express or Developer, free), ODBC Driver 18 for SQL Server, Power BI Desktop, and [Ollama](https://ollama.com) with the model named in `config/models.yaml` (`ollama pull qwen3.5:4b`). Without Ollama, set `MAILGATE_PLANNER=rules`.

```powershell
git clone <repo-url> MailGate
cd MailGate
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,dashboard]"

# 1. Create and seed the database (Windows authentication)
.\.venv\Scripts\python.exe scripts\seed_automotive.py --server "localhost\SQLEXPRESS"

# 2. Create the control (mg) and staging (stg) schemas
copy .env.example .env          # adjust MAILGATE_SQL_SERVER if needed
.\.venv\Scripts\alembic.exe upgrade head

# 3. Generate the synthetic mailbox (150 .eml files + labels.json)
.\.venv\Scripts\python.exe -m mailgate.synthetic.emails --out data\mailbox

# 4. Generate and verify the Power BI projects
.\.venv\Scripts\python.exe -m poc.generate_poc --step all --check-determinism --server "localhost\SQLEXPRESS"

# 5. Run the agent over the mailbox once (or keep watching it); new emails wait in Email Review
.\.venv\Scripts\python.exe -m mailgate.agent run
.\.venv\Scripts\python.exe -m mailgate.agent watch --every 60      # Ctrl+C to stop

# 6. Review in the browser (http://127.0.0.1:8000/): Email Review first, then Data Review ...
.\.venv\Scripts\python.exe -m mailgate.review
#    ... or from the command line
.\.venv\Scripts\python.exe -m mailgate.agent pending --stage email
.\.venv\Scripts\python.exe -m mailgate.agent approve-email <thread> --reviewer "your name"
.\.venv\Scripts\python.exe -m mailgate.agent pending --stage data
.\.venv\Scripts\python.exe -m mailgate.agent approve <thread> --reviewer "your name"

#    After an approval loads rows, a new Power BI project is written to output\reports\ ...
.\.venv\Scripts\python.exe -m mailgate.report latest
#    ... or generated on demand, and shown in the browser with Streamlit
.\.venv\Scripts\python.exe -m mailgate.report generate --designer rules
.\.venv\Scripts\python.exe -m streamlit run mailgate\dashboards\app.py

# 7. Benchmarks and the evaluation report
.\.venv\Scripts\python.exe -m mailgate.bench.validation_eval
.\.venv\Scripts\python.exe -m mailgate.bench.mapping_eval --planner llm
.\.venv\Scripts\python.exe -m mailgate.bench.freetext_eval
.\.venv\Scripts\python.exe -m mailgate.bench.fix_eval --fixer rules
.\.venv\Scripts\python.exe -m mailgate.bench.report_eval
.\.venv\Scripts\python.exe -m mailgate.bench.e2e --planner llm
.\.venv\Scripts\python.exe -m mailgate.bench.email_eval --classifier llm
.\.venv\Scripts\python.exe -m mailgate.bench.report_md      # writes docs\evaluation_report.md

# 8. Run the tests
.\.venv\Scripts\python.exe -m pytest
```

Or run everything in a separate demo database with one script: `.\scripts\demo.ps1` (see [docs/demo.md](docs/demo.md)).

Approving a batch **loads its rows into the `dbo` tables**. To experiment without changing your seeded data, point `MAILGATE_SQL_DATABASE` at a copy.

Then open a generated `MailGate_Report.pbip` (or the PoC, `output\poc\B\MailGate_POC_B.pbip`) in Power BI Desktop, sign in to SQL Server with Windows credentials when prompted, and click **Refresh**. The generated files contain no data and no credentials; Desktop loads the data from your SQL Server on refresh.

Re-download the vendored schemas (optional): `python scripts/fetch_pbir_schemas.py`.

## Repository layout

```
mailgate/
  settings.py          Configuration (MAILGATE_* env vars / .env)
  db/                  SQLAlchemy engine for SQL Server
  ingest/              .eml parsing, local and Gmail mailboxes, raw store, idempotent ledger
  extract/             CSV, XLSX, JSON, XML, PDF and email-body table extraction
  preprocess/          Strict parsers and table normalisation
  guard.py             Prompt-injection guard
  schema/              SQL Server schema reflection and FK load order
  staging/             Column mappings, staging tables, content hashing
  validate/            Validation engine and reference data
  mapping/             Table classification and column mapping (rules first, LLM for gaps)
  llm/                 Model factory, structured calls, call log
  extract/freetext.py  Free-text rows via the local LLM, kept only if verbatim in the source
  agent/               LangGraph graph, tools and permissions, audit, stores, runner, CLI
  load/                Transactional loader: approval re-check, ledger, lineage
  review/              Local review web UI (FastAPI + Jinja2, no JavaScript)
  report/              Report generation agent: profile, candidates, designers, check, layout, DAX, build, graph
  dashboards/          Streamlit fallback rendering the same report spec
  bench/               Ground-truth helpers, benchmarks, evaluation report writer
  synthetic/           Reference data and synthetic mailbox generator (+ ground truth)
  powerbi/             Power BI project generator and verifier
    model.py           Format-independent model/report description
    tmdl_writer.py     Semantic model -> TMDL
    pbir_writer.py     Report -> PBIR JSON
    project.py         Assembles the .pbip folder
    verify.py          Offline schema, reference and DAX checks
migrations/            Alembic migrations for the mg (control) and stg (staging) schemas
poc/                   Proof-of-concept specs (Step A and B) and CLI
sql/                   Target SQL Server schema
scripts/               Database seeding, schema vendoring, demo.ps1
config/                models.yaml (which model does which job), permissions.yaml (tool rules), theme.json
vendor/fabric-schemas/ Microsoft's published JSON schemas (unmodified)
tests/                 Automated tests
docs/                  Architecture, demo, evaluation report, PoC findings, progress log, plain-language guides
.streamlit/            Streamlit settings (local address only, no usage statistics)
```

## Roadmap

Planned 20-day MVP. All planned days are complete; [docs/progress.md](docs/progress.md) tracks actual progress by date.

| Days | Milestone | Status |
|---|---|---|
| 1–3 | Power BI generation PoC (TMDL + DAX + PBIR), verified in Desktop | ✅ Done |
| 4 | Control and staging schemas (Alembic); synthetic email scenarios (150 `.eml` files with planted noise and injection attempts) + ground-truth labels | ✅ Done |
| 5–6 | Mailbox adapters (local + Gmail), attachment hashing and idempotency, extraction, preprocessing, injection guard | ✅ Done (Gmail adapter not yet run against a real account) |
| 7 | Schema reflection, staging tables | ✅ Done |
| 8 | Validation engine | ✅ Done |
| 9 | LangGraph ingestion graph: checkpointing, human-approval `interrupt`, bounded retries, audit log, tool permissions | ✅ Done |
| 10 | Local LLM nodes on Ollama: classification and column mapping | ✅ Done |
| 11 | Local LLM nodes: free-text extraction, constrained correction suggestions | ✅ Done (LLM fixer off by default) |
| 12–13 | Review dashboard with versioned approvals; transactional loader with lineage. **Ingestion MVP** | ✅ Done |
| 14–16 | Report Generation Agent: dataset profiler, DAX template catalog, rule-based + LLM report designer, layout engine. **Full MVP: email → approved load → new `.pbip`** | ✅ Done (generated reports verified offline; not yet opened in Desktop) |
| 17 | Streamlit fallback renderer from the same report spec | ✅ Done (optional live DAX check against Desktop not built) |
| 18 | Benchmarking: classification / mapping / validation accuracy, human intervention rate, end-to-end latency | ✅ Done (manual-time baseline not measured yet) |
| 19–20 | Evaluation report, architecture, demo workflow, clean-copy reproduction | ✅ Done |
| After MVP | Email classification (rules, then local LLM), Email Review before extraction, watch loop, Gmail inbox mode for a dedicated mailbox | ✅ Done (Gmail still not run against a real account) |

**Next (optional):** a first run against a real Gmail account, opening the generated reports in Power BI Desktop and recording screenshots, a manual stopwatch baseline (`docs/manual_baseline.csv`), held-out emails from real senders, a value-range plausibility check for model-filled columns, a live DAX check against Desktop, publishing to the Power BI service (needs a license), OCR for scanned PDFs, SSO for the review UI, a separate SQL login for the loader, automatic re-review when the database changed after approval, an optional cloud LLM designer (OpenAI or Claude) behind the same model-independent interface.

All measurements are on synthetic data; see [docs/evaluation_report.md](docs/evaluation_report.md) and [docs/progress.md](docs/progress.md).

## Tech stack

**Implemented:** Python · LangGraph (SQLite checkpoints) · Ollama (local LLM) · LangChain model interface · SQL Server 2022 · SQLAlchemy / Alembic · pyodbc · Pydantic / pydantic-settings · PyYAML · openpyxl · pdfplumber · defusedxml · Faker · reportlab (synthetic PDFs) · jsonschema / referencing · pytest · FastAPI / Jinja2 / Uvicorn (review UI) · Streamlit (fallback dashboards, optional extra) · Power BI Desktop (PBIP, TMDL, PBIR, DAX) · Gmail API client (optional extra, not yet run live)

The plan named Plotly for the fallback; Streamlit's built-in Vega-Lite charts were enough, so Plotly is not used.

## License

MIT (see [LICENSE](LICENSE)). The files in `vendor/fabric-schemas/` are Microsoft's published schemas and remain under their original terms (see [vendor/fabric-schemas/README.md](vendor/fabric-schemas/README.md)).

The datasets are entirely synthetic. Any resemblance of generated names to real people, companies or vehicles is coincidental.
