---
name: job-search-setup
description: "Onboarding: read your CV PDF(s) from <workspace>/cvs/ and generate job-search-config/candidate-profile.json and cv-selection.json after asking only what a CV cannot tell. Writes local config files only; user-triggered only."
disable-model-invocation: true
---

> **Shell rule (zsh does not word-split variables).** `JS` in this file is shorthand only. Always run the full command `python3 scripts/jobsearch.py <args>` from the repo root (the current working directory). Never put the command in a shell variable (`JS=...; JS ...` fails in zsh).

# job-search-setup

Invoking this command is the user's instruction to create their personal config from their CV(s). This command sends no emails and submits no applications. Run shell commands in the foreground with a timeout; no background processes.

## Hard rules

- Never invent a fact. Every value in `identity`, `links`, `location`, `years_experience`, `experience`, `education`, `certifications`, `facts` and `known_answers` must come from a CV or from an answer the user gave in this session. If unsure, leave it out (use `null` for `education.year`, omit an optional link) and tell the user.
- Personal data stays inside the workspace: write only to `<workspace>/job-search-config/` and `<workspace>/cvs/`. Never write it into the repository's tracked files (including `config/*.example.json`, which must stay untouched), docs, memory files, issue text or any other location, and never send it to an external service.
- Never overwrite an existing `candidate-profile.json` or `cv-selection.json` without showing the user a summary of the change and getting a yes.
- Never assume the user's country, region or nationality. The tool serves users anywhere in the world: take the location from the CV or the user's answer, never default to Nigeria or Africa, and keep example values (such as Kenya) out of the result.
- Do not run `/job-search-run`, `/job-search-emails` or `/job-search-board`.

## 0. Locate the repo root and workspace

The repo root is the current working directory (the directory containing `scripts/jobsearch.py`). Verify with `ls scripts/jobsearch.py`; if it is missing, STOP and tell the user to start Claude Code from the cloned repo root. Commands are relative to it. Workspace = the repo root unless the user named another folder (then pass `--workspace <path>`).

## 1. Find the CVs

List `<workspace>/cvs/*.pdf`.

- If the user passed one or more file or folder paths, copy those PDFs into `<workspace>/cvs/` (create it; keep file names; never move or delete the originals; do not overwrite a different existing file of the same name without asking).
- If there are no PDFs at all, STOP: tell the user to put their CV PDF(s) in `<workspace>/cvs/` (or re-run `/job-search-setup <path-to-cv.pdf>`), and do nothing else.
- Several CVs are normal (for example one per specialty); one is fine too.

## 2. Read the CVs

Read each PDF with the Read tool (PDF support; use the `pages` parameter for PDFs over 10 pages). Extract, per CV and then merged:

- identity: full name (split into first and last), email, phone (split into country code and national number);
- links: LinkedIn, GitHub, portfolio or personal site (only those printed on the CV);
- location: city, country, ISO 3166 alpha-2 code, region (one of `africa`, `americas`, `asia`, `europe`, `oceania`, as in `registry/countries.json`), and the IANA timezone name with its UTC offset (derive from the city; if the country spans several zones and the city does not settle it, ask);
- total years of professional experience (from the earliest professional role to today; say how you computed it; if CVs disagree, say so);
- for each CV: the headline title and the skills, tools and technologies it lists;
- employers/clients (`experience`: name, `kind` of `employment`, `contract` or `project`, and which CV keys include it). For every role the CV dates, also record `title` (the job title printed for that role, not the CV headline), `start` and `end` as `YYYY-MM` (`end` is `"present"` for a current role; a role with only a year and no month gets no dates) and `technologies`: only the tools and technologies the CV names inside that role's own entry (its stack line or bullets), never the general skills list and never ones merely implied (Angular does not imply TypeScript). The current role and the years per technology asked on application forms are computed from these dated roles, so the user is never asked for them when the CV states them, education (qualification, institution, year; year `null` if CVs disagree or it is absent), certifications (name, issuer, date).

If CVs contradict each other on a fact, do not pick silently: add a `cv_warnings` entry and ask about it in the question batch below.

## 3. Ask what a CV cannot tell (one short batch)

Ask all of these in a single message and wait. Do not ask about anything already on the CVs:

1. Minimum acceptable compensation (the salary floor; roles paying less are skipped): amount, currency (3-letter code), period (hour/day/week/month/year). Ask for the gross (pre-tax) amount only; if the user gives a net figure, ask for the gross equivalent. Store `basis` as `"gross"`. Also ask whether to apply to listings that state no pay (default no) and store it as `apply_if_unstated`.
2. Work preferences: fully remote, international remote (employer in another country), hybrid, willing to relocate (each yes/no).
3. Locality, where the user is willing to work: `worldwide` (anywhere), `only certain regions` (choose from africa, americas, asia, europe, oceania) or `only certain countries` (get the countries and convert to ISO 3166 alpha-2 codes); and whether to always include their home country (default yes). Explain that it limits which regional job boards are searched and which hybrid/onsite roles are accepted, and that remote roles still need their country, region or worldwide to be explicit.
4. Target roles (they guide the CV categories; if the user has no preference, say so and use the CV titles).
5. Anything on the CVs that is out of date or should be left out (for example an old phone number).
6. Optional answers to common form questions (the `facts` section; each may be skipped, and a skipped one simply parks matching applications until the user answers via `/job-search-answers`): expected compensation (amount, currency, period, and whether it differs for contract vs full-time); years with a main technology ONLY for technologies the user targets that no dated CV role names (show the years computed from the CV first, and ask only about the gaps); the current role ONLY if the CV has no dated role ending "present" or has several; availability (notice period, earliest start date); nationality; the countries the user is legally authorised to work in (ISO2); and, only when `location.country` is Nigeria, NYSC status (completed, exempted or not completed) and whether they hold an NIMC slip. Facts come only from the user's answers or the CV; never infer one, and never fill a legal fact (nationality, work authorization, NYSC/NIMC) unless the user states it.
7. Optionally, `answers_policy.generate_narratives` (default false): explain that when true, the agent writes short answers to essay-style text questions ("why do you want to work here", "tell us about...") using only the CV and the listing, and every submitted answer is stored for audit. Ask yes or no.

The daily outreach cap is fixed at 10 emails and is not configurable; do not ask about it.

Answers to the optional questions above go into `facts` / `answers_policy`, never into `known_answers`: categorised questions (salary, notice period, years with a technology, nationality, work authorization, current role, NYSC/NIMC) can only be answered from `facts`. Anything the user does not answer stays unknown (see section 5). If the user volunteers an answer to some other form question (for example a sponsorship need), add one narrowly worded `known_answers` entry only if it is not in an `unknown_patterns` category, and tell them it will be submitted on real applications.

## 4. Propose the CV selection

Show the user a short table: one row per CV with its `key` (short lower-case slug such as `backend`, `devops`, `generalist`), `title`, PDF file name, and the 5 to 10 strongest keywords.

- Use `config/cv-selection.example.json` as the schema. Each `cvs.<key>` has `category_bonus` (use 6), `category_titles` (regexes matching job titles that fit this CV) and `evidence_keywords` (regex to weight; the strongest, most specific skills 2 to 3, general ones 0.5 to 1.5). Keywords must come from what that CV actually contains. Use word-boundary regexes for short tokens (`\\bgo\\b` in JSON) and escape metacharacters.
- Set `tie_breaker` to the key of the most general CV. With a single CV, that CV is the tie-breaker.
- Keys must be identical in `cv-selection.json` and in `candidate-profile.json` under `cvs`.

## 5. Build the files

Read `config/candidate-profile.example.json` and `cv-selection.example.json` and produce files with exactly the same structure (same top-level keys, same nested keys, same types). Drop only the `_readme`/`notes` text that describes the example; keep `form_matching_note`.

`candidate-profile.json`:

- `identity`, `links`, `location`, `timezone` (`name`, `utc_offset_hours`, `label` such as `UTC+1`), `years_experience`, `work_preferences`, `minimum_compensation` (`amount`, `currency`, `period`, `basis`, `apply_if_unstated`), `locality` (`scope` of `worldwide`, `regions` or `countries`; `regions` and `countries` lists, empty when unused; `include_home_country` boolean, `true` unless the user said otherwise), `cvs` (`file`, `title`, `header_email` per key), `cv_tie_breaker`, `experience`, `education`, `certifications`, `cv_warnings`, and, only with the user's answers, `facts` (`expected_compensation {amount, currency, period, by_employment_type?}`, `current_role {employer, title, since}`, `skill_years {technology: years}`, `availability {notice_period, earliest_start}`, `work_authorization {countries: [ISO2]}`, `nationality`, `local_eligibility {nysc_status, nimc_slip}`) and `answers_policy {generate_narratives}`. Omit `facts` sub-keys the user did not answer (drop the example's values; the example's `facts` and `answers_policy` are placeholders). `facts` and `answers_policy` are optional in the file.
- `known_answers`: start from the example's entries (keep every `key` and `patterns` array; they are tested form-matching logic) and replace only `value` and `source` with the candidate's true facts: names, email, phone (full, country code, national), city, state/province (only if certain from the city; otherwise remove that entry), country, location display, timezone, links (remove the entry for a link the CV does not have), years of experience, relocate/remote answers from the user's replies, highest education, graduation year (only if certain; otherwise remove it), school, degree, field of study. Keep `how_did_you_hear` and `resume_cv` with their `<SOURCE>` and `<CV>` placeholders unchanged: the rules engine fills them at run time.
- Replace every example-specific token in the patterns. The example is written for a candidate based in Kenya and educated at "Example University": rename `resides_in_kenya` to the user's country (for example `resides_in_<country>`), replace `kenya|nairobi` in its patterns and in the `residence_outside_kenya` unknown category with the user's country and city, and replace `example\\s+university` in the `graduation_year_bachelor` and `graduation_year` patterns with the user's school (or remove those entries if the year is unknown).
- `unknown_patterns`: copy the example's list unchanged apart from the home-country edit above. Legal declarations (consent, work authorization, visa sponsorship, security clearance, criminal record), salary (current and expected), notice period and start date, references, demographics, date of birth and similar stay unknown unless the user answered the matching `facts` question (those fields are then answered from `facts`). Never add a `known_answers` entry that answers them.

Write to `<workspace>/job-search-config/` (create it) as 2-space indented UTF-8 JSON. No example placeholder may survive: `Jane Doe`, `jane@example.com`, `Example University` and so on.

## 6. Confirm with the user

Show a short summary (not the raw JSON): identity and contact, location and timezone, years of experience, minimum compensation, locality, work preferences, the `facts` you recorded and whether narratives are on (state clearly that these answers will be submitted on real applications), the CV table, facts you could not find or that conflict, and the question categories that stay unanswered. Ask the user to confirm or edit. Apply edits and re-show only what changed. Treat the files as final only after an explicit yes; if the user is not ready, say the files are drafts and `/job-search-run` should not be used yet.

## 7. Validate

Run, following the shell rule above:

1. `JS config validate --workspace <path>`. It checks that both files exist and parse, required keys and types, that every CV has a PDF in `cvs/`, that the CV keys match, that every regex compiles, that the timezone is a valid IANA name, that the minimum compensation and `locality` values are valid, and that no example placeholder remains. Fix every entry in `errors` and re-run until `ok` is true; report `warnings` to the user.
2. `JS init --workspace <path>`, then `JS preflight --mode run --workspace <path>`. Report `ok`, `setup_required` (must be false), `cv_status` and any warnings. Preflight opens a run row; that is expected. If `ok` is false for a reason unrelated to the config (for example registry errors), say so and do not try to fix the project.

## 8. Final message

Tell the user, briefly:

- which files were written and where; they hold personal data and must stay out of version control and out of any shared location;
- the validate and preflight results;
- this tool sends real emails from their Gmail and submits real applications through their logged-in browser: review `job-search-config/candidate-profile.json`, `cv-selection.json` and the CVs first, and start with a short supervised `/job-search-run`;
- applications that hit a question not covered by `facts` are parked, not skipped; answer them later with `/job-search-answers`;
- next step: `/job-search-run`.
