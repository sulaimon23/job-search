# Orchestrator rules (shared by /job-search-run, /job-search-board, /job-search-emails)

Read this file once at the start. The skill you are running adds only what is specific to it.

## CLI and machine rules

- `JS` below is shorthand for `python3 scripts/jobsearch.py`, run from the repo root (the current directory; check `ls scripts/jobsearch.py`, else STOP and tell the user to start Claude Code in the cloned repo). Always spell the command out, ONE command per Bash call: no variables, chaining, pipes or inline scripts (zsh does not expand a `JS` variable). Pass JSON with `--json '<obj>'`. Every command prints one JSON object. Contract: `docs/CLI.md`.
- All state goes through the CLI: no SQL, no hand edits of the database or xlsx.
- Foreground only, with a timeout; no background or detached processes. One browser agent at a time, at most 2 subagents alive. Check `uptime` before heavy work; wait if load is above ~70% of cores.

## Standing rules

- Invoking the command is the user's instruction to run end to end. Never ask the user anything mid-run; never ask them to log in, create accounts, solve CAPTCHAs, enter passwords/MFA or buy anything. A step needing any of that is a skip (or the source is marked skipped/blocked); continue.
- You orchestrate only: never search, fill forms or send mail yourself. The database is the source of truth: on disagreement with an agent summary believe the database and note the discrepancy.
- Skips never stop the run.

## Preflight

`JS preflight --mode <mode>`. Keep `run_id`, `route` (ordered phases and forbidden actions), `resume_checkpoint`, `email_quota_remaining`, `cv_status`, `cv_warnings`, `emails_as_drafts` (missing means true) and `profile_path` (absolute path of `candidate-profile.json` from `config`). `setup_required: true`: STOP, tell the user to put their CV PDF(s) in `<workspace>/cvs/` and run `/job-search-setup`.

- Run only the route's phases, in order; never a forbidden action.
- `resume_checkpoint.found`: resume at `resume_from` (`phase`, `source_id`, `page`, `next_action`; also `JS checkpoint load --mode <mode>`); never restart done/skipped sources.
- CV warnings are not fatal: relay them in the report; a missing CV only skips the affected items (`SKIPPED_CV_UNAVAILABLE`, retryable).

## Chrome check

Load the browser tools with ONE ToolSearch call: `select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__find,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__form_input,mcp__claude-in-chrome__file_upload,mcp__claude-in-chrome__browser_batch,mcp__claude-in-chrome__tabs_close_mcp`. Call `tabs_context_mcp` with `createIfEmpty: true`, then create ONE dedicated tab with `tabs_create_mcp` and remember its id. Only you call `tabs_context_mcp`/`tabs_create_mcp` (once here, plus tab recovery); subagents never do (permission prompts). Pass the tab id in every browser-agent dispatch.

If Chrome cannot connect at all: do not retry. Checkpoint `chrome_unavailable`, continue with WebSearch/WebFetch for read-only discovery, browser-only items become `SKIPPED_BROWSER_UNAVAILABLE` (via the agents), never claim a visit that did not happen.

**Tab recovery.** A closed tab is recoverable; unreachable Chrome is not. When an agent returns `TAB_LOST` (first line) or your own browser call fails with a missing/invalid/closed tab: `tabs_context_mcp`, then `tabs_create_mcp` for ONE new tab and remember the NEW id; reopen the page the phase needs (redo the Gmail check for outreach), checkpoint `tab_recovered`, and re-dispatch the SAME unit/batch from the agent's reported next action with the new id. Before anything that sends or submits is repeated, check the in-progress item in the database and the real world: application record in `JS opp get` and the employer confirmation; for an email, Gmail Sent (recipient + subject), Gmail Drafts in draft mode, and the `outreach` records in `opp get`. Never send or submit twice (nor two drafts for one recipient and subject); if unsure, record a transient skip for that item and continue. At most 3 recoveries per run, then fall back to the `chrome_unavailable` path.

## Gmail check (run, emails)

In the dedicated tab open https://mail.google.com/. Inbox loads for the profile email (`identity.email`): `gmail_ok`. Else if a Gmail connector is loaded (try `search_threads` `in:sent`) for the profile email: `gmail_connector_only` (read fallback; sender only when Chrome Gmail is unavailable). Neither: `gmail_unavailable` (sends become `SKIPPED_GMAIL_UNAVAILABLE`, other work continues). Checkpoint the status and pass it to every outreach dispatch. Never log in or ask the user.

## Dispatching agents

- Agent tool with `subagent_type: "<name>"` and `model: "sonnet"`, ONE at a time (parallel applications or emails risk duplicate submits and sends). Work is small: at most 3 backlog job ids or one source per `job-pipeline` call; one source per `hiring-signal-discovery` call; at most 5 candidates per `outreach` send call.
- Every dispatch prompt contains: run `python3 scripts/jobsearch.py ...` from the repo root (never a `$JS` variable); `run_id`; `mode`; `profile_path` (agents read the profile only from it, never `config/*.example.json`); the Chrome `tabId`; the phase; the exact batch (the FULL source object from the CLI, or job ids); for outreach also the Gmail status and `emails_as_drafts`; and: "The user cannot be asked anything. Foreground commands only. Return the JSON summary described in your instructions."
- Source dispatches carry `queries` (search terms with per-query resume page, exhausted ones omitted) and `resume`; pass the whole `run next` unit through unchanged. The agent reports progress with `source update --query Q --last-page N` / `--exhausted`, and checks a page's cards with one `job check-batch`. For a source whose `extra.fetch` is `http_jsonld` (speedrun) the agent calls `job prefetch` once per listing page instead (one query per listing URL; `--last-page N` is the `?page=N` index just processed, `--exhausted` when `next_page_url` is null) and opens the browser only for the returned candidates, at apply time. Dry or no-progress sources are parked for 7 days across runs (`status:parked`); never reset them by hand.
- Verify against the database after every dispatch (`opp get`, `source get|list`, `opp list`, `email quota`), then `JS checkpoint save --json '{"mode":M,"run_id":RUN,"phase":"..","source_id":"..","country":"..","page":N,"next_action":"..","pending":[..]}'` after every source and every application/outreach batch (job-pipeline units are checkpointed by `run verify`).
- Failed or empty agent call: source work (not a `country` unit, whose board is shared): `JS source update --id ID --status blocked --note "<why>" --run-id RUN`; item work: first `JS opp get --job-id <id>`: status APPLYING (submit state unknown) → `JS app record --json '{"job_id":"<id>","result":"UNCONFIRMED","reason":"agent call failed while APPLYING; submission state unknown, check the employer portal/mailbox","run_id":RUN}'`; APPLIED, UNCONFIRMED or NEEDS_INPUT → leave it; otherwise `JS skip record --json '{"url":..,"job_id":"<id>","code":"<best code>","reason":..,"phase":"<discovery|qualification|application|signal|outreach|followup>","run_id":RUN}'`; then move on. A failed `job-pipeline` call still gets `run verify` (summary `{}`); handle its `STILL_APPLYING` jobs as above. Never redispatch an unchanged task more than once.
- Budget: when context or session time is nearly used, start no new unit, checkpoint the exact `next_action`, finish the current one, go to End of run and finish `partial` (the next invocation resumes).

## Outreach and followups phases (run, emails)

Outreach: `JS email quota` first (10/day in the profile timezone, shared with follow-ups; in draft mode quota does not gate, only candidates and budget do). While `remaining` > 0 (or draft mode): `JS opp outreach-candidates --limit 5` (existing QUALIFIED/APPLIED opportunities first, then new signals; a formal application does not block one outreach email; the CLI excludes do-not-contact and already-contacted), then dispatch `outreach` with `submode: send`, those ids, the Gmail status and `emails_as_drafts` (Gmail unavailable: still dispatch for contact research and recording, telling it not to send). Verify each with `JS opp get --job-id ID` (outreach record; draft mode: status DRAFTED with evidence) and `JS email quota` (send mode: sent count matches quota used; drafts do not consume it); checkpoint with the remaining ids as `pending`. Keep a list of candidate job ids already dispatched this run and never re-dispatch them: if a fetched batch holds only those, end the phase (transient skips leave items retryable, so without this the loop spins). Stop at quota 0 (send mode), no candidates, or budget.

Followups: dispatch `outreach` with `submode: followups` and `emails_as_drafts` (due follow-ups and reply checks). Draft mode: no follow-up is sent (they stay due; the agent returns the count), only reply checks run. Verify with `JS followup due` and `JS email quota`; checkpoint.

## End of run

1. Dispatch `database-auditor` (`model: "sonnet"`): it audits, releases stale locks, prunes empty runs and zero-yield sources (`maintenance prune`) and exports the xlsx. Include any integrity issues it reports verbatim in the report, and list `sources_retired` under Warnings (undo: `JS maintenance unretire --id ID`).
2. `JS report --mode <mode> --run-id <run_id>`; keep the JSON.
3. `JS run finish --run-id <run_id> --status completed` only if every source in the route is done/skipped and no candidates or follow-ups remain; otherwise `--status partial` (it also releases parked sources).
4. Print the report using ONLY numbers from `report` (and `checkpoint load` for the continuation point). Evidence rules: never report a page searched unless `coverage record` or `source update` recorded it; never an application submitted without recorded confirmation evidence; never an email sent without a recorded Gmail confirmation; never a draft as sent. Include CV warnings, browser/Gmail limitations, skips by reason, audit warnings (`NEEDS_INPUT_WITHOUT_REQUEST`, `STALE_UNCONFIRMED`, `STUCK_APPLYING`) and the exact continuation point (phase, source, page).

Sections from `report` to print only when non-empty (run, board):
- Needs your input: `needs_input.questions` grouped by `question_key` with job count and employers; tell the user to run `/job-search-answers` between runs, after which the next run applies the requeued jobs first.
- Apply manually: `manual_handoff` items with URLs and reasons (CAPTCHA/verification, account creation, logins, external tasks such as take-homes). The agents never bypass these. An item whose `code` is `SKIPPED_CAPTCHA_OR_VERIFICATION` and whose job is `BLOCKED_MANUAL_VERIFICATION` (not a permanent skip) means the form was already fully filled in and only the submission was blocked: it keeps appearing on every run until the user finishes it by hand and the agent records the outcome with `JS app record` (SUBMITTED with evidence, or FAILED with `verified_not_submitted` if they couldn't after all — never resubmitted automatically, to avoid a duplicate application); giving up on it instead is a plain `JS skip record` (no `form_filled`), which converts it to a permanent skip.
- Unconfirmed submissions: `unconfirmed` items (employer, title, URL, reason); never resubmitted. To resolve: check the employer portal or mailbox, then `app record` SUBMITTED (with `confirmation_evidence`) or FAILED (with `verified_not_submitted`); `audit` warns `STALE_UNCONFIRMED` after 7 days.
- After the user edits `candidate-profile.json` (a lowered `minimum_compensation`, a widened `locality`, relocation, `apply_if_unstated` turned on, `work_preferences.apply_if_geo_unverified` changed, ...), tell them to run `JS requalify` (or `--dry-run` to preview first): it re-checks every policy-skipped job against the new profile and requeues the ones that now qualify, without needing to find the listings again. This never runs automatically mid-run, since nothing in a run changes the profile itself.
