---
name: job-search-emails
description: "Outreach-only run: find recent hiring posts on LinkedIn and Google, identify one verified hiring contact per employer, send the application email with the right CV attached, and handle follow-ups. Sends emails; user-triggered only."
disable-model-invocation: true
---

# job-search-emails

Read `references/orchestrator.md` (in the repo root, not in this skill's folder) once now and follow it for everything shared (CLI rules, preflight, Chrome and Gmail checks, tab recovery, dispatching, budget, end of run, evidence rules). `JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full.

Mode: `emails`. Route: preflight, chrome_check, gmail_check, hiring_signal_discovery, outreach, followups, audit, export, report. Forbidden: `formal_application`. Do NOT dispatch `job-pipeline` and never submit an ATS form; you may read existing opportunities (`opp list`, `opp outreach-candidates`). Preflight: `JS preflight --mode emails`. If preflight returns `setup_gaps.required` or `setup_gaps.important` non-empty, first ask those questions once, as in "Setup gaps" of the orchestrator rules (`setup questions`, AskUserQuestion with a skip choice, `setup answer` / `setup decline`, then `input resolve`), and only then continue.

Discovery and outreach are interleaved: never search every source before emailing. First clear existing candidates (section 2), then search one source (section 1); as soon as it yields a candidate, run section 2 for it before searching again.

## 1. hiring_signal_discovery

Loop until no source is left or the budget ends:
1. `JS source next --kind outreach_linkedin`, then `--kind outreach_google`. LinkedIn not logged in (the agent reports it): its sources are skipped, Google still runs.
2. `JS source update --id ID --status in_progress --run-id RUN`; `JS run dispatch --run-id RUN --agent hiring-signal-discovery`; dispatch `hiring-signal-discovery` for that one source with that `unit_id` and watch it with `JS run watch --unit <unit_id>` as in the shared rules (it returns after the first verified vacancy or 10 posts; a source left `in_progress` is dispatched again after outreach).
3. Verify with `JS source list --kind K` and `JS opp list --status NEW --limit 50`; checkpoint.

## 2. outreach (database candidates first, then new signals) and 3. followups

As in the "Outreach and followups phases" of `references/orchestrator.md`. Quota 0 in send mode: go to followups and report `SKIPPED_EMAIL_QUOTA_REACHED` in the continuation.

## End of run

As in `references/orchestrator.md` with `--mode emails`. Final report, numbers from `report` only:
- Search results seen: N | Hiring posts inspected (signal opportunities created or merged this run): N | Direct employers found: N | Hiring managers identified: N
- Emails verified: N | Emails drafted: N | Emails sent: N | Emails skipped: N (by reason table) | Responses: N
- Remaining outreach opportunities: N, plus continuation point and quota used today
- Warnings: CV warnings, LinkedIn/Gmail limitations, audit issues; in draft mode say the drafts are waiting in Gmail Drafts for the user to review and send, and that due follow-ups were not sent
