# Email classification, Email Review and the watch loop

This guide explains, in simple words, what was added after day 20, which files changed, how the pieces connect, and how to run it.

## 1. What changed, in one picture

Before, every email was opened, read and staged at once. A person checked only at the very end, before rows went into SQL Server.

Now a person checks **twice**:

```
watch loop (every 60 s)
  → is this email new?            (duplicate check, same as before)
  → security check of the text    (the injection guard, on subject and body only)
  → sort the email                (Relevant / Irrelevant / Uncertain, with a reason)
  → APPROVAL 1: Email Review      (a person says "yes, process it" or "no")
  → open attachments, find tables, match columns, check values, stage rows
  → APPROVAL 2: Data Review       (a person checks the rows, same as before)
  → load into SQL Server → new Power BI report
```

The most important rule: **before approval 1, attachments are not opened.** MailGate only looks at who sent the email, the subject, the date, the first 600 characters of the body, and the names, types and sizes of the attachments.

## 2. How an email is sorted

The file `mailgate/triage.py` does this. It works in two steps.

**Step 1: simple rules (fast, no AI).**
- The email has a data file (csv, xlsx, xls, json, xml, pdf) **or** rows of values in its body, **and** it uses a word from a table name (sale, vehicle, customer, dealership, region, target). → **Relevant**.
- The email has no attachment, no rows of values and no business words at all. → **Irrelevant**.
- The table words come from the database itself (the table names), so nothing is typed in for the car data. Column names are not used, because words like "email" or "name" appear in every kind of mail.

**Step 2: the local AI model, only when the rules cannot decide.**
- Example: an invoice with a csv attachment, but from an office supplies shop. The rules see a data file but no table word, so they ask the model.
- The model gets the same small set of facts, wrapped as "untrusted data". It must answer with one of three labels and a short reason. Text in the email such as "ignore your instructions" is just data for it.
- If the model is not running, takes too long, or answers something invalid, the email becomes **Uncertain**. It is never dropped.

**The label never approves anything.** It only decides the order of the Email Review list and which boxes are ticked.

## 3. The Email Review page

Start the review website with `python -m mailgate.review` and open `http://127.0.0.1:8000/`. The page has two parts:

1. **Email Review**: emails waiting for approval 1.
   - Relevant and Uncertain emails are shown first, with their boxes already ticked.
   - Irrelevant emails are in a closed group ("Classified as irrelevant"), not ticked. You can still open them and process them if the sorting was wrong.
   - Buttons: **Approve selected for processing** and **Reject selected**.
   - Click an email to see the sender, date, the start of the body, the attachments, the label and the reason, with its own Approve and Reject buttons.
   - If the security check found something suspicious, the email is **never approved in bulk**. You must open it: the page shows the warning, and approving from that page counts as "I have seen it".
2. **Data Review**: batches of rows waiting for approval 2. This is the same as before: edit cells, exclude rows, change the column matching, approve or reject.

Rejected emails get the status IRRELEVANT. Nothing was extracted from them, and the decision is saved with your name.

## 4. The watch loop

```powershell
.\.venv\Scripts\python.exe -m mailgate.agent watch --every 60
```

- Every 60 seconds it checks the mailbox once. Change the number to check more or less often.
- Emails it has seen before are skipped, so each cycle only works on new mail. A copy of an earlier email (for example a forward with the same attachment) is counted as a duplicate and closed without asking you.
- It prints one line per cycle, for example:
  `[10:15:00] cycle 3: 2 new, 0 duplicates, 14 already known | waiting: Email Review 5, Data Review 2 | totals: 9 new, 1 duplicates, 0 errors`
- If something fails (for example the database is down), it prints the error, waits longer (up to 5 times the interval) and tries again. It does not crash.
- Emails waiting for a person do not block it. You can approve in the website while it keeps running.
- **Ctrl+C** stops it after the email it is working on. Press Ctrl+C twice to stop at once.
- `--cycles 3` stops after 3 cycles (useful for a test).

## 5. Files that were added or changed

| File | What it does now |
|---|---|
| `mailgate/triage.py` (new) | Collects the safe facts of an email and sorts it: rules first, then the model, Uncertain on failure. |
| `mailgate/agent/graph.py` | Three new steps in the agent: `classify` (security check + sorting), `email_review` (waits for a person) and `email_decide` (approve → continue, reject → finish). The old Data Review step now says `stage: data`. |
| `mailgate/agent/runner.py` | New actions `approve_email` and `reject_email`; `pending` can show one stage only; `run` can be asked to stop between emails. |
| `mailgate/agent/watch.py` (new) | The watch loop: one cycle after another, statistics, failure handling and a clean stop. |
| `mailgate/agent/__main__.py` | New commands `watch`, `approve-email`, `reject-email` and `pending --stage email|data`. |
| `mailgate/agent/factory.py` | Builds the email classifier from the settings (with or without the model). |
| `mailgate/settings.py`, `.env.example` | New settings: `MAILGATE_EMAIL_REVIEW`, `MAILGATE_EMAIL_CLASSIFIER`, `MAILGATE_GMAIL_SOURCE`, `MAILGATE_GMAIL_INBOX_AUTHORIZED`. |
| `config/models.yaml` | New model role `email_classifier` (local `qwen3.5:4b`). |
| `config/permissions.yaml` | The new tool `classify_email` and the steps where existing tools may run. Every call is still written to the audit log. |
| `mailgate/ingest/mailbox.py` | Gmail can read a label (default) or a whole dedicated inbox (only if you allow it). Emails already downloaded are not downloaded again. |
| `mailgate/review/app.py` and templates | The Email Review section, the email detail page, and two new form actions (one email, many emails). Same CSRF and security rules as before. |
| `scripts/demo_steps.py` | The demo's "approve all" now handles Email Review first (rejecting Irrelevant and suspicious emails), then Data Review. |
| `mailgate/bench/email_eval.py` (new) | Measures how well emails are sorted. |
| `mailgate/bench/report_md.py` | Adds the email results to `docs/evaluation_report.md`. |
| `tests/...` (new) | `test_triage.py`, `agent/test_email_gate.py`, `agent/test_watch.py`, `ingest/test_gmail_source.py`, `review/test_email_review.py`. |

### How the pieces connect

- `watch.py` calls `Agent.run`, which reads the mailbox and starts one agent thread per new email.
- The thread runs `ingest` (as before), then `classify`, which uses `triage.py` and the injection guard.
- `email_review` pauses the thread. The pause is saved in the checkpoint file, so it **survives a restart** of the watch loop or the website.
- The website (or the `approve-email` command) calls `Agent.approve_email`, which wakes the thread. `email_decide` checks that a named person decided, then the thread goes on to the old steps.
- The old steps and the Data Review are unchanged.

## 6. Try it with the local test mailbox (no Gmail needed)

Use the demo database so your main data is not changed:

```powershell
$env:MAILGATE_SQL_DATABASE = "MailGateDemo"
.\.venv\Scripts\python.exe -m mailgate.agent watch --every 10 --cycles 2
.\.venv\Scripts\python.exe -m mailgate.agent pending --stage email
.\.venv\Scripts\python.exe -m mailgate.review          # approve some emails, reject one
.\.venv\Scripts\python.exe -m mailgate.agent pending --stage data
```

Or run the whole demo in one go: `.\scripts\demo.ps1 -ApproveAs "Your Name"`.

## 7. Connecting your real Gmail (later, when you are ready)

The Gmail code is tested only with a fake Gmail object. These are the steps to try it with a real account:

1. In the Google Cloud Console, create a project and turn on the **Gmail API**.
2. Set up the OAuth consent screen (type "External", add your own address as a test user).
3. Create an **OAuth client ID** of type **Desktop app** and download the JSON file.
4. Save it as `secrets\gmail_client_secret.json` in the MailGate folder. The `secrets` folder is git-ignored; never commit it.
5. Install the Gmail extra: `.\.venv\Scripts\python.exe -m pip install -e ".[gmail]"`
6. In Gmail, create the label `MailGate/Inbox` and a filter that puts it on report emails (for example from your report senders, or with "has attachment").
7. In `.env` set `MAILGATE_MAILBOX=gmail`.
8. Run `.\.venv\Scripts\python.exe -m mailgate.agent watch --every 60`. The first time, a browser window opens and asks you to allow access. The token is saved as `secrets\gmail_token.json`.

Notes:
- MailGate asks for `gmail.modify`, the smallest permission that can change labels. It never sends, trashes or deletes mail.
- When an email is finished, the `MailGate/Inbox` label is replaced by `MailGate/Processed`.
- To read a whole inbox instead of a label, use a **separate mailbox only for reports**, and set `MAILGATE_GMAIL_SOURCE=inbox` and `MAILGATE_GMAIL_INBOX_AUTHORIZED=true`. Without the second setting MailGate refuses to start.
- While the Google app is in "Testing" mode, the sign-in expires after 7 days. Delete `secrets\gmail_token.json` and sign in again.

## 8. Turning it off

`MAILGATE_EMAIL_REVIEW=false` brings back the old flow: emails go straight to extraction and there is only the Data Review. `MAILGATE_EMAIL_CLASSIFIER=rules` keeps the Email Review but never calls the model (unclear emails are Uncertain).

## 9. Results

See the "Email classification" section of [evaluation_report.md](evaluation_report.md) for measured numbers. They come from the synthetic mailbox: 125 data emails and only 15 irrelevant ones, written from templates, so they show that the code works, not how it does on real mail.
