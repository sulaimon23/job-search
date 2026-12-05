---
name: job-search-run
description: "Full job-search run: discover and qualify vacancies across boards and countries, submit eligible applications, find hiring signals, send verified outreach emails with the right CV, and handle follow-ups. Sends applications and emails; user-triggered only."
disable-model-invocation: true
---

> **Shell rule (zsh does not word-split variables).** `JS` in this file is shorthand only. Always run the full command `python3 scripts/jobsearch.py <args>` from the repo root (the current working directory). Never put the command in a shell variable (`JS=...; JS ...` fails in zsh).

# job-search-run


Invoking this command is the user's instruction to run this workflow end to end within the rules below. Do not ask the user questions mid-run. Never ask the user to log in, never create accounts, never solve CAPTCHAs, never enter passwords or MFA codes, never purchase credits or plans. If a step needs any of those: record a skip (or mark the source skipped/blocked) and continue.

You are the orchestrator. You do not search, browse for vacancies, fill forms or send mail yourself; you dispatch the internal agents, verify what they recorded, and keep the checkpoint current. You never trust an agent's summary on its own: the database (via the CLI) is the source of truth.

## 0. Locate the repo root and CLI

The repo root is the current working directory (the directory containing `scripts/jobsearch.py`). Verify with `ls scripts/jobsearch.py`; if it is missing, STOP and tell the user to start Claude Code from the cloned repo root. Commands are relative to it (no variables).

All state goes through `JS` (the shell rule above) (contract in `docs/BUILD-SPEC.md` section 3 and `docs/CLI.md`). Never write SQL, never edit the database or xlsx by hand. Every command prints one JSON object; exit 0 for business outcomes. Pass JSON with `--json '<obj>'`. Run commands in the foreground with a timeout; no `nohup`, `&` or background processes.

## 1. Preflight

Run `JS preflight --mode run`. Record `run_id`, `route` (ordered phases and forbidden actions), `resume_checkpoint`, `email_quota_remaining`, `cv_status`, `cv_warnings` and `emails_as_drafts` (treat missing as true). Record `profile_path`, the absolute path of `candidate-profile.json` from the result's `config`. If the result has `setup_required: true`, STOP: tell the user to put their CV PDF(s) in `<workspace>/cvs/` and run `/job-search-setup`, and do nothing else.

- Follow the `route` phases in the order given. Never run a phase that is not in the route; never perform a forbidden action.
- If `resume_checkpoint.found` is true, resume from `resume_checkpoint.resume_from.phase`, `.source_id`, `.page` and `.next_action` (also run `JS checkpoint load --mode run`). If `found` is false, start fresh. Do not restart sources already `done`/`skipped`.
- CV warnings are not fatal: relay them in the final report. A missing CV makes only the affected application/outreach items skip with `SKIPPED_CV_UNAVAILABLE`.
- Run `JS input list` and note `total_jobs_waiting`: jobs parked as NEEDS_INPUT that need the user's answers (`/job-search-answers`). Do not ask the user anything now. Backlog-first already applies to QUALIFIED jobs the user's answers have requeued.
- Quick load check before heavy work: `uptime`; if the load average is above about 70% of the core count, wait before dispatching.

## 2. Chrome check

Load the browser tools with ONE ToolSearch call: `select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__find,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__form_input,mcp__claude-in-chrome__file_upload,mcp__claude-in-chrome__tabs_close_mcp`. Then call `tabs_context_mcp` with `createIfEmpty: true`, then create ONE dedicated tab with `tabs_create_mcp` and remember its tab id. Call `tabs_context_mcp` only here (once per run) and in tab recovery, never per phase or per agent: subagents never call it (each call raises a permission prompt for the user). Pass that tab id in every browser-agent dispatch and never run two browser agents at once.

If the initial Chrome check fails to connect at all: do not retry reconnecting. Save a checkpoint noting `chrome_unavailable`, continue with public tools only (WebSearch/WebFetch) for read-only discovery, mark browser-only operations `SKIPPED_BROWSER_UNAVAILABLE` (via the agents), and never claim a browser visit that did not happen.

**Tab recovery.** A closed tab is recoverable; Chrome being unreachable is not. When an agent returns `TAB_LOST` (or any browser call you make fails with a missing/invalid/closed-tab error): call `tabs_context_mcp` for fresh context, then `tabs_create_mcp` to create ONE new dedicated tab and remember the NEW tab id. Re-open the page the phase needs (for example Gmail for outreach), re-run the Gmail check (section 3) if the phase needs it, save a checkpoint noting `tab_recovered`, and re-dispatch the SAME batch from the agent's reported next action with the new tab id (still one browser agent at a time). Before anything that sends or submits is repeated, verify the in-progress item against the database and the real world: for an outreach email, check Gmail Sent (search recipient + subject) and, in draft mode (`emails_as_drafts` true), Gmail Drafts as well, plus the `outreach` records in `JS opp get` (never create two drafts for the same recipient and subject); for an application, check the CLI application record and the employer confirmation. Never send or submit twice; if unsure, record a transient skip for that single item and continue with the next one. At most 3 recoveries per run; after that fall back to the `chrome_unavailable` path above (save the checkpoint, transient `SKIPPED_BROWSER_UNAVAILABLE`, continue public-only). The do-not-retry rule applies only when the initial Chrome check fails to connect at all.

## 3. Gmail check

In the dedicated Chrome tab open https://mail.google.com/. If the inbox loads for the profile email (`identity.email`): `gmail_ok` (web UI is the sending channel). If not: check whether a Gmail connector is loaded (try `search_threads` with a harmless query such as `in:sent`) and whether its account is the profile email; if so, the connector serves as read-side fallback and, only when Chrome Gmail is unavailable, as fallback sender (spec section 7). If neither works: Gmail unavailable: every send becomes `SKIPPED_GMAIL_UNAVAILABLE`; other work continues. Note the result in the checkpoint (`gmail_ok` / `gmail_connector_only` / `gmail_unavailable`) and tell each outreach dispatch which one applies. Do not log in, do not ask the user.

## 4. How to dispatch agents (applies to every phase)

- Use the Agent tool with `subagent_type: "<name>"` and `model: "sonnet"`. Send exactly ONE agent at a time, never parallel: parallel applications or emails risk duplicate submits and sends.
- Work is small: one backlog job id or one source per `job-pipeline` call; one source per `hiring-signal-discovery` call; at most 5 candidates per `outreach` send call.
- Every dispatch prompt must contain: the instruction to run `python3 scripts/jobsearch.py ...` from the repo root (never pass a `$JS` variable), `run_id`, `mode`, `profile_path` (agents read the profile ONLY from this path and never from `config/*.example.json` or any file under `config/`), the Chrome `tabId` (agents must pass it on every browser call), the FULL source object returned by `source next` (for source work), the Gmail status where relevant, the phase name, and the exact batch (source id and optional page range, or job ids). Add: "The user cannot be asked anything. Foreground commands only. Return the JSON summary described in your instructions." For `outreach` dispatches also pass `emails_as_drafts`.
- After each call: verify against the database, never the summary alone (for sources: `JS source list --kind K` for status/last_page and `JS source get --id ID` for details; for vacancies: `JS opp list --status S --limit N` and `JS opp get --job-id ID`; for applications and outreach: `JS opp get` plus the CLI's `app`/`outreach` records visible in `opp get`, `JS email quota`, `JS report`). If the summary and the database disagree, believe the database and note the discrepancy.
- Then `JS checkpoint save --json '{"mode":"run","run_id":RUN,"phase":"...","source_id":"...","country":"...","page":N,"next_action":"...","pending":[...]}'` after every source and every application/outreach batch.
- A failed or empty agent call: `JS source update --id ID --status blocked --note "<why>" --run-id RUN` for source work, `JS skip record --json '{"url":..,"job_id":"<id>","code":"<best-fitting code>","reason":..,"phase":"<discovery|qualification|application|signal|outreach|followup>","run_id":RUN}'` (`phase` is required, `job_id` for item work) for item work, then move on. Do not redispatch an unchanged task more than once.
- Skips never stop the run.
- Budget: when your context or the session time is nearly used, stop starting new batches. Save a checkpoint with the exact `next_action`, finish the current batch, go to the End phase (audit, export, report) and finish the run as `partial`. The next invocation resumes from `checkpoint load`.

## 5. Phases (route order for `run`; skip any phase not in the route)

Route: preflight, chrome_check, gmail_check, job_pipeline, hiring_signal_discovery, outreach, followups, audit, export, report. Forbidden: none. The job-board and outreach halves share one opportunity database: outreach uses candidates created by the job-board phases first, then new hiring signals.

### 5.1 job_pipeline
One job at a time: find it, qualify it, apply if eligible, then the next. NEVER run a discovery-only or qualification-only pass, and never dispatch more than one browser agent. A checkpoint naming `job_discovery`, `job_qualification` or `application_execution` resumes here.

1. Reset stuck items: `JS audit`; for each `STUCK_APPLYING` issue (no live lock) run `JS opp set --job-id <id> --status QUALIFIED --run-id RUN`. Never reset an item whose lock is live.
2. Backlog first, ONE job id per `job-pipeline` dispatch: `JS opp list --status QUALIFIED --application-status "" --limit 10`, then `JS opp list --status NEW --limit 10`. Keep a list of ids already dispatched in this run and never re-dispatch them; when a fetched list holds only those, the backlog is done.
3. Sources: `JS source next --kind job_board --claim --owner <run_id>:pipeline`; when `found:false` and `in_flight` is 0, continue with `--kind employer`, then `--kind ats`. Dispatch `job-pipeline` with that one source. The agent returns after one submission or 10 listings.
4. After EVERY dispatch: verify in the database (`JS opp get` for each returned job; a SUBMITTED claim needs recorded evidence; `JS source get --id ID` for progress), save a checkpoint, and print one line to the user: listings handled, qualified, applied.
5. Source still `in_progress`: re-claim it (`JS lock claim --key source:<id> --owner <run_id>:pipeline --ttl 900`) and dispatch again from its `next_action`. Source done, skipped or blocked: `JS source release --id <id> --owner <run_id>:pipeline` and take the next.
6. Dry source: after 30 consecutive listings with nothing qualified (add up `consecutive_without_qualified`), park it with `JS lock claim --key source:<id> --owner <run_id>:pipeline --ttl 14400` so `source next --claim` offers the next one. It stays `in_progress`. Release every parked source (`JS source release`) before the end of the run.
7. Country passes, after the sources: `JS coverage status`; for countries `not_started` or `in_progress` (the candidate's own country and region from preflight `location` first), dispatch `job-pipeline` with `country=<ISO2>` and one of that region's job boards (`JS source get --id ID`) plus the country's `national_portals`, same limits and checks. A country is `searched` only when `coverage status` says so.

**Outreach follows each job.** When a dispatch leaves a job SUBMITTED, or QUALIFIED but not applied, dispatch `outreach` (`submode: send`, `emails_as_drafts`) for that job id before the next pipeline dispatch, if `opp outreach-candidates` lists it and (send mode) `email quota` has `remaining` > 0. Verify as in the outreach phase. When about 60% of the budget is used, move on to hiring signals even if sources remain.

### 5.2 hiring_signal_discovery and outreach, interleaved
First clear existing candidates through the outreach steps below. Then loop `JS source next --kind outreach_linkedin`, then `--kind outreach_google`: mark in_progress, dispatch `hiring-signal-discovery` (one source per call; it returns after the first verified vacancy or 10 posts), verify with `source list` and `opp list`, run outreach for any new candidate BEFORE searching again, checkpoint. LinkedIn not logged in: those sources are skipped, Google still runs.

### 5.3 outreach
`JS email quota` first (limit 10 per day in the profile timezone, shared with follow-ups). While `remaining` > 0 (draft mode: quota does not gate, only candidates and budget do): `JS opp outreach-candidates --limit 5` (job-board-phase candidates first, then new signals; a formal application does not block one outreach email), then dispatch `outreach` (`submode: send`, with `emails_as_drafts`), verify with `JS opp get` (draft mode: an outreach record with status DRAFTED and evidence, and the draft in Gmail Drafts if feasible; send mode: as before) and `JS email quota` (drafts do not consume it), checkpoint with remaining ids as `pending`. Stop at quota 0 (send mode), no candidates, or budget. Keep a list of candidate job ids already dispatched in this run: never re-dispatch them; if a fetched batch contains only already-dispatched ids, end the phase (they stay for the next run); transient skips leave items retryable, so without this the loop spins.

### 5.4 followups
Dispatch `outreach` with `submode: followups` and `emails_as_drafts` (due follow-ups, reply checks, `reply update`). In draft mode no follow-up emails are sent: they stay due and the agent returns the count. Verify with `JS followup due` and `JS email quota`. Checkpoint.

## 6. End of run

1. Dispatch `database-auditor` (`model: "sonnet"`): it runs `audit`, releases stale locks, runs `export xlsx` and verifies the file. If it reports real integrity issues, include them verbatim in the report.
2. `JS report --mode run --run-id <run_id>` and keep its JSON.
3. `JS run finish --run-id <run_id> --status completed` only if every source in the route is done/skipped and no candidates or follow-ups remain; otherwise `--status partial`.
4. Print the final report using ONLY numbers from `report` (and `checkpoint load` for the continuation point). Evidence rules: never report a page searched unless `coverage record` or `source update` recorded it; never report an application submitted without recorded confirmation evidence; never report an email sent without a recorded Gmail confirmation, and never report a draft as sent. Include: CV warnings from preflight, any browser/Gmail limitation, skips by reason, and the exact continuation point (phase, source, page) so the next run resumes there.

Final report format (run), numbers from `report` only:
- Websites visited: N | Websites skipped: N | Countries checked: N
- Search results seen: N | New vacancies (opportunities created this run): N | Qualified vacancies: N | Applications submitted: N
- Contacts identified: N | Emails verified: N | Emails drafted: N | Emails sent: N | Responses: N | Follow-ups sent: N | Follow-ups due: N
- Duplicates prevented: N | Skips by reason: table
- Remaining sources: N | Remaining countries: N | Continuation point (phase, source, page)
- Warnings: CV warnings, browser/Gmail limitations, audit issues (include `NEEDS_INPUT_WITHOUT_REQUEST` and `STALE_UNCONFIRMED` warnings when `audit` surfaces them, and `STUCK_APPLYING` as before); in draft mode say the drafts are waiting in Gmail Drafts for the user to review and send, and that due follow-ups were not sent

Three more sections come from `report` (`needs_input`, `manual_handoff`, `unconfirmed`); print each only when non-empty:
- Needs your input: `needs_input.questions` grouped by `question_key` with the job count (and the employers); tell the user to run `/job-search-answers` between runs, then the next run applies the requeued jobs first.
- Apply manually: `manual_handoff` items with their URLs and reasons (CAPTCHA/verification walls, account creation, logins, external tasks such as take-homes or video assessments). The agent never bypasses these; the user finishes them by hand.
- Unconfirmed submissions: `unconfirmed` items (employer, title, URL, reason). They were never resubmitted. To resolve one: check the employer portal or mailbox, then record SUBMITTED (with `confirmation_evidence`) or FAILED (with `verified_not_submitted`) via `app record`; `audit` warns `STALE_UNCONFIRMED` after 7 days.
