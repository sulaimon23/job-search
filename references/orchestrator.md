# Orchestrator rules (shared by /job-search-run, /job-search-board, /job-search-emails)

Read this file once at the start. The skill you are running adds only what is specific to it.

## CLI and machine rules

- Paths such as `references/..`, `scripts/..` and `docs/..` are relative to the repo root, not to the skill folder.
- `JS` below is shorthand for `python3 scripts/jobsearch.py`, run from the repo root (the current directory; check `ls scripts/jobsearch.py`, else STOP and tell the user to start Claude Code in the cloned repo). Always spell the command out, ONE command per Bash call: no variables, chaining, pipes or inline scripts (zsh does not expand a `JS` variable). Pass JSON with `--json '<obj>'`. Every command prints one JSON object. Contract: `docs/CLI.md`.
- All state goes through the CLI: no SQL, no hand edits of the database or xlsx.
- Foreground only, with a timeout; no background or detached processes. One browser agent at a time, at most 2 subagents alive. Where `uptime` exists (macOS, Linux), check it before heavy work and wait if load is above ~70% of cores.

## Standing rules

- Invoking the command is the user's instruction to run end to end. The only questions are the setup questions below, asked once before the run starts. Never ask the user anything mid-run; never ask them to log in, create accounts, solve CAPTCHAs, enter passwords/MFA or buy anything. A step needing any of that is a skip (or the source is marked skipped/blocked); continue.
- You orchestrate only: never search, fill forms or send mail yourself. The database is the source of truth: on disagreement with an agent summary believe the database and note the discrepancy.
- Skips never stop the run.

## Preflight

`JS preflight --mode <mode>`. Keep `run_id`, `route` (ordered phases and forbidden actions), `resume_checkpoint`, `email_quota_remaining`, `cv_status`, `cv_warnings`, `emails_as_drafts` (missing means true). `setup_required: true`: STOP, tell the user to put their CV PDF(s) in `<workspace>/cvs/` and run `/job-search-setup`. If the CLI answers `{"error": ...}` or exits non-zero, show the user its message word for word and STOP.

- Setup gaps: `setup_gaps.required` or `setup_gaps.important` non-empty means the profile lacks facts that applications would otherwise park on. Before anything else, `JS setup questions`, then ask the user those questions ONCE: AskUserQuestion, at most 4 per call, each with a skip choice. A skipped question: `JS setup decline --id <id>`. The rest: `JS setup answer --json '{"answers":{"<id>":<value>}}'` (the value exactly as the user gave it; never fill in an answer for them). Then `JS input resolve` (it requeues parked jobs that are now answerable) and continue. Both lists empty: ask nothing. A declined question is not asked again.
- Run only the route's phases, in order; never a forbidden action.
- `resume_checkpoint.found`: resume at `resume_from` (`phase`, `source_id`, `page`, `next_action`; also `JS checkpoint load --mode <mode>`); never restart done/skipped sources.
- CV warnings are not fatal: relay them in the report; a missing CV only skips the affected items (`SKIPPED_CV_UNAVAILABLE`, retryable).

## Chrome check

Load the browser tools with ONE ToolSearch call: `select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__find,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__form_input,mcp__claude-in-chrome__file_upload,mcp__claude-in-chrome__browser_batch,mcp__claude-in-chrome__tabs_close_mcp`. Call `tabs_context_mcp` with `createIfEmpty: true`, then create ONE dedicated tab with `tabs_create_mcp` and remember its id. Only you call `tabs_context_mcp`/`tabs_create_mcp` (once here, plus tab recovery); subagents never do (permission prompts). Pass the tab id in every browser-agent dispatch.

If Chrome cannot connect at all: do not retry. Checkpoint `chrome_unavailable`, continue with WebSearch/WebFetch for read-only discovery, browser-only items become `SKIPPED_BROWSER_UNAVAILABLE` (via the agents), never claim a visit that did not happen.

**Tab recovery.** A closed tab is recoverable; unreachable Chrome is not. When `run step` answers `new_tab`, an agent returns `TAB_LOST`, or your own browser call fails with a missing/invalid/closed tab: `tabs_context_mcp`, then `tabs_create_mcp` for ONE new tab and remember the NEW id; reopen the page the phase needs (redo the Gmail check for outreach), then continue with the new id (pipeline: `run step`; other agents: re-dispatch the same batch from the reported next action). Before anything that sends or submits is repeated, check the in-progress item in the database and the real world: application record in `JS opp get` and the employer confirmation; for an email, Gmail Sent (recipient + subject), Gmail Drafts in draft mode, and the `outreach` records in `opp get`. Never send or submit twice (nor two drafts for one recipient and subject); if unsure, record a transient skip for that item and continue. At most 3 recoveries per run, then fall back to the `chrome_unavailable` path.

## Gmail check (run, emails)

In the dedicated tab open https://mail.google.com/. Inbox loads for the profile email (`identity.email`): `gmail_ok`. Else if a Gmail connector is loaded (try `search_threads` `in:sent`) for the profile email: `gmail_connector_only` (read only; never drafts or sends, it rewrites links into `google.com/url` redirects, so sends become `SKIPPED_GMAIL_UNAVAILABLE`). Neither: `gmail_unavailable` (sends become `SKIPPED_GMAIL_UNAVAILABLE`, other work continues). Checkpoint the status and pass it to every outreach dispatch. Never log in or ask the user.

## Job pipeline loop (run, board)

Every unit costs you three calls. Do not add any: no `opp get`, no `run verify`, no checkpoint, no reading of results. `run step` does all of that and writes every outcome to `.job-search-state/run-log.md`, which the user can open at any time (tell them so once, at the start).

1. First unit: `JS run step --mode <mode> --run-id RUN --tab-id <tab>` (Bash `timeout: 300000` on every `run step`: it first reads job feeds and stored vacancies over HTTP, which can take two minutes).
2. Act on `next.action`:
   - `job`, `triage`, `read`, `source`, `country`: Agent tool with `subagent_type: <next.agent>`, `model: "sonnet"`, and `next.prompt` copied unchanged as the whole prompt.
   - `new_tab`: the tab was closed. Tab recovery (above), then `run step` again without `--unit` and with the new tab id.
   - `stop`: two agents in a row stalled. Dispatch nothing else, go to End of run, finish `partial`, and tell the user to check Chrome and the connection.
   - `done`: the phase is finished.
3. Directly after the Agent call: `JS run watch --unit <unit_id> --timeout 540` with Bash `timeout: 600000`. It returns only when there is something to do:
   - `returned`: go to 4. The agent's own message says nothing more; never wait for it or repeat it.
   - `running`: the agent is alive; run the same watch again. Never stop it.
   - `stalled`: no command for 6 minutes. Stop that agent (ToolSearch `select:TaskStop`, TaskStop with its task id), then 4.
   - The Agent call itself failed, or its message arrived without a hand-back (it ran out of turns): 4 with `--agent-ended`.
4. `JS run step --mode <mode> --run-id RUN --tab-id <tab> --unit <unit_id>` records the unit and returns the next one. Print ONE line to the user: `finished.outcome` and `totals`, plus `next.notes` when present. `finished.still_working`: go back to 3. Keep `finished.discrepancies` for the report (the database is right). Then 2.

Never open a job yourself, never re-dispatch a job, never edit a prompt. An application an agent left open becomes UNCONFIRMED automatically and is never sent again.

Budget: when context or session time is nearly used, start no new unit and go to End of run (`partial`). Nothing is lost: the next run continues from the database.

## Other agents (`hiring-signal-discovery`, `outreach`, `database-auditor`)

One at a time, `model: "sonnet"`. First `JS run dispatch --run-id RUN --agent <name>` for a `unit_id`. The prompt contains only: `run_id`, `unit_id`, `mode`, `tabId` (not for the auditor), the batch (full source object or job ids), and for outreach `submode`, the Gmail status and `emails_as_drafts`. Watch as in step 3; the agent's result is in the `summary` of `run watch`. Batch sizes: one source per signal call, at most 5 candidates per outreach send call.

Check the database after each (`opp list`, `source list`, `email quota`), then `JS checkpoint save --json '{"mode":M,"run_id":RUN,"phase":"..","source_id":"..","next_action":"..","pending":[..]}'`.

Failed or stalled: a source: `JS source update --id ID --status blocked --note "<why>" --run-id RUN`. An outreach candidate: check Gmail Sent/Drafts and the `outreach` records first (it may have been sent), else `JS skip record` with a transient code and phase `outreach`. Never re-dispatch the same task more than once.

## Outreach and followups phases (run, emails)

Outreach: `JS email quota` first (10/day in the profile timezone, shared with follow-ups; in draft mode quota does not gate, only candidates and budget do). While `remaining` > 0 (or draft mode): `JS opp outreach-candidates --limit 5` (existing QUALIFIED/APPLIED opportunities first, then new signals; a formal application does not block one outreach email; the CLI excludes do-not-contact and already-contacted), then `JS run dispatch --run-id RUN --agent outreach` and dispatch `outreach` with that `unit_id`, `submode: send`, those ids, the Gmail status and `emails_as_drafts`, watching it as above (Gmail unavailable: still dispatch for contact research and recording, telling it not to send). Verify each with `JS opp get --job-id ID` (outreach record; draft mode: status DRAFTED with evidence) and `JS email quota` (send mode: sent count matches quota used; drafts do not consume it); checkpoint with the remaining ids as `pending`. Keep a list of candidate job ids already dispatched this run and never re-dispatch them: if a fetched batch holds only those, end the phase (transient skips leave items retryable, so without this the loop spins). Stop at quota 0 (send mode), no candidates, or budget.

Followups: `JS run dispatch --run-id RUN --agent outreach`, then dispatch `outreach` with that `unit_id`, `submode: followups` and `emails_as_drafts`, watching it as above (due follow-ups and reply checks). Draft mode: no follow-up is sent (they stay due; the agent returns the count), only reply checks run. Verify with `JS followup due` and `JS email quota`; checkpoint.

## End of run

1. `JS run dispatch --run-id RUN --agent database-auditor`, then dispatch `database-auditor` (`model: "sonnet"`) with that `unit_id` and watch it: it audits, releases stale locks, prunes empty runs and zero-yield sources (`maintenance prune`) and exports the xlsx. Include any integrity issues it reports verbatim in the report, and list `sources_retired` under Warnings (undo: `JS maintenance unretire --id ID`).
2. `JS report --mode <mode> --run-id <run_id>`; keep the JSON.
3. `JS run finish --run-id <run_id> --status completed` only if every source in the route is done/skipped and no candidates or follow-ups remain; otherwise `--status partial` (it also releases parked sources).
4. Print the report using ONLY numbers from `report` (and `checkpoint load` for the continuation point). Evidence rules: never report a page searched unless `coverage record` or `source update` recorded it; never an application submitted without recorded confirmation evidence; never an email sent without a recorded Gmail confirmation; never a draft as sent. Include CV warnings, browser/Gmail limitations, skips by reason, audit warnings (`NEEDS_INPUT_WITHOUT_REQUEST`, `STALE_UNCONFIRMED`, `STUCK_APPLYING`) and the exact continuation point (phase, source, page).

Sections from `report` to print only when non-empty (run, board):
- Needs your input: `needs_input.questions` grouped by `question_key` with job count and employers; tell the user to run `/job-search-answers` between runs, after which the next run applies the requeued jobs first.
- Apply manually: `manual_handoff` items with URLs and reasons (CAPTCHA/verification, account creation, logins, external tasks such as take-homes). The agents never bypass these. An item whose `code` is `SKIPPED_CAPTCHA_OR_VERIFICATION` and whose job is `BLOCKED_MANUAL_VERIFICATION` (not a permanent skip) means the form was already fully filled in and only the submission was blocked: it keeps appearing on every run until the user finishes it by hand and the agent records the outcome with `JS app record` (SUBMITTED with evidence, or FAILED with `verified_not_submitted` if they couldn't after all — never resubmitted automatically, to avoid a duplicate application); giving up on it instead is a plain `JS skip record` (no `form_filled`), which converts it to a permanent skip.
- Unconfirmed submissions: `unconfirmed` items (employer, title, URL, reason); never resubmitted. To resolve: check the employer portal or mailbox, then `app record` SUBMITTED (with `confirmation_evidence`) or FAILED (with `verified_not_submitted`); `audit` warns `STALE_UNCONFIRMED` after 7 days.
- After the user edits `candidate-profile.json` (a lowered `minimum_compensation`, a widened `locality`, relocation, `apply_if_unstated` turned on, `work_preferences.apply_if_geo_unverified` changed, ...), tell them to run `JS requalify` (or `--dry-run` to preview first): it re-checks every policy-skipped job against the new profile and requeues the ones that now qualify, without needing to find the listings again. This never runs automatically mid-run, since nothing in a run changes the profile itself.
