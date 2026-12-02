# Contributing

Thanks for helping. The plugin is Python 3.9+, standard library only.

## Run the tests

```
cd job-search-plugin
python3 -m unittest discover -s tests
```

Tests use fixtures under `job-search-plugin/tests/fixtures/` and temporary workspaces; they never read your own `job-search-config/` or CVs. Add a test for every behaviour change.

## Guidelines

- Keep changes small and focused; no unrelated refactors.
- No personal data in pull requests: no real names, emails, phone numbers, profile URLs, employers, CVs or tracker files. Use placeholders such as Jane Doe and `jane@example.com`.
- Do not commit `job-search-config/`, `cvs/`, `.job-search-state/`, PDFs or spreadsheets (all are git-ignored).
- Database column names are part of the on-disk schema; do not rename them without a migration and tests.
