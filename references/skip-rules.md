# Skip rules (explanatory)

The deterministic authority is `JS rules evaluate` (see `docs/BUILD-SPEC.md` section 4). Evaluation order: platform, access, geography, compensation, technical fit, form. The first failing check decides; all check results are returned.

## Rules

1. Excluded platforms: Workday hosts, Proxify, micro1, Mercor. Checked on every URL in a redirect chain before visiting. Skipped without visiting.
2. Access: CAPTCHA/MFA/verification, account creation, login not already held, inaccessible site, closed vacancy: skip.
3. Geography (the candidate's `location.country_iso2`, `location.region` and `timezone` from the profile): eligible only when the candidate's country or region is explicitly accepted, the role is explicitly worldwide, EMEA with the candidate's country explicitly included, or hybrid/onsite with relocation or visa sponsorship. Plain "Remote" is never sufficient. Residence-restricted, existing-work-authorization or roles excluding the candidate's country (directly, by region, or by a bloc such as EMEA, MENA or APAC that contains it) are skipped; an exclusion naming an area the rules cannot resolve is `SKIPPED_GEO_UNVERIFIED`. "EU"/"EEA" mean member states only, not all of Europe. Locality: a hybrid or onsite role whose country is outside the profile's `locality` is skipped as `SKIPPED_LOCALITY_OUT_OF_SCOPE` (permanent, not retried); remote roles are not affected, and an unknown role country keeps the normal unverified path.
4. Compensation: floor = the profile's `minimum_compensation` (your minimum salary; converted to a gross monthly USD amount; 3000 USD/month only if the profile has none), using the lower bound of a range. Equity, bonus and commission do not count. "Up to X", missing figures or unverifiable FX are skipped as unverified. With `minimum_compensation.apply_if_unstated: true`, a listing stating no pay passes, "up to X" passes when X meets the floor, and an unconfirmed-as-guaranteed figure is compared with the floor; stated pay below the floor, equity/commission-only pay, and figures that cannot be compared (no currency or period, no FX) are still skipped. Conversion factors: hour x 173.33, day x 21.67, week x 52/12, year / 12.
5. Technical fit below 0.5 is skipped.
6. Forms: a required unknown field or legal declaration is either parked or skipped (see "Parked versus skipped"). Required fields the profile `facts` can answer (salary expectation, years with a technology, notice period/start date, nationality, work authorization for one named country, current role, NYSC/NIMC) are answered from `facts`; `answers_policy.generate_narratives` lets essay-style text fields be written from the CV. Optional unknown fields stay blank. EEO/self-ID questions are answered only with an explicit decline option. A required cover-letter file is unknown unless optional. Consent/privacy/terms declarations (category `consent_declaration`: "I agree...", "I've read the Privacy Notice...", "I certify the above is true", GDPR/data-processing consent) are auto-accepted rather than skipped: a standalone checkbox is checked, a choice field is answered with its one unambiguous affirmative option, and an ambiguous multi-option consent question (no single clear "yes") is still left for review. A bucketed numeric select (e.g. years-of-experience options like "5-10", "10+") is answered when the profile's number falls inside exactly one option's range; an overlapping or no match stays unknown.

## Skip codes (closed set)

SKIPPED_EXCLUDED_PLATFORM, SKIPPED_LOGIN_REQUIRED, SKIPPED_ACCOUNT_CREATION_REQUIRED, SKIPPED_CAPTCHA_OR_VERIFICATION, SKIPPED_SITE_INACCESSIBLE, SKIPPED_VACANCY_CLOSED, SKIPPED_EMPLOYER_UNVERIFIED, SKIPPED_UNKNOWN_MANDATORY_FIELD, SKIPPED_UNKNOWN_LEGAL_DECLARATION, SKIPPED_GEO_RESTRICTED, SKIPPED_GEO_UNVERIFIED, SKIPPED_WORK_AUTH_REQUIRED, SKIPPED_BELOW_MIN_COMPENSATION, SKIPPED_COMPENSATION_UNVERIFIED, SKIPPED_TECHNICAL_MISMATCH, SKIPPED_CV_UNAVAILABLE, SKIPPED_DUPLICATE_APPLICATION, SKIPPED_DUPLICATE_OUTREACH, SKIPPED_DO_NOT_CONTACT, SKIPPED_NO_VERIFIED_EMAIL, SKIPPED_NO_CONTACT_FOUND, SKIPPED_EMAIL_QUOTA_REACHED, SKIPPED_GMAIL_UNAVAILABLE, SKIPPED_ATTACHMENT_FAILED, SKIPPED_BROWSER_UNAVAILABLE, SKIPPED_MODE_FORBIDDEN, SKIPPED_LOCALITY_OUT_OF_SCOPE.

A skip is recorded with `skip record` and the run continues. A skip is not a failure.

## Outreach rules

Never guess pattern-based email addresses; require a verified or officially published address. Duplicate checks: same recipient, same LinkedIn contact, same job, same employer within 30 days, and the do-not-contact list. Maximum 10 emails per day in the profile timezone including follow-ups.

## Transient skips

SKIPPED_EMAIL_QUOTA_REACHED, SKIPPED_GMAIL_UNAVAILABLE, SKIPPED_BROWSER_UNAVAILABLE, SKIPPED_ATTACHMENT_FAILED and SKIPPED_CV_UNAVAILABLE are transient: they are logged but leave the opportunity retryable on a later run. `skip record` always carries a `phase` (discovery, qualification, application, signal, outreach, followup). On quota the agent simply stops sending.

## Parked versus skipped (unknown form fields)

`rules evaluate` returns, per unknown field, a `question_key` and `resolvable`, and top-level `all_resolvable`.

- Resolvable (the user can answer ahead of time): salary expectation, notice/start, years with a technology, nationality, work authorization, current role, NYSC/NIMC, narrative, and unmapped labels. When the form fails only on resolvable unknowns, the agent calls `input park`: the job becomes `NEEDS_INPUT` (application status `NEEDS_INPUT`), the form is stored and the lock is released. The user answers with `/job-search-answers`; `input resolve` requeues jobs whose form is now fully answerable (back to `QUALIFIED`). Declining (`input dismiss`) skips them with `SKIPPED_UNKNOWN_MANDATORY_FIELD` or `SKIPPED_UNKNOWN_LEGAL_DECLARATION`.
- Terminal (never parked): third-party details (referrer, recruiter, manager, ...), `external_task` (take-home, assessment, video), EEO and unlabelled fields. One terminal field makes the whole form a skip.
- Manual handoff: CAPTCHA/verification walls, account creation, logins and external tasks are skips the agent never bypasses. They are listed in the report under "Apply manually" with their URLs.
- `UNCONFIRMED`: a submit whose outcome could not be confirmed. It is never recorded as `FAILED` and never resubmitted. Resolve it by checking the employer page/portal (and Gmail in run mode): `app record` `SUBMITTED` needs `confirmation_evidence`, `FAILED` needs `verified_not_submitted`. `opp set` refuses to requeue it without `--force`; `audit` warns `STALE_UNCONFIRMED` after 7 days.
- Employer authority: title, location, pay and employment type are judged from the employer or ATS page, not a board card; a board/employer disagreement is noted as `board_mismatch` in the opportunity notes. Sources with `metadata_reliability: "low"` in `registry/job-sources.json` have all board-stated facts treated as absent.
