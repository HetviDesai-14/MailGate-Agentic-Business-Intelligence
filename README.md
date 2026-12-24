# MailGate

**A self-hosted agent that turns business reports arriving by email into validated SQL Server data and automatically generated Power BI reports, with a human approval step before anything changes production tables.**

MailGate shows how agentic AI, deterministic data engineering and business intelligence can work together to reduce manual, email-based reporting effort. It runs on your own machine: orchestration in Python and LangGraph, reasoning by a local LLM through Ollama, and no mandatory paid AI API.

> **Status: early development (day 1 of a planned 20-day MVP).**
> The Power BI generation proof of concept works and has been verified in Power BI Desktop.
> The email ingestion pipeline, the agent and the review UI are **planned and not implemented yet**.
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
  class PBIP,OUT,DB done;
```

<sub>Green: implemented today (the generator writes complete Power BI projects against the SQL Server schema). Everything else is planned.</sub>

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

### ✅ Tests

10 automated tests (`tests/powerbi/`). They cover:
- generated projects pass verification
- output is deterministic
- deliberate-breakage cases (unknown fields, schema violations, bad DAX references, broken relationships, space indentation) are each caught by the verifier

## Quick start

Requirements: Windows, Python 3.12+, SQL Server 2022 (Express or Developer, free), ODBC Driver 18 for SQL Server, Power BI Desktop.

```powershell
git clone <repo-url> MailGate
cd MailGate
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 1. Create and seed the database (Windows authentication)
.\.venv\Scripts\python.exe scripts\seed_automotive.py --server "localhost\SQLEXPRESS"

# 2. Generate and verify the Power BI projects
.\.venv\Scripts\python.exe -m poc.generate_poc --step all --check-determinism --server "localhost\SQLEXPRESS"

# 3. Run the tests
.\.venv\Scripts\python.exe -m pytest
```

Then open `output\poc\B\MailGate_POC_B.pbip` in Power BI Desktop, sign in to SQL Server with Windows credentials when prompted, and click **Refresh**. The generated files contain no data and no credentials; Desktop loads the data from your SQL Server on refresh.

Re-download the vendored schemas (optional): `python scripts/fetch_pbir_schemas.py`.

## Repository layout

```
mailgate/powerbi/      Power BI project generator and verifier (implemented)
  model.py             Format-independent model/report description
  tmdl_writer.py       Semantic model -> TMDL
  pbir_writer.py       Report -> PBIR JSON
  project.py           Assembles the .pbip folder
  verify.py            Offline schema, reference and DAX checks
poc/                   Proof-of-concept specs (Step A and B) and CLI
sql/                   Target SQL Server schema
scripts/               Database seeding, schema vendoring
config/theme.json      Report theme
vendor/fabric-schemas/ Microsoft's published JSON schemas (unmodified)
tests/                 Automated tests
docs/                  PoC findings, progress log
```

## Roadmap

Planned 20-day MVP. Day 1 is complete; [docs/progress.md](docs/progress.md) tracks actual progress by date.

| Days | Milestone | Status |
|---|---|---|
| 1–3 | Power BI generation PoC (TMDL + DAX + PBIR), verified in Desktop | ✅ Done (day 1) |
| 4 | Control and staging schemas (Alembic); synthetic email scenarios (~150 `.eml` files with planted noise and injection attempts) + ground-truth labels | ⏳ |
| 5–6 | Mailbox adapters (local + Gmail), attachment hashing and idempotency, extraction, preprocessing, injection guard | ⏳ |
| 7–8 | Schema reflection, staging, validation engine | ⏳ |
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

**Implemented:** Python · SQL Server 2022 · pyodbc · Faker · jsonschema / referencing · pytest · Power BI Desktop (PBIP, TMDL, PBIR, DAX)

**Planned:** LangGraph · Ollama (local LLM) · LangChain model interface · SQLAlchemy / Alembic · pandas / openpyxl / pdfplumber · FastAPI + HTMX · Streamlit + Plotly · Gmail API

## License

MIT (see [LICENSE](LICENSE)). The files in `vendor/fabric-schemas/` are Microsoft's published schemas and remain under their original terms (see [vendor/fabric-schemas/README.md](vendor/fabric-schemas/README.md)).

The datasets are entirely synthetic. Any resemblance of generated names to real people, companies or vehicles is coincidental.
