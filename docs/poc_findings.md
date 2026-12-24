# Power BI generation PoC: setup, acceptance checklist and findings

Goal: prove that PBIP projects **generated entirely by code** (TMDL semantic model + DAX + PBIR report)
open and render in Power BI Desktop **before** wiring the generator into the MailGate agent.

## 1. One-time setup (Windows)

1. **SQL Server 2022**: install *Developer* or *Express* (free), Database Engine only.
   - Express installs a named instance, so the server is `localhost\SQLEXPRESS`. Developer usually uses the default instance, `localhost`.
   - Keep Windows authentication.
2. **ODBC Driver 18 for SQL Server**: needed by the Python seed script. Power BI does not need it.
3. **Power BI Desktop**: latest version, from the Microsoft Store or the download page.
   - In *File → Options → Preview features*, if these options are listed, enable them and restart:
     *Power BI Project (.pbip) save option*, *Store semantic model using TMDL format*, *Store reports using enhanced metadata format (PBIR)*.
   - If they aren't listed, they are already on by default.
4. **Create and seed the database:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\seed_automotive.py --server "localhost\SQLEXPRESS"
   ```

## 2. Generate the PoC projects

```powershell
.\.venv\Scripts\python.exe -m poc.generate_poc --step all --check-determinism --server "localhost\SQLEXPRESS"
```
Output: `output\poc\A\MailGate_POC_A.pbip` and `output\poc\B\MailGate_POC_B.pbip`. Each one is schema-verified before it is written out as OK.

## 3. Acceptance checklist (run in Power BI Desktop)

| # | Check | A | B |
|---|---|---|---|
| 1 | Double-click the `.pbip`: it opens with **no error or "repair" dialog** | ✅ | ✅ |
| 2 | Model view shows the expected tables (A: Sale; B: 6 tables + Date) | ✅ | ✅ |
| 3 | B: relationships match the FKs (7 lines, Date → Sale and RegionalTarget) | – | ✅ |
| 4 | *Refresh*: enter Windows credentials once; data loads with no query errors | ✅ | ✅ |
| 5 | Every visual renders values (no "Something's wrong" or "Can't display the visual") | ✅ | ✅ |
| 6 | Card titles and chart titles show; bar and column charts are sorted descending | ✅ | ✅ |
| 7 | B: the Region slicer filters every visual on the page | – | ✅ |
| 8 | B: Revenue YoY % and Attainment % show plausible values | – | ✅ |
| 9 | B: the custom theme colours are applied | – | ✅ |
| 10 | *Save* in Desktop, then `git diff`: note what Desktop rewrote (it shows what Desktop expects) | not recorded | not recorded |

**Exit criteria:** rows 1–9 pass for both A and B, which is a go for integration. If PBIR fails while TMDL works, use the documented fallback: generate the semantic model only, and render the report pages in Streamlit.

**Outcome (2026-12-24): GO.** Rows 1–9 passed for both projects, as reported by the developer after manual testing in Desktop. Row 10 (Desktop's round-trip rewrite diff) was not recorded and remains a follow-up.

## 4. Generator assumptions confirmed by the PoC

These values came from the published JSON schemas or from prior knowledge. Desktop 2.161.851.0 opened and rendered both projects without errors, so they are accepted by that version.

| Assumption | Where | Result |
|---|---|---|
| `compatibilityLevel: 1600` is accepted | `tmdl_writer.COMPATIBILITY_LEVEL` | Accepted |
| `definition.pbism` version `4.0`, `definition.pbir` version `4.0`, PBIR `version.json` `2.0.0` | `pbir_writer` | Accepted |
| A custom theme with no `baseTheme` loads | `pbir_writer.report_json` | Accepted; theme applied (B) |
| Visual role names: card `Values`, column/bar/line/donut `Category` + `Y`, slicer `Values`, tableEx `Values` | `poc/automotive.py` | Accepted; all visuals rendered |
| `annotation` / `ref table` at column 0 in `model.tmdl` | `tmdl_writer.model_tmdl` | Accepted |
| Calculated Date table: `CALENDAR` partition, `isNameInferred`, `sourceColumn: [Date]` | `tmdl_writer` | Accepted; time-intelligence measures worked |
| Schema versions: report 3.3.0, page 2.1.0, visualContainer 2.13.0, pagesMetadata 1.1.0 | `scripts/fetch_pbir_schemas.py` | Accepted |

## 5. Findings log

| Date | Desktop version | Result | Notes / fixes |
|---|---|---|---|
| 2026-12-24 | 2.161.851.0 (Microsoft Store) | A ✅, B ✅ | SQL Server 2022 Express (`localhost\SQLEXPRESS`), Windows auth. The database was seeded by `scripts/seed_automotive.py` with 5 regions, 25 dealerships, 2,000 customers, 400 vehicles, 12,000 sales and 180 regional targets. No generator fixes were needed. |

**What was verified independently, and what was reported:**
- Independently checked on the machine: the database row counts above, the Desktop version, two Desktop model sessions on 2026-12-24, and that the generated projects target `localhost\SQLEXPRESS`.
- Reported by the developer: the visual and functional results in the checklist.
- No screenshots were captured during this run. Adding them to `docs/images/` is a follow-up.
