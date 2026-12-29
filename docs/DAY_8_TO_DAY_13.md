# MailGate: Day 8 to Day 13, explained simply

This guide follows [DAY_1_TO_DAY_7.md](DAY_1_TO_DAY_7.md). It explains every file added or changed in **plan days 8 to 13**: what the file is for, how it works step by step, why it was built that way, and how it connects to the other files.

- Days 8–10 (checking rows, the agent, the local AI model) were built on **26 December 2026**.
- Days 11–13 (reading free text, suggestions, the review website, loading into the real tables) were built on **27 December 2026**.

At the end of day 13, the **ingestion part of MailGate works from start to finish**: an email comes in, its data is checked, a person reviews it on a web page, and only approved rows go into the real SQL Server tables, with a record of where every row came from.

---

## Part 1. What changed, in one minute

At the end of day 7, MailGate could read emails, pull tables out of them, catch tricks, and put rows into a **waiting area** (the staging tables). Nothing decided whether the rows were right, nobody could approve them, and nothing reached the real tables.

Days 8 to 13 added the rest of the ingestion path:

| Day | What was added | In simple words |
|---|---|---|
| 8 | Validation engine | Checks every waiting row against the real table rules |
| 9 | The LangGraph agent | Runs each email through all the steps and **stops to wait for a person** |
| 10 | Local AI model for matching | Guesses which table and columns a file belongs to, but only where the rules are unsure |
| 11 | Free-text reading and suggestions | Reads rows written as sentences, and suggests fixes that code can check |
| 12 | Review website | A local web page where a person edits, excludes, remaps, approves or rejects |
| 13 | Loader with lineage | Writes approved rows into the real tables in one safe step, and records where each row came from |

---

## Part 2. The big picture after day 13

```
 Email (.eml file or Gmail)
   │
   ▼
 ingest ─ already seen? ──yes──► finish (nothing to do)
   │ no
   ▼
 analyse: pull out tables ─► trick check ─► which table? which columns?
   │                          (rules first, local AI only for gaps)
   │      no table found? ─► free-text reader (local AI copies values; code checks each one)
   ▼
 stage: write rows to the waiting area ─► check every row ─► suggestions ─► version 1
   │
   ▼
 review: STOP. Wait for a named person.        ◄────────────┐
   │   (review website or command line)                     │
   ▼                                                        │
 decide: approve / reject / edit cells / exclude rows / remap columns
   │        edit or remap = new version ────────────────────┘
   ▼
 load: re-check the approval ─► one transaction ─► real dbo tables + lineage + ledger
   │
   ▼
 finish
```

Every arrow that changes something goes through the **tool registry**, which checks a permission file and writes an audit line.

---

## Part 3. Why it was built in this order

1. **Checking first (day 8).** Nothing should be approved, or even shown to a person, before the computer has checked what it can. The checker had to exist before the agent that uses it.
2. **The agent with a stop (day 9).** The workflow and the human stop were built with a simple "exact names" matcher and no AI. This showed the safety parts (stop, approval rules, audit, permissions) work without any model.
3. **AI only where needed (day 10).** The model was added last, behind the rules, so it could be measured against the rules alone.
4. **Free text and suggestions (day 11).** These are the riskiest AI jobs, because they touch the actual values. They were built with strict checks: every value must be found in the email, and every suggestion must pass the checker again.
5. **Review website (day 12).** Once the agent could accept edits, remaps and approvals, a page was built on top. The page has no logic of its own: it calls the same agent actions as the command line.
6. **Loader last (day 13).** Writing to the real tables is the only step that can damage real data, so it came after everything that protects it.

---

## Part 4. New words

| Word | Meaning |
|---|---|
| **Validation** | Checking a value against the rules of its column: type, length, allowed values, links to other tables |
| **Issue** | A problem found by validation. An *error* stops the row from loading; a *warning* lets it load but asks a person to look |
| **Fix** | A change the code makes by itself, only when it can prove the change is right (for example "cash" → "Cash") |
| **Suggestion** | A proposed change the code is *not* sure about. It is shown to the reviewer and never applied unless the reviewer clicks it |
| **Reference data** | Rows already in the real tables. Used to check links (does dealer 7 exist?) and duplicates |
| **Lookup** | Turning a name into a key, for example "Northside Motors" → DealershipID 7, only when exactly one dealer has that name |
| **Graph / node** | LangGraph runs a workflow as a graph. Each box (ingest, analyse, stage, review, decide, load, finish) is a node |
| **Thread** | One run of the graph. MailGate uses one thread per email |
| **Checkpoint** | A saved copy of a thread's state after each node. If the computer restarts, the thread continues from there |
| **Interrupt** | The LangGraph feature that stops a thread and waits for an answer from outside (here: the reviewer) |
| **Version** | Each time staged rows change (edit, exclude, remap), a new numbered version is made. Only the newest can be approved |
| **Content hash** | A fingerprint of the exact staged rows and mapping. An approval must quote it, so a person approves exactly what they saw |
| **Tool** | A function that changes something (writes staging, loads rows). The agent can only change things through tools |
| **Permission file** | `config/permissions.yaml`. It says which node may call which tool, and which tools need a person |
| **Audit log** | A table (`mg.audit_log`) with one line per tool call and node run: who, what, result, how long |
| **Structured output** | The AI must answer by filling a fixed form (a Pydantic model). Anything that does not fit the form is thrown away |
| **Verbatim** | Word for word. A free-text value is kept only if it appears in the email exactly as written |
| **Transaction** | A group of database changes that all happen or none happen |
| **Ledger** | `mg.load_ledger`: one line per loaded batch and version. It stops the same batch from loading twice |
| **Lineage** | `mg.lineage` plus the `_mg_batch_id` / `_mg_source_row` columns: for every loaded row, which email, file, row, version and fixes it came from |
| **CSRF token** | A secret number in each form, so another website cannot send clicks to the review page |
| **CSP** | Content Security Policy: a header that tells the browser this page may not run any scripts or load outside files |

---

## Part 5. Day 8: checking every row

The waiting-area tables store everything as text. Day 8 turns that text into real values and checks each one against what the real table allows.

### `mailgate/validate/engine.py`

**What it is:** the validator. It looks at every staged row and decides: valid, warning, or error.

**How it works, step by step:**
1. For each column, it finds the rule of the real column (from the reflected schema in `mailgate/schema/reflect.py`).
2. It parses the text with the strict parsers in `mailgate/preprocess/parsing.py`. A value is accepted only if there is exactly **one** reading. "03/04/2026" could be 3 April or 4 March, so it becomes an *ambiguous date* issue instead of a guess.
3. It checks: required, length, number range, decimal places, allowed values (`CHECK (PaymentType IN (...))`), bounds (`> 0`), first-of-month dates.
4. For link columns (foreign keys), it checks the key exists in the reference data. If the file has a name instead of a key (a dealer name, a VIN), it does a **lookup**, and accepts it only when exactly one row matches.
5. It looks for duplicates inside the file (same primary key twice) and for rows that already exist in the database (*already in DB*).
6. It makes only the fixes it can prove: letter case of an allowed value, or a single exact lookup match. Each fix is written down.
7. Everything else becomes an issue with a severity, a type, the column, the value and a short explanation. If a close spelling exists, it adds a hint.

**Why:** a person should spend time only on real problems. And the code must never "fix" something it is not sure about.

**Connects to:** `reference.py` (existing rows), `schema/reflect.py` (rules), `preprocess/parsing.py` (strict parsing), `validate/suggest.py` (turns hints into checked suggestions), the agent's `validate_batch` tool, the loader (which validates again just before loading).

**Changed on day 11–13:** `staging_errors()` now keeps lists (the candidate values) as lists, instead of turning them into text.

### `mailgate/validate/reference.py`

**What it is:** a reader for rows already in the real tables.

**How it works:** `SqlReference` reads a table from SQL Server the first time it is needed and keeps it in memory. `MemoryReference` holds the same thing without a database (used by tests and benchmarks). Both build indexes on demand, for lookups like "which DealershipID has this name?". Names are compared without caring about upper/lower case or extra spaces.

**New on day 13:** `invalidate()` throws away the cached rows. The loader calls it after writing, and before its final re-check, so it always sees the current database.

**Why:** checking links and duplicates needs the real rows. Whole tables are read because the biggest one has 12,000 rows; a production system would read only the keys it needs.

### `mailgate/schema/snapshot.py` and `tests/fixtures/dbo_schema.json`

**What it is:** a saved copy of the real table rules, as JSON.

**How it works:** `save()` writes the reflected schema to a file; `load()` reads it back into the same objects. A test compares the file with the live database, so the copy cannot quietly go out of date.

**Why:** the validator, the matcher and most tests can run without SQL Server.

### `mailgate/mapping/base.py`

**What it is:** the agreement between the agent and anything that decides "which table, which columns".

**How it works:** a `TablePlanner` takes an extracted table and returns a `TablePlan`: the target table (or none), the column mapping, a confidence, and which columns are uncertain. `sender_key()` and `template_key()` make stable keys (sender address, set of headers) used to save and reuse mappings a person confirmed.

**Why:** the agent does not care *how* the plan is made. The exact-name planner, the rules planner, the AI planner and the test planner can all be swapped.

### `mailgate/bench/truth.py`

**What it is:** helpers that turn the ground-truth labels (`labels.json`) into the objects the pipeline uses.

**How it works:** `TruthPlanner` plans tables from the labels, so tests and benchmarks can check the agent, the validator or the loader without depending on how good the matcher is. It is for evaluation only, never for real runs.

### `mailgate/bench/validation_eval.py`

**What it is:** a benchmark for the validator.

**How it works:** it takes every data email, uses the correct column mapping, runs the validator, and compares the issues found with the errors planted by the generator. `--live` uses SQL Server instead of the saved copy.

**Result:** 103 of 103 planted errors found, no false alarms, and none of the 1,990 clean rows rejected.

---

## Part 6. Day 9: the agent that stops for a person

### `mailgate/agent/graph.py`

**What it is:** the heart of the agent: the LangGraph workflow.

**How it works, node by node:**
1. **ingest**: saves the raw email, records it in the ledger, and stops if it was seen before.
2. **analyse**: pulls tables out of the email (`extract/`), runs the trick check (`guard.py`), and asks the planner which table and columns each table belongs to. If no table is found, it tries the free-text reader (day 11).
3. **stage**: writes the rows to the waiting area, validates them, adds suggestions, and creates version 1 of a review batch.
4. **review**: calls `interrupt()`. The thread stops here and is saved. Nothing before the stop changes anything, because LangGraph runs this node again when it resumes.
5. **decide**: reads the reviewer's answer. It needs a real name (never "agent"), and the current version. If the trick check flagged the email, the reviewer must say they saw the warning. Then:
   - **approve**: must quote the exact version and content hash;
   - **reject**: with an optional comment;
   - **edit**: change cells, exclude rows or include them again; this re-stages the rows and makes a **new version** (day 12);
   - **remap**: choose different source columns; also a new version, and earlier cell edits are dropped (day 12).
6. **load** (day 13): for every approved batch, in the right order (parents before children), calls the loader.
7. **finish**: sets the final status and marks the email as processed in the mailbox.

**Other parts of the file:**
- `Services`: everything the graph needs (stores, planner, loader, free-text reader, fixer). Tests pass in-memory versions; real runs pass SQL Server versions.
- The tools (`ingest_message`, `write_staging`, `validate_batch`, `publish_version`, `extract_free_text`, `restage_batch`, `load_target` and others). Each one goes through the tool registry.
- `RetryPolicy(max_attempts=3)`: a node that fails for a short-lived reason (for example a database hiccup) is tried at most 3 times.

**Why:** a graph with a saved state makes the human stop real. The email can wait for days, the computer can restart, and the thread continues exactly where it stopped.

### `mailgate/agent/tools.py`

**What it is:** the tool registry.

**How it works:** every tool call goes through `ToolRegistry.call()`. It checks `config/permissions.yaml` (is this node allowed to call this tool?), checks that human-only tools are called for a person, times the call, and writes an audit entry: ok, error or denied. A denied call raises `PermissionDenied`.

**Why:** the rules about what the agent may do live in one readable file, not spread through the code.

### `config/permissions.yaml`

**What it is:** the rule book for tools.

**What it says:** for each tool, which nodes may call it and what it can change (nothing, MailGate's own tables, the waiting area, mailbox labels, or the real tables). `record_decision`, `save_mapping` and `restage_batch` need a person. `load_target`, the only tool that writes the real tables, can only be called from the **load** node and needs an approval.

**Changed on day 11–13:** added `extract_free_text`, `restage_batch` and `load_target`; `extract_tables`, `validate_batch` and `publish_version` may now also be called from **decide** (for edits and remaps).

### `mailgate/agent/audit.py`

**What it is:** the audit log.

**How it works:** an `AuditEntry` has the thread, node, tool, actor (agent or the reviewer's name), action, outcome, time taken and a short detail. Arguments are stored only as a hash, so no email content is copied into the log. `SqlAudit` writes to `mg.audit_log`; `MemoryAudit` keeps entries in memory for tests.

### `mailgate/agent/stores.py`

**What it is:** where the agent keeps its own records, with a memory version and a SQL Server version of each.

**How it works:**
- `ControlStore`: email status, review batches and their versions, approvals and rejections, and mappings a person confirmed. `approve()` refuses unless the status is "waiting for review", the version is the newest, and the content hash matches.
- `StagingStore`: writes and reads the waiting-area rows and their status.

**Why:** the graph does not know if it is talking to memory or SQL Server. Tests run fast in memory; the SQL Server test runs the same code against the real database.

### `mailgate/agent/runner.py`

**What it is:** the class that drives the graph from outside: `Agent`.

**How it works:** `submit()` starts one thread for one email (keyed by its Message-ID), `run()` goes through a mailbox, `pending()` lists threads waiting for a person, `waiting()` returns what the reviewer should see, `resume()` sends the reviewer's answer, `retry()` continues a failed thread. A thread that fails after retries is a **dead letter**: marked FAILED and logged, so the next email still runs.

**Changed on day 13:** the summary of each batch now includes the version, excluded rows, load result and error.

### `mailgate/agent/__main__.py`

**What it is:** the command line: `python -m mailgate.agent run | pending | show | approve | reject | dismiss | retry`. It was the review tool before the website existed, and it still works.

### `mailgate/agent/factory.py`

**What it is:** builds `Services` for real runs (`sql_services`) and for tests (`memory_services`).

**Changed on day 11–13:** adds the loader (SQL or memory), the free-text reader (when the AI planner is on) and the AI fixer (only if `MAILGATE_LLM_FIXER=true`).

### `mailgate/mapping/exact.py`

**What it is:** the simplest planner: a table matches only if its headers equal the real column names (ignoring case, spaces, underscores and dashes).

**Why:** it lets the agent run without any AI, and it is the floor that the smarter planner is measured against.

### Small changes on day 9

- `mailgate/ingest/idempotency.py`: the raw store accepts only SHA-256 names, so text from an email can never become part of a file path.
- `mailgate/ingest/mailbox.py`: a way to mark an email as processed by its ID; the Gmail token file is saved readable only by its owner.
- `mailgate/staging/mapping.py`: a small helper used by the agent.
- `mailgate/settings.py`: where the agent's saved state lives (`data/state/`).

---

## Part 7. Day 10: the local AI model, only for the gaps

### `mailgate/llm/factory.py`

**What it is:** the only way MailGate talks to an AI model.

**How it works, step by step:**
1. `config/models.yaml` says which provider and model each job (role) uses. The default is a local model through Ollama.
2. `StructuredLLM.ask()` sends instructions plus the email content. The email content is wrapped in `<untrusted_data>` markers, and anything inside that looks like those markers is removed, so the email cannot "close" the box and add its own instructions.
3. The model must answer by filling a Pydantic form. If the answer does not fit, it is thrown away. It is never repaired.
4. No tools are ever given to the model. It can only answer.
5. Every call is logged in `mg.llm_call_log`: role, model, time, tokens, whether the answer was valid, and any error.
6. If the model cannot be reached, the answer is "no answer", and the rules and the reviewer carry on.

**Changed on day 11:** a cap on how many words (tokens) the model may write (`max_output_tokens`), so a slow model cannot run for many minutes.

**Why:** swapping the model (another local model, or a cloud model if allowed) is a change in one YAML file, not in the code.

### `config/models.yaml`

**What it is:** which model does which job: classifier, mapper, extractor, fixer and the planned report designer. It also sets the time limit, temperature 0, a fixed seed and the output cap. The extractor gets a larger cap (3,072 tokens) because it writes whole rows.

### `mailgate/mapping/matcher.py`

**What it is:** the rules-first planner, with the AI model only for gaps.

**How it works, step by step:**
1. For every target table and column, it collects evidence from the **headers** (similar words, prefixes like "Cust" ≈ "Customer", generic synonyms like "No" ≈ "ID") and from the **values**:
   - values that are all allowed values of a column (Cash/Loan/Lease) point to that column;
   - numbers that exist as keys in a linked table point to that link column;
   - text that matches names or codes in a linked table becomes a lookup;
   - lengths, codes and types add more evidence.
2. It picks the table with the best score. If unsure, it asks the model to choose, but the model may only answer with a real table name or "none".
3. It maps columns. For a target column the rules cannot fill with confidence, it asks the model which source header fits, but the model may only answer with a real header. The answer is used only if the values fit the column.
4. Columns filled by the model are marked **uncertain**, so the reviewer sees them.

**Why:** rules are fast, repeatable and explainable. The model helps where the rules have no evidence, like a header "Rebate" for DiscountAmount.

### `mailgate/bench/mapping_eval.py`

**What it is:** the benchmark for table and column matching, comparing `exact`, `rules` and `llm` planners on the labelled mailbox.

**Result:** table choice 0.992 (rules) and 1.000 (rules + model); tables fully right 87/120 (rules) and 111/121 (rules + model). The model was asked 65 times, every answer was valid, median 5.7 seconds.

### Small changes on day 10

- `mailgate/preprocess/parsing.py`: a 6-digit number like an invoice number is no longer read as a date.
- `mailgate/settings.py` and `.env.example`: `MAILGATE_PLANNER` (`llm`, `rules` or `exact`).
- `tests/llm/fakes.py`: a fake model for tests, so tests do not need Ollama.

---

## Part 8. Day 11: reading sentences, and safe suggestions

### `mailgate/extract/freetext.py`

**What it is:** the reader for data written as sentences, for example *"Sale 10234 on 3 March 2026 at Northside Motors, paid by cash, 24,500 EUR"*.

**How it works, step by step:**
1. **A cheap check first** (`looks_like_records`): the text must have at least two lines with at least three value-like pieces (numbers, dates, codes). Most emails ("lunch on Friday?") stop here and never reach the model.
2. **Which table?** The model chooses from the real table names or "none".
3. **Copy the values.** The model fills one form per row, with one field per column of that table. It is told to copy characters exactly, never calculate and never reformat.
4. **Code checks every value** (`find_whole`): the value must appear in the email as a whole value, not hidden inside a bigger one. "0" inside "2026" does not count. The email's own spelling is kept ("cash", not the model's "Cash").
5. A value that is not found is **dropped**, so the cell is empty and the validator reports it as missing. The model can never add a value that is not in the email.
6. The result is a normal table (format "prose") with notes like "values copied by the model and checked to appear verbatim in the source" and the source line numbers. From here it goes through the same planner, staging, validation and review as any spreadsheet.

**Why:** reading sentences needs judgement, but the values must come from the email, never from the model.

**Connects to:** `llm/factory.py` (structured calls), `agent/graph.py` (the `extract_free_text` tool, used when no table is found in the body or a PDF), the raw store (the result is saved there by hash so the graph state stays small).

### `mailgate/validate/suggest.py`

**What it is:** makes correction **suggestions** for the reviewer. It never changes data by itself.

**How it works, step by step:**
1. For each issue, it builds a **closed list of candidates**: the allowed values of the column, the five closest names in a linked table, or the two readings of an ambiguous date.
2. It picks a suggestion only by rules:
   - if the list is complete (all readings of a date, all allowed values) and exactly **one** candidate passes the validator, that one;
   - if other dates in the same column are clearly day-first or month-first, the matching reading;
   - otherwise, the validator's close-spelling hint.
3. Every suggestion is checked by running the validator again on that row with the new value. If it fails, it is not offered.
4. An optional AI fixer can choose from the same list, but it is **off by default** (`MAILGATE_LLM_FIXER=false`). In testing it chose wrong 6 times out of 15.
5. A suggestion appears as a button on the review page. Clicking it is a normal reviewer edit, recorded with the reviewer's name.

**Why:** the rule "never invent business values" covers fixes too. A wrong guess that looks right is worse than no suggestion.

### `mailgate/bench/freetext_eval.py` and `mailgate/bench/fix_eval.py`

**What they are:** benchmarks for the free-text reader and for suggestions, against the labels.

### Small changes on day 11

- `mailgate/preprocess/parsing.py`: whole numbers written with a number sign ("#555") are accepted.
- `mailgate/settings.py` and `.env.example`: `MAILGATE_LLM_FIXER`.
- `config/models.yaml` and `mailgate/llm/factory.py`: the output cap.

---

## Part 9. Day 12: the review website

### `mailgate/review/app.py`

**What it is:** a small website (FastAPI) where a person reviews staged data.

**Pages:**
- **`/`**: the list of emails waiting for review: subject, sender, tables, number of rows with errors, and a red tag if the trick check flagged it.
- **`/t/<thread>`**: one email. For each batch it shows the counts, how the columns were mapped (with uncertain columns marked), every row with a problem and the first clean rows, the issues in each cell, suggestion buttons, candidate buttons, a box to type a new value, and Exclude/Include buttons. At the bottom: a form to change the column mapping, and the agent's notes. If the email was flagged, a red box explains why.

**Actions (each is a form):** save your name, approve, reject, edit a cell (or accept a suggestion), exclude or include a row, remap columns, close a security-only review.

**How it works:** every action calls `Agent.resume()`, exactly like the command line. The page itself never writes to the database. So the same rules apply: a named reviewer, the newest version, the exact content hash, permissions and audit. A form shown for an old version cannot approve a newer one.

**Safety, and why:**
- It listens only on `127.0.0.1` (this computer), and refuses requests whose Host name is not `127.0.0.1` or `localhost`. This blocks a trick where a website points its own name at your computer.
- Every form carries a **CSRF token** that must match a cookie, so another website cannot send clicks.
- All email text is escaped before it is shown, so `<script>` in a subject appears as text.
- The page runs **no JavaScript**, and the **CSP** header forbids scripts, frames and outside files.
- The reviewer's name is a label for the record, not a login. For a shared server, a real sign-in (SSO) would go in front. This is written in the code.
- One action at a time (a lock), because the saved state is shared.

**Note:** the original plan said HTMX. Plain forms were used instead, so the page needs no JavaScript library from the internet.

### `mailgate/review/__main__.py`

**What it is:** starts the website against SQL Server: `python -m mailgate.review` (then open `http://127.0.0.1:8000/`).

### `mailgate/review/templates/` and `mailgate/review/static/review.css`

**What they are:** the HTML pages (`base.html`, `index.html`, `thread.html`) and the stylesheet. Jinja2 fills in the values and escapes them.

### Changes in `mailgate/agent/graph.py` for day 12

The **decide** node learned **edit** and **remap**:
- **edit**: change cells (`{row, column, value}`), exclude rows, include rows. The edited rows are written back to the waiting area (`restage_batch`, which needs a person), validated again, and published as a new version created by the reviewer. Each edit records the old value, new value, reviewer and version.
- **remap**: a new column mapping. The file is mapped again from the original table, validated, and published as a new version. A mapping that leaves out a required column is refused.

---

## Part 10. Day 13: loading into the real tables

### `mailgate/load/loader.py`

**What it is:** the only code that writes to the real `dbo` tables.

**How it works, step by step (`SqlLoader.load`):**
1. Open **one transaction** for the batch.
2. **Lock** the batch row, so two loaders cannot both pass the gate.
3. If the ledger already has this batch and version, return "already loaded" and change nothing.
4. **Re-check the approval:** status APPROVED, a named reviewer, the approved version, and the hash of what is staged *now* must equal the approved hash. If someone changed a row after approval, it stops.
5. **Validate again** against the current database. If a row that was fine at approval is now an error (for example someone else added the same key), it stops with "needs another review".
6. Skip rows with errors and rows the reviewer excluded. Rows already in the database count as "unchanged".
7. Insert the rows, parents before children, only with the columns that have values, so database defaults still apply. Each row gets `_mg_batch_id` and `_mg_source_row`.
8. Write one **lineage** line per row: table, key, batch, version, staging row, attachment hash, email, and the fixes, reviewer edits and transforms applied.
9. Write the **ledger** line and set the batch to LOADED.
10. **Commit.** If anything fails, everything is rolled back and the batch is marked FAILED, with the reason.

`MemoryLoader` does the same in memory for tests and benchmarks.

**Why:** this is the step that can damage real data, so it trusts nothing that happened earlier and checks again inside the transaction.

### Changes in `mailgate/agent/graph.py` for day 13

- New **load** node after **decide**. It loads approved batches in the order from `schema/topo.py` (parents first).
- If the loader refuses, the batch becomes FAILED with the reason. It is not retried automatically, because only a person can fix that.
- After loading, if other batches in the same email still wait, the thread goes back to **review**; otherwise to **finish**.

---

## Part 11. One email's journey after day 13

Take a sales report with one wrong payment type ("Spaceship" instead of "Lease"):

1. **ingest**: the email is new; it is saved and recorded.
2. **analyse**: a CSV table is found; the trick check is clean; the matcher picks `Sale` and maps the columns.
3. **stage**: the rows go to `stg.Sale_stg`. The validator marks one row as an error (*check violation*: "Spaceship" is not an allowed value). The suggester offers the allowed values as buttons. Version 1 is created.
4. **review**: the thread stops.
5. The reviewer opens `http://127.0.0.1:8000/`, enters their name, opens the email, clicks **Lease** on that cell.
6. **decide**: the row is re-staged, validated again (now valid) and saved as version 2, created by the reviewer. The page shows version 2.
7. The reviewer clicks **Approve version 2**.
8. **decide**: the approval quotes version 2 and its hash; the control store accepts it.
9. **load**: the loader locks the batch, re-checks the hash, validates again, inserts the rows into `dbo.Sale`, writes lineage (including "PaymentType changed from Spaceship to Lease by the reviewer on version 1") and the ledger, and sets LOADED.
10. **finish**: the email is marked done.

If the same email arrives again, step 1 stops it. If the load is replayed, the ledger answers "already loaded".

---

## Part 12. Tests added in days 8–13

| Test file | What it checks |
|---|---|
| `tests/validate/test_validate.py` | Every validation rule, lookups, duplicates, the planted-error benchmark, and that the saved schema matches the live one |
| `tests/validate/test_suggest.py` | Candidates, the rules for picking a suggestion, re-validation, and that a wrong AI choice is refused |
| `tests/agent/test_graph.py` | The stop for review, approval rules, restarts, retries, permissions, saved mappings, and loading after approval |
| `tests/agent/test_graph_sql.py` | The same on SQL Server, including a real load into `dbo` with lineage and ledger, a replay that changes nothing, and a full clean-up |
| `tests/agent/test_review_actions.py` | Edit makes a new version, an old version cannot be approved, exclude/include, accepting a suggestion, remap, and refusal of edits without a reviewer |
| `tests/llm/test_factory.py` | The untrusted-data box, invalid answers dropped, an unreachable model |
| `tests/mapping/test_matcher.py` | The rules, model answers limited to real names, uncertain columns flagged |
| `tests/extract/test_freetext.py` | The cheap check, word-for-word copying, whole-value matching, and a prose email going all the way to the real tables |
| `tests/load/test_loader.py` | Load once with lineage, replay, unapproved refused, changed rows refused, database changed refused, errors and exclusions skipped, defaults, and every loaded value equal to the ground truth |
| `tests/review/test_review_app.py` | Security headers, Host check, CSRF, reviewer name, fix-approve-load through the website, exclude and reject, remap, and escaping of hostile email text |

---

## Part 13. Which file uses which

| File | Uses | Used by |
|---|---|---|
| `validate/engine.py` | `schema/reflect.py`, `preprocess/parsing.py`, `validate/reference.py` | agent `validate_batch`, `validate/suggest.py`, `load/loader.py`, benchmarks |
| `validate/suggest.py` | `validate/engine.py`, `llm/factory.py` (optional) | agent `validate_batch`, `bench/fix_eval.py` |
| `mapping/matcher.py` | `mapping/base.py`, `validate/reference.py`, `llm/factory.py` | `agent/factory.py`, `bench/mapping_eval.py` |
| `extract/freetext.py` | `llm/factory.py`, `extract/models.py` | agent `extract_free_text`, `bench/freetext_eval.py` |
| `llm/factory.py` | `config/models.yaml`, LangChain | matcher, free-text reader, fixer |
| `agent/graph.py` | everything above, `agent/tools.py`, `agent/stores.py`, `load/loader.py` | `agent/runner.py` |
| `agent/tools.py` | `config/permissions.yaml`, `agent/audit.py` | `agent/graph.py` |
| `agent/runner.py` | `agent/graph.py`, LangGraph SQLite checkpoints | `agent/__main__.py`, `review/app.py`, tests |
| `review/app.py` | `agent/runner.py`, templates | `review/__main__.py` |
| `load/loader.py` | `validate/engine.py`, `agent/stores.py`, `staging/mapping.py` | agent `load_target` |

---

## Part 14. Not built yet

- **Days 14–16:** the report generation agent: profile the loaded data, pick KPIs and visuals, and generate a new Power BI project automatically after a load.
- **Day 17:** the Streamlit dashboard from the same report plan.
- **Day 18:** the end-to-end benchmark (manual vs automated time, how often a person had to step in, total time).
- **Days 19–20:** evaluation report, demo and polish.
- **Also not done:** running the Gmail reader against a real account; a separate database login for the loader; a real sign-in for the review website on a shared server; sending a batch back to review automatically when the database changed after approval (today it becomes FAILED with the reason).

---

## Part 15. How to run it

Everything below uses the SQL Server from day 4 (`localhost\SQLEXPRESS`) and Ollama with the model in `config/models.yaml`. Without Ollama, set `MAILGATE_PLANNER=rules` in `.env`.

```powershell
# once: install (adds the website libraries)
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 1. process the synthetic mailbox: data emails stop for review
.\.venv\Scripts\python.exe -m mailgate.agent run --limit 10

# 2. open the review website, then go to http://127.0.0.1:8000/
.\.venv\Scripts\python.exe -m mailgate.review

# 3. or review from the command line
.\.venv\Scripts\python.exe -m mailgate.agent pending
.\.venv\Scripts\python.exe -m mailgate.agent approve <thread> --reviewer "your name"

# benchmarks
.\.venv\Scripts\python.exe -m mailgate.bench.validation_eval
.\.venv\Scripts\python.exe -m mailgate.bench.mapping_eval --planner llm
.\.venv\Scripts\python.exe -m mailgate.bench.freetext_eval
.\.venv\Scripts\python.exe -m mailgate.bench.fix_eval --fixer rules

# tests
.\.venv\Scripts\python.exe -m pytest
```

Approving on the website or the command line **writes the rows into the real `dbo` tables**. To try it without touching your seeded data, use a copy of the database.
