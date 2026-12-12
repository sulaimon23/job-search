# Usage reference

Detailed reference for job-search. For the short version, see the [README](../README.md).

## Contents

- [How it works](#how-it-works)
- [Safety](#safety)
- [Setup and workspace](#setup-and-workspace)
- [Configuration files](#configuration-files)
- [Commands in detail](#commands-in-detail)
- [State files](#state-files)
- [How resume works](#how-resume-works)
- [Skips: transient vs permanent](#skips-transient-vs-permanent)
- [Unlocking more applications (known_answers)](#unlocking-more-applications-known_answers)
- [CV checks](#cv-checks)
- [Limitations](#limitations)
- [Tests and validation](#tests-and-validation)

## How it works

job-search is a Claude Code project that runs a rule-bound job search for you. It discovers vacancies, qualifies them against strict skip rules, submits eligible applications, finds hiring signals, sends verified outreach emails with the right CV, and follows up. State is kept in a local SQLite database through a Python CLI, so every run is resumable. Everything is driven by your own profile and CVs; nothing about a specific person is built in.

Each run works through internal agents (job-pipeline, hiring-signal-discovery, outreach, database-auditor) dispatched one browser agent at a time. Jobs are handled one at a time: existing backlog first, then each new listing is qualified and, if eligible, applied to before the next one is opened. The orchestrator asks the CLI for the next unit (`run next`: up to 3 backlog jobs, one source or one country), dispatches one agent for it, and `run verify` checks the agent's summary against the database and saves the checkpoint. A pipeline agent stops after 3 submissions, 15 listings or when its source is exhausted. While an agent works, the orchestrator runs `run watch`, which waits on the database and prints a line whenever something happens ("applied to X", "skipped Y: reason", "agent active, last command 12s ago"), so a long unit is never silent. Every CLI command an agent runs is a heartbeat; an agent is stopped and its unit retried only after 10 minutes without one, and two stalled units in a row end the run early with a message to check Chrome and the connection instead of burning hours. After each unit you get one line per job and the run totals. Shared orchestrator rules live in `references/orchestrator.md`; per-job sequencing is done by the compound commands `job qualify`, `job start-apply` and `job finish` (see [CLI.md](CLI.md)).

## Safety

- It sends real emails from your Gmail account and submits real job applications through your logged-in browser.
- Commands are user-triggered only (`disable-model-invocation`); Claude never starts them on its own.
- Outreach is capped at 10 emails per day (your profile's local day, follow-ups included).
- Review your `job-search-config/` files and CVs first. It only answers form questions you have explicitly configured, but it submits on your behalf: start with a short run and check the results (xlsx tracker, `audit`) before running unattended.
- Sites needing login, CAPTCHA or MFA are skipped; it never creates accounts or guesses email addresses.
- `job-search-config/` and `cvs/` are git-ignored, so your personal data stays out of version control.

## Setup and workspace

No plugin or marketplace install is needed: Claude Code discovers the skills and agents in `.claude/` when you start it inside the repo.

1. Clone and open the repo:
   ```
   git clone https://github.com/sulaimon23/job-search && cd job-search && claude
   ```
2. Put your CV PDF(s) in `cvs/`.
3. Run `/job-search-setup`. It reads your CVs, asks a few things a CV cannot tell (minimum compensation, where you will work (worldwide, certain regions or certain countries), remote/relocation preferences, target roles), proposes the CV selection, writes `job-search-config/candidate-profile.json` and `cv-selection.json` after your confirmation, then runs `config validate` and `preflight`.
4. Review the generated files, then run `/job-search-board`, `/job-search-emails` or `/job-search-run`. If no personal config is found, `preflight` stops with a message pointing back to `/job-search-setup`.

**Workspace resolution:** `--workspace` flag, then env `JOB_SEARCH_WORKSPACE`, then the current directory. By default the workspace is the repo root.

**Permission prompts:** Claude will ask you to approve the `python3 scripts/jobsearch.py` calls the first time. Allow them for the session, or add `Bash(python3 scripts/jobsearch.py:*)` to your own settings, to avoid repeated prompts.

**Manual configuration (without `/job-search-setup`):** copy `config/candidate-profile.example.json` and `config/cv-selection.example.json` into `job-search-config/` (dropping `.example`), replace every value, and check them with `python3 scripts/jobsearch.py config validate`.

## Configuration files

| File | Purpose |
|---|---|
| `<workspace>/job-search-config/candidate-profile.json` | Identity, links, `location` (country, ISO2, region), `timezone` (IANA name and UTC offset), `minimum_compensation` (your minimum salary), `locality` (where you will work), CV files, `facts`/`known_answers` (extra form answers) and `unknown_patterns` (questions never answered). Name, email, phone, links, location, timezone, years of experience, work preferences, education and similar fields are derived from the profile; you do not copy them into `known_answers`. |
| `<workspace>/job-search-config/cv-selection.json` | Keyword scoring used to choose which CV to send for a vacancy. |
| `<workspace>/cvs/*.pdf` | Your CVs. |

Two settings you choose yourself, both in `candidate-profile.json`:

- **Minimum salary** (`minimum_compensation`): `amount`, `currency` (3-letter code such as USD or EUR), `period` (`hour`, `day`, `week`, `month`, `year`) and `basis` (only `"gross"` is supported: enter the gross, pre-tax amount; `config validate` reports any other value). Roles that guarantee less than this (converted to USD per month; the lower end of a range) are skipped. If you leave it out the floor is 3000 USD per month. `apply_if_unstated` (boolean, default `false`): `true` applies to listings that state no pay and skips only pay stated below the floor.
- **Locality** (`locality`): where you are willing to work. `scope` is `worldwide` (anywhere), `regions` (also set `regions` to any of `africa`, `americas`, `asia`, `europe`, `oceania`) or `countries` (also set `countries`, e.g. `["DE","FR"]`). `include_home_country` (default `true`) always keeps your own country and its region's job boards in scope. Job boards and employers tied to a region or country outside your locality are not searched, and hybrid or onsite roles in other countries are skipped (`SKIPPED_LOCALITY_OUT_OF_SCOPE`). Remote roles are not limited by locality; their geography is decided by the rule below. If `locality` is absent it means worldwide. You can change it at any time; sources hidden by it keep their progress.

Check both with `python3 scripts/jobsearch.py config validate`.

### Email mode

`run_settings.emails_as_drafts` in `candidate-profile.json` (boolean, default `true` when absent) controls what happens to outreach emails. With `true`, every email is saved as a Gmail draft with your CV attached, and you review and send it yourself; nothing is sent by the tool, and follow-ups are not sent. With `false`, emails are sent automatically, up to 10 per day, and due follow-ups are sent too (send mode only). Drafts do not count toward the daily cap. Nothing asks you anything mid-run either way.

### First run: browser permissions

The repo ships `.claude/settings.json`, which pre-allows the job-search CLI (`python3 scripts/jobsearch.py`) and the Claude in Chrome tools the agents use (open pages, read pages, click, fill forms, upload the CV, manage tabs), so Claude Code does not ask for each command or page. It deliberately leaves out the page-script, console, network and recording tools. Claude Code shows a one-time prompt to trust the project's settings; review `.claude/settings.json` before accepting. Claude in Chrome itself, a separate layer that this repo cannot configure, asks for permission per site, so each new job board or employer site prompts the first time. The extension has no global "allow all sites" toggle outside its "Skip all approvals" mode (chosen in the extension side panel; see `/chrome`), which skips every approval for browsing. Consider a dedicated Chrome profile with only Gmail and the job boards you use signed in. With `emails_as_drafts` true (the default) the tool sends nothing, so skipping browser approvals does not risk emails you did not send yourself. With `false`, emails are sent without further confirmation.

If a file is missing from `job-search-config/`, the CLI falls back to `config/<name>.example.json` (placeholder data) and `preflight` reports `setup_required`. The example values are never meant to be used for real applications.

How your profile drives behaviour:

- **Geography eligibility:** `location.country_iso2` and `location.region` decide it. Explicit exclusions (your country or region), residence or existing-work-authorization requirements and timezone windows that exclude you always skip. A remote role whose eligibility is simply not confirmed is applied to by default (`work_preferences.apply_if_geo_unverified`, default `true`; the stored `home_eligibility` becomes `Unverified`). Hybrid and onsite roles with unverified eligibility are still skipped (`SKIPPED_GEO_UNVERIFIED`) unless they are in your own country or offer relocation or visa sponsorship. Set the flag to `false` for the strict behaviour: a remote role then also needs your country, your region or worldwide to be explicit. After changing the flag run `JS requalify` to re-check roles already skipped.
- **Derived form answers:** identity, links, location (plus optional `location.address` and `location.postal_code`), timezone, years of experience, `work_preferences` yes/no questions, education, "how did you hear", the resume/CV field, "authorised to work in your country of residence", your GitHub username and the applied role (from the vacancy title) are answered from the profile automatically. Add a `known_answers` entry only for a genuinely personal question; if its `key` matches a derived one, yours wins.
- **Work authorization:** `facts.work_authorization.countries` lists where you may work. With `complete: true` the list is treated as exhaustive: "Are you authorised to work in X?" is answered No and "Do you require sponsorship for X?" Yes for any country not in the list (H-1B and green-card questions map to the US). Without `complete`, those questions are parked for `/job-search-answers`.
- **Outreach email:** the email is a fixed template rendered by `JS outreach compose`; the agent never writes it by hand. `outreach.experience_line` is the phrase inserted into it ("I've spent the last N years {experience_line}, ...", for example `building and operating web applications`). Without it the email says "working in software development"; `config validate` warns when it is absent.
- **Email-cap day and timestamps:** `timezone.name` defines the day used for the email cap and for timestamps without an offset (UTC if unset or invalid).

## Commands in detail

| Command | What it does |
|---|---|
| `/job-search-setup` | One-time onboarding: generates your config from your CV PDF(s). Writes local config files only; sends nothing. |
| `/job-search-run` | Everything: job-board find-qualify-apply one job at a time, then hiring-signal discovery, outreach emails, follow-ups, audit, xlsx export, report. |
| `/job-search-emails` | Outreach only: LinkedIn/Google hiring signals, one verified contact per employer, application email with CV, follow-ups. Uses existing opportunities from the database; never submits ATS forms. |
| `/job-search-board` | Job boards, employer pages and ATS only: finds, qualifies and applies one job at a time. Never sends email. |
| `/job-search-answers` | Between runs: asks you the questions applications are parked on, saves your answers to `facts` in the profile, requeues the jobs. Submits and sends nothing. |

Every command is safe to re-run: state is in the database, so an interrupted run is picked up again by invoking the same command.

## State files

- `<workspace>/.job-search-state/jobsearch.db` - all state (sources, opportunities, applications, outreach, skips, checkpoints).
- `<workspace>/.job-search-state/fx-cache.json` - exchange rates (24h cache).
- `<workspace>/.job-search-state/logs/` - run logs.
- `<workspace>/job-search-tracker.xlsx` - generated tracker (11 tabs); regenerated at the end of each run.

## How resume works

Every source and batch saves a checkpoint (phase, source, page, next action, pending ids). A new invocation of the same command runs `preflight`, which returns the latest checkpoint, and continues there; finished sources are not repeated. One run cannot exhaust all countries, so country coverage advances run by run (`coverage status` shows what is `searched`). The daily email limit (10 per day in your profile timezone, follow-ups included) also carries leftover candidates to the next day.

## Skips: transient vs permanent

Every skipped item is recorded with a code, reason and phase (`skips_by_reason` in the report). Before a listing card is opened the agent runs `JS job check --json '{"urls":[...]}'`; action `skip` means it was already handled, so it is neither opened nor recorded again. `skip record` creates no stub opportunity for a listing-page or empty URL without employer and title, and `maintenance prune` removes existing stubs (`stub_opportunities_deleted`) and still retires sources with zero qualified jobs after enough listings and at least 2 runs. `JS requalify` re-checks geography, compensation and technical fit of policy-skipped jobs.

- Stored jobs whose title is clearly outside every CV (for example a security, QA or ML research role when your CVs are backend/frontend) are skipped by `run next` itself, before any browser agent is dispatched. After you add a CV or keywords to `cv-selection.json`, `JS requalify` brings them back.
- Permanent skips (login required, CAPTCHA, closed vacancy, geo or pay rule, a form field that can never be answered ahead of time, duplicate, do-not-contact, and so on) mark the opportunity `SKIPPED` and it is not retried.
- Transient skips (`SKIPPED_EMAIL_QUOTA_REACHED`, `SKIPPED_GMAIL_UNAVAILABLE`, `SKIPPED_BROWSER_UNAVAILABLE`, `SKIPPED_ATTACHMENT_FAILED`, `SKIPPED_CV_UNAVAILABLE`, `SKIPPED_FORM_EXTRACTION_UNVERIFIED`) leave the item retryable for the next run. A form that fails to load or to take the CV upload in two runs is not retried a third time: it moves to "Apply manually".
- Stored jobs from a static board get their description over plain HTTP just before they are dispatched, so they are qualified without a browser; a vacancy the board has taken down is closed at that point. After three backlog units in a row with no application, the run searches one fresh source before returning to the stored jobs. Within one run an item is dispatched at most once, so a transient skip never makes a loop spin. The one exception is a closed browser tab: the orchestrator opens a new tab (at most 3 times per run) and re-dispatches the interrupted batch, checking Gmail Sent or the application record first so nothing is sent or submitted twice.
- Outreach is capped at 10 emails per day in your profile timezone, follow-ups included; hitting the cap simply stops sending and carries the rest to the next day.

## The answers loop (parked applications)

A form with required questions the profile cannot answer is not discarded when every such question is one you can answer ahead of time. The job is parked (`NEEDS_INPUT`) with its form, and the run moves on.

1. Run `/job-search-run` or `/job-search-board`. The final report has a "Needs your input" section (questions grouped by `question_key` with the job count), an "Apply manually" section (CAPTCHA/verification walls, account creation, logins and external tasks such as take-homes, with URLs; the agent never bypasses these) and an "Unconfirmed submissions" section (submits whose outcome could not be confirmed; never resubmitted).
2. Run `/job-search-answers`. It asks you each unanswered question, stores your true answer in `facts` of `candidate-profile.json`, validates the config and requeues the jobs that are now answerable. It is the only skill besides setup that asks you questions, and it never suggests an answer. Declining a question skips those jobs for good.
3. The next `/job-search-run` or `/job-search-board` applies to the requeued jobs first, re-reading each live form before filling it.

Two kinds of question that used to end an application are now yours to decide: a required gender, pronoun or similar self-identification question on a form with no "prefer not to say" (answer it once in `facts.self_identification`, or dismiss it; forms that let you decline always get the decline option), and referee fields (add `facts.referees`, or dismiss).

`facts` can also be filled at `/job-search-setup`. Set `answers_policy.generate_narratives` to `true` to let the agent write essay-style answers from your CV only (every submitted answer is stored with its source in the application record). Questions it cannot ground in your CV or the listing still park the job.

## Unlocking more applications (known_answers)

Profile fields (identity, location, links, years of experience, work preferences, education) are derived automatically, so `known_answers` is only for genuinely personal questions without a `facts` slot (for example an unusual select or a company-specific yes/no). A user entry shadows a derived answer only when its `key` matches. Before adding an entry, check whether a profile field answers the question (`work_authorization.complete`, `outreach.experience_line`, `location.address`); categorised questions (salary expectation, notice period, years with a technology, nationality, work authorization, current role, NYSC/NIMC) can only be answered through `facts`. To answer a recurring question truthfully, add a pattern to `known_answers` in `<workspace>/job-search-config/candidate-profile.json` (regex on the field label mapped to your real answer) and remove the matching entry from `unknown_patterns`.

- Only add answers that are true. Typical candidates: notice period, salary expectation, and work-authorisation statements (for example "authorised to work in X" or "do not require sponsorship"), each only if it is accurate for you.
- Patterns must match the whole normalised field label.
- An entry in `unknown_patterns` wins over `known_answers`, so remove the conflicting `unknown_patterns` entry.
- Yes/no questions are answered only by entries with `"boolean": true`.
- Without an answer the form is parked (or skipped when a question can never be pre-answered), never guessed.

## CV checks

`preflight` verifies each CV listed in your profile exists in `<workspace>/cvs/` and is a PDF. A missing CV is reported with the expected folder, and vacancies needing it are skipped (`SKIPPED_CV_UNAVAILABLE`, retryable). Keep the contact details in every CV consistent with your profile. The tool never edits the PDFs.

## Limitations

- Sites needing login, registration, CAPTCHA or MFA are skipped and the run continues; it never creates accounts, solves CAPTCHAs, enters passwords or buys credits.
- Email-finder tools (Hunter, Apollo, Snov.io, Lusha) are used only where already logged in or free without an account; otherwise the contact is skipped as `SKIPPED_NO_VERIFIED_EMAIL`. Addresses are never guessed.
- LinkedIn needs an existing logged-in browser session; without it LinkedIn sources are skipped and Google sources still run.
- Workday, Proxify, micro1 and Mercor are excluded.
- A remote role that explicitly excludes your country or region is skipped; one that does not state eligibility is applied to unless `work_preferences.apply_if_geo_unverified` is `false`. Pay below your profile's `minimum_compensation` (lower bound of a range) or unverifiable pay is skipped.
- One run cannot cover every country or source; it stops at its budget and the next invocation resumes from the checkpoint.
- Claude may still ask for confirmation before irreversible actions (submitting forms, sending email) depending on the session's permission settings. In an unattended run an unanswered prompt blocks it, so set the permission mode deliberately.
- If Chrome or Gmail is unavailable the run degrades (public web discovery only; sends skipped) instead of stopping.

## Tests and validation

```
/usr/bin/python3 -m unittest discover -s tests
```

The CLI is documented in [CLI.md](CLI.md); the full contract is [BUILD-SPEC.md](BUILD-SPEC.md). In the skills and agents, `JS` is shorthand for `python3 scripts/jobsearch.py` (run from the repo root); it is always spelled out in full when run (zsh does not word-split a command stored in a variable).
