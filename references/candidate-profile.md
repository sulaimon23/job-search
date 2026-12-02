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

## Never answer (mandatory ask means skip the vacancy)

Unless you deliberately add a truthful `known_answers` entry: nationality/citizenship, passport, visa status, right to work, sponsorship need, security clearance, criminal record, references, notice period/start date, current salary, salary expectation, degree classification/GPA, a generic graduation year with no degree named, unlisted certifications, years with a specific technology, residence outside your home country, date of birth, gender/ethnicity/veteran/disability (except choosing an explicit "decline to answer / prefer not to say" option, which is truthful).
