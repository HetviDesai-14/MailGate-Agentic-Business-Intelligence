# Development progress

MailGate is planned as a 20-day MVP. This log records what was actually completed, on the date it was completed.
The planned schedule is in the README roadmap. "Day" means a development day, not a calendar day.

## Status overview

| Area | Status |
|---|---|
| Power BI project generation (TMDL + DAX + PBIR) | ✅ PoC complete, Desktop-verified |
| Offline PBIP verification (schemas, references, DAX) | ✅ Implemented and tested |
| Automotive SQL schema and synthetic seed data | ✅ Implemented and seeded locally |
| Control and staging schemas (Alembic migration) | ✅ Implemented, applied locally |
| Synthetic email scenarios + ground-truth labels | ✅ Implemented and tested |
| Mail ingestion (local `.eml` and Gmail) | ✅ Local implemented and tested; Gmail adapter written but not yet run against a real account |
| Attachment hashing and idempotency | ✅ Implemented and tested (in-memory and SQL Server ledgers) |
| Extraction, preprocessing, injection guard | ✅ Implemented and tested |
| Schema reflection and staging tables | ✅ Implemented and tested against SQL Server |
| Validation engine | ⏳ Planned (next) |
| LangGraph ingestion graph + human approval | ⏳ Planned |
| Local LLM nodes (Ollama) | ⏳ Planned |
| Review dashboard | ⏳ Planned |
| Transactional loader + lineage | ⏳ Planned |
| Dashboard Intelligence Agent (automatic report design) | ⏳ Planned |
| Streamlit fallback renderer | ⏳ Planned |
| Benchmarking and evaluation report | ⏳ Planned. No results exist yet. |

## Log

### 2026-12-24: Day 1, Power BI generation proof of concept

**Completed**
- Project scaffolding: `pyproject.toml`, MIT license, `.gitignore`.
- Automotive target schema (`sql/001_automotive_schema.sql`): Region, Dealership, Customer, Vehicle, Sale and RegionalTarget, with PK, FK, unique and check constraints plus `_mg_*` lineage columns.
- Fixed-seed synthetic data generator (`scripts/seed_automotive.py`). Seeded SQL Server 2022 Express locally with 12,000 sales and supporting reference data.
- Power BI project generator (`mailgate/powerbi/`):
  - TMDL writer: tables, Import-mode M partitions with server/database parameters, calculated Date table, relationships, DAX measures
  - PBIR writer: pages, visuals, sorting, titles, custom theme
  - `.pbip` assembler with deterministic IDs, so the same spec gives byte-identical output
- Verifier (`mailgate/powerbi/verify.py`): validates every file against Microsoft's published JSON schemas (vendored offline), lints TMDL, and checks visual field references, relationships and DAX references.
- PoC projects generated from a fixed spec:
  - **A**: 1 table, 1 measure, 2 visuals
  - **B**: 7 tables, 7 relationships, 9 measures including YoY and target attainment, 3 pages, 18 visuals, slicer and theme
- 10 automated tests, including deliberate-breakage tests showing the verifier catches bad fields, schema violations, bad DAX references, broken relationships and space indentation.
- **Desktop acceptance:** both projects opened in Power BI Desktop 2.161.851.0, refreshed from SQL Server and rendered every visual. Go decision for integration. Details: [poc_findings.md](poc_findings.md).

**Ahead of plan:** the PoC was scheduled for days 1–3 and was completed on day 1.

**Open follow-ups**
- Record Desktop's save round-trip diff (checklist row 10).
- Capture screenshots for the README.
- Choose and pull the default local model (a ~7–9B instruct model, sized for 16 GB RAM and a 4 GB GPU).

**Next (day 2):** Alembic `mg`/`stg` schemas, the synthetic email scenario generator, and `labels.json` ground truth.

### 2026-12-26: Day 2, ingestion foundations (planned days 4–7)

**Completed**
- **Configuration and database access**: `mailgate/settings.py` reads `MAILGATE_*` environment variables or `.env`, with `.env.example` as a template. `mailgate/db/engine.py` builds a SQLAlchemy engine over ODBC Driver 18 using Windows authentication by default.
- **Control and staging schemas** (Alembic migration `0001`, version table in schema `mg`):
  - mail message and attachment ledgers, with SHA-256 unique keys
  - review batches and versions, with a database check that approved or loaded batches record an approver, an approved version and a content hash
  - column mappings, a load ledger unique per batch and approval version, lineage, the audit log, the LLM call log, metrics and report artifacts
  - Upgrade, downgrade and re-upgrade all ran cleanly against SQL Server Express, leaving the `dbo` tables untouched.
- **Synthetic mailbox** (`python -m mailgate.synthetic.emails --out data/mailbox`):
  - 150 `.eml` messages: 125 data messages, 15 irrelevant and 10 forwarded duplicates
  - 2,106 data rows across Sale, Customer, Vehicle, Dealership and RegionalTarget
  - formats: xlsx 31, csv 30, json 20, xml 16, pdf 13, body tables 11, prose 4
  - planted noise: renamed headers, extra and missing columns, mixed date formats, currency formatting, preamble rows, extra sheets, semicolon delimiters
  - 103 planted validation errors: duplicates 31, check violations 18, unresolved foreign keys 18, missing required values 17, invalid values 11, ambiguous dates 8
  - 10 injection attempts, placed in the body, hidden HTML, spreadsheet cells, XML comments and PDF text
  - ground truth in `labels.json`
  - Output is byte-identical across runs (fixed seeds; xlsx and PDF timestamps pinned).
- **Ingestion**:
  - `.eml` parsing, a local folder mailbox and a Gmail adapter (label-based and read-only apart from relabelling)
  - a content-addressed raw store
  - idempotent ingestion that records each message and attachment once and flags forwarded copies as duplicates
- **Extraction**: CSV (delimiter sniffing), XLSX (header detection under title rows; every sheet), JSON (nested records), XML (elements or attributes, parsed with `defusedxml`), PDF tables (with continuation across pages) and pipe, TSV and HTML tables in the email body. A malformed attachment is skipped and recorded instead of crashing the run.
- **Preprocessing**:
  - strict parsers for dates, decimals and integers that return *ambiguous* or *invalid* instead of guessing (e.g. `03/02/2026` stays ambiguous unless a convention is given)
  - header and cell normalisation that records every transform and keeps the original row numbers for lineage
- **Prompt-injection guard** (`mailgate/guard.py`): Unicode sanitisation (zero-width and bidi characters), separation of hidden HTML, and pattern detection over the body, hidden HTML and every table cell. Any finding forces human review.
- **Schema reflection** (`mailgate/schema/`): reads columns, types, nullability, defaults, primary keys, foreign keys, unique indexes and check constraints (enums, bounds, first-of-month) from SQL Server, and derives the FK load order `Customer, Region, Dealership, RegionalTarget, Vehicle, Sale`.
- **Staging** (`mailgate/staging/`): column mappings checked against the reflected schema, staging tables `stg.<Table>_stg` created from the reflection (raw text columns plus batch, row, status and error fields), batch write, read and replace, and a content hash that changes on any edit (the basis for approval versioning).

**Measured on the synthetic mailbox**
- Extraction: 121 of 121 structured data messages produced exactly the labelled table (same headers, row count and header row).
- Injection guard: 11 of 11 flagged messages (the 10 injections plus one forward of an injected message) and 0 false positives among the other 139. **Caveat:** the detection patterns were tuned on this same mailbox, so these figures show the wiring works but do not estimate real-world recall or precision.

**Tests:** 77 automated tests, all passing:

| Area | Tests |
|---|---|
| Power BI generation | 10 |
| Synthetic mailbox | 7 |
| Ingestion | 6 |
| Extraction | 9 |
| Parsing | 30 |
| Guard | 5 |
| Reflection and staging | 10 |

4 of the tests need SQL Server and skip automatically when it is not reachable. They clean up every row they create.

**Open follow-ups**
- Run the Gmail adapter against a real test account (needs OAuth client credentials under `secrets/`).
- Build a held-out set of injection examples so the guard can be measured fairly.

**Next:** the validation engine (types, constraints, foreign keys, in-batch and against-database duplicates), checked against the 103 planted errors.
