---
name: job-search-answers
description: "Answer the questions that parked applications are waiting on: shows each unanswered form question, asks you for the true answer, stores it in your profile and requeues the jobs for the next run. Edits job-search-config/candidate-profile.json only; sends and submits nothing; user-triggered only."
disable-model-invocation: true
---

# job-search-answers

Invoking this command is the user's instruction to answer the questions earlier runs parked. Run it between runs, never during one. With `/job-search-setup` it is the only skill that asks the user questions. It submits nothing and sends no email; the next `/job-search-run` or `/job-search-board` applies the requeued jobs first.

`JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full, run from the repo root, ONE command per Bash call (no chaining, variables or `python3 -c`). Read the profile with the Read tool, never through a shell.

## Hard rules

- The answer must come from the user. Never suggest, infer, guess or invent a value, never pre-select an option, never copy a value from a CV, another form or an example file as if the user gave it.
- Legal questions (`legal: true`: work authorization, nationality, national-service/ID status, criminal record, visa, declarations) must be answered by the user verbatim. Always offer "Don't answer: skip these jobs".
- Say once at the start that answers are submitted on real applications.
- Personal data stays in `<workspace>/job-search-config/candidate-profile.json`; never write it elsewhere, never touch `config/*.example.json`.
- Never run `/job-search-run`, `/job-search-board` or `/job-search-emails`.

## Steps

0. Verify `ls scripts/jobsearch.py` (else STOP: start Claude Code from the cloned repo root). No `job-search-config/candidate-profile.json`: tell the user to run `/job-search-setup` first and stop.

1. `JS input list` returns `{status, total_jobs_waiting, questions:[{question_key, category, legal, count, jobs:[{job_id, employer, title, label, options}]}]}`, most jobs first. Empty: say nothing is waiting, offer step 7, stop after it. Read the profile once (re-read after edits).

2. One `question_key` group at a time: show the key, the exact form labels, the employers/titles (job count) and the form's `options` (for choice fields the answer must be one of them). Ask with AskUserQuestion: the form's options when they exist, free typing, and "Don't answer: skip these jobs". Ask follow-ups only as the mapping below says.

3. Before adding a `known_answers` entry, check whether a profile field answers the question and prefer adjusting that field: `facts.work_authorization` (`countries`, `complete`), `outreach.experience_line`, `location.address` / `location.postal_code`, `years_experience`, `work_preferences`. Identity, links, location, timezone, years, work preferences, education, the applied role (matched from the vacancy title) and the home-country residence question are derived automatically and are never parked. A `known_answers` entry shadows a derived answer only when its `key` matches.

   Edit the profile with the Edit tool (add `facts` and sub-keys if missing; every sub-key optional; true statements only; `config validate` checks it):
   - `facts.expected_compensation`: `{amount (>0), currency (ISO), period (month|year|hour), by_employment_type?: {"<type>": {amount, currency, period}}}`
   - `facts.current_role`: `{employer, title, since: "YYYY-MM"}`
   - `facts.skill_years`: `{"<technology, lower case>": <number >= 0>}`
   - `facts.availability`: `{notice_period, earliest_start}` (non-empty strings)
   - `facts.work_authorization`: `{countries: ["<ISO2 upper case>"], complete?: true|false}` (`complete: true` only if the user states the list is exhaustive)
   - `outreach.experience_line`: non-empty string, the phrase after "I've spent the last N years" in the outreach email
   - `facts.nationality`: non-empty string
   - `facts.local_eligibility`: `{nysc_status: completed|exempted|not_completed, nimc_slip: true|false}` (Nigeria-specific national-service and ID slip)
   - `facts.self_identification`: `{gender?, pronouns?, ethnicity?, disability?, veteran?, orientation?}`, each a non-empty string or a list of acceptable spellings (first match wins)
   - `facts.referees`: `[{name, email?, phone?, address?, relationship?, company?, title?}]` (non-empty strings; order = "Referee 1", "Referee 2", ...)
   - `answers_policy.generate_narratives`: true|false

| question_key | where it goes |
|---|---|
| `expected_salary[:<CCY>]` | `facts.expected_compensation`: amount, currency (a `:<CCY>` key means the form uses that currency; the stored one must match or the field stays unknown), period; ask if contract differs from full-time (`by_employment_type`). |
| `skill_years:<tech>[+<tech>]` | First read the CV PDFs in `cvs/`: if a dated role's own entry names the technology but the profile's `experience` entry lacks it (or its dates), fix that entry exactly as the CV prints it and tell the user (years are then computed). Ask only when no dated CV role names it: `facts.skill_years.<tech>`, one number each. `years_experience_technology`: technology not recognised in the label; ask which. |
| `availability_notice` | `facts.availability.notice_period` and/or `earliest_start`, whichever the label asks. |
| `current_role` | Computed from the CV's dated role ending `present`; ask and store `facts.current_role` only when the CV has none or several. |
| `nationality_citizenship` | `facts.nationality`. |
| `work_authorization` | `facts.work_authorization.countries`: only countries the user explicitly confirms they may legally work in (ISO2). Plain "authorised to work in <one country>" yes/no questions are answered Yes for a listed country. Ask the user whether the list is complete: only then (`complete: true`) are countries outside it answered No and "require sponsorship for <country>" questions answered (Yes outside the list, No inside; H-1B and green-card questions map to US). Without `complete`, those questions stay unknown. |
| `local_eligibility` | `facts.local_eligibility`. A "No" to a national-service question is never filled automatically. |
| `label:<...>`, `<key>:options`, other categories without a facts slot | a new `known_answers` entry `{"key":"<snake_case>","patterns":["<regex matching the WHOLE normalised label>"],"value":"<answer>","source":"user answer <YYYY-MM-DD>"}` (`"boolean": true` only for yes/no). Patterns match the whole lower-cased label with a leading "your", trailing `*`, `(required)` and punctuation removed. For a choice field the value must be exactly one option. `<key>:options` means an existing answer was not among the options: fix or add the right value. |
| `eeo:<topic>` (`gender`, `pronouns`, `ethnicity`, `disability`, `veteran`, `orientation`) | A required self-identification question (the bare question, such as "Gender" or "Veteran status", never a yes/no question or a sentence that only mentions the word) on a form that offers no way to decline. Say exactly that, show the form's options, and offer "Don't answer: skip these jobs" first. If the user answers: `facts.self_identification.<topic>` = their choice, worded exactly as the option. It is used ONLY on forms with no decline option; wherever a form lets the candidate decline, the decline option is still chosen and the stored value is not disclosed. Never ask about a topic no job is waiting on. |
| `eeo:<topic>:options` | The stored value is none of this form's options: show the options; if one is the same answer in other words, make the stored value a list and add that exact wording (`["Male", "Man"]`); otherwise dismiss. Never add "Yes" or "No" to such a list. |
| `references` | The form asks for referees. Ask for each referee the form needs (`Referee Name 2` means at least two): name, and the details the labels ask for (email, phone, address, relationship, company, title). The user must confirm each person has agreed to be named as a referee; if not, dismiss. Store in `facts.referees` in the order given. Numbered referee fields are then filled from it (only where the form requires them); a free-form "list your references" box or an upload is not filled automatically: tell the user those jobs still wait and offer to dismiss them. |
| `narrative` | Not answered by the user: essay-style answers are written from the CV when `answers_policy.generate_narratives` is true (all stored for audit). Offer to set it true; otherwise dismiss (step 5). |

   A categorised question (salary, notice, years with a technology, nationality, work authorization, current role, national-service/ID) is always answered from `facts`: a `known_answers` entry can never answer it (`unknown_patterns` wins). Self-identification and referee questions are answered only from `facts.self_identification` and `facts.referees`. Other third-party questions (referrer, recruiter, hiring manager, emergency contact) and external tasks (take-homes, assessments, videos) are never parked and never answered.

4. `JS config validate` after the edits; fix every error you introduced and re-run until `ok` is true; report `warnings`.

5. Declined group: `JS input dismiss --key <question_key> --reason "user declined"` (permanently skips every job waiting only on that question). Tell the user how many jobs it skipped (`job_ids`).

6. `JS input resolve` (`--dry-run` first if the user wants a preview) returns `{requeued, still_waiting:[{job_id, question_keys}], no_snapshot, blocked_by_application, dry_run}` (plus `errors` when a stored form could not be re-checked). Tell the user: how many jobs were requeued (QUALIFIED again; the next run applies them first, re-reading each live form), which questions still wait and for how many jobs, and any `no_snapshot` or `errors` job (needs a fresh form read; leave it).

7. Older jobs skipped for good before parking existed (`SKIPPED_UNKNOWN_MANDATORY_FIELD` or `SKIPPED_UNKNOWN_LEGAL_DECLARATION`): offer to bring some back once the facts are filled in. `JS export xlsx`, tell the user to filter the "Skipped Opportunities" sheet of `job-search-tracker.xlsx` by those two codes (reasons also via `JS opp list --status SKIPPED --limit 200`, `JS opp get --job-id <id>`) and ask which jobs to requeue. Never requeue a job skipped for any other code (geography, pay, closed, duplicate, platform, mismatch, login/CAPTCHA); if its code is unconfirmed, do not requeue. Per job: `JS opp set --job-id <id> --status QUALIFIED --application-status ""` (the next run re-reads the live form; an unanswered question parks it). Report what was requeued.
