---
name: job-search-board
description: "Job-board-only run: search boards, employer careers pages and ATS sources across countries, qualify vacancies against the skip rules, and submit eligible formal applications. Never sends outreach emails; user-triggered only."
disable-model-invocation: true
---

# job-search-board

Read `references/orchestrator.md` once now and follow it for everything shared (CLI rules, preflight, Chrome check, tab recovery, dispatching, budget, end of run, evidence rules). `JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full.

Mode: `job-board`. Route: preflight, chrome_check, job_pipeline, audit, export, report. Forbidden: `send_email`, `followup_email`. Do NOT dispatch `hiring-signal-discovery` or `outreach`; send no email and do not open Gmail (skip the Gmail check). Preflight: `JS preflight --mode job-board`; also `JS input list` and note `total_jobs_waiting` (parked NEEDS_INPUT jobs; do not ask the user now).

## job_pipeline

One job at a time: find, qualify, apply if eligible, then the next. Never a discovery-only or qualification-only pass; one browser agent at a time. A checkpoint naming `job_discovery`, `job_qualification` or `application_execution` resumes here.

Loop:
1. `JS run next --mode job-board --run-id RUN` returns one unit (its first call marks APPLYING jobs left by dead runs UNCONFIRMED, never requeued; it serves the backlog first, claims sources, parks dry and no-progress ones and never repeats a unit in this run; it always ends with `done`).
2. Print the `line` of `triaged`, `backfilled` and `interleaved` when the unit has them. Dispatch `job-pipeline` for it with its `unit_id`, then watch it with `JS run watch --unit <unit_id>` as in the shared rules (print each `line`; stop the agent only on `stalled`):
   - `{action:"job", job_ids}` (up to 3): pass the ids.
   - `{action:"source", source, ...}`: pass the full unit (source object, `last_page`, `search_terms`).
   - `{action:"country", country, source, national_portals}`: pass all of it and say it is a country unit; the agent searches that country and must not change the board's status or page.
   - `{action:"done"}`: end the phase.
3. `JS run verify --mode job-board --run-id RUN --json '{"unit":<the unit>,"summary":<agent JSON>}'` replaces manual verification, source lock handling and the checkpoint. Print its `line`, every entry of `outcomes` and `progress` to the user. Note any `discrepancies` (the database wins) for the report. `STILL_APPLYING`: if the agent returned `TAB_LOST`, the re-dispatch resolves it; otherwise (and if still APPLYING after the re-dispatch) `JS app record --json '{"job_id":"<id>","result":"UNCONFIRMED","reason":"dispatch returned while APPLYING; submission state unknown, check the employer portal/mailbox","run_id":RUN}'`, never a skip and never a re-dispatch of that job. Ignore `outreach_job_ids` (no outreach in this mode).
4. Repeat until `done` or the budget ends.

## End of run

As in `references/orchestrator.md` with `--mode job-board`. Final report, numbers from `report` only:
- Job boards visited: N | Countries processed: N | Search results seen: N | Vacancies found (opportunities created this run): N | Qualified jobs: N
- Applications completed: N | Applications skipped: N (by reason table) | Duplicates prevented: N
- Remaining source coverage: sources and countries left, plus continuation point
- Warnings: as in the shared rules

Then the shared sections (Needs your input, Apply manually, Unconfirmed submissions).
