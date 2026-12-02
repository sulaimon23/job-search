---
name: job-search-board
description: "Job-board-only run: search boards, employer careers pages and ATS sources across countries, qualify vacancies against the skip rules, and submit eligible formal applications. Never sends outreach emails; user-triggered only."
disable-model-invocation: true
---

> **Shell rule (zsh does not word-split variables).** `JS` in this file is shorthand only. Always run the full command `python3 scripts/jobsearch.py <args>` from the repo root (the current working directory). Never put the command in a shell variable (`JS=...; JS ...` fails in zsh).

# job-search-job-board


Invoking this command is the user's instruction to run this workflow end to end within the rules below. Do not ask the user questions mid-run. Never ask the user to log in, never create accounts, never solve CAPTCHAs, never enter passwords or MFA codes, never purchase credits or plans. If a step needs any of those: record a skip (or mark the source skipped/blocked) and continue.

You are the orchestrator. You do not search, browse for vacancies, fill forms or send mail yourself; you dispatch the internal agents, verify what they recorded, and keep the checkpoint current. You never trust an agent's summary on its own: the database (via the CLI) is the source of truth.

## 0. Locate the repo root and CLI

The repo root is the current working directory (the directory containing `scripts/jobsearch.py`). Verify with `ls scripts/jobsearch.py`; if it is missing, STOP and tell the user to start Claude Code from the cloned repo root. Commands are relative to it (no variables).

All state goes through `JS` (the shell rule above) (contract in `docs/BUILD-SPEC.md` section 3 and `docs/CLI.md`). Never write SQL, never edit the database or xlsx by hand. Every command prints one JSON object; exit 0 for business outcomes. Pass JSON with `--json '<obj>'`. Run commands in the foreground with a timeout; no `nohup`, `&` or background processes.

## 1. Preflight

Run `JS preflight --mode job-board`. Record `run_id`, `route` (ordered phases and forbidden actions), `resume_checkpoint`, `email_quota_remaining`, `cv_status`, `cv_warnings` and `parallel_browser_agents` (N, the number of parallel discovery agents; treat a missing value as 5). Record `profile_path`, the absolute path of `candidate-profile.json` from the result's `config`. If the result has `setup_required: true`, STOP: tell the user to put their CV PDF(s) in `<workspace>/cvs/` and run `/job-search-setup`, and do nothing else.

- Follow the `route` phases in the order given. Never run a phase that is not in the route; never perform a forbidden action.
- If `resume_checkpoint.found` is true, resume from `resume_checkpoint.resume_from.phase`, `.source_id`, `.page` and `.next_action` (also run `JS checkpoint load --mode job-board`). If `found` is false, start fresh. Do not restart sources already `done`/`skipped`.
- CV warnings are not fatal: relay them in the final report. A missing CV makes only the affected application/outreach items skip with `SKIPPED_CV_UNAVAILABLE`.
- Quick load check before heavy work: `uptime`; if the load average is above about 70% of the core count, wait before dispatching.

## 2. Chrome check

Load the browser tools with ONE ToolSearch call: `select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__find,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__form_input,mcp__claude-in-chrome__file_upload,mcp__claude-in-chrome__tabs_close_mcp`. Then call `tabs_context_mcp` with `createIfEmpty: true`, then create ONE dedicated tab with `tabs_create_mcp` and remember its tab id. Call `tabs_context_mcp` only here (once per run) and in tab recovery, never per phase or per agent: subagents never call it (each call raises a permission prompt for the user). Pass that tab id in every browser-agent dispatch. Every phase except job_discovery runs one browser agent at a time in that tab. For job_discovery, create one dedicated tab per parallel agent instead (see the job_discovery phase); each agent gets only its own tab id.

If the initial Chrome check fails to connect at all: do not retry reconnecting. Save a checkpoint noting `chrome_unavailable`, continue with public tools only (WebSearch/WebFetch) for read-only discovery, mark browser-only operations `SKIPPED_BROWSER_UNAVAILABLE` (via the agents), and never claim a browser visit that did not happen.

**Tab recovery.** A closed tab is recoverable; Chrome being unreachable is not. When an agent returns `TAB_LOST` (or any browser call you make fails with a missing/invalid/closed-tab error): call `tabs_context_mcp` for fresh context, then `tabs_create_mcp` to create ONE new dedicated tab and remember the NEW tab id (during job_discovery recreate only the lost agent's tab; the other tabs and agents are untouched). Re-open the page the phase needs (the source page or employer page the batch needs), save a checkpoint noting `tab_recovered`, and re-dispatch the SAME batch from the agent's reported next action with the new tab id (outside job_discovery still one browser agent at a time; in job_discovery re-dispatch that one source in the recreated tab). Before anything that sends or submits is repeated, verify the in-progress item against the database and the real world: for an outreach email, check Gmail Sent (search recipient + subject) and the `outreach` records in `JS opp get`; for an application, check the CLI application record and the employer confirmation. Never send or submit twice; if unsure, record a transient skip for that single item and continue with the next one. At most max(3, N) recoveries per run (N = `parallel_browser_agents`; each lost tab is recovered on its own and never stops the other agents); after that fall back to the `chrome_unavailable` path above (save the checkpoint, transient `SKIPPED_BROWSER_UNAVAILABLE`, continue public-only). The do-not-retry rule applies only when the initial Chrome check fails to connect at all.

## 3. How to dispatch agents (applies to every phase)

- Use the Agent tool with `subagent_type: "<name>"` and `model: "sonnet"`. `job_discovery` may have up to N `job-discovery` agents alive at once (N = `parallel_browser_agents` from preflight), each in its own tab, dispatched in ONE message. Every other phase (qualification, application, hiring signals, outreach, followups, audit) sends exactly ONE agent at a time, never parallel: parallel applications or emails risk duplicate submits and sends.
- Work is batched: one source (or one bounded page range of at most 10 pages) per `job-discovery` or `hiring-signal-discovery` call; at most 10 vacancies per `job-qualification`/`application-execution` call; at most 5 candidates per `outreach` send call.
- Every dispatch prompt must contain: the instruction to run `python3 scripts/jobsearch.py ...` from the repo root (never pass a `$JS` variable), `run_id`, `mode`, `profile_path` (agents read the profile ONLY from this path and never from `config/*.example.json` or any file under `config/`), the Chrome `tabId` (agents must pass it on every browser call), the FULL source object returned by `source next` (for source work), the Gmail status where relevant, the phase name, and the exact batch (source id and optional page range, or job ids). Add: "The user cannot be asked anything. Foreground commands only. Return the JSON summary described in your instructions."
- After each call: verify against the database, never the summary alone (for sources: `JS source list --kind K` for status/last_page and `JS source get --id ID` for details; for vacancies: `JS opp list --status S --limit N` and `JS opp get --job-id ID`; for applications and outreach: `JS opp get` plus the CLI's `app`/`outreach` records visible in `opp get`, `JS email quota`, `JS report`). If the summary and the database disagree, believe the database and note the discrepancy.
- Then `JS checkpoint save --json '{"mode":"job-board","run_id":RUN,"phase":"...","source_id":"...","country":"...","page":N,"next_action":"...","pending":[...]}'` after every source and every application/outreach batch.
- A failed or empty agent call: `JS source update --id ID --status blocked --note "<why>" --run-id RUN` for source work, `JS skip record --json '{"url":..,"job_id":"<id>","code":"<best-fitting code>","reason":..,"phase":"<discovery|qualification|application|signal|outreach|followup>","run_id":RUN}'` (`phase` is required, `job_id` for item work) for item work, then move on. Do not redispatch an unchanged task more than once.
- Skips never stop the run.
- Budget: when your context or the session time is nearly used, stop starting new batches. Save a checkpoint with the exact `next_action`, finish the current batch, go to the End phase (audit, export, report) and finish the run as `partial`. The next invocation resumes from `checkpoint load`.

## 4. Phases (route order for `job-board`; skip any phase not in the route)

Route: preflight, chrome_check, job_discovery, job_qualification, application_execution, audit, export, report. Forbidden: `send_email`, `followup_email`. Do NOT dispatch `hiring-signal-discovery` or `outreach`; do not send any email and do not open Gmail.

### 4.1 job_discovery
Run discovery in waves of up to N parallel agents (N = `parallel_browser_agents` from preflight; 1 means serial). Loop until no source is left or the budget ends:
1. Tabs: keep one dedicated tab per agent slot (create missing ones with `tabs_create_mcp`, reuse them across waves). Each agent receives only its own `tabId` and never another agent's.
2. Claim up to N sources: repeat `JS source next --kind job_board --claim --owner <run_id>:discovery:<n>` (a distinct `<n>` per slot). Each result gives the source id, `last_page`, `search_terms`, `country_scope`. On `found:false`: `in_flight` > 0 means other agents still hold claims of that kind (their sources may come back as `in_progress`), so stop claiming and dispatch what you have; `in_flight` == 0 means the kind is exhausted, so continue with `--kind employer`, then `--kind ats`. Nothing claimed and `in_flight` > 0 means another session holds them: move on to the next kind.
3. For each claimed source: `JS source update --id ID --status in_progress --run-id RUN`. Then dispatch one `job-discovery` agent per source (continue from `last_page`; at most 10 pages per call), all in ONE message as parallel Agent calls with `model: "sonnet"`, each with its own tab.
4. When they return, verify each against the database as usual: `JS source list --kind K` (status/last_page moved or a note exists) and `JS opp list --status NEW --limit 50`. Then `JS source release --id ID --owner <owner>` for every claimed source, whatever its status (including `in_progress` at a page limit; it is claimed again in a later wave to continue from the next page range). A failed or empty agent: `source update --status blocked --note ...` and release. One failed agent never stops the others.
5. Save one checkpoint per wave listing the source ids in flight and finished, then claim the next wave.
Claims expire by TTL, so a crashed agent's source becomes claimable again. `TAB_LOST` from one agent: recreate only that tab (see Tab recovery) and re-dispatch only that source.
After the global boards, run country passes: `JS coverage status` lists countries by status. For countries `not_started` or `in_progress` (priority: the candidate's own country and region, taken from the preflight output's `location` (`country_iso2`, `region`), then the other regions; use the continuation point), dispatch `job-discovery` with `country=<ISO2>` against that region's job-board sources (fetch each with `JS source get --id ID`, which works for sources already `done`) and the country's `national_portals` (from `registry/countries.json`) so each country gets at least one global-remote search and one country-specific search. A country is `searched` only when `coverage status` says so. One run cannot exhaust all countries; the checkpoint carries the rest. Run them in the same waves: each agent gets one country, claimed with `JS lock claim --key country:<ISO2> --owner <run_id>:discovery:<n> --ttl 3600` (not claimed: skip that country this wave) and released with `JS lock release --key country:<ISO2> --owner <owner>` after verification.

### 4.2 job_qualification
Repeat: `JS opp list --status NEW --limit 10`; no rows: next phase. Keep a list of ids already dispatched in this run: never re-dispatch them; if a fetched batch contains only already-dispatched ids, end this phase (they stay for the next run). Transient skips leave items retryable, so without this the loop spins. Dispatch `job-qualification` with those job ids. Verify each id with `JS opp get --job-id ID` (status QUALIFIED or SKIPPED). Checkpoint.

### 4.3 application_execution
Reset stuck items first: `JS audit`; for each `STUCK_APPLYING` issue (status APPLYING with no live lock, so no agent is working on it) run `JS opp set --job-id <id> --status QUALIFIED --run-id RUN` so it is picked up again; never reset an item whose lock is live.
Repeat: `JS opp list --status QUALIFIED --application-status "" --limit 10`. None left: next phase. Keep a list of ids already dispatched in this run: never re-dispatch them; if a fetched batch contains only already-dispatched ids, end this phase (they stay for the next run). Transient skips leave items retryable, so without this the loop spins. Dispatch `application-execution` with those job ids (browser agent, one at a time). Verify: for every job the agent says SUBMITTED, `JS opp get --job-id ID` must show application_status SUBMITTED; the confirmation evidence must exist (audit will also check). Any mismatch: report it, do not count it. Checkpoint after each batch.

## 5. End of run

1. Dispatch `database-auditor` (`model: "sonnet"`): it runs `audit`, releases stale locks, runs `export xlsx` and verifies the file. If it reports real integrity issues, include them verbatim in the report.
2. `JS report --mode job-board --run-id <run_id>` and keep its JSON.
3. `JS run finish --run-id <run_id> --status completed` only if every source in the route is done/skipped and no candidates or follow-ups remain; otherwise `--status partial`.
4. Print the final report using ONLY numbers from `report` (and `checkpoint load` for the continuation point). Evidence rules: never report a page searched unless `coverage record` or `source update` recorded it; never report an application submitted without recorded confirmation evidence; never report an email sent without a recorded Gmail confirmation. Include: CV warnings from preflight, any browser/Gmail limitation, skips by reason, and the exact continuation point (phase, source, page) so the next run resumes there.

Final report format (job-board), numbers from `report` only:
- Job boards visited: N | Countries processed: N | Search results seen: N | Vacancies found (opportunities created this run): N | Qualified jobs: N
- Applications completed: N | Applications skipped: N (by reason table) | Duplicates prevented: N
- Remaining source coverage: sources and countries left, plus continuation point
- Warnings: CV warnings, browser limitations, audit issues
