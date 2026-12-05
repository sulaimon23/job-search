# Candidate profile (explanatory)

Runtime source: `<workspace>/job-search-config/candidate-profile.json` and `cv-selection.json` (created by the user; the repo ships `config/*.example.json` templates with placeholder data). CV PDFs live in `<workspace>/cvs/` and are never modified by the tool.

## Identity and location

`identity` (name, email, phone), `links` (portfolio, LinkedIn, GitHub), `location` (`city`, `country`, `country_iso2`, `region`: one of africa, europe, americas, asia, oceania) and `timezone` (`name` IANA zone, `utc_offset_hours`). The email is used for all forms and outreach and must match the Gmail account that sends. Country, region and timezone drive the geography rule and the daily email cap. `work_preferences` records remote, hybrid and relocation openness; `years_experience` feeds generic total-years answers.

## Minimum salary and locality

- `minimum_compensation` (`amount`, `currency` 3-letter code, `period` hour/day/week/month/year, `basis` which must be `"gross"`, or omitted) is your minimum gross (pre-tax) salary; net amounts are not supported, so enter the gross amount. Vacancies whose guaranteed minimum pay, converted to gross monthly USD, is below it are skipped. Set it to what you will actually accept.
- `locality` (optional) says where you are willing to work: `scope` is `worldwide`, `regions` (list `regions` from africa, americas, asia, europe, oceania) or `countries` (list `countries` as two-letter codes); `include_home_country` (default true) always keeps your own country, and its region's job boards, in scope. It limits (1) which region and country job sources are offered and (2) hybrid/onsite roles, which are skipped (`SKIPPED_LOCALITY_OUT_OF_SCOPE`) when the role's country is outside it. Remote roles still need your country, region or worldwide to be explicit. Without `locality` the scope is worldwide. Changing it later is safe: hidden sources keep their progress.

## CVs

`cvs` maps a key to `{file, title, header_email}`. Keys must also appear in `cv-selection.json`, which scores each CV against a vacancy (category title regexes plus weighted evidence keywords). Describe, per CV, what it is for (for example generalist, specialist, DevOps) so the technical-fit judgement and CV choice stay honest: only claim what the selected CV supports.

## Experience, education, certifications

Listed with exact wording so answers never drift from the CVs. If CVs disagree about a fact (for example a graduation year), set it to `null`: the engine then treats it as unknown and the form is skipped rather than guessed.

## Form answers

`known_answers`: regex patterns on whole normalised field labels mapped to truthful values (a `boolean: true` entry may answer yes/no questions). `unknown_patterns`: questions that must never be answered, so the vacancy is skipped when they are mandatory. Patterns that mention your country, city or education in the example file must be adapted to yours.

`facts` (optional; every sub-key optional; true statements only, an absent key means the field stays unknown): `expected_compensation` `{amount, currency, period month|year|hour, by_employment_type {type: {amount, currency, period}}}`, `current_role` `{employer, title, since YYYY-MM}`, `skill_years` `{technology: years}`, `availability` `{notice_period, earliest_start}`, `work_authorization` `{countries: [ISO2]}`, `nationality`, `local_eligibility` `{nysc_status completed|exempted|not_completed, nimc_slip true|false}` (Nigeria-specific, add only if it applies). The engine answers the matching `unknown_patterns` categories from `facts` (answer source `profile facts`); a choice field is answered only when the fact equals one of its options. Categorised questions can only be answered through `facts`, never through `known_answers`, because `unknown_patterns` win over `known_answers`. `answers_policy.generate_narratives` (true/false, default false): when true, essay-style text fields (category `narrative`) are written by the agent from the CV text, `experience` and the listing only (max 150 words); every submitted answer is stored with its source on the application record.

CV-derived facts: `experience` entries may carry `title`, `start`/`end` (`YYYY-MM`, `end` may be `"present"`) and `technologies` (only those the CV names in that role's entry). The current role is the single employment entry ending `present`; years with a technology are the whole years (rounded down) of the merged month spans of dated employment and contract roles naming it (overlaps are not double counted; undated work and projects add nothing; under a year counts as none). `facts.current_role` replaces the derived role and `facts.skill_years` overrides per technology: use them only for what the CV does not state, from the user's own answer.

Expected salary answers: a form that states monthly or annual gets the stored amount (month and year convert by ×12 only; hour, day, week and biweekly never convert). A form that states no period gets "4000 USD per month" style text in free-text fields and stays unknown in number or choice fields. A different currency, or units such as thousands, k or lakhs, leaves the field unknown.

New `unknown_patterns` categories: `current_role` (checked first, with `third_party`), `external_task` (take-homes, assessments, video recordings: never resolvable), `local_eligibility` (NYSC/NIMC, legal) and `narrative` (checked last so every specific category wins). Run `JS config validate` after editing; it checks the `facts` and `answers_policy` shapes.

## Never guess (mandatory ask means park or skip the vacancy)

A required question with no truthful answer is never guessed. If every such question is one you can answer ahead of time, the job is parked (`NEEDS_INPUT`) until you answer via `/job-search-answers`; otherwise it is skipped. Unless you add the answer to `facts` (or, for non-categorised questions, a truthful `known_answers` entry): nationality/citizenship, passport, visa status, right to work, sponsorship need, security clearance, criminal record, references, notice period/start date, current salary, salary expectation, degree classification/GPA, a generic graduation year with no degree named, unlisted certifications, years with a specific technology, residence outside your home country, date of birth, gender/ethnicity/veteran/disability (except choosing an explicit "decline to answer / prefer not to say" option, which is truthful).
