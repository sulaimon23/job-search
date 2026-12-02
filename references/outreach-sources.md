# Outreach sources (explanatory)

Runtime source of truth: `registry/outreach-sources.json`.

## Hiring-signal sources

- LinkedIn content (post) searches: one base search plus ten keyword searches (Frontend Engineer #Hiring, React Engineer, Angular Developer, TypeScript Engineer, Senior Software Engineer, Full Stack Engineer, Next.js Developer, AI Software Engineer, Product Engineer, "We're hiring" Frontend). Sort by Most Recent; windows 24h / 7d / 30d; repeat with target countries and "remote".
- LinkedIn people search: used to find the hiring contact at a verified employer.
- Google searches: eight fixed queries (LinkedIn posts and the open web) plus the `google_query_patterns` templates with `[ROLE]` and `[COUNTRY]` filled in.
- People patterns: `site:linkedin.com/in "COMPANY" "Engineering Manager"` and variants for Head of Engineering, Talent Acquisition, CTO.

## Rules

- Normal browsing only, with an already-logged-in LinkedIn session. No scraping or automation beyond reading visible results. If LinkedIn is not logged in, those sources are skipped and Google still runs.
- A post alone is not a vacancy: the role must be verified on the employer's own careers page or ATS.

## Email tools

Hunter, Apollo, Snov.io and Lusha are used only where an existing login or free no-account access works. No account creation, no credits purchased, no pattern guessing. An address is used only if a verifier says valid/deliverable or it is published by the person or company on an official page.

## Contact role priority

post author; internal recruiter; technical recruiter; Talent Acquisition Manager; Engineering Manager; Head of Engineering; Director of Engineering; VP Engineering; CTO; Founder (when appropriate). One primary contact per employer.

## Limits

10 emails per day in the profile timezone, follow-ups included. One follow-up per outreach, only if there is no reply.
