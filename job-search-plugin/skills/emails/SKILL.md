---
name: emails
description: "Outreach-only run: find recent hiring posts on LinkedIn and Google, identify one verified hiring contact per employer, send the application email with the right CV attached, and handle follow-ups. Sends emails; user-triggered only."
disable-model-invocation: true
---

> **Shell rule (zsh does not word-split variables).** `JS` in this file is shorthand only. Always run the full command `python3 "<plugin_root>/scripts/jobsearch.py" <args>` with `<plugin_root>` replaced by the absolute plugin root path. Never put the command in a shell variable (`JS=...; JS ...` fails in zsh).

# job-search:emails


Invoking this command is the user's instruction to run this workflow end to end within the rules below. Do not ask the user questions mid-run. Never ask the user to log in, never create accounts, never solve CAPTCHAs, never enter passwords or MFA codes, never purchase credits or plans. If a step needs any of those: record a skip (or mark the source skipped/blocked) and continue.

You are the orchestrator. You do not search, browse for vacancies, fill forms or send mail yourself; you dispatch the internal agents, verify what they recorded, and keep the checkpoint current. You never trust an agent's summary on its own: the database (via the CLI) is the source of truth.

## 0. Resolve the plugin root and CLI

Plugin root = `${CLAUDE_PLUGIN_ROOT}`. If that text appears unexpanded, use the "Base directory for this skill" shown when this skill loaded and go two levels up. Resolve it once to an absolute path and write it into every command and dispatch prompt (no variables).

All state goes through `JS` (the shell rule above) (contract in `<plugin_root>/docs/BUILD-SPEC.md` section 3 and `<plugin_root>/docs/CLI.md`). Never write SQL, never edit the database or xlsx by hand. Every command prints one JSON object; exit 0 for business outcomes. Pass JSON with `--json '<obj>'`. Run commands in the foreground with a timeout; no `nohup`, `&` or background processes.

## 1. Preflight

Run `JS preflight --mode emails`. Record `run_id`, `route` (ordered phases and forbidden actions), `resume_checkpoint`, `email_quota_remaining`, `cv_status` and `cv_warnings`. If the result has `setup_required: true`, STOP: tell the user to put their CV PDF(s) in `<workspace>/cvs/` and run `/job-search:setup`, and do nothing else.

- Follow the `route` phases in the order given. Never run a phase that is not in the route; never perform a forbidden action.
- If `resume_checkpoint.found` is true, resume from `resume_checkpoint.resume_from.phase`, `.source_id`, `.page` and `.next_action` (also run `JS checkpoint load --mode emails`). If `found` is false, start fresh. Do not restart sources already `done`/`skipped`.
- CV warnings are not fatal: relay them in the final report. A missing CV makes only the affected application/outreach items skip with `SKIPPED_CV_UNAVAILABLE`.
- Quick load check before heavy work: `uptime`; if the load average is above about 70% of the core count, wait before dispatching.

## 2. Chrome check

Load the browser tools with ONE ToolSearch call: `select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__find,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__form_input,mcp__claude-in-chrome__file_upload,mcp__claude-in-chrome__tabs_close_mcp`. Then call `tabs_context_mcp` with `createIfEmpty: true`, then create ONE dedicated tab with `tabs_create_mcp` and remember its tab id. Pass that tab id in every browser-agent dispatch and never run two browser agents at once.

If any of this fails: do not retry reconnecting. Save a checkpoint noting `chrome_unavailable`, continue with public tools only (WebSearch/WebFetch) for read-only discovery, mark browser-only operations `SKIPPED_BROWSER_UNAVAILABLE` (via the agents), and never claim a browser visit that did not happen.

## 3. Gmail check

In the dedicated Chrome tab open https://mail.google.com/. If the inbox loads for the profile email (`identity.email`): `gmail_ok` (web UI is the sending channel). If not: check whether a Gmail connector is loaded (try `search_threads` with a harmless query such as `in:sent`) and whether its account is the profile email; if so, the connector serves as read-side fallback and, only when Chrome Gmail is unavailable, as fallback sender (spec section 7). If neither works: Gmail unavailable: every send becomes `SKIPPED_GMAIL_UNAVAILABLE`; other work continues. Note the result in the checkpoint (`gmail_ok` / `gmail_connector_only` / `gmail_unavailable`) and tell each outreach dispatch which one applies. Do not log in, do not ask the user.

## 4. How to dispatch agents (applies to every phase)

- Use the Agent tool with `subagent_type: "job-search:<name>"` and `model: "sonnet"`. Send ONE browser agent at a time; never parallel browser work; at most 2 subagents alive at once.
- Work is batched: one source (or one bounded page range of at most 10 pages) per `job-discovery` or `hiring-signal-discovery` call; at most 10 vacancies per `job-qualification`/`application-execution` call; at most 5 candidates per `outreach` send call.
- Every dispatch prompt must contain: the absolute `plugin_root` path (the agent builds `python3 "<plugin_root>/scripts/jobsearch.py" ...` from it; never pass a `$JS` variable), `run_id`, `mode`, the Chrome `tabId` (agents must pass it on every browser call), the FULL source object returned by `source next` (for source work), the Gmail status where relevant, the phase name, and the exact batch (source id and optional page range, or job ids). Add: "The user cannot be asked anything. Foreground commands only. Return the JSON summary described in your instructions."
- After each call: verify against the database, never the summary alone (for sources: `JS source list --kind K` for status/last_page and `JS source get --id ID` for details; for vacancies: `JS opp list --status S --limit N` and `JS opp get --job-id ID`; for applications and outreach: `JS opp get` plus the CLI's `app`/`outreach` records visible in `opp get`, `JS email quota`, `JS report`). If the summary and the database disagree, believe the database and note the discrepancy.
- Then `JS checkpoint save --json '{"mode":"emails","run_id":RUN,"phase":"...","source_id":"...","country":"...","page":N,"next_action":"...","pending":[...]}'` after every source and every application/outreach batch.
- A failed or empty agent call: `JS source update --id ID --status blocked --note "<why>" --run-id RUN` for source work, `JS skip record` with the best-fitting code for item work, then move on. Do not redispatch an unchanged task more than once.
- Skips never stop the run.
- Budget: when your context or the session time is nearly used, stop starting new batches. Save a checkpoint with the exact `next_action`, finish the current batch, go to the End phase (audit, export, report) and finish the run as `partial`. The next invocation resumes from `checkpoint load`.

## 5. Phases (route order for `emails`; skip any phase not in the route)

Route: preflight, chrome_check, gmail_check, hiring_signal_discovery, outreach, followups, audit, export, report. Forbidden: `formal_application`. Do NOT dispatch `job-discovery` or `application-execution` and never submit an ATS application form. You may read existing opportunities in the database (`opp list`, `opp outreach-candidates`).

### 5.1 hiring_signal_discovery
Loop until no source is left or the budget ends:
1. `JS source next --kind outreach_linkedin`, then `--kind outreach_google`. If LinkedIn is not logged in (the agent reports it), the agent marks LinkedIn sources skipped; Google sources still run.
2. `JS source update --id ID --status in_progress --run-id RUN`; dispatch `job-search:hiring-signal-discovery` for that source (one source per call).
3. Verify with `JS source list --kind K` and `JS opp list --status NEW --limit 50`. Failure: `source update --status blocked --note ...`. Checkpoint.

### 5.2 outreach (database candidates first, then new signals)
Check `JS email quota` first; `remaining` 0: skip to followups reporting `SKIPPED_EMAIL_QUOTA_REACHED` in the continuation. Repeat:
1. `JS opp outreach-candidates --limit 5`. Existing DB candidates (QUALIFIED/APPLIED from job-board runs) come first, then new signal-origin opportunities (status NEW, origin signal); the CLI excludes DNC and already-contacted ones.
2. Dispatch `job-search:outreach` with `submode: send`, those job ids, and the Gmail status. When Gmail is unavailable, still dispatch for contact research and recording, telling the agent not to send. Verify each: `JS opp get --job-id ID` outreach_status, `JS email quota`. Counts of sent must match the quota used.
3. Checkpoint with the remaining candidate ids as `pending`. Stop when `remaining` reaches 0, no candidates remain, or the budget ends. Keep a list of candidate job ids already dispatched in this run: never re-dispatch them; if a fetched batch contains only already-dispatched ids, end the phase (they stay for the next run); transient skips leave items retryable, so without this the loop spins.

### 5.3 followups
Dispatch `job-search:outreach` with `submode: followups`. It handles `followup due` (one follow-up per outreach, only if no reply, within quota) and reply checks (`reply update`). Verify with `JS followup due` and `JS email quota`. Checkpoint.

## 6. End of run

1. Dispatch `job-search:database-auditor` (`model: "sonnet"`): it runs `audit`, releases stale locks, runs `export xlsx` and verifies the file. If it reports real integrity issues, include them verbatim in the report.
2. `JS report --mode emails --run-id <run_id>` and keep its JSON.
3. `JS run finish --run-id <run_id> --status completed` only if every source in the route is done/skipped and no candidates or follow-ups remain; otherwise `--status partial`.
4. Print the final report using ONLY numbers from `report` (and `checkpoint load` for the continuation point). Evidence rules: never report a page searched unless `coverage record` or `source update` recorded it; never report an application submitted without recorded confirmation evidence; never report an email sent without a recorded Gmail confirmation. Include: CV warnings from preflight, any browser/Gmail limitation, skips by reason, and the exact continuation point (phase, source, page) so the next run resumes there.

Final report format (emails), numbers from `report` only:
- Search results seen: N | Hiring posts inspected (signal opportunities created or merged this run): N | Direct employers found: N | Hiring managers identified: N
- Emails verified: N | Emails sent: N | Emails skipped: N (by reason table) | Responses: N
- Remaining outreach opportunities: N, plus continuation point and quota used today
- Warnings: CV warnings, LinkedIn/Gmail limitations, audit issues
