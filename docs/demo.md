# MailGate demo

A reproducible walk through the whole pipeline: synthetic emails → review → SQL Server → a new Power BI project (and the same report in Streamlit).

The demo uses its **own database, `MailGateDemo`**, and its own folders (`data\demo\`, `output\demo\`). It never touches the `MailGate` database. Each run drops and re-seeds the `dbo` tables of `MailGateDemo` and clears its `mg` and `stg` tables.

## Requirements

- Windows, Python 3.12+, SQL Server 2022 Express or Developer with Windows authentication, ODBC Driver 18 for SQL Server
- `python -m venv .venv` and `.\.venv\Scripts\python.exe -m pip install -e ".[dev,dashboard]"`
- Optional: [Ollama](https://ollama.com) with `ollama pull qwen3.5:4b`. Without it, the demo uses the rules planner and the rules report designer.
- Optional: Power BI Desktop, to open the generated project

On the test laptop (16 GB RAM, 4 GB GPU) the unattended run of 12 emails took about 30 seconds with the rules planner and about 2 minutes with the local model, including seeding. If PowerShell refuses to run the script, start it with `powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1 ...`.

## Option A: review it yourself (recommended)

```powershell
.\scripts\demo.ps1 -Limit 12
```

1. **Checks**: virtual environment, ODBC driver, Ollama.
2. **Seed**: `MailGateDemo` with the synthetic automotive tables (5 regions, 25 dealerships, 2,000 customers, 400 vehicles, 12,000 sales, 180 regional targets), then the `mg` and `stg` schemas.
3. **Mailbox and agent**: the 150 synthetic emails are written to `data\mailbox`, and the agent processes the first 12. Data emails stop and wait for review; duplicates and irrelevant mail are closed automatically. `pending` lists what is waiting.
4. In the same PowerShell window (the script's settings stay set), start the review UI:

   ```powershell
   .\.venv\Scripts\python.exe -m mailgate.review
   ```

   Open `http://127.0.0.1:8000/`, enter your name, and open an email. Try:
   - a row marked **ERROR**: click a suggestion or candidate, or type a value, and see a new version appear
   - **Exclude** a row, then **Include** it again
   - **Change the column mapping** at the bottom of a batch
   - **Approve version N**. The rows are loaded into `MailGateDemo.dbo`, and the report agent writes a new Power BI project. Its path appears at the bottom of the page.
5. Open the `.pbip` in Power BI Desktop, sign in to SQL Server with Windows credentials when asked, and click **Refresh**.
6. The same report in the browser, without Power BI:

   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run mailgate\dashboards\app.py
   ```

## Option B: unattended

```powershell
.\scripts\demo.ps1 -Limit 20 -ApproveAs "Your Name"
```

This runs `scripts\demo_steps.py approve-all`, which approves every waiting batch exactly as shown, under the name you give (it is your decision, recorded under your name in `mg.audit_log`), then generates one report and prints its path. Emails flagged as possible prompt injection are rejected instead of approved, and rows with errors are never loaded, whoever approves.

## What to look at afterwards

```sql
USE MailGateDemo;
SELECT status, COUNT(*) FROM mg.review_batch GROUP BY status;            -- LOADED, ...
SELECT TOP 20 * FROM mg.lineage ORDER BY id DESC;                         -- where each loaded row came from
SELECT * FROM mg.load_ledger;                                             -- one row per loaded batch and version
SELECT TOP 50 ts, node, tool, actor, outcome FROM mg.audit_log ORDER BY id DESC;
SELECT designer, verified, output_path FROM mg.report_artifact;
SELECT COUNT(*) FROM dbo.Sale WHERE _mg_batch_id IS NOT NULL;             -- rows loaded by MailGate
```

## Benchmarks and the evaluation report

```powershell
.\.venv\Scripts\python.exe -m mailgate.bench.e2e --planner rules       # in memory, all 150 emails
.\.venv\Scripts\python.exe -m mailgate.bench.e2e --planner llm         # needs Ollama; slower
.\.venv\Scripts\python.exe -m mailgate.bench.report_eval               # report agent on 3 datasets
.\.venv\Scripts\python.exe -m mailgate.bench.report_md                 # writes docs\evaluation_report.md
```

To compare with manual work, time a person doing the same tasks by hand, write the minutes into `docs\manual_baseline.csv`, and run `report_md` again.

## Clean up

```sql
DROP DATABASE MailGateDemo;
```

and delete `data\demo\` and `output\demo\`.
