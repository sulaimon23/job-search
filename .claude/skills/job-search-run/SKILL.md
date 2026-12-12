---
name: job-search-run
description: "Full job-search run: discover and qualify vacancies across boards and countries, submit eligible applications, find hiring signals, send verified outreach emails with the right CV, and handle follow-ups. Sends applications and emails; user-triggered only."
disable-model-invocation: true
---

# job-search-run

Read `references/orchestrator.md` once now and follow it for everything shared (CLI rules, preflight, Chrome and Gmail checks, tab recovery, dispatching, budget, end of run, evidence rules). `JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full.

Mode: `run`. Route: preflight, chrome_check, gmail_check, job_pipeline, hiring_signal_discovery, outreach, followups, audit, export, report. Forbidden: none. Preflight: `JS preflight --mode run`; also `JS input list` and note `total_jobs_waiting` (parked NEEDS_INPUT jobs; do not ask the user now).

The job-board and outreach halves share one opportunity database: outreach uses candidates created by the job_pipeline phase first, then new hiring signals.

## 1. job_pipeline

One job at a time: find, qualify, apply if eligible, then the next. Never a discovery-only or qualification-only pass; one browser agent at a time. A checkpoint naming `job_discovery`, `job_qualification` or `application_execution` resumes here.

Loop:
1. `JS run next --mode run --run-id RUN` returns one unit (its first call marks APPLYING jobs left by dead runs UNCONFIRMED, never requeued; it serves the backlog first, claims sources, parks dry and no-progress ones and never repeats a unit in this run; it always ends with `done`).
2. Print the `line` of `triaged`, `backfilled` and `interleaved` when the unit has them. Dispatch `job-pipeline` for it with its `unit_id`, then watch it with `JS run watch --unit <unit_id>` as in the shared rules (print each `line`; stop the agent only on `stalled`):
   - `{action:"job", job_ids}` (up to 3): pass the ids.
   - `{action:"source", source, ...}`: pass the full unit (source object, `last_page`, `search_terms`).
   - `{action:"country", country, source, national_portals}`: pass all of it and say it is a country unit; the agent searches that country and must not change the board's status or page.
   - `{action:"done"}`: end the phase.
3. `JS run verify --mode run --run-id RUN --json '{"unit":<the unit>,"summary":<agent JSON>}'` replaces manual verification, source lock handling and the checkpoint. Print its `line`, every entry of `outcomes` and `progress` to the user. Note any `discrepancies` (the database wins) for the report. `STILL_APPLYING`: if the agent returned `TAB_LOST`, the re-dispatch resolves it; otherwise (and if still APPLYING after the re-dispatch) `JS app record --json '{"job_id":"<id>","result":"UNCONFIRMED","reason":"dispatch returned while APPLYING; submission state unknown, check the employer portal/mailbox","run_id":RUN}'`, never a skip and never a re-dispatch of that job.
4. For each id in `outreach_job_ids` (and only if, in send mode, `JS email quota` has `remaining` > 0), dispatch `outreach` (`submode: send`, `emails_as_drafts`) before the next `run next`; verify as in section 3.
5. Repeat. When about 60% of the budget is used, move on to section 2 even if units remain.

## 2. hiring_signal_discovery and outreach, interleaved

First clear existing candidates (section 3). Then loop `JS source next --kind outreach_linkedin`, then `--kind outreach_google`: `JS source update --id ID --status in_progress --run-id RUN`, `JS run dispatch --run-id RUN --agent hiring-signal-discovery`, dispatch `hiring-signal-discovery` with that `unit_id` and watch it (one source per call; it returns after the first verified vacancy or 10 posts), verify with `source list` and `opp list`, run section 3 for any new candidate BEFORE searching again, checkpoint. LinkedIn not logged in: those sources are skipped, Google still runs.

## 3. outreach and 4. followups

As in the "Outreach and followups phases" of `references/orchestrator.md`.

## 5. End of run

As in `references/orchestrator.md` with `--mode run`. Final report, numbers from `report` only:
- Websites visited: N | Websites skipped: N | Countries checked: N
- Search results seen: N | New vacancies (opportunities created this run): N | Qualified vacancies: N | Applications submitted: N
- Contacts identified: N | Emails verified: N | Emails drafted: N | Emails sent: N | Responses: N | Follow-ups sent: N | Follow-ups due: N
- Duplicates prevented: N | Skips by reason: table
- Remaining sources: N | Remaining countries: N | Continuation point (phase, source, page)
- Warnings: as in the shared rules; in draft mode say the drafts are waiting in Gmail Drafts for the user to review and send, and that due follow-ups were not sent

Then the shared sections (Needs your input, Apply manually, Unconfirmed submissions).
