---
name: job-search-board
description: "Job-board-only run: search boards, employer careers pages and ATS sources across countries, qualify vacancies against the skip rules, and submit eligible formal applications. Never sends outreach emails; user-triggered only."
disable-model-invocation: true
---

# job-search-board

Read `references/orchestrator.md` (in the repo root, not in this skill's folder) once now and follow it for everything shared (CLI rules, preflight, Chrome check, tab recovery, dispatching, budget, end of run, evidence rules). `JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full.

Mode: `job-board`. Route: preflight, chrome_check, job_pipeline, audit, export, report. Forbidden: `send_email`, `followup_email`. Do NOT dispatch `hiring-signal-discovery` or `outreach`; send no email and do not open Gmail (skip the Gmail check). Preflight: `JS preflight --mode job-board`; also `JS input list` and note `total_jobs_waiting` (parked NEEDS_INPUT jobs; do not ask the user now). If preflight returns `setup_gaps.required` or `setup_gaps.important` non-empty, first ask those questions once, as in "Setup gaps" of the orchestrator rules (`setup questions`, AskUserQuestion with a skip choice, `setup answer` / `setup decline`, then `input resolve`), and only then continue.

## job_pipeline

Loop exactly as in "Job pipeline loop" of `references/orchestrator.md` with `--mode job-board`: `run step`, dispatch its prompt, `run watch --timeout 540`, `run step --unit`. The program decides the order: jobs ready to apply first (one per agent), stored jobs judged in text-only batches, and a fresh source after every two applications, so the same jobs and sites are not repeated. Ignore `outreach_job_ids` (no outreach in this mode). Repeat until `done`, `stop` or the budget ends.

## End of run

As in `references/orchestrator.md` with `--mode job-board`. Final report, numbers from `report` only:
- Job boards visited: N | Countries processed: N | Search results seen: N | Vacancies found (opportunities created this run): N | Qualified jobs: N
- Applications completed: N | Applications skipped: N (by reason table) | Duplicates prevented: N
- Remaining source coverage: sources and countries left, plus continuation point
- Warnings: as in the shared rules

Then the shared sections (Needs your input, Apply manually, Unconfirmed submissions).
