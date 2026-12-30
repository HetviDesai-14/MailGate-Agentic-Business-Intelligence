# MailGate

**MailGate reads business reports that arrive by email, puts the data into SQL Server after a person approves it, and then builds a Power BI report on its own.**

Many teams still get sales numbers as email attachments (Excel, CSV, PDF and others) and copy them into a database by hand. MailGate does that work, but a person stays in charge: nothing is read before someone approves the email, and nothing reaches the real tables before someone approves the rows.

It runs on your own computer. The AI part is a small local model (through Ollama), so no paid AI service is needed.

> **Status:** the 20-day MVP is finished. It was built and measured on a synthetic (made-up) dataset first, then tested live on a real Gmail account through the Gmail API, where it worked. It is a portfolio project, not hardened for production use.

---

## How it works

```mermaid
flowchart LR
  A[New email<br/>Gmail or .eml files] --> B[Sort the email<br/>rules + local AI]
  B --> C{{Email Review<br/>person approves}}
  C --> D[Read the files<br/>match columns to SQL]
  D --> E[(Staging table<br/>+ checks)]
  E --> F{{Data Review<br/>person approves}}
  F --> G[(SQL Server<br/>real tables)]
  G --> H[New Power BI report<br/>+ Streamlit version]
```

1. **Watch the mailbox.** Every minute MailGate looks for new emails, in Gmail or in a folder of `.eml` files. An email it has seen before is skipped.
2. **Sort each email.** It is marked Relevant, Irrelevant or Uncertain. Simple rules decide first; the local AI only looks at unclear emails, and only at the sender, subject, a short preview and the attachment names.
3. **Email Review (approval 1).** In a small local website, a person approves or rejects each email. Nothing inside an email is opened before this.
4. **Read and match.** Tables are read from the attachments or the email body. Each column is matched to a column of the SQL Server table (rules first, the AI for the hard ones).
5. **Staging and checks.** The rows go into a temporary staging table (for example `stg.Sale_stg`). Every value is checked: types, required values, allowed values, links to other tables, duplicates.
6. **Data Review (approval 2).** The person sees every problem, cell by cell, can fix or leave out rows, and approves. Only then are the rows loaded into the real table (for example `dbo.Sale`), all at once or not at all, and each row remembers which email it came from.
7. **Report.** After a load, MailGate picks KPIs and charts and writes a new Power BI project (`.pbip`) that opens in Power BI Desktop. The same report also runs in the browser with Streamlit.

**Safety rules built in:** email text is always treated as data, never as instructions to the AI. The AI never makes up values; a missing value stays an error for the person to decide. Every action is logged with the reviewer's name.

## What was tested

| Stage | What was done |
|---|---|
| 1. Synthetic data | A made-up car-sales company: 5 regions, 25 dealerships, 2,000 customers, 400 vehicles, 12,000 sales. 150 test emails in 7 formats (Excel, CSV, PDF, JSON, XML, tables and plain sentences in the email body), with 103 planted data errors and 10 hidden prompt-injection attempts. |
| 2. Automated tests | 240 tests: reading files, matching, checks, both approvals, loading, the review website, Power BI files and more. |
| 3. Power BI | The proof-of-concept projects were opened and refreshed in Power BI Desktop with no errors. Reports written by MailGate pass the same offline checks against Microsoft's published file schemas. |
| 4. Real Gmail | Connected to a real Gmail account through the Gmail API (Google Cloud, OAuth sign-in). New report emails were picked up and classified in real time. Reports sent as an Excel file and as a PDF were both read and processed. |

Results on the synthetic test emails, with the local model `qwen3.5:4b`:

- 136 of 140 test emails sorted correctly, 0 data emails lost (the other 4 went to a person as Uncertain)
- 103 of 103 planted data errors caught, 0 false alarms
- 111 of 121 tables had every column matched to the right SQL column
- the generated report: 3 pages, 19 visuals, checked and valid

These numbers come from the project's own synthetic data, so they show that the parts work together, not real-world accuracy. Full details: [docs/evaluation_report.md](docs/evaluation_report.md).

## Folders

| Folder | What it does |
|---|---|
| `mailgate/` | The application code (details below) |
| `config/` | `models.yaml`: which AI model does which job. `permissions.yaml`: which agent step may use which tool. `theme.json`: Power BI colours |
| `sql/` | The SQL Server tables for the car-sales data |
| `migrations/` | Creates MailGate's own tables: `mg` (emails, reviews, lineage, audit log) and `stg` (staging) |
| `scripts/` | `seed_automotive.py` fills the database with synthetic data. `demo.ps1` runs the whole demo. `check_tables.sql` shows what is waiting in staging and what reached the real table. `video/` makes the demo video |
| `poc/` | The first Power BI proof of concept |
| `tests/` | Automated tests (pytest) |
| `docs/` | Architecture, demo guide, evaluation report, daily progress, plain-language guides |
| `vendor/fabric-schemas/` | Microsoft's published Power BI file schemas, used to check generated files |
| `.streamlit/` | Streamlit settings (local only, no usage statistics) |

Inside `mailgate/`:

| Folder or file | What it does |
|---|---|
| `agent/` | The LangGraph agent: the steps, the two approval pauses, saved progress, retries, the `watch` command |
| `ingest/` | Reads emails from Gmail or `.eml` files; skips emails and attachments it has already seen |
| `triage.py` | Sorts emails into Relevant, Irrelevant or Uncertain |
| `guard.py` | Looks for hidden instructions (prompt injection) in emails and files |
| `extract/` | Reads tables from Excel, CSV, PDF, JSON, XML and the email body; `freetext.py` reads rows written as sentences |
| `preprocess/` | Strict date and number parsing (reports "unclear" instead of guessing) |
| `mapping/` | Decides which table a file belongs to and matches its columns |
| `llm/` | One place for all AI calls; the model can be changed in `config/models.yaml` |
| `schema/`, `staging/` | Read the SQL Server tables and create the `stg` staging tables |
| `validate/` | Checks every value and offers safe suggestions |
| `load/` | The only code that writes to the real tables: one transaction, with lineage |
| `review/` | The review website (Email Review and Data Review) |
| `report/`, `powerbi/` | Pick KPIs and charts, then write and check the Power BI project |
| `dashboards/` | The Streamlit version of the report |
| `synthetic/` | Makes the 150 synthetic test emails and their answer key |
| `bench/` | Benchmarks and the evaluation report |
| `settings.py` | Reads the settings from `.env` |

Made on your computer and never put in git: `.venv/`, `.env`, `secrets/`, `data/` (mailbox, saved email copies, agent state) and `output/` (reports, videos).

## What you need

- Windows with Python 3.12 or newer
- SQL Server 2022 Express or Developer (both free), with Windows sign-in
- ODBC Driver 18 for SQL Server
- [Ollama](https://ollama.com) with the model `qwen3.5:4b` (`ollama pull qwen3.5:4b`). Without Ollama, MailGate still runs on rules only: set `MAILGATE_PLANNER=rules`, `MAILGATE_EMAIL_CLASSIFIER=rules` and `MAILGATE_REPORT_DESIGNER=rules` in `.env`.
- Power BI Desktop (free), to open the generated report. Optional.

## Setup (once)

```powershell
git clone https://github.com/HetviDesai-14/MailGate-Agentic-Business-Intelligence.git MailGate
cd MailGate
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if this is blocked, use .\.venv\Scripts\python.exe instead of python below
pip install -e ".[dev,dashboard]"

copy .env.example .env               # then open .env and check MAILGATE_SQL_SERVER
python scripts\seed_automotive.py --server "localhost\SQLEXPRESS"   # creates the MailGate database with synthetic data
alembic upgrade head                 # creates the mg and stg tables
```

## Run it on the synthetic data

**Quickest way:** one script runs everything in a separate database called `MailGateDemo`, so your own data is not touched.

```powershell
.\scripts\demo.ps1 -Limit 12
python -m mailgate.review            # same PowerShell window; then open http://127.0.0.1:8000/
```

More options: [docs/demo.md](docs/demo.md).

**Step by step:**

```powershell
# 1. Make the 150 synthetic test emails (written to data\mailbox)
python -m mailgate.synthetic.emails --out data\mailbox

# 2. Start the watcher: it checks the mailbox every 60 seconds (Ctrl+C to stop)
python -m mailgate.agent watch --every 60

# 3. In a second terminal, start the review website: http://127.0.0.1:8000/
python -m mailgate.review
#    Type your name, approve emails in Email Review, then check and approve rows in Data Review.

# 4. See the change in SQL Server: staging rows before approval, real-table rows after
#    (works once the first sales email has been staged; sqlcmd comes with SQL Server)
sqlcmd -S .\SQLEXPRESS -d MailGate -E -i scripts\check_tables.sql

# 5. The Power BI report is written to output\reports\ after each load. Show its path, or make one now:
python -m mailgate.report latest
python -m mailgate.report generate

# 6. The same report in the browser
python -m streamlit run mailgate\dashboards\app.py
```

Open the `MailGate_Report.pbip` file in Power BI Desktop, sign in to SQL Server with your Windows account when asked, and click **Refresh**. The project files hold no data and no passwords; Desktop reads the data from your SQL Server.

Note: approving rows **loads them into the real tables** of the database named in `.env`. To try things safely, use the demo script or point `MAILGATE_SQL_DATABASE` at a copy.

## Run it on your Gmail

This is how the live test was done. It is free: a Google Cloud project with the Gmail API costs nothing at this size.

**1. Create the Google sign-in file (once)**

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and create a project.
2. Under **APIs & Services → Library**, turn on the **Gmail API**.
3. Under **OAuth consent screen**, choose **External** and add your own Gmail address as a **test user**.
4. Under **Credentials → Create credentials → OAuth client ID**, choose **Desktop app** and download the JSON file.
5. Make a folder called `secrets` inside the MailGate folder and save the file as `secrets\gmail_client_secret.json`.

**2. Prepare Gmail**

1. In Gmail, create the label `MailGate/Inbox`.
2. Create a Gmail filter that puts this label on your report emails (for example by sender, or "has attachment" plus a word in the subject).
3. MailGate only reads emails with this label. When it has finished an email, it swaps the label for `MailGate/Processed`, which it creates itself.

**3. Switch MailGate to Gmail**

```powershell
pip install -e ".[gmail]"
```

In `.env`:

```ini
MAILGATE_MAILBOX=gmail
MAILGATE_GMAIL_SOURCE=label
```

**4. Run it**

```powershell
python -m mailgate.agent watch --every 60
```

The first time, a browser window opens and asks you to allow access. After that, the sign-in is saved as `secrets\gmail_token.json` and the watcher checks Gmail every 60 seconds. Start the review website in a second terminal (`python -m mailgate.review`) and approve emails as they arrive.

Good to know:
- MailGate asks for the `gmail.modify` permission, the smallest one that can change labels. It never sends, deletes or trashes mail.
- While your Google app is in "Testing" mode, the sign-in ends after 7 days. Delete `secrets\gmail_token.json` and run the watcher again to sign in.
- To read a whole inbox instead of one label, use a mailbox that only receives reports, and set `MAILGATE_GMAIL_SOURCE=inbox` and `MAILGATE_GMAIL_INBOX_AUTHORIZED=true`. Without the second setting MailGate refuses to start.

## Secrets and settings

**Never commit secrets.** All of these are already listed in `.gitignore`.

| Secret | Where it goes | How you get it |
|---|---|---|
| Google sign-in file | `secrets\gmail_client_secret.json` | Downloaded from Google Cloud (see above) |
| Gmail sign-in token | `secrets\gmail_token.json` | Created by MailGate at the first sign-in |
| SQL Server user name and password (only if you don't use Windows sign-in) | `.env`: `MAILGATE_SQL_USER`, `MAILGATE_SQL_PASSWORD` | Your SQL Server login |
| OpenAI or Anthropic API key (only if you switch a role to a cloud model) | Environment variable `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` | From the provider; also install `pip install -e ".[openai]"` or `".[anthropic]"` |

If a secret is ever committed by mistake, delete it at the provider (for Google: delete the OAuth client in Google Cloud) and make a new one. Removing the file from git is not enough.

Main settings in `.env` (the full list with comments is in [.env.example](.env.example)):

| Setting | Default | What it does |
|---|---|---|
| `MAILGATE_SQL_SERVER` | `localhost\SQLEXPRESS` | Your SQL Server |
| `MAILGATE_SQL_DATABASE` | `MailGate` | The database to load into |
| `MAILGATE_MAILBOX` | `local` | `local` = `.eml` files in `data\mailbox`, `gmail` = Gmail |
| `MAILGATE_GMAIL_SOURCE` | `label` | `label` = only emails labelled `MailGate/Inbox`, `inbox` = the whole inbox |
| `MAILGATE_GMAIL_INBOX_AUTHORIZED` | `false` | Must be `true` before `inbox` mode will run |
| `MAILGATE_EMAIL_REVIEW` | `true` | Each new email waits for Email Review before anything is read |
| `MAILGATE_EMAIL_CLASSIFIER` | `llm` | `llm` = rules, then the local AI; `rules` = rules only |
| `MAILGATE_PLANNER` | `llm` | How tables and columns are matched: `llm`, `rules` or `exact` |
| `MAILGATE_LLM_FIXER` | `false` | Let the AI choose correction suggestions (off: it was wrong too often) |
| `MAILGATE_REPORT_ON_LOAD` | `true` | Write a new Power BI project after each load |
| `MAILGATE_REPORT_DESIGNER` | `llm` | `llm` = the AI picks from safe chart options, `rules` = rules only |

To use another AI model, change its line in [config/models.yaml](config/models.yaml). No code changes are needed.

## Tests and benchmarks

```powershell
python -m pytest                                    # 240 tests; SQL Server and Ollama tests skip if those are not running
python -m mailgate.bench.email_eval --classifier llm
python -m mailgate.bench.mapping_eval --planner llm
python -m mailgate.bench.validation_eval
python -m mailgate.bench.e2e --planner llm
python -m mailgate.bench.report_md                  # rewrites docs\evaluation_report.md from the results
```

## Limits

- The accuracy numbers come from synthetic data that the rules were built on. Real emails from real senders will be harder.
- The time a person saves (manual versus automatic) has not been measured yet.
- The review website is for one person on one computer. The reviewer name is a label, not a login.
- Scanned PDFs (images) are not read; there is no OCR.
- Publishing to the Power BI online service is not built (it needs a paid license).

## More documents

- [docs/architecture.md](docs/architecture.md): how the parts fit together, and where the AI is and is not used
- [docs/EMAIL_CLASSIFICATION_AND_APPROVAL.md](docs/EMAIL_CLASSIFICATION_AND_APPROVAL.md): email sorting, the watcher and Email Review, in simple words
- [docs/demo.md](docs/demo.md): the demo script
- [docs/evaluation_report.md](docs/evaluation_report.md): all measured results
- [docs/progress.md](docs/progress.md): what was built on each day
- [docs/DAY_1_TO_DAY_7.md](docs/DAY_1_TO_DAY_7.md), [docs/DAY_8_TO_DAY_13.md](docs/DAY_8_TO_DAY_13.md), [docs/DAY_14_TO_DAY_20.md](docs/DAY_14_TO_DAY_20.md): every file explained, day by day

## Tech stack

Python · LangGraph · Ollama (local AI model) · SQL Server 2022 · SQLAlchemy and Alembic · FastAPI (review website) · Power BI project files (TMDL, DAX, PBIR) · Streamlit · Gmail API (Google Cloud, OAuth) · pytest

## License

MIT (see [LICENSE](LICENSE)). The files in `vendor/fabric-schemas/` are Microsoft's published schemas and keep their own terms (see [vendor/fabric-schemas/README.md](vendor/fabric-schemas/README.md)).

All data in this project is synthetic. Any resemblance of generated names to real people, companies or vehicles is a coincidence.
