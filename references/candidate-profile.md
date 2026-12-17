# Candidate profile (the one reference)

Files, created by `/job-search-setup` (never edit the examples):

- `<workspace>/job-search-config/candidate-profile.json`: who you are and what you accept.
- `<workspace>/job-search-config/cv-selection.json`: how each CV is scored against a vacancy.
- `<workspace>/cvs/*.pdf`: your CVs; never modified.

`config/*.example.json` show the shape with a fictional person. Rule for every key: **absent means unknown**. Only facts printed on your CV or stated by you belong in the file. An unknown fact never blocks a job by itself: an application that needs it waits (`NEEDS_INPUT`) until you answer it, ideally once through `/job-search-setup`.

## Commands (all print one JSON object)

| Command | Purpose |
|---|---|
| `setup scaffold --json '{...}' [--force]` | Create both config files from CV-extracted data plus first answers. Refuses to overwrite without `--force` (then the old files are kept as dated `.bak` copies). |
| `setup questions [--tier required\|important\|optional] [--all]` | Open questions (no value, not declined), grouped and ordered. Default tiers: required and important. `--all` adds answered/declined ones with their current value. |
| `setup answer --json '{"answers": {"<id>": value}}'` | Validate, normalise and store. Valid answers are stored even if others fail; exit code 1 and `errors` per id. `languages`, `skills`, `work_auth_countries` and `referees` are ADDED to the stored list (same name = updated); to remove entries send `{"replace": [...]}`. Changing one of these lists clears its `*_complete` answer unless it is given in the same call. |
| `setup decline --id ID [--id ID2]` | "Don't answer": the question is not asked again (not possible for required ones). |
| `setup status` | `{ready, missing_required, unanswered_important, declined, ...}`. |
| `config validate` | Static check of both files. |
| `config migrate [--dry-run]` | Removes from an older profile the `unknown_patterns` / `known_answers` entries that are byte-identical copies of the shipped defaults (and the old `form_matching_note`). Everything else is untouched; your own entries stay. The previous file is kept as a dated `.bak` copy. It does not convert any other field. |

The questions live in `registry/setup-questions.json` (id, path, tier, type, legal, source, `applies_when`). Tiers: `required` (the profile is unusable without it), `important` (forms commonly demand it), `optional`. `legal: true` questions are only ever answered from the user's own words.

## Keys

Identity and place
- `identity`: `first_name`, `full_name`, `email` (required); `last_name`, `phone`, `phone_country_code`, `phone_national`, `honorific` (Mr, Ms, ...), `phone_type` (default Mobile) optional. A single-name person has no `last_name`; a CV without a phone has no phone (validate warns).
- `links`: optional `linkedin`, `github`, `portfolio`, only those printed on the CV.
- `location`: `country`, `country_iso2`, `region` (africa, americas, asia, europe, oceania) required; `city`, `display`, `address`, `postal_code`, `state` optional.
- `timezone`: `name` (IANA), `utc_offset_hours` (standard time), `label`.
- `years_experience`: total professional years (number).
- `target_roles`: job titles to search for and judge fit against.

Work preferences and pay
- `work_preferences`: `fully_remote`, `international_remote`, `hybrid`, `relocation`, `apply_if_geo_unverified` (default true: apply to a remote role that neither confirms nor excludes your country), `min_technical_fit` (0 to 1, default 0.5), `apply_if_sponsorship_needed` (default false: a form asking about work authorization/visa abroad ends the job; true: it is answered truthfully from `facts.work_authorization`), `apply_if_office_abroad` (default false: a form asking about an office or hybrid work abroad ends the job; true: answered from `relocation`/`hybrid`/`work_authorization`), `apply_if_relocation_asked` (the same for a question only about relocating, answered from `relocation`; left out: follows `apply_if_office_abroad`).
- `minimum_compensation`: `amount`, `currency` (3 letters), `period` (hour/day/week/month/year), `basis` (`gross`), `apply_if_unstated` (default false). Vacancies whose guaranteed pay, converted to gross monthly USD, is below it are skipped.
- `locality` (default worldwide): `scope` `worldwide|regions|countries`, `regions`, `countries` (ISO2), `include_home_country` (default true). Limits which boards are searched and which on-site roles are accepted. Optional, any scope: `excluded_countries` (ISO2; never searched, jobs located only there are skipped), `last_countries` (ISO2; their jobs and boards, and boards covering their region, are served only when nothing else is left), `priority_regions` (searched and applied to before other regions), `main_countries` (ISO2; every search is one of these, in this order, until none is due; boards resume afterwards), `board_languages` (two-letter codes, e.g. `["en"]`; boards in other languages are not searched, their stored jobs are skipped, and no local-language search terms are used).
- `run_settings`: `max_parallel_browser_agents` (1 to 10, default 5), `emails_as_drafts` (default true: outreach emails are Gmail drafts).
- `answers_policy.generate_narratives` (default false): essay-style questions are answered with short text written from the CV and the listing only (max 150 words, every answer stored for audit).
- `outreach.experience_line`: finishes "I've spent the last N years ..." in the fixed outreach email (fallback "working in this field").

CVs and history
- `cvs`: `{key: {file, title, header_email}}`; keys must match `cv-selection.json`. `cv_tie_breaker`: the most general CV.
- `experience`: `name`, `kind` (employment/contract/project), `cvs`, optional `title`, `start`/`end` (`YYYY-MM`, end may be `present`), `technologies` (only those named in that role). The current role and years per technology on forms are computed from these.
- `education` (`year` is `null` when your CVs disagree), `certifications`, `cv_warnings`.

`facts` (every sub-key optional; true statements only)
- Pay and availability: `expected_compensation {amount, currency, period month|year|hour, by_employment_type}`, `current_compensation {amount, currency, period}`, `availability {notice_period, earliest_start}`, `employment_types_ok` (permanent, contract, freelance, part_time, internship).
- Authorization: `nationality`, `work_authorization {countries [ISO2], complete, status, sponsorship_later}`. `countries`: where you may work today, temporary permits included. `complete: true` declares the list exhaustive, so "authorised to work in X" is No and "require sponsorship for X" Yes for any other country; without it those questions stay unknown. `status` answers "visa status" in a country it is clearly about. A `status` other than citizenship or permanent residence (a visa, a permit) leaves "now or in the future require sponsorship", "for any employer" and "without restrictions" unanswered until `sponsorship_later` says whether an employer will ever have to sponsor you there (false: No; true: Yes to questions about the future). H-1B and green-card questions map to US.
- Terms: `over_18`, `willing_to_travel`, `standard_hours_ok`, `attend_events_ok`, `on_call_ok`, `overlap_regions_ok` (americas, europe, africa, asia, oceania), `restrictive_agreements` (non-compete or similar; legal), `in_full_time_education`, `drivers_license`, `date_of_birth` (`YYYY-MM-DD`, legal).
- Legal declarations (only from you): `criminal_record` (arrests, charges and, when true, the kind of conviction are asked separately), `background_check_ok` (also answers "I consent to a background check"), `security_clearance` (`none` or text; a level is confirmed only when it is the one stated). Consent boxes are ticked without asking only for privacy, data processing, the terms of the application or site, and the accuracy of the application.
- Skills: `skills [{name, years?}]`, `skill_years {technology: years}`, `skills_complete` (true: skills + skill_years + CV technologies are everything, so an unlisted technology is answered No / 0 years unless a listed one implies it, such as Laravel for PHP), `employment_history_complete` (true: `experience` lists every employer/client, so "have you worked at X" is No unless X is listed), `languages [{name, level native|fluent|professional|intermediate|basic, cefr?, rating_10?}]`, `languages_complete`, `ai_tools`, `experience_topics {topic: bool}` (startup, distributed_team, on_call_rotation, people_management, technical_leadership, llm_in_production, open_source, customer_facing, compliance_environments, fintech, remote_work), `degree_result` (for example `2:1`), `school_results {subject: result}`.
- `current_role {employer, title, since}` and `skill_years` override what is computed from `experience`; use them only for what the CV does not state.
- `local_eligibility {nysc_status completed|exempted|not_completed, nimc_slip}`: Nigeria only.
- `self_identification {gender, pronouns, ethnicity, disability, veteran, orientation}`: each a string or list of acceptable spellings. Used only for a required bare question on a form with no decline option; wherever a form offers a decline option, that is chosen and the stored value is not disclosed.
- `referees [{name, email, phone, address, relationship, company, title}]`: only people who agreed. Fills numbered referee fields ("Referee Name 1") where required.

A choice field is answered only when the fact equals one of its options. Expected salary: a form stating monthly or annual gets the stored amount (month and year convert by x12 only); a different currency or units such as k or lakhs leave the field unknown.

`setup`: bookkeeping written by the CLI: `{version, declined: [ids], answered_at: {id: date}}`. Do not edit by hand.

## Form patterns

Which form labels are never guessed (`unknown_patterns`) and the shipped answers (`how did you hear`, `resume/CV`) come from `registry/form-patterns.json`, loaded by the engine for everyone. `unknown_patterns`, `known_answers` and `form_matching_note` in the profile are optional additions of your own; older profiles that still hold a full copy keep working (`config migrate` removes the copies). Identity, links, location, timezone, years, work preferences, first education entry, the applied role and the residence question are derived from the profile: never copy them into `known_answers`. Categorised questions (salary, notice, years with a technology, ...) are answered from `facts` first; when the facts give nothing, a `known_answers` entry matching that exact label is used. Legal questions (work authorization, visa, local eligibility, non-compete), nationality, passport/ID, self-identification, referees and third-party questions never use that fallback (consent, criminal-record and clearance wordings do). A custom `known_answers` entry is `{key, patterns [regex matching the WHOLE normalised label], value, source, boolean?}`.

## Never guessed

A required form question with no truthful answer is never guessed: if you could answer it ahead of time the job is parked (`NEEDS_INPUT`) until `/job-search-answers`, otherwise it is skipped. Typical: citizenship, passport, visa status, right to work, sponsorship, clearance, criminal record, referees, notice/start, current/expected salary, degree classification, unlisted certifications, years with a specific technology, residence outside the home country, date of birth, gender/ethnicity/veteran/disability (except choosing an explicit "decline to answer").

## scaffold input

```json
{"identity": {"full_name": "..", "email": "..", "phone": "+49 151 2345678"},
 "links": {"linkedin": ".."},
 "location": {"city": "..", "country": "Germany"},
 "timezone": "Europe/Berlin",
 "years_experience": 6,
 "cvs": {"main": {"file": "cv.pdf", "title": "..", "keywords": ["Python", "dbt"], "category_titles": ["Data Engineer"]}},
 "cv_tie_breaker": "main",
 "experience": [], "education": [], "certifications": [], "cv_warnings": [],
 "answers": {"target_roles": ["Data Engineer"], "pay_floor": "5000 EUR per month"}}
```

Region, ISO code, canonical country name, timezone offset/label, phone split, regexes and weights of `cv-selection.json` are computed. `answers` takes any question id (same validation as `setup answer`).
