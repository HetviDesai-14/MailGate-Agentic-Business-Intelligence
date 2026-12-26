# MailGate

**A self-hosted agent that turns business reports arriving by email into validated SQL Server data and automatically generated Power BI reports, with a human approval step before anything changes production tables.**

MailGate shows how agentic AI, deterministic data engineering and business intelligence can work together to reduce manual, email-based reporting effort. It runs on your own machine: orchestration in Python and LangGraph, reasoning by a local LLM through Ollama, and no mandatory paid AI API.

> **Status: early development. Planned days 1–7 of a 20-day MVP are complete.**
> The Power BI generation proof of concept works and has been verified in Power BI Desktop.
> The ingestion foundations are implemented and tested: mailbox, idempotency, extraction, injection guard, schema reflection and staging.
> The validation engine, the LangGraph agent, the LLM nodes, the review UI and the loader are **planned and not implemented yet**.
> See [What works today](#what-works-today) and the [Roadmap](#roadmap).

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
  MB[Mailbox<br/>Gmail or local .eml] --> IDEM{Seen before?<br/>message-id / SHA-256}
  IDEM -- new --> EX[Extract<br/>xlsx csv pdf json xml body]
  EX --> GUARD[Prompt-injection guard]
  GUARD --> CL[Classify dataset<br/>rules, then LLM]
  CL --> MAP[Map columns<br/>saved/fuzzy, then LLM]
  MAP --> STG[(Staging tables)]
  STG --> VAL[Validate<br/>types, constraints, FKs, duplicates]
  VAL --> HR{{Human review<br/>versioned approval}}
  HR -- approve --> LOAD[Transactional load<br/>+ lineage]
  LOAD --> DB[(SQL Server)]
  DB --> DIA[Dashboard Intelligence Agent<br/>KPIs + visuals]
  DIA --> PBIP[Power BI project generator<br/>TMDL + DAX + PBIR]
  PBIP --> OUT[/.pbip opens in<br/>Power BI Desktop/]
  DIA --> ST[Streamlit fallback]

  classDef done fill:#d4edda,stroke:#28a745,color:#000;
  class MB,IDEM,EX,GUARD,STG,PBIP,OUT,DB done;
```

<sub>Green: implemented today. Everything else is planned.</sub>

### Design principles

- **Human in the loop by construction.** The approval gate is enforced twice: in the LangGraph workflow (`interrupt`) and in the database. The loader re-checks the approval status and a content hash of the approved version.
- **Untrusted input stays data.** Email and attachment text never enters system prompts. LLM nodes have no tools and return structured output limited to known table and column names.
- **No invented values.** Missing required values stay as validation errors. Automatic fixes are allowed only when code can verify them: a reformat of the same value, or a single exact match in a reference table.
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

### ✅ Tests

77 automated tests:
- Power BI generation, verification and deliberate-breakage cases
- mailbox determinism and label consistency
- idempotent ingestion
- extraction against the labels
- strict parsers
- injection guard
- constraint parsing and load order
- live reflection and staging round-trips

The 4 SQL Server tests skip automatically when no server is reachable, and they clean up after themselves.

## Quick start

Requirements: Windows, Python 3.12+, SQL Server 2022 (Express or Developer, free), ODBC Driver 18 for SQL Server, Power BI Desktop.

```powershell
git clone <repo-url> MailGate
cd MailGate
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 1. Create and seed the database (Windows authentication)
.\.venv\Scripts\python.exe scripts\seed_automotive.py --server "localhost\SQLEXPRESS"

# 2. Create the control (mg) and staging (stg) schemas
copy .env.example .env          # adjust MAILGATE_SQL_SERVER if needed
.\.venv\Scripts\alembic.exe upgrade head

# 3. Generate the synthetic mailbox (150 .eml files + labels.json)
.\.venv\Scripts\python.exe -m mailgate.synthetic.emails --out data\mailbox

# 4. Generate and verify the Power BI projects
.\.venv\Scripts\python.exe -m poc.generate_poc --step all --check-determinism --server "localhost\SQLEXPRESS"

# 5. Run the tests
.\.venv\Scripts\python.exe -m pytest
```

Then open `output\poc\B\MailGate_POC_B.pbip` in Power BI Desktop, sign in to SQL Server with Windows credentials when prompted, and click **Refresh**. The generated files contain no data and no credentials; Desktop loads the data from your SQL Server on refresh.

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
scripts/               Database seeding, schema vendoring
config/theme.json      Report theme
vendor/fabric-schemas/ Microsoft's published JSON schemas (unmodified)
tests/                 Automated tests
docs/                  PoC findings, progress log
```

## Roadmap

Planned 20-day MVP. Planned days 1–7 are complete; [docs/progress.md](docs/progress.md) tracks actual progress by date.

| Days | Milestone | Status |
|---|---|---|
| 1–3 | Power BI generation PoC (TMDL + DAX + PBIR), verified in Desktop | ✅ Done |
| 4 | Control and staging schemas (Alembic); synthetic email scenarios (150 `.eml` files with planted noise and injection attempts) + ground-truth labels | ✅ Done |
| 5–6 | Mailbox adapters (local + Gmail), attachment hashing and idempotency, extraction, preprocessing, injection guard | ✅ Done (Gmail adapter not yet run against a real account) |
| 7 | Schema reflection, staging tables | ✅ Done |
| 8 | Validation engine | ⏳ Next |
| 9 | LangGraph ingestion graph: checkpointing, human-approval `interrupt`, bounded retries, audit log, tool permissions | ⏳ |
| 10–11 | Local LLM nodes on Ollama: classification, column mapping, unstructured extraction, constrained fixes | ⏳ |
| 12–13 | Review dashboard with versioned approvals; transactional loader with lineage. **Ingestion MVP** | ⏳ |
| 14–16 | Report Generation Agent: dataset profiler, DAX template catalog, rule-based + LLM report designer, layout engine. **Full MVP: email → approved load → new `.pbip`** | ⏳ |
| 17 | Streamlit fallback renderer from the same report spec | ⏳ |
| 18 | Benchmarking: manual vs automated time, classification / mapping / validation accuracy, human intervention rate, end-to-end latency | ⏳ |
| 19–20 | Evaluation report, demo workflow, documentation polish | ⏳ |

**After the MVP (optional):** publishing to the Power BI service (needs a license), OCR for scanned PDFs, SSO for the review UI, an optional cloud LLM designer (OpenAI or Claude) behind the same model-independent interface.

No benchmark results exist yet. They will be published in `docs/evaluation_report.md` once the pipeline is implemented and measured.

## Tech stack

**Implemented:** Python · SQL Server 2022 · SQLAlchemy / Alembic · pyodbc · pydantic-settings · openpyxl · pdfplumber · defusedxml · Faker · reportlab (synthetic PDFs) · jsonschema / referencing · pytest · Power BI Desktop (PBIP, TMDL, PBIR, DAX) · Gmail API client (optional extra, not yet run live)

**Planned:** LangGraph · Ollama (local LLM) · LangChain model interface · FastAPI + HTMX · Streamlit + Plotly

## License

MIT (see [LICENSE](LICENSE)). The files in `vendor/fabric-schemas/` are Microsoft's published schemas and remain under their original terms (see [vendor/fabric-schemas/README.md](vendor/fabric-schemas/README.md)).

The datasets are entirely synthetic. Any resemblance of generated names to real people, companies or vehicles is coincidental.
