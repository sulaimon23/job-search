---
name: job-search-run
description: "Full job-search run: discover and qualify vacancies across boards and countries, submit eligible applications, find hiring signals, send verified outreach emails with the right CV, and handle follow-ups. Sends applications and emails; user-triggered only."
disable-model-invocation: true
---

# job-search-run

Read `references/orchestrator.md` (in the repo root, not in this skill's folder) once now and follow it for everything shared (CLI rules, preflight, Chrome and Gmail checks, tab recovery, dispatching, budget, end of run, evidence rules). `JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full.

Mode: `run`. Route: preflight, chrome_check, gmail_check, job_pipeline, hiring_signal_discovery, outreach, followups, audit, export, report. Forbidden: none. Preflight: `JS preflight --mode run`; also `JS input list` and note `total_jobs_waiting` (parked NEEDS_INPUT jobs; do not ask the user now). If preflight returns `setup_gaps.required` or `setup_gaps.important` non-empty, first ask those questions once, as in "Setup gaps" of the orchestrator rules (`setup questions`, AskUserQuestion with a skip choice, `setup answer` / `setup decline`, then `input resolve`), and only then continue.

The job-board and outreach halves share one opportunity database: outreach uses candidates created by the job_pipeline phase first, then new hiring signals.

## 1. job_pipeline

Loop exactly as in "Job pipeline loop" of `references/orchestrator.md` with `--mode run`: `run step`, dispatch its prompt, `run watch --timeout 540`, `run step --unit`. The program decides the order: jobs ready to apply first (one per agent), stored jobs judged in text-only batches, and a fresh source after every two applications, so the same jobs and sites are not repeated.

For each id in `finished.outreach_job_ids` (only if, in send mode, `JS email quota` has `remaining` > 0), dispatch `outreach` (`submode: send`) before the next unit. Collect the ids and send them together, at most 5 per dispatch.

When about 60% of the budget is used, move on to section 2 even if units remain.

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
