# Database schema (summary)

State lives in SQLite at `<workspace>/.job-search-state/jobsearch.db` (WAL mode), written only through `scripts/jobsearch.py`. Full details:

- Schema: [../docs/DB-SCHEMA.md](../docs/DB-SCHEMA.md)
- CLI reference: [../docs/CLI.md](../docs/CLI.md)
- Contract: [../docs/BUILD-SPEC.md](../docs/BUILD-SPEC.md)

## Main entities

| Entity | Purpose |
|---|---|
| sources | Registry of job boards, employers, ATS, LinkedIn/Google searches, email tools, with status and last page. |
| countries / coverage | Country list and the searches actually performed per country. |
| opportunities | One row per vacancy; stable `job_id = J-<sha1(canonical_url)[:12]>`; status NEW, QUALIFIED, APPLYING, APPLIED, SKIPPED, FAILED, CLOSED; application and outreach status. |
| applications | Submission records; SUBMITTED needs confirmation evidence. |
| contacts, outreach, followups | Hiring contacts, emails sent (with Gmail reference) and the one scheduled follow-up. |
| dnc | Do-not-contact emails, domains, employers. |
| skipped_items | Every skip with its code and reason. |
| locks, checkpoints, runs | Processing locks, resume points, run history. |

Exports: `export xlsx` writes `<workspace>/job-search-tracker.xlsx` with 11 tabs (Opportunities, Applications, Direct Outreach, Contacts, Email Log, Country Coverage, Source Registry, Follow-up Queue, Do Not Contact, Execution Checkpoints, Skipped Opportunities).

Never edit the database or the xlsx by hand; the xlsx is regenerated from the database.
