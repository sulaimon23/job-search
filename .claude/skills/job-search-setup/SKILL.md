---
name: job-search-setup
description: "Onboarding: read your CV PDF(s) from <workspace>/cvs/, build job-search-config/ with the setup CLI, and ask each remaining question once. Writes local config files only; user-triggered only."
disable-model-invocation: true
---

# job-search-setup

Invoking this command is the user's instruction to create or complete their personal config from their CV(s). It sends no email and submits no application. `JS` is shorthand for `python3 scripts/jobsearch.py`, spelled out in full, run from the repo root, ONE command per Bash call (no variables or chaining), foreground. Reference for every key: `references/candidate-profile.md`.

## Hard rules

- Never invent a fact. A value comes from a CV or from the user's answer in this session; otherwise leave it out. Legal facts (`legal: true`: nationality, work authorization, criminal record, clearance, agreements, date of birth, self-identification) come only from the user's own words, never from the CV.
- Personal data stays in `<workspace>/job-search-config/` and `<workspace>/cvs/`: never in tracked files, docs, memory or issue text, never sent to an external service. Never touch `config/*.example.json`.
- Never overwrite an existing profile without showing the change and getting a yes.
- Never assume the user's country, language or profession; take them from the CV or the user.
- Never run `/job-search-run`, `/job-search-emails` or `/job-search-board`.

## Steps

0. `ls scripts/jobsearch.py` (else STOP: start Claude Code from the cloned repo root). Workspace = repo root unless the user named another folder (`--workspace <path>` on every command).

1. CVs: list `<workspace>/cvs/*.pdf`. Copy PDFs the user pointed to into it (never move originals, never overwrite a different file of the same name). None: STOP and ask for their CV PDF(s).

2. Existing profile? `JS setup status`. If `profile_exists` is true, skip to step 5 (ask only what is missing; offer `JS config migrate --dry-run` once if the profile still has `unknown_patterns`/`known_answers`). Never re-scaffold without a yes (`--force`).

3. Read each PDF with the Read tool. Extract only what is printed: name, email, phone (as printed, with country code), LinkedIn/GitHub/portfolio, city and country, total years of professional experience (say how computed), per CV its headline title and 5 to 10 strongest skills, `experience` (name, `kind` employment|contract|project, `cvs`, and for dated roles `title`, `start`/`end` as `YYYY-MM` with `end` `"present"`, `technologies` named in that role's own entry), `education` (year `null` if CVs disagree), `certifications`, and the languages, tools and degree result the CV states. If CVs contradict each other add a `cv_warnings` entry. Timezone: the IANA name of the CV city (ask if unsure).

4. `JS setup scaffold --json '<object>'` (shape: "scaffold input" in the reference). Put CV-derived answers in `answers` (`target_roles` from the CV titles, `languages`, `ai_tools`, `skills`, `degree_result`, `experience_topics` only those the CV shows). It writes both config files and returns `validation` and `status`. Show the user a short summary of the CV-extracted values to confirm or correct (correct with `setup answer`); do not re-ask them.

5. Loop until nothing is open: `JS setup questions` returns `questions` (ordered, each `{id, question, why, type, options?, hint?, tier, legal}`), `next_batch` (up to 4 ids of one group) and `counts`.
   - Ask the `next_batch` with ONE AskUserQuestion call (max 4 questions). Use the question text as is; for `bool` give Yes / No, for `choice`/`multi` the `options`; every question also gets "Skip" (and for `legal: true` say it is answered only from their own words). A free-text or structured answer goes through "Other".
   - Turn answers into `JS setup answer --json '{"answers": {"<id>": value}}'` (values by `type`: bool, text, number, choice, multi, text_list, money `{amount,currency,period}`, country, country_list, language_list, locality, ...). Pay figures must be gross. Fix every id in `errors` by asking again; valid ones are already stored.
   - "Skip" -> `JS setup decline --id <id>` (required questions cannot be skipped).
   - Tier `required` first, then `important`. Afterwards offer once: "Answer the optional questions too (`JS setup questions --tier optional`)?" and loop the same way if yes.

6. Confirm: show a short summary (not raw JSON) of identity, location/timezone, years, pay floor, work preferences and locality, authorization, what was skipped, CV table. Apply edits with `setup answer`. Final only after an explicit yes.

7. Validate: `JS config validate` (fix every error, report warnings), `JS init`, then `JS preflight --mode run` (opens a run row; expected). Report `ok`, `setup_required` (must be false), `setup_gaps`. Registry errors unrelated to config: say so, do not fix the project.

8. Final message (brief): files written (keep out of version control); this tool submits real applications in their logged-in browser and writes Gmail drafts (sends only if `emails_as_drafts` is false); skipped questions park matching applications until `/job-search-answers`; start with a short supervised `/job-search-run`.
