# User guide

For the short version, see the [README](../README.md). This page covers a run in detail, the settings you can change, what happens to jobs it cannot finish, and what to do when something breaks.

## Contents

- [What it does](#what-it-does)
- [Risks](#risks)
- [Requirements](#requirements)
- [Install and set up](#install-and-set-up)
- [Your first supervised run](#your-first-supervised-run)
- [Commands](#commands)
- [Parked applications and how to answer](#parked-applications-and-how-to-answer)
- [Where your data lives and how to delete it](#where-your-data-lives-and-how-to-delete-it)
- [Updating](#updating)
- [Settings you can change](#settings-you-can-change)
- [Skips: temporary and permanent](#skips-temporary-and-permanent)
- [Troubleshooting](#troubleshooting)
- [Cost](#cost)
- [Limitations](#limitations)
- [Tests](#tests)

## What it does

You give it your CV and a few answers. A run then does this, one job at a time:

1. Reads the job sites that publish their vacancies as data (Remote OK, Himalayas, Jobicy, We Work Remotely, Workable and others, and the Greenhouse, Lever and Ashby boards of employers met before) without a browser, about once a day. Then reads stored vacancies directly over the web, with their form questions. Closed ones are dropped. Forms that need a visa you do not have or presence in an office abroad are skipped. Forms with a question only you can answer are parked.
2. Judges stored jobs from their text (`job-triage` agent, no browser): does the work fit your CV, is the pay above your minimum, may you work there. A location limit counts only when the exact sentence is in the post.
3. Applies (`job-apply` agent): opens one qualified job in your Chrome, fills the form from your profile and CV, submits, records the confirmation.
4. Searches (`job-pipeline` agent): after every two applications it searches one more job site and stores what it finds. Sites take turns: the one searched longest ago is next, also after a restart, and each keeps its page. A finished site is searched again for new jobs after 7 days, a blocked one is retried after 1 to 30 days.
5. In `/job-search-emails` and `/job-search-run`: finds hiring posts on LinkedIn and Google, checks that the vacancy is open on the employer's own page, finds one verified contact, and writes the application email with the right CV.

Your CV, profile and the database decide everything. Nothing about a specific person is built in. A small Python program (`scripts/jobsearch.py`) keeps all state in a local SQLite database, so every run can be stopped and resumed.

Every job handled is one line in `.job-search-state/run-log.md`. A job gets at most two browser attempts over all runs, then it is listed under "Apply manually". A site that asked for a login or a new account gets no second agent for 60 days: its other jobs that are ready to be applied to go straight to that list (for a job found on a board or on a shared applicant tracking system, "site" means that employer's jobs there). Signing in yourself and recording one application there (`app record`) ends this. An agent that runs no command for 6 minutes is stopped. A job it had open becomes "unconfirmed" and is never sent twice.

## Risks

- **Real applications and emails.** Applications are submitted for real, with the answers from your profile. Emails are saved as Gmail drafts by default. If you set `run_settings.emails_as_drafts` to `false`, they are sent, up to 10 a day, follow-ups included.
- **Terms of service.** Many job sites and LinkedIn forbid automated use. Your account on a site can be limited or closed. LinkedIn is only read: no likes, comments, connection requests or messages. The risk is yours.
- **Your sessions.** The agents use your Chrome, with the Gmail and LinkedIn sessions already signed in. A separate Chrome profile with only the sites you need keeps this contained.
- **It acts without asking.** Once a run starts, it does not ask before each submission. Commands start only when you type them. Claude never starts them by itself.
- **Wrong answers cost you.** It answers only from your CV and profile. It never guesses, but check the profile once: a wrong fact there ends up on real forms.
- **Your data.** Nothing is uploaded by this project. Your CV and answers do reach the sites you apply to, Gmail, and Claude (as part of any Claude Code session).

## Requirements

- Claude Code on a paid Claude plan: https://code.claude.com/docs/en/overview
- The Claude in Chrome extension (also needs a paid plan): https://code.claude.com/docs/en/chrome
- Chrome, signed in to Gmail (for outreach) and LinkedIn (optional)
- Python 3.9 or newer, standard library only: https://www.python.org/downloads/
- Git: https://git-scm.com/downloads
- A CV as PDF

The skills run `python3 scripts/jobsearch.py ...`. On macOS and Linux `python3` exists. A default Windows install has no `python3`. Use WSL, or copy `python.exe` to `python3.exe` in the Python folder and check `python3 --version` in the terminal Claude Code uses. Claude Code on Windows runs commands in a Bash shell (Git for Windows), so the commands in this project work there once `python3` does.

## Install and set up

```
git clone https://github.com/sulaimon23/job-search
cd job-search
claude
```

No plugin or install step. Claude Code finds the skills and agents in `.claude/` when started inside the folder. It asks once to trust the project settings (`.claude/settings.json`). Read them, then accept.

1. Put your CV PDF(s) in `cvs/`.
2. Run `/job-search-setup`. It reads your CVs and asks the questions a CV cannot answer, in a few groups, once: where you live, where you will work, minimum pay, work authorization, target roles, and the facts forms keep asking. You may skip any question. The answers are recorded in `job-search-config/candidate-profile.json`. It also proposes which CV is sent for which kind of job (`cv-selection.json`), and writes both files only after you confirm. Then it checks them with `config validate`.
3. To check yourself at any time: `python3 scripts/jobsearch.py config validate`. It lists errors and warnings in plain words.

Run `/job-search-setup` again whenever you change CVs or want to answer something you skipped. It asks only what is missing. At the start of every run the run skills also ask what is still missing (once, up to four questions at a time, each with a skip choice) before they do anything else.

## Your first supervised run

1. Start with `/job-search-board`. It sends no email.
2. Stay with it for the first applications. Open `.job-search-state/run-log.md` to follow along.
3. Check one or two submitted applications on the employer's site or in your mailbox.
4. Read the report at the end: applications, skips by reason, "Needs your input", "Apply manually", "Unconfirmed submissions".
5. When you are happy, try `/job-search-emails`. With the default setting you review each Gmail draft yourself.

Stop at any time with Esc. State is in the database, so the same command continues where it stopped.

## Commands

| Command | What it does |
|---|---|
| `/job-search-setup` | Reads your CV(s), asks what is missing, writes your config. Sends nothing. |
| `/job-search-board` | Job boards, employer pages and application systems. Finds, qualifies and applies one job at a time. Never sends email. |
| `/job-search-emails` | Hiring posts on LinkedIn and Google, one verified contact per employer, application email with CV, follow-ups. Never submits application forms. |
| `/job-search-run` | Everything: board, then emails, follow-ups, audit, spreadsheet export, report. |
| `/job-search-answers` | Between runs: asks the questions parked applications wait on, saves your answers, requeues the jobs. Sends and submits nothing. |

Every command is safe to run again. One run cannot cover every source or country: it stops at its budget and the next run continues.

## Parked applications and how to answer

When a form has a required question your profile cannot answer, and you could answer it ahead of time, the job is parked and the run moves on. The report lists these under "Needs your input", grouped by question.

1. Run `/job-search-answers`. It asks each open question, never suggests an answer, saves your true answer in your profile and requeues the jobs that can now be answered.
2. Run `/job-search-board` or `/job-search-run`. It applies to the requeued jobs first and re-reads each live form before filling it.

Declining a question marks those jobs skipped for good, and it is not asked again. Questions it can never pre-answer (another person's contact details, a take-home task) end the job at once. A required gender or similar self-identification question on a form with no "prefer not to say" option is yours to decide: answer it once, or dismiss it. Forms that offer to decline always get the decline option.

Other lists in the report:

- **Apply manually:** CAPTCHA or verification walls, account creation, logins, take-home tasks, with links. The agents never bypass these. If a form was already filled in and only the submission was blocked, it stays on the list every run until you finish it by hand and record the outcome.
- **Unconfirmed submissions:** a submit whose result could not be confirmed. Never sent again. Check the employer's portal or your mailbox. `audit` warns after 7 days.

## Where your data lives and how to delete it

Everything is in the cloned folder (the workspace). It is all git-ignored.

| Path | Contents |
|---|---|
| `cvs/*.pdf` | Your CVs |
| `job-search-config/candidate-profile.json` | Your profile: identity, links, location, timezone, minimum pay, where you will work, CV files, facts, answers |
| `job-search-config/cv-selection.json` | Keyword scoring that picks the CV for a vacancy |
| `.job-search-state/jobsearch.db` | All state: sources, vacancies, applications, contacts, emails, skips |
| `.job-search-state/run-log.md`, `logs/` | What happened in each run |
| `.job-search-state/fx-cache.json` | Exchange rates (24 hour cache) |
| `.job-search-state/backups/` | Database copies made before cleanup |
| `job-search-tracker.xlsx` | Spreadsheet, rebuilt at the end of every run (11 tabs) |

To delete your data: delete `cvs/`, `job-search-config/`, `.job-search-state/` and `job-search-tracker.xlsx`, or the whole folder. Emails and applications already sent stay where they were sent. To start over with an empty database but keep your profile, delete only `.job-search-state/`.

Another folder can serve as workspace: `--workspace PATH` or the environment variable `JOB_SEARCH_WORKSPACE`. The default is the current directory.

## Updating

```
git pull
```

Your config and database are untracked, so `git pull` does not touch them. After updating from an older version, run once:

```
python3 scripts/jobsearch.py config migrate
```

It removes outdated copies of the built-in form rules from your profile and keeps your own entries. Then run `/job-search-setup` once: it asks only for what the new version needs. If `git pull` reports a conflict in a tracked file, you edited it. Move your edit aside and pull again.

## Settings you can change

All in `job-search-config/candidate-profile.json`. Check with `config validate` after editing. After changing anything that decides which jobs qualify, run `python3 scripts/jobsearch.py requalify` (`--dry-run` to preview). It re-checks jobs skipped under the old setting and requeues those that now qualify.

- **Minimum pay** (`minimum_compensation`): `amount`, `currency` (3-letter code), `period` (`hour`, `day`, `week`, `month`, `year`) and `basis`, which must be `gross` (before tax). Pay below it, using the lower end of a range, is skipped. Absent: 3000 USD a month. `apply_if_unstated: true` applies to listings that state no pay.
- **Where you will work** (`locality`): `scope` is `worldwide`, `regions` (with `regions`: `africa`, `americas`, `asia`, `europe`, `oceania`) or `countries` (with `countries`: two-letter codes). `include_home_country` (default true) keeps your own country in scope. Regional boards outside your scope are not searched. Hybrid and onsite roles in other countries are skipped. Remote roles are decided by the rule below.
- **Remote roles that do not state who may apply** (`work_preferences.apply_if_geo_unverified`, default true): applied to. Explicit exclusions of your country or region and residence or work-authorization requirements still skip; a required timezone does not. An agent cannot record "location not confirmed" as a skip. Hybrid and onsite roles abroad stay skipped unless they offer relocation or sponsorship, or `work_preferences.relocation` is true. `false` is strict: a remote role must name your country, region or worldwide, and a timezone window that excludes you skips.
- **Fit threshold** (`work_preferences.min_technical_fit`, 0 to 1, default 0.5): lower it to apply more widely.
- **Email mode** (`run_settings.emails_as_drafts`, default true): true saves each outreach email as a Gmail draft with the CV attached. You send it. No follow-ups are sent. false sends automatically, up to 10 a day in your timezone, follow-ups included.
- **Work authorization** (`facts.work_authorization`): `countries` lists where you may work. With `complete: true` the list is final: "authorised to work in X" is answered No and "need sponsorship for X" Yes for any country not listed. Without it, those questions are parked for you. On a temporary or employer-tied permit, also give `status` and `sponsorship_later`: questions about future sponsorship are then answered from that, or parked.
- **Outreach email:** a fixed template filled in by the program. `outreach.experience_line` finishes the sentence "I've spent the last N years ..." (for example `nursing in intensive care`). Without it the email uses a generic phrase and `config validate` warns.
- **Answers to form questions.** Name, email, phone, links, location, timezone, years of experience, work preferences, education, "how did you hear", the CV field and the applied role come from the profile. Questions about pay expectations, notice period, years with a skill, nationality, work authorization and similar come from `facts`, which setup and `/job-search-answers` fill in. `answers_policy.generate_narratives: true` lets the agent write short essay answers from your CV and the listing only; every submitted answer is stored. `known_answers` and `unknown_patterns` in the profile are optional additions of your own on top of the built-in patterns: a pattern is a regular expression matching the whole field label. An `unknown_patterns` entry wins over `known_answers`. Yes/no questions are answered only by entries with `"boolean": true`. Add only answers that are true.
- **Time zone** (`timezone.name`): defines the day for the email cap and timestamps without an offset.

### Browser permissions

`.claude/settings.json` pre-allows the CLI (`python3 scripts/jobsearch.py`), the Claude in Chrome tools the agents use (open and read pages, click, fill forms, upload the CV, several steps at once, manage tabs), web search and fetch, and reading Gmail (search and read threads). It denies every Gmail write tool (create draft, update draft, send, reply, forward): the connector rewrites links, so mail is written in the Gmail web page instead. It leaves out page scripts, the console, network inspection and screen recording.

The Chrome extension asks for permission per site, so each new job site prompts once. It has a "skip all approvals" mode in its side panel (see `/chrome`). With drafts on (the default) that is lower risk because nothing is sent unless you send it. With drafts off, emails go out without further confirmation. In an unattended run an unanswered prompt blocks it, so choose the permission mode on purpose.

## Skips: temporary and permanent

Every skipped item is recorded with a code, a reason and a phase; the report counts them by reason (full list: [skip-rules.md](../references/skip-rules.md)).

- **Permanent:** login required, CAPTCHA, closed vacancy, location or pay rule, a form field that can never be answered ahead of time, duplicate, do-not-contact. The vacancy is marked skipped and not tried again.
- **Temporary** (`SKIPPED_EMAIL_QUOTA_REACHED`, `SKIPPED_GMAIL_UNAVAILABLE`, `SKIPPED_BROWSER_UNAVAILABLE`, `SKIPPED_ATTACHMENT_FAILED`, `SKIPPED_CV_UNAVAILABLE`, `SKIPPED_FORM_EXTRACTION_UNVERIFIED`): tried again next run. A form that fails to load or to take the CV in two runs moves to "Apply manually".
- Before a listing is opened, the program checks whether it was already handled. A closed browser tab is replaced (at most 3 times per run) and the interrupted batch continues, after checking that nothing was sent or submitted twice.
- Stored jobs whose title is clearly outside your field are skipped without opening a browser, for users whose CVs are technical. After you add a CV or keywords to `cv-selection.json`, run `requalify` to bring them back.

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| `python3: command not found`, or the Microsoft Store opens | Python is missing or `python3` is not defined. Install Python 3.9+. On Windows use WSL or make `python3.exe` (see Requirements). |
| "No such file" for `scripts/jobsearch.py` | Claude Code was not started in the cloned folder. Quit, `cd` into it, run `claude`. |
| Preflight: "Setup required" | No profile yet. Put your CV in `cvs/`, run `/job-search-setup`. |
| `config validate` lists "placeholder values from the example profile" | A file still has the example person's data. Run `/job-search-setup` again or replace those values. |
| `config validate` says a file is not found | Same: run `/job-search-setup`. |
| CV reported unavailable (`SKIPPED_CV_UNAVAILABLE`) | A CV named in your profile is not in `cvs/` or is not a real PDF. Put it there. Jobs that needed it are retried next run. |
| Claude cannot connect to Chrome | Open Chrome, check the Claude in Chrome extension is installed and signed in, run again. Without Chrome only public web search works. |
| Permission prompt for every site | Each new site asks once. Approve it. |
| LinkedIn sources skipped | Not signed in to LinkedIn in that Chrome. Google sources still run. |
| Gmail unavailable, no drafts | Gmail is not signed in as the profile email in that Chrome. Sign in and run again. Contact research is kept. |
| No email was sent | Expected with the default: drafts only. Look in Gmail Drafts. |
| Run stops or says an agent stalled | A stalled agent is stopped and the run goes on with another site or job; the site is tried again on a later day. Two in a row end the run with a message: check Chrome and your connection, run again. |
| Session or usage limit reached | Run the same command later. It resumes from the database. |
| A job sits under "Unconfirmed" | The submit could not be confirmed. Check the employer portal or your mailbox. It is never sent a second time. |
| Few jobs qualify | Check minimum pay, `locality` and `min_technical_fit`. After a change run `requalify --dry-run`, then without `--dry-run`. |
| Garbled characters in the terminal on Windows | Set the environment variable `PYTHONUTF8=1`. The program already forces UTF-8 output. |

`python3 scripts/jobsearch.py audit` checks the database for problems and prints them in plain words.

## Cost

The project is free (MIT). What costs is your Claude plan. A run is long: one agent per application, one per search, more for outreach. Together they use a large part of a plan's usage, and a long first run can hit the session or weekly limit. When that happens it stops, and the next run continues. A run is cheaper when your profile is complete, because fewer jobs park and fewer pages are re-read. Job sites with public data and most single vacancies are read over plain web requests, without a browser agent. No other fees: the email-finder tools it can use (Hunter, Apollo, Snov.io, Lusha) are touched only where you are already signed in, and it never buys credits.

## Limitations

- Sites needing a login, registration, CAPTCHA or MFA are skipped. It never creates accounts, solves CAPTCHAs, enters passwords or pays.
- Email addresses are never guessed. A contact needs a verified address or one published by the person or the company; otherwise the contact is skipped.
- LinkedIn needs an existing signed-in session.
- Workday, Proxify, micro1 and Mercor are excluded.
- One run cannot cover every country or source.
- If Chrome or Gmail is unavailable the run does what it can without them (public web search; no mail) instead of stopping.

## Tests

```
python3 -m unittest discover -s tests
```

The suite is standard library only and offline. The CLI is documented in [CLI.md](CLI.md). The database in [DB-SCHEMA.md](DB-SCHEMA.md). Design notes for contributors: [BUILD-SPEC.md](BUILD-SPEC.md). In skills and agents `JS` is shorthand for `python3 scripts/jobsearch.py`, spelled out in full whenever it runs.
