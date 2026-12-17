---
name: job-search-answers
description: "Answer the questions that parked applications are waiting on: shows each unanswered form question, asks you for the true answer, stores it in your profile and requeues the jobs for the next run. Edits job-search-config/candidate-profile.json only; sends and submits nothing; user-triggered only."
disable-model-invocation: true
---

# job-search-answers

Invoking this command is the user's instruction to answer the questions earlier runs parked. Run it between runs, never during one. With `/job-search-setup` it is the only skill that asks the user questions. It submits nothing and sends no email; the next `/job-search-run` or `/job-search-board` applies the requeued jobs first.

`JS` is shorthand for `python3 scripts/jobsearch.py`, spelled out in full, run from the repo root, ONE command per Bash call (no chaining, variables or `python3 -c`). Read the profile with the Read tool, never through a shell. Reference: `references/candidate-profile.md`.

## Hard rules

- The answer must come from the user. Never suggest, infer, guess or invent a value, never pre-select an option, never copy a value from a CV, another form or an example file as if the user gave it.
- Legal questions (`legal: true`: work authorization, nationality, national-service/ID, criminal record, visa, declarations) are answered by the user verbatim. Always offer "Don't answer: skip these jobs".
- Say once at the start that answers are submitted on real applications.
- Personal data stays in `<workspace>/job-search-config/candidate-profile.json`; never touch `config/*.example.json`.
- Never run `/job-search-run`, `/job-search-board` or `/job-search-emails`.

## Steps

0. `ls scripts/jobsearch.py` (else STOP). No `job-search-config/candidate-profile.json`: tell the user to run `/job-search-setup` first and stop.

1. `JS input list` returns `{status, total_jobs_waiting, questions:[{question_key, category, legal, count, jobs:[{job_id, employer, title, label, options}]}]}`, most jobs first. Empty: say nothing is waiting, offer step 6, stop after it.

2. One `question_key` group at a time: show the key, the exact form labels, employers/titles (job count) and the form's `options` (for choice fields the answer must be one of them). Ask with AskUserQuestion: the form's options when they exist, free typing, and "Don't answer: skip these jobs".

3. Store the answer as a GENERAL FACT whenever a setup question covers it, so the same question in other words never comes back. Find the question with `JS setup questions --all` (match by what the form asks; `path` shows the profile key), then `JS setup answer --json '{"answers": {"<id>": value}}'`. Examples: expected salary -> `expected_pay`; current salary -> `current_pay`; notice/start -> `notice_period`, `earliest_start`; nationality -> `nationality`; work authorization -> `work_auth_countries` + `work_auth_complete` (+ `work_auth_status`, `work_auth_sponsorship_later`); sponsorship or office-abroad forms -> `sponsorship_ok`, `office_abroad_ok`; languages, non-compete, criminal record, background check, clearance, over 18, travel, on call, overlap hours, employment types, address, postal code, AI tools, experience topics, degree result -> the matching id; essay questions -> `generate_narratives`; self-identification -> `self_identification`; referees -> `referees` (each must have agreed to be named); Nigeria NYSC/NIMC -> `nysc_status`, `nimc_slip`. Fix every id in `errors` by asking again. Years with one technology: first read the CV PDFs in `cvs/`; if a dated role names it but the profile's `experience` entry lacks it, fix that entry as the CV prints it (Edit tool) and tell the user; otherwise `facts.skill_years.<tech>` (Edit tool, one number, true statement) or, for completeness, `skills_complete` / `employment_history_complete` through `setup answer`.

   Add a one-off `known_answers` entry (Edit tool) ONLY when no setup question fits and the question is genuinely personal: `{"key":"<snake_case>","patterns":["<regex matching the WHOLE normalised label>"],"value":"<answer>","source":"user answer <YYYY-MM-DD>"}` (`"boolean": true` only for yes/no). Patterns match the whole lower-cased label with leading "your", trailing `*`, `(required)` and punctuation removed; a choice value must be exactly one option. Categorised questions are answered from `facts` first. Work authorization, visa, local eligibility, non-compete, nationality, national-service/ID, self-identification and referee questions are answered only from `facts`. For the others (salary, notice, years with a technology, languages, on call, ...) and for consent or declaration, criminal-record or clearance wordings the facts cannot answer, a `known_answers` entry that matches that exact label is used (store it only for the wording the user saw). Third-party questions (referrer, recruiter, hiring manager, emergency contact) and external tasks (take-homes, assessments, videos) are never parked and never answered. Identity, links, location, timezone, years, work preferences, education, applied role and home-country residence are derived automatically.

   Question keys with a special meaning: `skill_years:<tech>` (above); `current_role` (computed from a dated role ending `present`; ask only if the CV has none or several, then `facts.current_role {employer,title,since}`); `eeo:<topic>` (required self-identification on a form with no decline option: show the form's options, offer "Don't answer: skip these jobs" first; the stored value is used ONLY on such forms, wherever a decline option exists it is chosen instead); `eeo:<topic>:options` (stored value matches none of the form's options: if one is the same answer in other words make the stored value a list with that exact wording, never add Yes/No; else dismiss); `<key>:options` (a stored answer was not among the options: fix it); `references` (a free-form box or upload is not filled automatically: tell the user those jobs still wait, offer to dismiss); `narrative` (offer `generate_narratives`, else dismiss).

4. `JS config validate` after any manual edit; fix every error and re-run until `ok` is true; report `warnings`.

5. Declined group: `JS input dismiss --key <question_key> --reason "user declined"` (permanently skips every job waiting only on that question); also `JS setup decline --id <id>` when a setup question covers it so it is not asked again. Tell the user how many jobs were skipped (`job_ids`).

   Then `JS input resolve` (`--dry-run` first on request) returns `{requeued, still_waiting:[{job_id, question_keys}], no_snapshot, blocked_by_application, dry_run}` (plus `errors`). Tell the user how many jobs were requeued (QUALIFIED again; the next run applies them first, re-reading each live form), which questions still wait for how many jobs, and any `no_snapshot` or `errors` job (needs a fresh form read; leave it).

6. Older jobs skipped for good before parking existed (`SKIPPED_UNKNOWN_MANDATORY_FIELD`, `SKIPPED_UNKNOWN_LEGAL_DECLARATION`): offer to bring some back once the facts are filled in. `JS export xlsx`, tell the user to filter the "Skipped Opportunities" sheet of `job-search-tracker.xlsx` by those codes (reasons: `JS opp list --status SKIPPED --limit 200`, `JS opp get --job-id <id>`), ask which to requeue. Never requeue a job skipped for any other code (geography, pay, closed, duplicate, platform, mismatch, login/CAPTCHA) or with an unconfirmed code. Per job: `JS opp set --job-id <id> --status QUALIFIED --application-status ""`.
