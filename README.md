# job-search

[![CI](https://github.com/sulaimon23/job-search/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sulaimon23/job-search/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Finds jobs, applies on employer and ATS pages, emails hiring contacts with your CV, and tracks everything. You only supply your CV.

## Quick start

No install or plugin needed: Claude Code picks up the skills in `.claude/` when started in the repo.

1. Clone and open it:
   ```
   git clone https://github.com/sulaimon23/job-search && cd job-search && claude
   ```
2. Drop your CV PDF(s) in `cvs/`.
3. Run `/job-search-setup`. It reads your CV, asks a few questions (including your minimum salary and where you are willing to work) and writes your config.
4. Run `/job-search-board` (applies via job boards, no email) or `/job-search-run` (everything).

## Commands

| Command | What it does |
|---|---|
| `/job-search-setup` | One-time setup: builds your config from your CV |
| `/job-search-board` | Job boards and ATS applications only; never emails |
| `/job-search-emails` | Outreach emails and follow-ups only |
| `/job-search-run` | Everything: boards, applications, emails, report |
| `/job-search-answers` | Between runs: answer the questions parked applications are waiting on; requeues them for the next run |

## Requirements

- Claude Code with the Claude in Chrome extension
- Python 3.9+ (standard library only, no packages)
- Chrome logged in to Gmail and LinkedIn

## Before you run

- It sends REAL emails and submits REAL applications from your accounts.
- Commands only run when you type them, and outreach is capped at 10 emails per day.
- Review the generated `job-search-config/` first, and start with `/job-search-board`.
- Your CVs and config are git-ignored and never leave your machine except in the applications and emails you send.

## How it works

Each run asks the CLI for one unit of work at a time (backlog jobs first, then a job source, then a country), dispatches one browser agent for it and checks the result against the local database. Every listing is qualified and, if eligible, applied to before the next one is opened. Identity, location, links, years of experience and work preferences are answered from your profile automatically. Unknown mandatory form fields park the job until you answer them with `/job-search-answers`; nothing is ever guessed. A job is skipped for a form question only when the question cannot be answered ahead of time at all (another person's contact details, a take-home task).

While an agent works you get a progress line whenever something happens and one line per job when it finishes. An agent that stops responding is detected from the CLI heartbeat, stopped after 10 quiet minutes and its work retried; two in a row end the run with a clear message instead of a silent wait.

## More

Details: [docs/USAGE.md](docs/USAGE.md). CLI: [docs/CLI.md](docs/CLI.md). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md). Security: [SECURITY.md](SECURITY.md). MIT license.
