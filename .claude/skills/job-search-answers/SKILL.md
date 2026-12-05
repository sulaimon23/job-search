---
name: job-search-answers
description: "Answer the questions that parked applications are waiting on: shows each unanswered form question, asks you for the true answer, stores it in your profile and requeues the jobs for the next run. Edits job-search-config/candidate-profile.json only; sends and submits nothing; user-triggered only."
disable-model-invocation: true
---

> **Shell rule (zsh does not word-split variables).** `JS` in this file is shorthand only. Always run the full command `python3 scripts/jobsearch.py <args>` from the repo root (the current working directory). Never put the command in a shell variable (`JS=...; JS ...` fails in zsh). Run exactly one `python3 scripts/jobsearch.py ...` command per Bash call: never chain commands (`;`, `&&`, `|`), never use `python3 -c` or other inline scripts. Read the profile with the Read tool, never through a shell command.

# job-search-answers

Invoking this command is the user's instruction to answer the questions that earlier runs parked. Run it between runs, never during one. Together with `/job-search-setup` this is the only skill that asks the user questions. It submits no applications and sends no emails; the next `/job-search-run` or `/job-search-board` applies the requeued jobs first.

## Hard rules

- The answer must come from the user. Never suggest, infer, guess or invent a value, and never pre-select an option for them. Do not copy a value from a CV, another form or an example file as if the user had given it.
- Legal questions (`legal: true`: work authorization, nationality, NYSC/NIMC, criminal record, visa, declarations) must be answered by the user verbatim. Always offer "Don't answer: skip these jobs".
- Answers are submitted on real applications: say so once at the start.
- Personal data stays in `<workspace>/job-search-config/candidate-profile.json`. Never write it anywhere else, never touch `config/*.example.json`.
- Do not run `/job-search-run`, `/job-search-board` or `/job-search-emails`.

## 0. Locate the repo root

The repo root is the current working directory (the directory containing `scripts/jobsearch.py`). Verify with `ls scripts/jobsearch.py`; if it is missing, STOP and tell the user to start Claude Code from the cloned repo root. If `job-search-config/candidate-profile.json` does not exist, tell the user to run `/job-search-setup` first and stop.

## 1. List what is waiting

Run `JS input list`. Output: `{status, total_jobs_waiting, questions:[{question_key, category, legal, count, jobs:[{job_id, employer, title, label, options}]}]}`, groups sorted by job count (most first).

If `questions` is empty: say nothing is waiting, offer step 6 (older skipped jobs), and stop after it.

Read `job-search-config/candidate-profile.json` with the Read tool (once; re-read after edits).

## 2. Ask, one question_key group at a time (most jobs first)

For each group show the user: the question_key, the exact form labels, the employers/titles (job count), and the options when the forms had them (`options`; for choice fields the answer must be one of them). Then ask with AskUserQuestion: the options from the forms when they exist, plus free typing for the user's own answer, plus "Don't answer: skip these jobs". Ask follow-ups only as listed in the mapping below.

## 3. Map the answer into the profile

Edit `job-search-config/candidate-profile.json` with the Edit tool. Add `facts` (and sub-keys) if missing. Schema (every sub-key optional; true statements only; `config validate` checks it):

- `facts.expected_compensation`: `{"amount": <number > 0>, "currency": "<3-letter ISO>", "period": "month|year|hour", "by_employment_type": {"<type, e.g. contract>": {amount, currency, period}}}` (`by_employment_type` optional)
- `facts.current_role`: `{"employer": "...", "title": "...", "since": "YYYY-MM"}`
- `facts.skill_years`: `{"<technology, lower case, e.g. react, node.js>": <number >= 0>}`
- `facts.availability`: `{"notice_period": "...", "earliest_start": "..."}` (non-empty strings)
- `facts.work_authorization`: `{"countries": ["<ISO2 upper case>", ...]}`
- `facts.nationality`: non-empty string
- `facts.local_eligibility`: `{"nysc_status": "completed|exempted|not_completed", "nimc_slip": true|false}` (Nigeria-specific)
- `answers_policy.generate_narratives`: `true|false`

question_key to slot:

| question_key | where it goes |
|---|---|
| `expected_salary` or `expected_salary:<CCY>` | `facts.expected_compensation`: ask amount, currency (a `:<CCY>` key means the form uses that currency; the stored currency must match the form's or the field stays unknown), period. Ask whether it differs for contract vs full-time; if so fill `by_employment_type`. |
| `skill_years:<tech>` or `skill_years:<a>+<b>` | First check the CV (read the PDFs in `cvs/`): if a dated role's own entry names the technology but the profile's `experience` entry for that role lacks it (or lacks `start`/`end`), fix that `experience` entry instead (add the technology, title or dates exactly as the CV prints them) and tell the user; years are then computed from the CV. Ask the user only when no dated CV role names it: `facts.skill_years.<tech>`, one number per technology (ask each separately). `years_experience_technology` means the technology was not recognised in the label: ask the user which technology it is. |
| `availability_notice` | `facts.availability.notice_period` and/or `earliest_start`, whichever the label asks. |
| `current_role` | Normally computed from the CV's dated role ending `present`. Only when the CV has none, or several current roles, ask the user and store `facts.current_role` (employer, title, since). |
| `nationality_citizenship` | `facts.nationality`. |
| `work_authorization` | `facts.work_authorization.countries`: only countries the user explicitly confirms they are legally authorised to work in (ISO2). Only plain "authorised to work in <one country>" yes/no questions are answered from this; sponsorship questions stay unknown. |
| `local_eligibility` | `facts.local_eligibility` (`nysc_status`, `nimc_slip`). The answer "No" to a NYSC question is never filled automatically. |
| `label:<...>`, `<key>:options`, other categories without a facts slot | a new `known_answers` entry: `{"key": "<short snake_case>", "patterns": ["<regex matching the WHOLE normalised label>", ...], "value": "<answer>", "source": "user answer <YYYY-MM-DD>"}` (add `"boolean": true` only for a yes/no question). Patterns match the whole lower-cased label with a leading "your", a trailing `*`, `(required)` and punctuation removed. For a choice field the value must be exactly one of the options. `<key>:options` means an existing answer was not among the field's options: fix or add the right value. |
| `narrative` | Not answered by the user. Explain that essay-style answers are written automatically from the CV when `answers_policy.generate_narratives` is true (every submitted answer is stored for audit). Offer to set it to true; if the user does not want that, dismiss (step 5). |

A question whose category is in `unknown_patterns` wins over `known_answers`, so a `known_answers` entry can never answer a categorised question (salary, notice, years with a technology, nationality, work authorization, current role, NYSC/NIMC and the like). Explain this if the user asks, and use the facts slot. Third-party questions (referrer, recruiter, hiring manager), external tasks (take-homes, assessments, videos) and EEO questions are never answered this way.

## 4. Validate

After the edits run `JS config validate`. Fix every error you introduced and re-run until `ok` is true. Report `warnings`.

## 5. Declined questions

If the user declines a group: `JS input dismiss --key <question_key> --reason "user declined"`. This skips every job waiting only on that question (permanently) with the matching skip code. Tell the user how many jobs that skipped (`job_ids` in the output).

## 6. Requeue and report

Run `JS input resolve`. Output: `{requeued:[job_id], still_waiting:[{job_id, question_keys}], no_snapshot:[job_id], blocked_by_application:[{job_id, application}], dry_run}` (plus `errors` when a stored form could not be re-checked). Use `JS input resolve --dry-run` first if the user wants a preview.

Tell the user: how many jobs were requeued (they are QUALIFIED again and the next `/job-search-run` or `/job-search-board` applies to them first, re-reading each live form), which questions are still waiting and for how many jobs, and any `no_snapshot` or `errors` job (it needs a fresh form read; leave it).

## 7. Older skipped jobs (before parking existed)

Before parking existed, jobs whose forms had unknown mandatory fields were skipped for good with `SKIPPED_UNKNOWN_MANDATORY_FIELD` or `SKIPPED_UNKNOWN_LEGAL_DECLARATION`. Offer to bring some back, only after the user's facts are filled in.

1. The CLI has no per-code skip list. Run `JS export xlsx`, then tell the user to open the "Skipped Opportunities" sheet of `job-search-tracker.xlsx`, filter by those two codes, and read the recorded reasons (they name the unanswered field). Show the reasons you can obtain via `JS opp list --status SKIPPED --limit 200` and `JS opp get --job-id <id>`. Ask which jobs (by job id or employer and title) they want requeued. Never requeue a job skipped for any other code (geography, pay, closed vacancy, duplicate, excluded platform, technical mismatch, login/CAPTCHA, ...). If you cannot confirm a job's skip code, do not requeue it.
2. For each chosen job: `JS opp set --job-id <id> --status QUALIFIED --application-status ""`. The next run re-reads the live form and evaluates it again, so a question still unanswered parks the job instead of skipping it.
3. Report what was requeued.
