# Development progress

MailGate is planned as a 20-day MVP. This log records what was actually completed, on the date it was completed.
The planned schedule is in the README roadmap. "Day" means a development day, not a calendar day.

## Status overview

| Area | Status |
|---|---|
| Power BI project generation (TMDL + DAX + PBIR) | ✅ PoC complete, Desktop-verified |
| Offline PBIP verification (schemas, references, DAX) | ✅ Implemented and tested |
| Automotive SQL schema and synthetic seed data | ✅ Implemented and seeded locally |
| Synthetic email scenarios + ground-truth labels | ⏳ Planned |
| Mail ingestion (local `.eml` and Gmail) | ⏳ Planned |
| Extraction, preprocessing, injection guard | ⏳ Planned |
| Schema reflection, staging, validation engine | ⏳ Planned |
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
