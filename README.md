# job-search

[![CI](https://github.com/sulaimon23/job-search/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sulaimon23/job-search/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A Claude Code project that searches for jobs, applies to the ones that fit you, and writes to hiring contacts. It works for any profession and any country. You give it your CV and answer a few questions once. Claude then drives your own Chrome browser: it opens job boards and employer pages, fills application forms from your CV and profile, and records everything in a local database and a spreadsheet.

It is not a service. Everything runs on your computer, inside your own Claude Code session and your own browser logins.

## Read this first

- **It acts in your name.** It submits real job applications and, if you allow it, sends real emails from your Gmail account. Your profile answers (name, phone, work authorization, salary) go into those forms.
- **Emails are drafts by default.** Outreach emails are saved as Gmail drafts with your CV attached. You read them and press send. Automatic sending is a setting you must turn on yourself (`run_settings.emails_as_drafts`), capped at 10 emails a day.
- **Websites may not like it.** Many job sites, and LinkedIn in particular, forbid automated use in their terms of service. They can limit or close an account. LinkedIn is only read (no likes, comments, connection requests or messages), but the risk is yours.
- **It uses your logged-in sessions.** The agents work in your Chrome with your LinkedIn and Gmail sessions. Use a separate Chrome profile if you want to keep those apart.
- **It never invents facts.** A question your CV and profile cannot answer is parked for you, not guessed. It never creates accounts, solves CAPTCHAs or pays for anything. Those jobs are listed for you to finish by hand.
- **Run it supervised the first time.** Watch the first few applications before you leave it alone.

## Requirements

| What | Notes |
|---|---|
| [Claude Code](https://code.claude.com/docs/en/overview) | Needs a paid Claude plan. A run makes many model calls, see "Cost" in [docs/USAGE.md](docs/USAGE.md). |
| [Claude in Chrome](https://code.claude.com/docs/en/chrome) extension | Lets Claude Code use your Chrome. Also needs a paid plan. |
| Google Chrome | Signed in to the sites you want to use: Gmail (for outreach) and LinkedIn (optional). |
| [Python](https://www.python.org/downloads/) 3.9 or newer | Standard library only. Nothing to `pip install`. |
| [Git](https://git-scm.com/downloads) | To clone and update. Claude Code on Windows needs it too. |
| Your CV as a PDF | One or several. Any profession. |

**Windows:** the skills call the command `python3`, which a default Windows install does not have. Either run Claude Code inside WSL, or make `python3` work: copy `python.exe` to `python3.exe` in your Python folder, then check that `python3 --version` prints 3.9 or higher in the terminal Claude Code uses.

## Install

```
git clone https://github.com/sulaimon23/job-search
cd job-search
claude
```

Start Claude Code from inside the cloned folder. The skills in `.claude/` are found automatically. Nothing else to install. Claude Code asks once whether you trust the project settings in `.claude/settings.json`: read them, then accept.

## Set up (once)

1. Put your CV PDF(s) in the `cvs/` folder (create it if it is missing).
2. Run `/job-search-setup`.

Setup reads your CVs, then asks its questions in a few groups, once: where you live and will work, minimum pay, work authorization, the target roles, and the facts application forms keep asking. Only what a CV cannot tell is asked. Skip anything you do not want to answer. The answers are saved in `job-search-config/` on your computer. Run it again at any time: it asks only what is still missing.

## Your first run

1. Run `/job-search-board`. It applies through job boards and employer pages and sends no email.
2. Watch it. A line is printed for every job it handles. `.job-search-state/run-log.md` has one line per job and can be opened during the run.
3. When it ends, read the report. Check the applications it submitted on the employers' pages or in your mailbox.
4. Only then try `/job-search-emails` or `/job-search-run`.

| Command | What it does |
|---|---|
| `/job-search-setup` | One-time setup from your CV. Sends nothing. |
| `/job-search-board` | Job boards, careers pages and application systems. Never sends email. |
| `/job-search-emails` | Finds hiring posts, picks one verified contact per employer, drafts (or sends) the application email, handles follow-ups. |
| `/job-search-run` | Both of the above, then audit, spreadsheet export and report. |
| `/job-search-answers` | Between runs: answer the questions that parked applications are waiting on. |

Stop a run at any time (Esc). Progress is in the database; running the same command again continues where it stopped.

## Parked applications

If a form asks something your profile cannot answer, for example notice period or a work-authorization detail, the job is parked and the run goes on. The report lists these under "Needs your input". Run `/job-search-answers`: it asks you each question, saves your true answer and requeues the jobs. The next run applies to them first. Questions you decline are not asked again, and those jobs stay skipped.

Jobs that need a login, an account, a CAPTCHA or a take-home task are listed under "Apply manually" with their links.

## Where your data lives

All of it is in the folder you cloned, and none of it is uploaded anywhere by this project. It leaves your machine only inside the applications and emails you send, and in what Claude Code itself sends to Claude.

| Path | Contents |
|---|---|
| `cvs/` | Your CV files |
| `job-search-config/` | Your profile and CV selection (`candidate-profile.json`, `cv-selection.json`) |
| `.job-search-state/` | Database, run log, exchange-rate cache, database backups |
| `job-search-tracker.xlsx` | Spreadsheet of everything, rebuilt at the end of each run |

All four are ignored by git. **To delete everything about you,** delete those four paths, or delete the cloned folder.

## Update

```
git pull
```

Your config and database are kept. After updating from an older version, run once:

```
python3 scripts/jobsearch.py config migrate
```

This removes outdated copies of the built-in form rules from your profile and keeps your own entries. Then run `/job-search-setup` once: it asks only for what the new version needs.

## If something goes wrong

| What you see | What to do |
|---|---|
| `python3: command not found` (or the Microsoft Store opens) | Install Python 3.9+. On Windows see the note under Requirements. |
| `scripts/jobsearch.py` not found | Claude Code was started outside the repo. Quit, `cd` into the cloned folder, run `claude` again. |
| "Setup required" | Put your CV PDF(s) in `cvs/` and run `/job-search-setup`. |
| Claude cannot reach Chrome | Open Chrome, check that the Claude in Chrome extension is installed and signed in, then run the command again. |
| Claude asks permission for every page | Normal for each new site the first time. Approve it, or see "Browser permissions" in [docs/USAGE.md](docs/USAGE.md). |
| LinkedIn sources are skipped | You are not signed in to LinkedIn in that Chrome. Google sources still run. |
| No emails were sent | Expected: they are drafts by default. Look in Gmail Drafts. |
| Nothing new happens, or the session stopped | A usage limit may be reached. Run the same command later. It resumes. |

More in [docs/USAGE.md](docs/USAGE.md). Command reference: [docs/CLI.md](docs/CLI.md). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md). Security: [SECURITY.md](SECURITY.md). MIT license.
