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
| Validation engine | ✅ Implemented and tested (in-memory and SQL Server reference data) |
| LangGraph ingestion graph + human approval | ✅ Implemented and tested (pauses for review, resumes after restart, audited tools, bounded retries) |
| Local LLM nodes (Ollama): classification and column mapping | ✅ Implemented and measured on the synthetic mailbox |
| Local LLM nodes: free-text extraction and correction suggestions | ✅ Implemented and measured (the LLM fixer exists but is off by default) |
| Review web UI (versioned approval, edits, remaps) | ✅ Implemented and tested |
| Transactional loader + lineage | ✅ Implemented and tested on SQL Server: **ingestion MVP complete** |
| Report generation agent (profile, design, check, layout, DAX, PBIP, verify) | ✅ Implemented and tested; runs after every load. Generated reports pass offline verification; not yet opened in Desktop |
| Streamlit fallback renderer | ✅ Implemented and tested (same report spec and measure definitions) |
| Benchmarks and evaluation report | ✅ End-to-end, report and component benchmarks; `docs/evaluation_report.md` generated from results. Manual-time baseline not measured |
| Architecture, demo script, clean-copy reproduction | ✅ Done |
| Email classification, Email Review before extraction, watch loop | ✅ Implemented and tested; Gmail inbox mode tested only with a fake service |

## Log

### 2026-12-29: email classification, Email Review before extraction, watch loop

**Completed**
- **Email classification** (`mailgate/triage.py`): every new email is labelled Relevant, Irrelevant or Uncertain with a short reason, from the sender, subject, date, the first 600 characters of the body and the attachment names, types and sizes only.
  - Rules first: a data attachment or rows of values in the body, plus a word from a target table name, is Relevant; no attachment, no rows of values and no business words is Irrelevant. The words come from the reflected table names, not from a hard-coded list of the demo tables.
  - The local model (new role `email_classifier`) decides only what the rules cannot. A failed or invalid answer gives Uncertain.
- **Email Review, the first approval** (`classify`, `email_review` and `email_decide` nodes in the ingestion graph): the thread pauses with a LangGraph `interrupt` before anything is extracted, mapped, validated or staged. A named reviewer approves (the thread goes on to the old steps) or rejects (status IRRELEVANT, nothing extracted). An email flagged by the injection guard needs an acknowledgement. Pending emails are kept in the checkpoint store and survive a restart. Irrelevant emails wait too, in their own group, so a wrong label can be undone.
- **Review website**: two sections, Email Review (single and bulk approve or reject; a flagged email is never approved in bulk) and Data Review (unchanged).
- **Duplicates are still closed without review**: a copy (for example a forward) whose attachments were all received before, with no rows in its own body, is marked DUPLICATE in the classify step, as the analyse step did before.
- **Watch loop**: `python -m mailgate.agent watch --every 60 [--cycles N]`, a plain polling loop with one status line per cycle, longer waits after a failed cycle (up to 5 times the interval) and a clean stop on Ctrl+C.
- **Gmail**: label mode (default, as before) or inbox mode for a dedicated reporting mailbox, refused unless `MAILGATE_GMAIL_INBOX_AUTHORIZED=true`. Emails already downloaded in a run are not downloaded again. Tested only with a fake Gmail service; no real account was used.
- New commands `approve-email`, `reject-email`, `pending --stage email|data`; new settings `MAILGATE_EMAIL_REVIEW` (default true; false restores the old flow) and `MAILGATE_EMAIL_CLASSIFIER` (llm or rules). The demo's bulk approval handles both stages.
- Beginner guide: [EMAIL_CLASSIFICATION_AND_APPROVAL.md](EMAIL_CLASSIFICATION_AND_APPROVAL.md).

**Measured** (`python -m mailgate.bench.email_eval`, the 140 non-forwarded emails of the synthetic mailbox: 125 data, 15 irrelevant)

| Mode | Right | Uncertain | Wrong | Data emails marked Irrelevant | Model calls | Time |
|---|---|---|---|---|---|---|
| rules only | 136 | 4 | 0 | 0 | 0 | 0.6 s |
| rules, then local model (default) | 136 | 4 | 0 | 0 | 4 (all valid, median 6.8 s) | 47.1 s |
| local model on every email (for comparison) | 128 | 12 | 0 | 0 | 140 (all valid, median 6.5 s) | 1,091.7 s |

Used alone, the model was never wrong, but it was less sure (5 data emails and 7 irrelevant ones Uncertain) and about 23 times slower, which is why the rules go first. The rules sorted 136 emails. The 4 they left open (two office-supplies invoices with a csv, two sets of meeting notes) went to the model, which labelled all 4 Uncertain although its reasons said they held no records for the tables. Uncertain is the safe answer here, since a person approves every email anyway, so the prompt was left as it is.

**Caveat.** Only 15 irrelevant emails, written from templates, in the same mailbox the rules were developed on. The numbers show the code works, not how it does on real mail.

**Tests:** 240 automated tests, all passing with SQL Server and Ollama running (31 new: classification, the Email Review gate, the watch loop, the Gmail modes with a fake service, the Email Review pages). The SQL Server tests need a database whose control tables have not seen the same attachments; they were run against a freshly seeded `MailGateDemo`, so the `MailGate` data was not touched.

### 2026-12-27 (continued): report agent, Streamlit, benchmarks and demo (planned days 14–20)

**Completed**
- **Report generation agent** (`mailgate/report/`), a LangGraph graph run after every load that inserted new rows, or with `python -m mailgate.report generate`:
  - **profile** (deterministic): column roles (key, foreign key, date, measure, attribute, dimension, label, identifier), fact and target tables, row counts, ranges, and a dataset version (hash of every row). No table or column of the demo data is named in the code.
  - **candidates** (deterministic): counts, totals, averages, previous year, YoY %, rates, attainment against targets, a monthly trend, top-N bars, columns, donuts, tables, one slicer
  - **design**: the rules designer, or the LLM designer choosing candidate IDs from metadata only (no row values, no email text), with the rules as fallback
  - **check**: every measure and visual must resolve; bad ones are dropped and listed; a report without KPI cards is refused
  - **layout** by code on a 1280 × 720 page; **DAX** from a template catalog with a matching Python evaluation
  - **write and verify** with the PoC writers and the offline checks; **record** once per dataset version and designer in `mg.report_artifact`; the review UI shows the latest report
  - permissions: four new tools in `config/permissions.yaml`; `write_report` may only write report files
- **Streamlit fallback** (`mailgate/dashboards/`): renders the same spec with the same measure definitions; filters follow foreign keys; 127.0.0.1 only, no usage statistics.
- **Benchmarks**: end to end over all 150 emails (`mailgate/bench/e2e.py`), report generation on three schemas (`report_eval.py`, `datasets.py`), and the evaluation report writer (`report_md.py` → `docs/evaluation_report.md`).
- **Docs and demo**: `docs/architecture.md`, `docs/demo.md`, `scripts/demo.ps1` and `scripts/demo_steps.py` (own database `MailGateDemo`; with `-ApproveAs`, emails flagged as possible injection are rejected, not approved), `docs/DAY_14_TO_DAY_20.md`.
- Fixes: the seed script honours `--database`; `pyproject.toml` uses the SPDX licence form (no build warning).

**Measured** (details in `docs/evaluation_report.md`)

End to end, 150 synthetic emails, in memory, eval-only reviewer that approves everything as shown:

| | Rules only | Rules + `qwen3.5:4b` |
|---|---|---|
| Table classification | 120/121 | 125/125 |
| Data emails treated as irrelevant | 4 (the prose emails) | 0 |
| Column mapping exactly right | 87/121 | 110/121 |
| Reviews needing attention | 75/122 (61.5%) | 76/126 (60.3%) |
| Rows loaded / held back as errors | 1,623 / 470 | 1,895 / 211 |
| Loaded values wrong | 0 of 11,619 | 76 of 13,852 |
| Time per email p50 / p95 / max | 0.13 / 0.45 / 0.89 s | 0.29 / 7.7 / 326 s |
| Total | 34 s | 816 s |

- The recorded examples of the 76 wrong values are sales rows whose SalePrice and DiscountAmount were loaded the wrong way round: the model mapped a price column and a discount/rebate column crosswise (the first is a PDF with "Invoice Amount" and "Rebate"). Every one of the 76 is in a batch the review page flagged as uncertain, so a reviewer checking the flagged columns sees them; the eval reviewer approves anyway. Nothing stops an approval that ignores the flag, and a value-range plausibility check for model-mapped columns is the obvious next safeguard.
- One email took 326 s in the model run (a slow model call; 72 of 73 calls returned valid output). The first run of the same benchmark had a maximum of 57 s.
- Correction suggestions re-run on the final code: rules 5 offered, 5 correct; LLM fixer 15 offered, 9 correct, 6 wrong (it stays off by default).

Report generation (`report_eval`): all 6 projects (2 designers × 3 schemas) verified with 0 unresolved references and 0 dropped measures. Headline KPI coverage: rules 5/5 on all three; the model 4/5, 4/5, 5/5, at 13–19 s per report. One KPI candidate rule was added after the retail schema showed a gap, so retail is not fully held out.

Demo (`scripts/demo.ps1 -Limit 12 -ApproveAs "Test Reviewer"`): 11 batches loaded into `MailGateDemo` and one verified report; the `MailGate` database was unchanged afterwards. The rehearsal found two problems:
- the cleanup step was inline Python whose quotes Windows PowerShell 5.1 strips, so it failed silently and a second run treated every email as a duplicate
- in the first run, about 14 minutes passed between the seventh and eighth approval (each approval was its own Python process); the audited steps add up to under 3 minutes, and the cause was not found

Both inline blocks moved to `scripts/demo_steps.py` (approvals now run in one process), and every step stops on an error. After the fix the demo runs again cleanly: about 30 s with the rules planner, about 2 min with the local model, and the same dataset version and report as the first run.

Clean copy: only the files git would publish, copied to an empty folder, installed into a new virtual environment with `pip install -e ".[dev,dashboard]"`, and the full test suite run from there.

**Tests:** 209 automated tests, all passing, also in the clean copy, with SQL Server and Ollama running. New since days 11–13: report agent 44, Streamlit 4, evaluation report 2, demo steps 2.

**Caveats.** All data is synthetic and the rules were developed on it. Reports from the report agent pass the offline checks and use only visual types proven in the Desktop PoC, but have not been opened in Power BI Desktop. The manual-versus-automated time comparison needs real stopwatch timings in `docs/manual_baseline.csv` and is shown as "Not measured" until then. The optional live DAX check against Desktop was not built.

### 2026-12-27: free text, suggestions, review UI and loader (planned days 11–13)

**Completed**
- **Free-text extraction** (`mailgate/extract/freetext.py`), for rows written as sentences in an email body or a PDF with no table:
  - a deterministic gate first (at least two lines with three or more value-like tokens), so ordinary emails never reach the model
  - the model picks the table from the reflected table names or "none", then fills one per-column form per row; it is told to copy characters exactly and never calculate or reformat
  - code keeps a value only if it appears in the source as a whole value (so "0" inside "2026" or "12" inside "12.50" does not count), and keeps the source's spelling, not the model's
  - a value not found is dropped and becomes a missing-value error; the result then goes through the normal matching, staging, validation and review
  - the model's output is capped (`max_output_tokens` in `config/models.yaml`), so a slow model cannot run for minutes
- **Correction suggestions** (`mailgate/validate/suggest.py`):
  - candidates come from closed lists only: allowed values, the five closest names in a referenced table, the two readings of an ambiguous date
  - rules pick a suggestion only when exactly one candidate of a complete list passes validation, when the column's other dates show its date convention, or from the validator's close-spelling hint; every suggestion is re-validated on its row
  - never applied automatically; accepting one is a reviewer edit recorded with its origin
  - the optional LLM fixer (`MAILGATE_LLM_FIXER=true`) chooses from the same lists, and its choice must also pass validation; it is off by default (see the measurements)
- **Reviewer actions in the agent**: edit cells, exclude or include rows, accept a suggestion, or remap columns. Each one re-stages the batch through a human-only tool, re-validates it and publishes a new version created by the reviewer; only the newest version can be approved. A remap that leaves out a required column, or looks up a table the column has no foreign key to, is refused.
- **Review web UI** (`mailgate/review/`, `python -m mailgate.review`):
  - FastAPI + Jinja2 server-rendered forms; every action calls the same `Agent.resume()` as the CLI
  - 127.0.0.1 only plus a Host-name allowlist, a CSRF token on every form, SameSite=Strict HttpOnly cookies, escaped email content, no JavaScript, and a CSP forbidding scripts, frames and outside resources
  - plain forms replace the HTMX planned originally, so there is no JavaScript or CDN dependency
- **Transactional loader** (`mailgate/load/loader.py`) and a `load` node in the graph:
  - one transaction per batch, with the batch row locked; FK order, parents first
  - re-checks the approval (status, reviewer, version, staged content hash equal to the approved hash) and re-validates against the current database
  - error and excluded rows are skipped; empty values are left out so database defaults apply
  - writes `_mg_batch_id` / `_mg_source_row`, one `mg.lineage` row per loaded row (email, attachment hash, staging row, approval version, fixes, reviewer edits, transforms) and one `mg.load_ledger` row per batch and version; a replay returns "already loaded"
  - a refusal marks the batch FAILED with the reason and is not retried
- Small fixes: whole numbers written as "#555" are accepted; issue candidate lists are kept as lists in `errors_json`.

**Measured on the synthetic mailbox**

Free text (`python -m mailgate.bench.freetext_eval`, `qwen3.5:4b` on Ollama):
- 4 prose emails: 13 of 13 rows and 104 of 104 values correct, 0 values dropped
- 15 irrelevant emails: none reached the model
- 8 model calls, all valid, median 38 s, 203 s in total (4 GB GPU; only part of the model fits in GPU memory)

Suggestions (`python -m mailgate.bench.fix_eval --fixer rules|llm`, 103 planted errors):

| Fixer | Offered | Correct | Wrong | None offered |
|---|---|---|---|---|
| Rules only (default) | 5 | 5 | 0 | 98 |
| LLM fixer (rules first, then the model; re-run on the final code) | 15 | 9 | 6 | 88 |

- All 5 rule suggestions are ambiguous first-of-month dates, decided by the column's constraint.
- The LLM fixer's wrong answers replace an invalid value with an arbitrary allowed one ("Spaceship" → "Petrol" where the truth was "Diesel", "VIP" → "Loan" where it was "Cash"). Of its 8 correct dates, 5 come from the rules, and the other 3 are explained by the first-of-month rule, so it added little. A wrong correction that looks right is worse than none, so it stays off.
- Missing values, unknown dealers and duplicates have no checkable correction; the reviewer decides those.

End to end in memory (ground-truth planner, every batch approved): 121 batches loaded, 1,990 rows inserted, 103 error rows skipped, 1,990 lineage rows; every one of the 14,558 loaded values equals the ground truth.

On SQL Server: three approved batches loaded into `dbo`; the rows tagged with each batch equal its lineage count and its ledger entry; a replay changed nothing; the test removed every row it added and the seeded counts were unchanged afterwards (Sale 12,000).

**Caveats.** The prose emails come from one template, and the free-text gate and suggestion rules were tuned on this mailbox, so these results show the safeguards work, not real-world accuracy. If the database changed between approval and load, the batch is marked FAILED with the reason; sending it back to review automatically is not built yet. A separate SQL login for the loader is not implemented; the same Windows login is used for everything. The reviewer name in the UI is an attribution, not authentication.

**Tests:** 157 automated tests, all passing (7 need SQL Server and 1 needs Ollama; they skip when unavailable). New since days 8–10: free text 6, suggestions 7, reviewer actions 5, loader 7, review UI 7, SQL load 1.

**Next:** the report generation agent (planned days 14–16): profile the loaded tables, choose KPIs and visuals, and generate a new Power BI project automatically after a load.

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

### 2026-12-26 (continued): validation, the agent and the local LLM (planned days 8–10)

**Completed**
- **Validation engine** (`mailgate/validate/`):
  - checks every staged value against the reflected schema: type, required, length, integer range, decimal precision, check constraints (allowed values, bounds, first of month) and foreign keys
  - resolves lookups (for example a dealership name or a VIN) to the key, only when there is exactly one match
  - finds duplicates inside the batch (primary and unique keys) and conflicts with rows already in the database
  - never guesses: the only automatic fixes are ones code can verify (letter case of an allowed value, a single exact lookup match), and each one is recorded; everything else is an error or warning for the reviewer, with a suggestion where one exists
  - works with reference data read from SQL Server or held in memory (tests use a schema snapshot, `tests/fixtures/dbo_schema.json`, checked against the live database by a test)
- **LangGraph agent** (`mailgate/agent/`):
  - one graph thread per email: ingest → analyse (extract, injection guard, plan) → stage (staging tables, validation, review version) → **pause for human review** → decide → finish
  - state is checkpointed to SQLite (`data/state/`), so a paused review survives a restart and resumes where it stopped
  - approval must name a reviewer (the agent itself cannot approve), must be for the current version, and must match the content hash the reviewer saw; a message flagged by the injection guard needs an explicit acknowledgement
  - every tool call goes through a registry that enforces `config/permissions.yaml` (which node may call which tool, which tools need a human) and writes an audit entry; denied calls are audited too
  - transient database errors are retried at most 3 times with backoff; a message that still fails is marked FAILED (dead letter) and can be retried later without repeating finished steps
  - a mapping confirmed by a reviewer is saved per sender and header set and reused next time
  - command line: `python -m mailgate.agent run | pending | show | approve | reject | dismiss | retry`
- **Model-independent LLM layer** (`mailgate/llm/`, `config/models.yaml`):
  - each role (classifier, mapper, and the planned extractor, fixer and report designer) names a provider and model in YAML; the default is a local model through Ollama, and OpenAI or Anthropic are optional extras, so switching is a config change
  - one call path, `StructuredLLM.ask()`: structured output only, validated against a Pydantic model; invalid output is dropped, never repaired; no tools are bound to any model
  - email content is passed only inside `<untrusted_data>` delimiters that it cannot close; the system prompt says that content is data, never instructions
  - every call is logged (`mg.llm_call_log`): role, model, latency, tokens, whether the output was valid, error
  - an unreachable model returns no answer and the rules and the reviewer carry on
- **Rules-first table and column matcher** (`mailgate/mapping/matcher.py`):
  - rules use header similarity plus evidence from the values: allowed values, keys that exist in referenced tables, names or codes that match a referenced table, fixed-length codes, types
  - the local model is asked only when the rules are unsure: which table, and which source column fills a missing or low-confidence target column
  - model answers are limited to the real table, column and header names, and are used only if the data fits the column; columns filled by the model are flagged for the reviewer
  - the agent uses it by default (`MAILGATE_PLANNER=llm`; `rules` turns model calls off, `exact` is the baseline)
- Fix: the date parser no longer reads a 6-digit number such as an invoice number as a date.

**Measured on the synthetic mailbox** (`python -m mailgate.bench.validation_eval`, `python -m mailgate.bench.mapping_eval --planner exact|rules|llm`)

Validation, using the ground-truth column mapping (121 data tables, 2,093 rows):
- 103 of 103 planted errors found, 0 missed, 0 false alarms; 0 of 1,990 clean rows wrongly rejected. Same result with reference data from SQL Server and from memory.

Table classification and column mapping (123 extracted tables):

| Planner | Table classification | Column precision | Column recall | Tables fully right | Time |
|---|---|---|---|---|---|
| Exact column names (baseline) | 0.154 | 1.000 | (only 17 tables matched) | 17/17 | – |
| Rules only | 0.992 | 0.994 | 0.949 | 87/120 | 50 s |
| Rules + `qwen3.5:4b` (Ollama, local) | 1.000 | 0.994 | 0.984 | 111/121 | 515 s |

- The model was asked 65 times; all 65 answers were valid structured output; median latency 5.7 s on a 4 GB GPU.
- The model fixed most header-only gaps (for example "Invoice Amount" → SalePrice, "Rebate" → DiscountAmount, "Town" → City, "Client" → FullName). It also swapped two money columns in one table that the rules had right ("Net Price" and "Discount"); both columns were flagged as model-filled, so the reviewer sees them. Remaining misses: "Line" → TargetID (5 tables), "MY"/"RRP" in one table, "Sales Region" in one table.

Agent run over the whole mailbox (in memory, rules planner): 121 data messages paused for review, 4 prose-only messages marked irrelevant (free-text extraction is not built yet), 10 forwards marked duplicate, 14 irrelevant messages ignored, 1 irrelevant message with an injection attempt sent to review. After approving every batch: 122 of 122 reviews closed, 121 batches approved, 95 confirmed mappings saved, every tool call and node step audited.

**Caveats.** The planted errors, header variants and injection attempts all come from this project's own generator, and the rules were developed against the same mailbox, so these numbers show the pieces work together. They are not real-world accuracy. A held-out set of emails is needed for that. The model results are from one run with temperature 0 and a fixed seed.

**Tests:** 124 automated tests, all passing (the SQL Server and live-Ollama tests skip automatically when those services are not reachable):

| Area | Tests |
|---|---|
| Power BI generation | 10 |
| Synthetic mailbox | 7 |
| Ingestion | 6 |
| Extraction | 9 |
| Parsing | 31 |
| Guard | 5 |
| Reflection and staging | 10 |
| Validation | 21 |
| Agent graph (in memory and SQL Server) | 9 |
| LLM layer | 7 |
| Matcher | 9 |

**Open follow-ups**
- Run the Gmail adapter against a real test account.
- Build held-out emails (new header names, new layouts) to measure the guard and the matcher fairly.
- Try a larger local model (7–9B) where hardware allows, and compare it with the same benchmark.

**Next:** free-text extraction from email bodies and PDFs (every value must appear in the source text), and correction suggestions limited to what code can verify.
