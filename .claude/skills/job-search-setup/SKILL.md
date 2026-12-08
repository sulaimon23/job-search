---
name: job-search-setup
description: "Onboarding: read your CV PDF(s) from <workspace>/cvs/ and generate job-search-config/candidate-profile.json and cv-selection.json after asking only what a CV cannot tell. Writes local config files only; user-triggered only."
disable-model-invocation: true
---

# job-search-setup

Invoking this command is the user's instruction to create their personal config from their CV(s). It sends no email and submits no application. `JS` is shorthand for `python3 scripts/jobsearch.py`, always spelled out in full, run from the repo root, ONE command per Bash call (no variables or chaining), foreground with a timeout.

## Hard rules

- Never invent a fact. Every value in `identity`, `links`, `location`, `years_experience`, `experience`, `education`, `certifications`, `facts`, `outreach` and `known_answers` comes from a CV or from an answer the user gave in this session. If unsure, leave it out (`null` for `education.year`, omit an optional link) and tell the user.
- Personal data stays in `<workspace>/job-search-config/` and `<workspace>/cvs/`: never in tracked files (`config/*.example.json` stay untouched), docs, memory or issue text, and never sent to an external service.
- Never overwrite an existing `candidate-profile.json` or `cv-selection.json` without showing the change and getting a yes.
- Never assume the user's country, region or nationality (the tool serves users anywhere): take them from the CV or the user's answer, and keep every example value (the example file's names, city, country, school) out of the result.
- Never run `/job-search-run`, `/job-search-emails` or `/job-search-board`.

## 0. Repo root and workspace

Verify `ls scripts/jobsearch.py`; if missing STOP and tell the user to start Claude Code from the cloned repo root. Workspace = the repo root unless the user named another folder (then pass `--workspace <path>`).

## 1. Find the CVs

List `<workspace>/cvs/*.pdf`. If the user passed file or folder paths, copy those PDFs into `<workspace>/cvs/` (create it; keep names; never move or delete originals; never overwrite a different existing file of the same name without asking). No PDFs at all: STOP and tell the user to put their CV PDF(s) in `<workspace>/cvs/` (or re-run `/job-search-setup <path-to-cv.pdf>`). 

## 2. Read the CVs

Read each PDF with the Read tool (`pages` for over 10 pages). Extract, per CV and merged:
- identity (first and last name, email, phone as country code + national number); links (LinkedIn, GitHub, portfolio: only those printed on the CV);
- location: city, country (required), ISO2 code, region (`africa|americas|asia|europe|oceania`, as in `registry/countries.json`), IANA timezone with UTC offset (ask if the city does not settle it); `address` and `postal_code` only if the CV prints them or the user gives them (optional);
- total years of professional experience (earliest professional role to today; say how computed and if CVs disagree);
- per CV: headline title and listed skills;
- `experience`: name, `kind` (`employment|contract|project`), which CV keys include it. For every dated role also `title` (that role's title, not the CV headline), `start`/`end` as `YYYY-MM` (`end` `"present"` for a current role; a year without month gets no dates) and `technologies`: only those named inside that role's own entry (stack line or bullets), never the general skills list or implied ones (Angular does not imply TypeScript). The current role and years per technology on forms are computed from these, so the user is not asked when the CV states them;
- education (qualification, institution, year; year `null` if CVs disagree or it is absent), certifications (name, issuer, date).

If CVs contradict each other on a fact, do not pick silently: add a `cv_warnings` entry and ask in the batch below.

## 3. Ask what a CV cannot tell (one message, then wait)

Ask nothing already on the CVs.
1. Minimum acceptable compensation (roles paying less are skipped): amount, currency (3-letter), period (hour/day/week/month/year), GROSS (pre-tax; if the user gives net ask for the gross equivalent); store `basis: "gross"`. Also whether to apply to listings that state no pay (default no) -> `apply_if_unstated`.
2. Location details a CV may not show: country (required), city, optional street address and postal code, timezone. Work preferences: fully remote, international remote (employer in another country), hybrid, willing to relocate (each yes/no). Also `work_preferences.apply_if_geo_unverified` (recommend yes, the default): with yes, a remote role that neither confirms nor excludes the user's country is applied to; explicit exclusions, residence or work-authorization requirements and timezone windows still skip, and hybrid/onsite roles abroad still skip. Trade-off: more applications and a few that turn out ineligible, versus no for strict mode where a remote role must name the user's country, region or worldwide. Store the answer as a boolean.
3. Locality: `worldwide`, `only certain regions` (africa, americas, asia, europe, oceania) or `only certain countries` (convert to ISO2); and whether to always include their home country (default yes). It limits which regional boards are searched and which hybrid/onsite roles are accepted; remote roles still need their country, region or worldwide to be explicit.
4. Target roles (no preference: use CV titles).
5. Anything on the CVs that is out of date or to leave out.
6. Optional `facts` (each may be skipped; a skipped one parks matching applications until `/job-search-answers`): expected compensation (amount, currency, period, differs for contract?); years with a target technology ONLY where no dated CV role names it (show the CV-computed years first); the current role ONLY if the CV has no dated role ending "present" or has several; availability (notice period, earliest start); nationality; countries they may legally work in (ISO2) and whether that list is complete (`facts.work_authorization.complete`: ask explicitly; true means it is exhaustive, so "authorised to work in X" is answered No and "require sponsorship for X" Yes for any other country X; leave it false or absent if unsure); and, only when `location.country` is Nigeria, `facts.local_eligibility` (national-service status, ID slip). Facts come only from the user's answers or the CV; never infer one; never fill a legal fact (nationality, work authorization, national-service/ID) unless the user states it.
7. `outreach.experience_line`: ask for the phrase that finishes "I've spent the last N years ..." in the fixed outreach email, e.g. "building and operating web applications" (what the user does, from their own words; without it the email says "working in software development" and `config validate` warns). The email itself is a fixed template rendered by `JS outreach compose`; never write or edit it here.
8. Optionally `answers_policy.generate_narratives` (default false): when true the agent writes short answers to essay-style questions ("why do you want to work here") using only the CV and the listing, and every submitted answer is stored for audit. Yes or no.

Optional answers go into `facts`/`answers_policy`/`outreach`, never `known_answers` (categorised questions can only be answered from `facts`). Identity, links, location, timezone, years of experience, work preferences and education are derived from the profile at form time: never copy them into `known_answers`. If the user volunteers an answer to a genuinely personal form question outside those, add one narrowly worded `known_answers` entry only if it is not in an `unknown_patterns` category, and tell them it will be submitted on real applications.

## 4. Propose the CV selection

Show a short table: per CV `key` (lower-case slug), `title`, PDF name, 5 to 10 strongest keywords. Use `config/cv-selection.example.json` as the schema: each `cvs.<key>` has `category_bonus` (6), `category_titles` (regexes matching fitting job titles) and `evidence_keywords` (weighted regexes; strongest specific skills 2 to 3, general 0.5 to 1.5), all from what that CV contains. Word-boundary regexes for short tokens (`\\bgo\\b` in JSON). `tie_breaker` = key of the most general CV (the only CV if single). Keys must be identical in `cv-selection.json` and in `candidate-profile.json` `cvs`.

## 5. Build the files

Read `config/candidate-profile.example.json` and `cv-selection.example.json` and produce files with exactly the same structure (same keys and types). Drop only the `_readme`/`notes` text describing the example; keep `form_matching_note`.

`candidate-profile.json`:
- `identity`, `links`, `location`, `timezone` (`name`, `utc_offset_hours`, `label` e.g. `UTC+1`), `years_experience`, `work_preferences` (`fully_remote`, `international_remote`, `hybrid`, `relocation`, `apply_if_geo_unverified`), `minimum_compensation` (`amount`, `currency`, `period`, `basis`, `apply_if_unstated`), `locality` (`scope` `worldwide|regions|countries`; `regions`, `countries` lists, empty when unused; `include_home_country` true unless the user said otherwise), `cvs` (`file`, `title`, `header_email` per key), `cv_tie_breaker`, `experience`, `education`, `certifications`, `cv_warnings`, and only with the user's answers `facts` (`expected_compensation {amount, currency, period, by_employment_type?}`, `current_role {employer, title, since}`, `skill_years {technology: years}`, `availability {notice_period, earliest_start}`, `work_authorization {countries: [ISO2], complete}`, `nationality`, `local_eligibility {nysc_status, nimc_slip}`) `outreach {experience_line}` and `answers_policy {generate_narratives}`. `location` may also carry `address`, `postal_code` and `state` when the user gave them. Omit `facts` sub-keys the user did not answer (the example's values are placeholders; `facts` and `answers_policy` are optional).
- `known_answers`: keep only the example's `how_did_you_hear` and `resume_cv` entries, unchanged (their `<SOURCE>` and `<CV>` placeholders are filled at run time). Do NOT add entries for names, email, phone, city, state, country, address, timezone, links, years of experience, relocate/remote answers, school, degree, field or graduation year: the engine derives them from the profile.
- Replace every example-specific token that survives in patterns: replace `example\\s+university` in the `graduation_year` unknown pattern with the user's school (or leave the education year `null` and remove that token if the year is unknown). The residence-outside-home category is built in and needs no editing.
- `unknown_patterns`: copy the example's list unchanged apart from that school edit. Legal declarations (consent, work authorization, visa sponsorship, security clearance, criminal record), salary, notice period and start date, references, demographics, date of birth and similar stay unknown unless the user answered the matching `facts` question. Never add a `known_answers` entry that answers them.

Write to `<workspace>/job-search-config/` (create it) as 2-space indented UTF-8 JSON. No example placeholder may survive (`Jane Doe`, `jane@example.com`, `Example University`, ...).

## 6. Confirm

Show a short summary (not raw JSON): identity, location and timezone, years of experience, compensation, locality, work preferences (with `apply_if_geo_unverified`), the outreach `experience_line`, work authorization countries and whether the list is complete, the `facts` recorded and whether narratives are on (say these answers will be submitted on real applications), the CV table, facts missing or conflicting, and the categories left unanswered. Ask the user to confirm or edit; apply edits and re-show only what changed. Final only after an explicit yes; otherwise say the files are drafts and `/job-search-run` should not be used yet.

## 7. Validate

1. `JS config validate --workspace <path>`; fix every `errors` entry and re-run until `ok` is true; report `warnings`.
2. `JS init --workspace <path>`, then `JS preflight --mode run --workspace <path>` (it opens a run row; expected). Report `ok`, `setup_required` (must be false), `cv_status`, warnings. If `ok` is false for a reason unrelated to the config (e.g. registry errors), say so; do not fix the project.

## 8. Final message (brief)

Files written and where (personal data: keep out of version control); validate and preflight results; this tool submits real applications through their logged-in browser and writes Gmail drafts (sends only if `emails_as_drafts` is false), so review the config and CVs first and start with a short supervised `/job-search-run`; questions not covered by `facts` park the application and are answered later with `/job-search-answers`.
