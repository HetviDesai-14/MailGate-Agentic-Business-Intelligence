<#
.SYNOPSIS
  Reproducible MailGate demo in its own database (MailGateDemo): seed, migrate, ingest, review, report.

.DESCRIPTION
  Everything runs against a separate database and separate folders, so your own MailGate database and
  data are never touched:
    database  MailGateDemo (dbo tables are dropped and re-seeded on every run)
    state     data\demo\state      raw store  data\demo\raw      reports  output\demo\reports

  Steps:
    1. checks: Python venv, ODBC driver, SQL Server, Ollama (falls back to the rules planner without it)
    2. seed MailGateDemo and create the mg / stg schemas
    3. generate the synthetic mailbox (deterministic) and run the agent over the first -Limit emails
    4. either stop for you to review in the browser, or with -ApproveAs "<your name>" approve every
       waiting batch under your name (that is a human decision you make by running it); emails
       flagged as possible prompt injection are rejected instead, so they are never loaded
    5. after approvals load rows, the report agent writes a new Power BI project; its path is printed
       (with -ApproveAs, one report is generated after all approvals instead of one per load)

.EXAMPLE
  .\scripts\demo.ps1                                   # stops at review: then run the review UI
  .\scripts\demo.ps1 -Limit 20 -ApproveAs "Your Name"  # approve everything shown, then generate the report
#>
param(
  [string]$Server = "localhost\SQLEXPRESS",
  [string]$Database = "MailGateDemo",
  [int]$Limit = 12,
  [string]$ApproveAs = "",
  [ValidateSet("llm", "rules")][string]$Planner = "llm"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

Step "1. Checks"
if (-not (Test-Path $Py)) { throw "No virtual environment. Run: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e "".[dev,dashboard]""" }
& $Py -c "import pyodbc,sys; d=[x for x in pyodbc.drivers() if 'SQL Server' in x and 'ODBC Driver' in x]; print('ODBC:', d[-1] if d else 'MISSING'); sys.exit(0 if d else 1)"
if ($LASTEXITCODE -ne 0) { throw "Install ODBC Driver 18 for SQL Server." }
try { Invoke-RestMethod -TimeoutSec 3 http://localhost:11434/api/tags | Out-Null; Write-Host "Ollama: running" }
catch { if ($Planner -eq "llm") { Write-Host "Ollama: not reachable, using the rules planner and rules designer"; $Planner = "rules" } }

$env:MAILGATE_SQL_SERVER = $Server
$env:MAILGATE_SQL_DATABASE = $Database
$env:MAILGATE_STATE_DIR = Join-Path $Root "data\demo\state"
$env:MAILGATE_RAW_STORE_DIR = Join-Path $Root "data\demo\raw"
$env:MAILGATE_REPORTS_DIR = Join-Path $Root "output\demo\reports"
$env:MAILGATE_MAILBOX = "local"
$env:MAILGATE_MAILBOX_DIR = Join-Path $Root "data\mailbox"
$env:MAILGATE_PLANNER = $Planner
$env:MAILGATE_REPORT_DESIGNER = $Planner
$env:MAILGATE_REPORT_ON_LOAD = "true"

Step "2. Seed $Database on $Server and create the control and staging schemas"
Remove-Item -Recurse -Force (Join-Path $Root "data\demo") -ErrorAction SilentlyContinue
& $Py scripts\seed_automotive.py --server $Server --database $Database
if ($LASTEXITCODE -ne 0) { throw "seeding failed" }
& $Py scripts\demo_steps.py reset --database $Database
if ($LASTEXITCODE -ne 0) { throw "could not clear the demo control tables" }
& (Join-Path $Root ".venv\Scripts\alembic.exe") upgrade head
if ($LASTEXITCODE -ne 0) { throw "migration failed" }

Step "3. Synthetic mailbox and agent run (first $Limit emails, planner: $Planner)"
& $Py -m mailgate.synthetic.emails --out data\mailbox | Select-Object -Last 1
if ($LASTEXITCODE -ne 0) { throw "mailbox generation failed" }
& $Py -m mailgate.agent run --limit $Limit
if ($LASTEXITCODE -ne 0) { throw "agent run failed" }
& $Py -m mailgate.agent pending

if ($ApproveAs -eq "") {
  Step "4. Your turn: review in the browser"
  Write-Host "Run these in this window (the settings above stay set):"
  Write-Host "   $Py -m mailgate.review          then open http://127.0.0.1:8000/"
  Write-Host "After an approval loads rows, the report path is shown on the review page."
  exit 0
}

Step "4. Approving every waiting batch as '$ApproveAs' (possible injections are rejected)"
$env:MAILGATE_REPORT_ON_LOAD = "false"  # one report after all approvals instead of one per load
& $Py scripts\demo_steps.py approve-all --reviewer $ApproveAs
if ($LASTEXITCODE -ne 0) { throw "approving failed" }

Step "5. Report for the loaded data (designer: $Planner)"
& $Py -m mailgate.report generate | Select-String '"output_path"|"verified"|"designer"'
if ($LASTEXITCODE -ne 0) { throw "report generation failed" }
Write-Host "`nOpen the .pbip above in Power BI Desktop (sign in with Windows credentials, then Refresh),"
Write-Host "or see the same report in the browser:"
Write-Host "   $Py -m streamlit run mailgate\dashboards\app.py"
