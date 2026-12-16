# Database schema (`<workspace>/.job-search-state/jobsearch.db`)

SQLite, WAL journal, `busy_timeout=5000`, schema version 6. Created/upgraded idempotently by every command: `CREATE TABLE IF NOT EXISTS`, then `ALTER TABLE ... ADD COLUMN` for every column a DB written by an older version is missing (no data is rewritten or lost). On the first open of a v1 DB the opportunity identity keys are back-filled (ATS identity keys, location-stripped title keys) and `meta.schema_version` becomes `3`. Opening a v2 DB back-fills `apply:` keys and removes a legacy `url:` key that held a shared (not vacancy-specific) application URL other than the row's own job URL. Timestamps are stored as UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`; input timestamps without an offset are read as Africa/Lagos local time. `sent_day` is the Africa/Lagos calendar date (`YYYY-MM-DD`). All SQL is parameterised; write commands run under `BEGIN IMMEDIATE`.

Generated from the live schema; regenerate by opening a fresh DB and reading `PRAGMA table_info`.

Columns added in v2 (BUILD-SPEC 8): `opportunities.description, posted_at, source_url, source_post_url, post_author_name, post_author_title, post_author_linkedin, origin, salary_text, geo_facts, comp_facts`; `contacts.email_source`; `outreach.violations, override_reason`; `followups.violations`; `skipped_items.transient`.

Added in v4: `applications.answers_json` (JSON list of `{label,value,source}`, default `[]`), tables `input_requests` and `form_snapshots`, opportunity/application statuses `NEEDS_INPUT` and `UNCONFIRMED`.

## `meta`

| column | type | notes |
|---|---|---|
| `key` | TEXT | PRIMARY KEY |
| `value` | TEXT |  |

Watchdog keys (JSON values, removed by `run finish`): `last_activity` `{at, command}` written by every successful CLI command; `unit:<unit_id>` one dispatch `{run_id, agent, ref, job_ids, started_at, handback_at, start, cursor}`; `stalls:<run_id>` consecutive stalled units.

## `runs`

| column | type | notes |
|---|---|---|
| `run_id` | TEXT | PRIMARY KEY |
| `mode` | TEXT | NOT NULL |
| `started_at` | TEXT | NOT NULL |
| `finished_at` | TEXT |  |
| `status` | TEXT | NOT NULL, default 'running' |

## `sources`

| column | type | notes |
|---|---|---|
| `id` | TEXT | PRIMARY KEY |
| `seq` | INTEGER | NOT NULL, default 0 |
| `name` | TEXT |  |
| `kind` | TEXT | NOT NULL |
| `region` | TEXT |  |
| `country` | TEXT |  |
| `urls_json` | TEXT | NOT NULL, default '[]' |
| `search_terms_json` | TEXT | NOT NULL, default '[]' |
| `actions_json` | TEXT | NOT NULL, default '[]' |
| `extra_json` | TEXT | NOT NULL, default '{}' |
| `notes` | TEXT |  |
| `status` | TEXT | NOT NULL, default 'pending' |
| `last_page` | INTEGER | NOT NULL, default 0 |
| `note` | TEXT |  |
| `last_run_id` | TEXT |  |
| `updated_at` | TEXT |  |

Indexes:

- `CREATE INDEX idx_sources_kind_status ON sources(kind, status, seq)`

## `source_events`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `source_id` | TEXT | NOT NULL |
| `run_id` | TEXT |  |
| `status` | TEXT | NOT NULL |
| `last_page` | INTEGER |  |
| `note` | TEXT |  |
| `at` | TEXT | NOT NULL |

Indexes:

- `CREATE INDEX idx_source_events_run ON source_events(run_id, status)`

## `countries`

| column | type | notes |
|---|---|---|
| `iso2` | TEXT | PRIMARY KEY |
| `name` | TEXT |  |
| `region` | TEXT |  |
| `subregion` | TEXT |  |
| `portals_json` | TEXT | NOT NULL, default '[]' |
| `status_override` | TEXT |  |
| `updated_at` | TEXT |  |

## `coverage`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `country` | TEXT | NOT NULL |
| `source_id` | TEXT |  |
| `query` | TEXT |  |
| `results` | INTEGER | NOT NULL, default 0 |
| `qualifying` | INTEGER | NOT NULL, default 0 |
| `scope` | TEXT | NOT NULL |
| `run_id` | TEXT |  |
| `at` | TEXT | NOT NULL |

Indexes:

- `CREATE INDEX idx_coverage_country ON coverage(country, scope)`
- `CREATE INDEX idx_coverage_run ON coverage(run_id)`

## `opportunities`

| column | type | notes |
|---|---|---|
| `job_id` | TEXT | PRIMARY KEY |
| `canonical_url` | TEXT |  |
| `employer` | TEXT |  |
| `employer_norm` | TEXT |  |
| `title` | TEXT |  |
| `title_norm` | TEXT |  |
| `ats_req_id` | TEXT |  |
| `country` | TEXT |  |
| `region` | TEXT |  |
| `location` | TEXT |  |
| `job_url` | TEXT |  |
| `original_employer_url` | TEXT |  |
| `application_url` | TEXT |  |
| `source_id` | TEXT |  |
| `source_platform` | TEXT |  |
| `salary` | TEXT |  |
| `currency` | TEXT |  |
| `gross_monthly_usd` | REAL |  |
| `salary_qualification` | TEXT |  |
| `work_mode` | TEXT |  |
| `home_eligibility` | TEXT | Home-country eligibility (Yes/No/Unverified) for the profile's `location.country`. v5; copied from `nigeria_eligibility` on upgrade. |
| `nigeria_eligibility` | TEXT | Deprecated, no longer written (kept, never dropped). `opp get`/`opp list` emit it as an alias of `home_eligibility`. |
| `visa_sponsorship` | TEXT |  |
| `technical_fit` | TEXT |  |
| `cv_selected` | TEXT |  |
| `duplicate_status` | TEXT | NOT NULL, default 'UNIQUE' |
| `status` | TEXT | NOT NULL, default 'NEW' |
| `application_status` | TEXT | NOT NULL, default '' |
| `outreach_status` | TEXT | NOT NULL, default '' |
| `last_verified` | TEXT |  |
| `notes` | TEXT |  |
| `created_run_id` | TEXT |  |
| `qualified_run_id` | TEXT |  |
| `qualified_at` | TEXT |  |
| `created_at` | TEXT | NOT NULL |
| `updated_at` | TEXT | NOT NULL |
| `description` | TEXT |  |
| `posted_at` | TEXT |  |
| `source_url` | TEXT |  |
| `source_post_url` | TEXT |  |
| `post_author_name` | TEXT |  |
| `post_author_title` | TEXT |  |
| `post_author_linkedin` | TEXT |  |
| `origin` | TEXT | NOT NULL, default 'board' |
| `salary_text` | TEXT |  |
| `geo_facts` | TEXT |  |
| `comp_facts` | TEXT |  |

Indexes:

- `CREATE INDEX idx_opp_status ON opportunities(status, application_status, outreach_status)`
- `CREATE INDEX idx_opp_employer ON opportunities(employer_norm)`

## `opp_keys`

| column | type | notes |
|---|---|---|
| `key` | TEXT | PRIMARY KEY |
| `job_id` | TEXT | NOT NULL |

Indexes:

- `CREATE INDEX idx_opp_keys_job ON opp_keys(job_id)`

## `applications`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `job_id` | TEXT | NOT NULL |
| `application_url` | TEXT |  |
| `cv_filename` | TEXT |  |
| `result` | TEXT | NOT NULL |
| `code` | TEXT |  |
| `confirmation_evidence` | TEXT |  |
| `ats_reference` | TEXT |  |
| `reason` | TEXT |  |
| `run_id` | TEXT |  |
| `submitted_at` | TEXT |  |
| `created_at` | TEXT | NOT NULL |
| `answers_json` | TEXT | NOT NULL, default '[]' (v4: every value typed or selected, with its source) |

Indexes:

- `CREATE INDEX idx_app_job ON applications(job_id)`
- `CREATE UNIQUE INDEX uq_app_submitted ON applications(job_id) WHERE result='SUBMITTED'`

## `contacts`

| column | type | notes |
|---|---|---|
| `contact_id` | TEXT | PRIMARY KEY |
| `contact_key` | TEXT | NOT NULL, UNIQUE |
| `employer` | TEXT |  |
| `employer_norm` | TEXT |  |
| `name` | TEXT |  |
| `position` | TEXT |  |
| `email` | TEXT |  |
| `linkedin_url` | TEXT |  |
| `verification_status` | TEXT |  |
| `source_post_url` | TEXT |  |
| `job_id` | TEXT |  |
| `notes` | TEXT |  |
| `run_id` | TEXT |  |
| `created_at` | TEXT | NOT NULL |
| `updated_at` | TEXT | NOT NULL |
| `email_source` | TEXT |  |

Indexes:

- `CREATE INDEX idx_contacts_email ON contacts(email)`

## `outreach`

| column | type | notes |
|---|---|---|
| `outreach_id` | INTEGER | PRIMARY KEY |
| `job_id` | TEXT |  |
| `contact_id` | TEXT |  |
| `employer` | TEXT |  |
| `employer_norm` | TEXT |  |
| `email` | TEXT |  |
| `linkedin_url` | TEXT |  |
| `subject` | TEXT |  |
| `body` | TEXT |  |
| `cv_filename` | TEXT |  |
| `gmail_message_ref` | TEXT |  |
| `gmail_confirmation` | TEXT |  |
| `sent_at` | TEXT |  |
| `sent_day` | TEXT |  |
| `status` | TEXT | NOT NULL |
| `code` | TEXT |  |
| `reason` | TEXT |  |
| `source_post_url` | TEXT |  |
| `verification_status` | TEXT |  |
| `reply_status` | TEXT |  |
| `replied_at` | TEXT |  |
| `reply_note` | TEXT |  |
| `run_id` | TEXT |  |
| `created_at` | TEXT | NOT NULL |
| `violations` | TEXT | NOT NULL, default '[]' |
| `override_reason` | TEXT |  |

Indexes:

- `CREATE INDEX idx_outreach_email ON outreach(email, status)`
- `CREATE INDEX idx_outreach_job ON outreach(job_id, status)`
- `CREATE INDEX idx_outreach_employer ON outreach(employer_norm, status, sent_at)`
- `CREATE INDEX idx_outreach_day ON outreach(status, sent_day)`
- `CREATE UNIQUE INDEX uq_outreach_gmail_ref ON outreach(gmail_message_ref) WHERE gmail_message_ref IS NOT NULL AND gmail_message_ref<>''`

## `followups`

| column | type | notes |
|---|---|---|
| `followup_id` | INTEGER | PRIMARY KEY |
| `outreach_id` | INTEGER | NOT NULL, UNIQUE |
| `due_at` | TEXT | NOT NULL |
| `status` | TEXT | NOT NULL, default 'SCHEDULED' |
| `subject` | TEXT |  |
| `body` | TEXT |  |
| `gmail_message_ref` | TEXT |  |
| `sent_at` | TEXT |  |
| `sent_day` | TEXT |  |
| `attempts` | INTEGER | NOT NULL, default 0 |
| `last_error` | TEXT |  |
| `run_id` | TEXT |  |
| `created_at` | TEXT | NOT NULL |
| `violations` | TEXT | NOT NULL, default '[]' |

Indexes:

- `CREATE INDEX idx_followups_due ON followups(status, due_at)`

## `dnc`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `kind` | TEXT | NOT NULL |
| `value` | TEXT | NOT NULL |
| `reason` | TEXT |  |
| `added_at` | TEXT | NOT NULL |

## `skipped_items`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `skip_key` | TEXT | NOT NULL, UNIQUE |
| `url` | TEXT |  |
| `employer` | TEXT |  |
| `title` | TEXT |  |
| `source_id` | TEXT |  |
| `country` | TEXT |  |
| `code` | TEXT | NOT NULL |
| `reason` | TEXT |  |
| `alternative_source_used` | TEXT |  |
| `job_id` | TEXT |  |
| `phase` | TEXT |  |
| `run_id` | TEXT |  |
| `created_at` | TEXT | NOT NULL |
| `transient` | INTEGER | NOT NULL, default 0 |

Indexes:

- `CREATE INDEX idx_skipped_run ON skipped_items(run_id, code)`

## `locks`

| column | type | notes |
|---|---|---|
| `key` | TEXT | PRIMARY KEY |
| `owner` | TEXT |  |
| `claimed_at` | TEXT | NOT NULL |
| `expires_at` | TEXT | NOT NULL |

## `input_requests`

One row per (parked job, unanswered question).

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `job_id` | TEXT | NOT NULL |
| `run_id` | TEXT |  |
| `question_key` | TEXT | NOT NULL |
| `label` | TEXT |  |
| `category` | TEXT |  |
| `kind` | TEXT |  |
| `options_json` | TEXT | NOT NULL, default '[]' |
| `legal` | INTEGER | NOT NULL, default 0 |
| `status` | TEXT | NOT NULL, default 'OPEN' (`OPEN, RESOLVED, DISMISSED`) |
| `created_at` | TEXT | NOT NULL |
| `resolved_at` | TEXT |  |

Constraints and indexes:

- `UNIQUE(job_id, question_key)`
- `CREATE INDEX idx_input_requests_status ON input_requests(status, question_key)`

## `form_snapshots`

The exact form given to `rules evaluate` when the job was parked; `input resolve` re-checks it against the updated profile.

| column | type | notes |
|---|---|---|
| `job_id` | TEXT | PRIMARY KEY |
| `form_json` | TEXT | NOT NULL |
| `captured_at` | TEXT | NOT NULL |
| `run_id` | TEXT |  |

## `checkpoints`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `mode` | TEXT | NOT NULL |
| `run_id` | TEXT |  |
| `phase` | TEXT |  |
| `source_id` | TEXT |  |
| `country` | TEXT |  |
| `page` | INTEGER |  |
| `next_action` | TEXT |  |
| `pending_json` | TEXT | NOT NULL, default '[]' |
| `extra_json` | TEXT | NOT NULL, default '{}' |
| `saved_at` | TEXT | NOT NULL |

Indexes:

- `CREATE INDEX idx_checkpoints_mode ON checkpoints(mode, id)`

## `events`

| column | type | notes |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `run_id` | TEXT | NOT NULL, default '' |
| `type` | TEXT | NOT NULL |
| `ref` | TEXT | NOT NULL |
| `detail` | TEXT |  |
| `at` | TEXT | NOT NULL |

## `dispatches`

Units handed out by `run next` (v5). One row per dispatch: `id` INTEGER PK, `run_id` TEXT, `kind` TEXT (`job` ref=job id, `source` ref=source id, `country` ref=ISO2, `applying` ref=job id set APPLYING by `job start-apply` in this run, `browser` ref=job id sent to `job-apply`, `triage` / `read` ref=job id judged from text / read in the browser, `screen` ref=job id tried over HTTP, `screen_miss` ref=job id that could not be read (not tried again for 7 days), `feed` ref=source id read without an agent, `tab_lost` one row per tab recovery, `reset` ref=`stuck_applying` marks the once-per-run STUCK_APPLYING check, `unit` ref=`job:<id>,<id>,..` \| `source:<id>` \| `country:<ISO2>` one row per unit in the order served, read by `run next` to count backlog units without an application), `ref` TEXT, `dispatched_at` TEXT. Index `(run_id, kind, ref)`.

## `run_source_stats`

Per-run dry-source bookkeeping for `run verify` (v5). PRIMARY KEY `(run_id, source_id)`; `consecutive_without_qualified` INTEGER, `parked` INTEGER (1 = parked by this run; never served again in it), `updated_at` TEXT, `no_progress` INTEGER (consecutive source dispatches with no listing handled and no page advanced), `park_reason` TEXT (`dry` \| `no_progress`).

## `source_progress`

Per-source, per-query crawl position (v6), written by `source update --query`. PRIMARY KEY `(source_id, query)`; `last_page` INTEGER NOT NULL default 0 (resume page), `exhausted_at` TEXT (set by `--exhausted`; the query is not served for 7 days, then restarts at page 0), `updated_at` TEXT.

## `seen_urls`

Cross-run cache of card URLs checked by `job check-batch` (v6). `canonical_url` TEXT PRIMARY KEY, `source_id` TEXT, `first_seen` TEXT, `last_seen` TEXT, `outcome` TEXT (`seen` \| `qualified` \| `skipped` \| `applied`; kept in step with the opportunity by `opp upsert`/`opp set`/`skip record`/`app record`), `run_id` TEXT (run that last proceeded with it). A `seen`/`skipped`/`applied` entry from an earlier run, last seen within 14 days, makes the URL `skip`. Listing/search pages are never stored.

Cross-run source parking (v6) lives in `sources`: `status='parked'` with `extra_json.parked_until` (now + 7 days) and `parked_reason`. `extra_json.refresh` (true) marks a finished source that is due again and is being searched for new vacancies only. These runtime keys survive registry re-sync; the next `source next`/`run next` after `parked_until` sets the source back to `pending`. Registry fields beyond `id,name,kind,region,country,urls,search_terms,actions,notes` are merged into `extra_json`.

## Status enums and conventions

| field | values |
|---|---|
| `opportunities.status` | `NEW, QUALIFIED, APPLYING, APPLIED, SKIPPED, FAILED, CLOSED, NEEDS_INPUT, UNCONFIRMED, BLOCKED_MANUAL_VERIFICATION` (`NEEDS_INPUT` = parked by `input park`, waiting for the user's answers; `UNCONFIRMED` = submit clicked but not confirmed, never resubmitted; `BLOCKED_MANUAL_VERIFICATION` = form fully filled, blocked only by a CAPTCHA/verification wall at submission (`skip record`/`job finish` with `code:"SKIPPED_CAPTCHA_OR_VERIFICATION", form_filled:true`); never re-qualified or re-applied automatically, surfaces in `report`'s `manual_handoff` on every run until a human finishes it (`app record`) or gives up (a plain `skip record`); `DISCOVERED` is accepted as an input alias for `NEW` by `opp upsert`, `opp list`, `opp set`) |
| `opportunities.application_status` | `''` (none yet), `PENDING, SUBMITTED, FAILED, SKIPPED, NEEDS_INPUT, UNCONFIRMED, BLOCKED_MANUAL_VERIFICATION` (`APPLYING` is not an application status: use `--status APPLYING`) |
| `opportunities.outreach_status` | `''` (none yet), `PENDING, SENT, DRAFTED, SKIPPED, FAILED, REPLIED` (`DRAFTED` = email saved as a Gmail draft, not sent; never overwrites `SENT`/`REPLIED`; `REPLIED` only for real replies; `BOUNCED`/auto-replies leave the status unchanged) |
| `opportunities.origin` | `board` (default: found on a job source), `signal` (found from a hiring post / signal) |
| `opportunities.geo_facts`, `comp_facts` | compact JSON text (the observed geography / compensation facts); `opp get`/`opp list` return them parsed |
| `opportunities.description` | at most 20,000 characters (longer input is truncated and reported in `truncated`) |
| `opportunities.duplicate_status` | `UNIQUE`, `DUPLICATE_MERGED` (a later upsert matched this record) |
| `applications.result` | `SUBMITTED, FAILED, SKIPPED, UNCONFIRMED` (an `UNCONFIRMED` row is active until a later `SUBMITTED` or `FAILED` row for the same job resolves it; at most one `SUBMITTED` per `job_id`: partial unique index `uq_app_submitted`; `app record` also rejects a `SUBMITTED` whose vacancy matches another job's `SUBMITTED` on any identity key) |
| `outreach.status` | `SENT, DRAFTED, FAILED, SKIPPED` (`DRAFTED` rows must carry `gmail_confirmation` (draft subject+timestamp or permalink), have `sent_at`/`sent_day` NULL, never count toward the quota, get no follow-up, and block a second email to the same address/LinkedIn/job/employer-window like `SENT`; `audit` flags `DRAFTED_WITHOUT_EVIDENCE`; `SENT` rows must carry `gmail_message_ref` or `gmail_confirmation`; `gmail_message_ref` is unique; re-recording a FAILED/SKIPPED row's ref as `SENT` upgrades that row) |
| `outreach.violations`, `followups.violations` | JSON array of `{code, ...}` for sends that really happened but broke a rule: `QUOTA_EXCEEDED, DUPLICATE_OUTREACH, DNC_CONTACTED, MISSING_RECIPIENT` (outreach); `QUOTA_EXCEEDED, DNC_CONTACTED, FOLLOWUP_AFTER_REPLY, FOLLOWUP_CANCELLED_SENT, DUPLICATE_FOLLOWUP` (follow-ups). `[]` when clean. Reported by `audit`. |
| `outreach.override_reason` | the documented reason that suppressed the 30-day same-employer rule (also logged as an `employer_window_override` event) |
| `followups.status` | `SCHEDULED, SENT, SKIPPED, CANCELLED` (one row per outreach: `outreach_id` is UNIQUE; a second real send is kept as a `DUPLICATE_FOLLOWUP` violation on that row) |
| `contacts.email_source` | where the address came from (e.g. `team page`, `hunter.io`, `published_official`) |
| `contacts.verification_status` | free text; `verified, valid, deliverable, published_official` (case-insensitive) count as verified in reports |
| `outreach.reply_status` | free text; `BOUNCED, AUTO_REPLY` (case-insensitive; also `AUTOREPLY, AUTO-REPLY, OUT_OF_OFFICE`) are not counted as responses |
| `sources.status` | `pending, in_progress, done, skipped, blocked` |
| `sources.kind` | `job_board, employer, ats, outreach_linkedin, outreach_people, outreach_google, email_tool` (`outreach_people` = the LinkedIn people search; it is not served by the content-search `outreach_linkedin` loop) |
| `coverage.scope` | `global_remote` (source region `global`), `google` (outreach_google source), `country` (anything else); override with `--scope` |
| country status (derived) | `not_started` (0 searches), `in_progress` (some), `searched` (>=1 `global_remote` AND >=1 `country`/`google` search); `countries.status_override` (set by `coverage mark`) wins when present |
| `dnc.kind` | `email` (lowercased address), `domain` (suffix match incl. subdomains), `employer` (normalised name) |
| `checkpoints.mode` | `run, emails, job-board` (last 50 kept per mode) |
| `events.type` | `duplicate_prevented` (unique per `(run_id, type, ref)`; feeds `duplicates_prevented` in reports), `outreach_violation`, `employer_window_override` |
| `locks.owner` | required, `<run_id>:<agent>`; only the owner (or anyone, once `expires_at` has passed) may release. Job lock keys: `<job_id>`, `job:<job_id>`, `app:<job_id>`, `outreach:<job_id>`. Parallel discovery keys: `source:<source_id>` (`source next --claim`), `country:<ISO2>` |
| `skipped_items.phase` | `discovery, qualification, application, signal, outreach, followup` (legacy names `job_discovery, job_qualification, application_execution, hiring_signal_discovery, followups` are accepted and stored normalised) |
| `skipped_items.transient` | `1` for `SKIPPED_EMAIL_QUOTA_REACHED, SKIPPED_GMAIL_UNAVAILABLE, SKIPPED_BROWSER_UNAVAILABLE, SKIPPED_ATTACHMENT_FAILED, SKIPPED_CV_UNAVAILABLE, SKIPPED_FORM_EXTRACTION_UNVERIFIED` (the opportunity stays retryable), else `0` |
| `skipped_items.code` | one of the 28 skip codes: `SKIPPED_EXCLUDED_PLATFORM, SKIPPED_LOGIN_REQUIRED, SKIPPED_ACCOUNT_CREATION_REQUIRED, SKIPPED_CAPTCHA_OR_VERIFICATION, SKIPPED_SITE_INACCESSIBLE, SKIPPED_VACANCY_CLOSED, SKIPPED_EMPLOYER_UNVERIFIED, SKIPPED_UNKNOWN_MANDATORY_FIELD, SKIPPED_UNKNOWN_LEGAL_DECLARATION, SKIPPED_GEO_RESTRICTED, SKIPPED_GEO_UNVERIFIED, SKIPPED_WORK_AUTH_REQUIRED, SKIPPED_BELOW_MIN_COMPENSATION, SKIPPED_COMPENSATION_UNVERIFIED, SKIPPED_TECHNICAL_MISMATCH, SKIPPED_CV_UNAVAILABLE, SKIPPED_DUPLICATE_APPLICATION, SKIPPED_DUPLICATE_OUTREACH, SKIPPED_DO_NOT_CONTACT, SKIPPED_NO_VERIFIED_EMAIL, SKIPPED_NO_CONTACT_FOUND, SKIPPED_EMAIL_QUOTA_REACHED, SKIPPED_GMAIL_UNAVAILABLE, SKIPPED_ATTACHMENT_FAILED, SKIPPED_BROWSER_UNAVAILABLE, SKIPPED_MODE_FORBIDDEN, SKIPPED_LOCALITY_OUT_OF_SCOPE, SKIPPED_FORM_EXTRACTION_UNVERIFIED` |

Non-skip rejection codes returned by record commands (never stored in `skipped_items`): `EVIDENCE_REQUIRED, UNKNOWN_JOB, UNKNOWN_OUTREACH, FOLLOWUP_NOT_DUE, FOLLOWUP_REF_REUSED, INVALID_SENT_AT, LOCK_HELD_BY_OTHER`.

### Keys and identity

- `opportunities.job_id = "J-" + sha1(canonical_url)[:12]` (falls back to `employer_norm|title_norm` when no URL). `opp_keys` maps every known alias to the job: `url:<canonical job_url>`, `apply:<canonical application_url> <job_id>` (one row per opportunity using that application URL, so a shared careers page can be recorded for several jobs), `ats:<identity>`, `req:<employer_norm>|<req id>`, `et:<employer_norm>|<title_norm>`. A probe's job URL matches a stored `url:` or `apply:` key; a probe's application URL matches a stored `url:` key, and another record's `apply:` key only when the URL is vacancy-specific (see BUILD-SPEC 8B).
- ATS identity (`ats:` keys, derived from `job_url`, `application_url`, `original_employer_url`): Greenhouse `gh_jid=<id>` on any host or `*.greenhouse.io/<co>/jobs/<id>` -> `gh:<id>`; Lever `jobs.lever.co/<co>/<uuid>[/apply]` -> `lever:<uuid lower>`; Ashby `jobs.ashbyhq.com/<co>/<uuid>[/application]` -> `ashby:<uuid lower>`; Workable `apply.workable.com/<co>/j/<code>[/apply]` -> `workable:<code lower>`; LinkedIn `currentJobId=<id>` or `/jobs/view/[slug-]<id>` -> `li:<id>`; Indeed `jk=`/`vjk=` -> `indeed:<id lower>`.
- An `et:` (employer+title) match is ignored when both records carry different non-empty `ats_req_id`s or different ATS identities within one namespace. When both carry ATS identities of different namespaces only (`li:` vs `gh:`), a merge needs the same non-empty country (or, with no country on either, the same normalised location); `dedupe application` still reports such a match unless the countries (or locations) are known to differ.
- `title_norm` strips trailing location / work-mode qualifiers (`(Remote)`, `- Remote`, `– EMEA`, `| Remote, US`, `(m/f/d)`, country names) before normalising.
- Merge on a match: only empty columns are filled; `notes` are appended with `\n---\n` (never replaced, never duplicated); an existing `job_url`/`application_url`/status is never changed.
- Canonical URL: https scheme, lowercase host without `www.`, default ports removed, duplicate slashes collapsed, trailing slash removed, tracking params (`utm_*`, `gclid`, `fbclid`, `ref`, `src`, `source`, `trk`, ...) dropped, remaining params sorted, fragment dropped unless it is a `#/` or `#!/` route.
- `contacts.contact_key = lower(email)` else canonical LinkedIn URL; `contact_id = "C-" + sha1(contact_key)[:10]`.
- Run scoping in reports: a row belongs to a run when its `run_id` matches, or when it has no `run_id` and its timestamp falls inside the run's `[started_at, finished_at]` window.
- Quota: `email quota` counts `outreach.status='SENT'` (never `DRAFTED`) plus `followups.status='SENT'` rows whose `sent_day` equals the local date in the profile timezone (`timezone.name`; UTC if unset or invalid; the legacy `date_lagos` output key means this local day; the xlsx headers are `Home-country eligibility` and `Date sent (local day)`) (sends recorded with `QUOTA_EXCEEDED` still count).
