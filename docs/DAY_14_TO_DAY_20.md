# MailGate: Day 14 to Day 20, explained simply

This guide follows [DAY_8_TO_DAY_13.md](DAY_8_TO_DAY_13.md). It explains every file added or changed in **plan days 14 to 20**: what the file is for, how it works step by step, why it was built that way, and how it connects to the other files.

Days 14 to 20 were built on **27 December 2026**.

At the end of day 20, the full MVP works: **an email comes in → a person approves it → the rows are loaded → a new Power BI project is generated automatically**, and the same report can be shown in a browser with Streamlit.

---

## Part 1. What changed, in one minute

| Day | What was added | In simple words |
|---|---|---|
| 14 | Dataset profiler | Looks at the loaded tables and works out what each table and column is |
| 15 | Measure catalog, designer, checker, layout, builder | Picks KPIs and charts, checks them, places them on pages, and turns them into Power BI files |
| 16 | Report agent, AI designer, trigger after load | Runs all of that as a LangGraph agent after every load; the local AI may choose which KPIs and charts to show |
| 17 | Streamlit fallback | The same report in a browser, for when Power BI is not available |
| 18 | Benchmarks and evaluation report | Measures the whole pipeline on 150 emails and writes the results into one report |
| 19 | Architecture, demo, documentation | How it fits together, and a script that runs the demo in its own database |
| 20 | Clean-copy check | A fresh copy of the project installed and tested from scratch |

---

## Part 2. The big picture after day 20

```
 email ─► ingestion agent ─► review (a person) ─► load into SQL Server
                                                        │ new rows
                                                        ▼
                                  report agent:  profile ─► design ─► check ─► write ─► verify ─► record
                                                                         │          │
                                                                         │          └─► MailGate_Report.pbip  (Power BI Desktop)
                                                                         └─► spec.json ─► Streamlit dashboard  (browser)
```

The **report spec** (`spec.json`) is the shared plan: which measures, which charts, on which pages. Power BI and Streamlit are two ways to draw the same plan.

---

## Part 3. Why it was built in this order

1. **Profile first (day 14).** Nothing can be designed before the code knows which tables hold facts (sales) and which hold descriptions (regions, vehicles). The profile is pure code, so it is the same every time.
2. **Rules designer before the AI designer (day 15).** A complete report must exist with no model at all. The AI designer was added on top and falls back to the rules whenever its answer is unusable.
3. **The report agent reuses the PoC writers (day 16).** The Power BI writers from days 1–3 were already checked in Power BI Desktop. The agent only produces the same objects they accept.
4. **Streamlit from the same spec (day 17).** A fallback that shows different numbers would be worse than none, so it uses the same measure catalog.
5. **Benchmarks last (day 18).** They need the whole pipeline.

---

## Part 4. New words

| Word | Meaning |
|---|---|
| **Profile** | A description of the tables made from their schema and their rows: row counts, distinct values, ranges, and a role for each column |
| **Fact table** | A table of events with numbers to add up, a date, and links to other tables (here: Sale, RegionalTarget) |
| **Dimension** | A table or column that describes facts and is used to group or filter them (Region, Vehicle Segment) |
| **Target fact** | A fact table with planned values (its name or columns say target, budget, plan, goal or quota) |
| **Measure** | A calculation shown in a report, such as Total Sale Price or Revenue Attainment % |
| **Template** | One of a few fixed kinds of measure: sum, count, average, distinct count, ratio, previous year, YoY %, attainment |
| **KPI card** | A box at the top of a page showing one measure |
| **Slicer** | A filter on the side of a page (here: Region) |
| **Report spec** | The plan for a report: measures and pages with their visuals. Saved as `spec.json` |
| **Candidate** | A measure or chart that fits the data. The designer may only choose candidates |
| **Dataset version** | A fingerprint of every row of every table. If any row changes, the version changes |
| **Layout** | Where each visual goes on the page. Always decided by code |
| **Evaluation report** | `docs/evaluation_report.md`, written by code from the benchmark results |

---

## Part 5. Day 14: understanding the loaded tables

### `mailgate/report/profile.py`

**What it is:** the profiler. It describes every table and column from the schema and the rows.

**How it works, step by step:**
1. For each column, it counts values, empty cells and distinct values, and finds the smallest and largest value of numbers and dates.
2. It gives each column a **role**:
   - `key`: the table's own ID; `fk`: a link to another table (both hidden in the report)
   - `date`: a date column
   - `measure`: a number worth adding up (a price, a count of units). Money is recognised from the decimal type and words like price, revenue, amount.
   - `attribute`: a number that labels rather than measures (a model year)
   - `dimension`: text with few different values (payment type, segment)
   - `label`: text that names each row (region name, dealer name)
   - `identifier`: other long or unique text (VIN, e-mail address), never charted
3. It marks a table as a **fact** if it has links, a measure and a date, and no table links to it. A fact whose name or columns say target, budget, plan, goal or quota is a **target fact**.
4. It makes a **fingerprint** (the dataset version) over every row of every table, sorted so the order of rows does not matter.

**Why:** the rest of the report agent must work for any tables, not only the automotive ones. Nothing in this file names a table or column of the demo data. A retail test dataset (stores, products, orders) checks it.

**Connects to:** `validate/reference.py` (reads the rows), `schema/reflect.py` (types and keys); used by the designer, checker, builder, report graph and the Streamlit fallback.

---

## Part 6. Day 15: choosing, checking and drawing the report

### `mailgate/report/spec.py`

**What it is:** the shape of a report plan (`ReportSpec`): a list of measures (`MeasureSpec`) and pages (`PageSpec`) with visuals (`VisualSpec`: card, line, column, bar, donut, table or slicer).

**Why:** the designer, the checker, Power BI and Streamlit all speak this one format.

### `mailgate/report/dax.py`

**What it is:** the measure template catalog.

**How it works:**
- `render()` turns a measure into DAX: `SUM('Sale'[SalePrice])`, `COUNTROWS('Sale')`, `DIVIDE([Total Sale Price], [Total Target Revenue])`, `CALCULATE([Total Sale Price], SAMEPERIODLASTYEAR('Date'[Date]))`, and so on.
- `Evaluator` computes the same measure in Python over plain rows, with the same rule for blanks as DAX's `DIVIDE`.

**Why:** the AI never writes DAX. It can only pick a template, and code writes the formula. Having the Python version next to the DAX means Streamlit and the tests use the same definition.

### `mailgate/report/designer.py`

**What it is:** the Dashboard Intelligence part: it chooses KPIs and charts.

**How it works, step by step:**
1. `candidates()` lists everything that fits the data:
   - for each fact: a count, a total for each measure column, the average of the main money column, previous year and YoY % of the main total, and rates such as Discount Amount Rate
   - **attainment** (actual ÷ target) when a target fact shares a dimension with an actual fact, for example Region
   - charts: a trend over months, columns and donuts for fields with few values, top-N bars for name columns, tables
   - the slicer: the name column of a small dimension table, preferring one shared with the targets (Region)
2. `RulesDesigner` picks by a fixed order: five KPI cards, then a trend and one chart of each kind from different tables for the Overview page, a Targets page if there are targets, and a Breakdown page.
3. `LlmDesigner` lets the `report_designer` model choose. It sees only table names, column roles and counts, never row values or email text. It may only answer with candidate IDs; anything else is rejected and the rules decide instead.
4. `assemble()` builds the spec: titles come from code, and only the measures used (and those they depend on) are kept.

### `mailgate/report/check.py`

**What it is:** the checker, run before any file is written.

**How it works:** every measure must use a real column of the right kind, and its arguments must exist (in any order). Every visual must use real measures and a real field. A line chart needs the date axis, a card shows one measure, and a chart may not have too many categories (for example a donut at most 8). Problems are dropped and listed. A report with no KPI card is refused.

### `mailgate/report/layout.py`

**What it is:** places visuals on a 1280 × 720 page: a slicer rail on the left, a row of KPI cards on top, and the charts in one to four boxes below. A test checks that nothing overlaps and that everything stays on the page.

### `mailgate/report/build.py`

**What it is:** turns a checked spec into the `SemanticModel` and `Report` objects that the Power BI writers from days 1–3 serialise.

**How it works:** every profiled table becomes a model table, with keys hidden and number formats from the column types. Relationships come from the foreign keys. A **Date** table covers the facts' years, with one active date relationship per fact. Measures get their DAX from `dax.py`, and visuals get their positions from `layout.py`.

---

## Part 7. Day 16: the report agent

### `mailgate/report/graph.py`

**What it is:** the report agent, a LangGraph graph: **profile → design → check → write → verify → record**.

**How it works, step by step:**
1. **profile**: reads the current tables and computes the dataset version.
2. **design**: the rules or the model choose; if the model fails, a note says the rules designed it.
3. **check**: the spec checker; refuses a report without KPIs.
4. **write**: writes `MailGate_Report.pbip` and `spec.json` into `output/reports/<dataset version>-<designer>/`.
5. **verify**: the offline Power BI checks from day 3 (Microsoft's JSON schemas, TMDL structure, field and DAX references).
6. **record**: saves the result in `mg.report_artifact` (once per dataset version and spec).

There is one graph thread per dataset version and designer. Running it again on the same data does nothing ("a report for this data already exists"), and a crash resumes from the last finished step. Every step that reads or writes goes through the tool registry and the permission file, like the ingestion agent.

### `mailgate/report/store.py`, `mailgate/report/factory.py`, `mailgate/report/__main__.py`

- **store**: records reports in `mg.report_artifact` (or in memory for tests), and finds the latest one.
- **factory**: builds the report agent for SQL Server or for tests, with the rules or the model designer.
- **command line**: `python -m mailgate.report generate [--designer llm|rules]` and `python -m mailgate.report latest`.

### Changes elsewhere for day 16

- `mailgate/agent/runner.py`: after a step that **loaded new rows**, the runner calls the report agent. If the report fails, the failure is written to the audit log; the loaded data stays loaded.
- `mailgate/agent/factory.py`: `sql_agent()` builds the ingestion agent together with the report agent. Both command lines use it.
- `mailgate/review/app.py` and `templates/base.html`: the review pages show the path of the latest report.
- `config/permissions.yaml`: four new tools: `profile_dataset`, `design_report`, `write_report` (may write only report files) and `record_report`.
- `mailgate/settings.py` and `.env.example`: `MAILGATE_REPORT_ON_LOAD`, `MAILGATE_REPORT_DESIGNER`, `MAILGATE_REPORTS_DIR`.

---

## Part 8. Day 17: the Streamlit fallback

### `mailgate/dashboards/data.py`

**What it is:** computes every card, chart and table of a spec in plain Python.

**How it works:** filters follow the links between tables like Power BI relationships. Choosing a Region filters sales through their dealership, and targets directly. A table that cannot reach the field (vehicles, for a region filter) is not filtered, which is also what Power BI does. Time measures (YoY %) use the latest year in the data, and the card says which years.

### `mailgate/dashboards/app.py`

**What it is:** the Streamlit page: one tab per report page, a slicer, KPI cards and charts. Run it with `python -m streamlit run mailgate\dashboards\app.py`. By default it reads the newest `spec.json` and the SQL Server in `.env`.

### `.streamlit/config.toml`

Makes Streamlit listen on 127.0.0.1 only and turns off its usage statistics.

---

## Part 9. Day 18: measuring

### `mailgate/bench/e2e.py`

**What it is:** the end-to-end benchmark. All 150 synthetic emails go through the real agent in memory, using the real matcher (rules, or rules plus the local model). An **eval-only** reviewer called "eval-bot" approves every batch exactly as shown and never edits. This is the worst case for data quality, so any wrong value that a person would have caught is counted.

**It measures:** time per email, time from approval to loaded, table and mapping accuracy, how many reviews need attention (the intervention rate, and why), loaded values compared with the ground truth, error rows held back, and the report after the last load.

### `mailgate/bench/report_eval.py` and `mailgate/bench/datasets.py`

**What they are:** the report benchmark on three datasets (automotive, automotive without targets, and a small retail schema), with both designers. KPI coverage compares the headline cards with a reference list written by the project, which is not an industry standard.

### `mailgate/bench/report_md.py` and `docs/evaluation_report.md`

**What they are:** `report_md` writes the evaluation report from the result files. It shows only what was measured. The manual-versus-automated comparison says **"Not measured"** until real stopwatch timings are written into `docs/manual_baseline.csv`.

---

## Part 10. Days 19 and 20: documentation, demo and the clean-copy check

- `docs/architecture.md`: both agents in one diagram, where the AI is used and how it is limited, and where each safety rule is enforced.
- `docs/demo.md` and `scripts/demo.ps1`: the demo in its own database, `MailGateDemo`, so your `MailGate` database is never touched. It stops for you to review in the browser, or with `-ApproveAs "Your Name"` approves everything under your name. Emails flagged as possible injection are rejected, never approved.
- `scripts/demo_steps.py`: two helper steps for the demo, kept in a file because Windows PowerShell 5.1 breaks quotes inside inline Python:
  - `reset` empties MailGate's own tables in the demo database, and refuses if the settings point at a different database
  - `approve-all` approves, rejects (possible injection) or dismisses (nothing staged) every waiting review in one process
- `scripts/seed_automotive.py`: now honours `--database` (before, the SQL file always used `MailGate`).
- `README.md`: updated for the full MVP.
- **Clean-copy check (day 20):** only the files git publishes were copied to an empty folder, installed into a new virtual environment and tested from there: all tests passed with SQL Server and Ollama running.
- **Demo rehearsal (day 20):** the second run of the demo found a bug (the cleanup step failed silently, so every email looked like a duplicate). The helper script above fixed it, and every step of `demo.ps1` now stops on an error.

---

## Part 11. Tests added in days 14–20

| Test file | What it checks |
|---|---|
| `tests/report/test_report.py` | Profile roles, dataset version, rules design, DAX text, Python values, the checker dropping bad visuals, layout without overlaps, verified and byte-identical projects using only visual types proven in Desktop, the AI designer limited to candidates (and falling back), one report per dataset version, permissions, a report after an approved load, and the two other schemas |
| `tests/dashboards/test_dashboard.py` | Cards and charts equal the data, filters follow the links, and the Streamlit app renders every page and the slicer |
| `tests/bench/test_report_md.py` | The evaluation report claims nothing that was not measured |
| `tests/agent/test_demo_steps.py` | The demo's bulk approval loads clean data, rejects possible injections and dismisses empty reviews; the reset refuses the wrong database |

---

## Part 12. Not built

- Publishing to the Power BI service (needs a license and a workspace).
- A live DAX check against a running Power BI Desktop.
- Opening each newly generated report in Power BI Desktop automatically. The PoC was opened by hand; new reports use the same formats and visual types, and pass the offline checks.
- Manual baseline timings: they need a person with a stopwatch.
- From earlier days: Gmail against a real account, a separate SQL login for the loader, SSO for the review website, automatic re-review when the database changed after approval.
