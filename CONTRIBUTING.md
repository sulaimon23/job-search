# Contributing

Thanks for helping. The project is Python 3.9+, standard library only. By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).

## Workflow

`main` is protected: nobody pushes to it directly, maintainers included. Every change lands through a pull request that passes CI and gets a maintainer review.

1. **Open an issue first** for anything bigger than a small fix, so the approach is agreed before you write code. Use the templates (bug, feature, job source). Small fixes and docs can go straight to a PR.
2. **Fork** the repo and create a branch from `main`: `fix/short-description`, `feat/...`, `docs/...` or `source/<source-id>`.
3. **Make the change** with tests (see below), then run the local checks.
4. **Open a pull request** against `main` and fill in the template. Link the issue with `Closes #123`.
5. **CI must be green** (`CI passed`) and review conversations resolved before merge. Maintainers squash-merge, so the PR title becomes the commit message: make it a clear imperative sentence, e.g. `Skip listings with expired apply links`.

Keep a PR to one logical change. Rebase or merge `main` into your branch if it falls behind.

## Local checks

These are exactly what CI runs:

```
python3 -m unittest discover -s tests
python3 -m pip install ruff==0.16.9 && ruff check .
python3 .github/scripts/check_repo.py
```

Tests use fixtures under `tests/fixtures/` and temporary workspaces; they never read your own `job-search-config/` or CVs. Add a test for every behaviour change. CI runs the tests on Linux (Python 3.9 to 3.13, so avoid syntax newer than 3.9), macOS and Windows. Use `pathlib` or `os.path` for paths, pass `encoding="utf-8"` to every text `open()`, and do not assume file modes or a POSIX shell.

`check_repo.py` validates the registry and config JSON, checks that skill and agent `name` frontmatter matches the file or folder name, and fails if a CV, config, database, spreadsheet or other personal-data file is tracked.

`tests/test_docs_consistency.py` checks that every `JS ...` command, flag, skip code and file path named in the README, docs, references, skills and agents exists, and that the agents' `tools:` lists and `.claude/settings.json` agree. Change a command and its docs together.

## Adding a job source

Job sources live in `registry/job-sources.json` (`{"version":1,"sources":[...]}`); `registry.py` seeds them into the database on every run and never resets progress. Fields per source:

- `id` (unique, stable), `name`, `kind` (`job_board`, `employer` or `ats`; default `job_board`), `region` (`global`, `africa`, `americas`, `asia`, `europe`, `oceania`), `country` (ISO2 or `null`)
- `urls` (start pages), `search_terms` (job titles to search), `actions` (what the agent may do, e.g. `open_site`, `search_by_title`, `filter_by_date`, `paginate_all_pages`, `open_listing`, `follow_apply_link`), `notes`
- optional `feed` (`{"type": ...}`): the site is read over HTTP by `scripts/jobsearch_lib/feeds.py` instead of by a browser agent. `employer` (with `ats`, `org`) needs no code; a new site needs a reader there and a test with a trimmed sample
- optional `refresh_days`: days until a finished source is searched again (default 7; feeds 1)
- optional `metadata_reliability: "low"`: board-stated geography, title and pay are then ignored until verified on the employer page

Copy an existing entry, keep the same keys, then run the local checks and `python3 scripts/jobsearch.py init`. Removing an entry retires the source (never deletes its history). Do not add sites that need login or CAPTCHA, or the excluded platforms (Workday, Proxify, micro1, Mercor). Outreach sources are in `registry/outreach-sources.json`.

## Guidelines

- Keep changes small and focused; no unrelated refactors.
- No personal data in pull requests: no real names, emails, phone numbers, profile URLs, employers, CVs or tracker files. Use placeholders such as Jane Doe and `jane@example.com`.
- Do not commit `job-search-config/`, `cvs/`, `.job-search-state/`, PDFs or spreadsheets (all are git-ignored).
- Prompts are token-budgeted: shared orchestrator text goes in `references/orchestrator.md`, not copied into each skill, and anything the CLI already enforces should not be restated in an agent prompt.
- `docs/BUILD-SPEC.md` holds design notes that code comments cite ("BUILD-SPEC 4"). Keep its section numbers; [CLI.md](docs/CLI.md) is the command contract.
- Skills live in `.claude/skills/<name>/SKILL.md` and agents in `.claude/agents/<name>.md`; the `name` in the frontmatter must match the directory or file name.
- Database column names are part of the on-disk schema; do not rename them without a migration and tests.

## Reporting bugs and security issues

Bugs go in an issue using the bug template; strip personal data from any output you paste. Security problems go through a private advisory, see [SECURITY.md](SECURITY.md).
