# Job sources (explanatory)

The runtime source of truth is `registry/job-sources.json`. The scripts' `init` seeds the database from it; skills read sources with `source next`, never from this file.

| Group | Region | Sources (ids) |
|---|---|---|
| A | Africa | workafro, freshtalent-africa, opentoafrica, aworkado, abl-jobs, myjobmag, remotefrontendjobs |
| B | Global remote | remoteok, remoteyeah, wellfound, ycombinator, hackernews, speedrun, workingnomads, onlyfrontendjobs, weworkremotely, remotive, himalayas, nodesk, jobicy |
| C | Europe | eures, make-it-in-germany, uk-find-a-job, jobsireland, jobs-ch, stepstone-de, apec, infojobs-es, justjoin-it, startupjobs-cz, net-empregos, welcometothejungle, landing-jobs |
| D | Americas | canada-job-bank, getonboard, torre, builtin |
| E | Asia | japan-dev, tokyodev, mycareersfuture, bayt, gulftalent, jobstreet-my |
| F | Oceania | seek-au-482 (three SEEK Australia sponsorship pages), seek-nz |
| G | Direct employers | speedrun-companies (a16z portfolio directory, fallback only), Canonical, Cloudflare, GitLab, Automattic, Toptal, Crossover, Deel, Remote, Revolut, Shopify |
| H | ATS | Greenhouse, Lever, Ashby, Workable |

## Notes

- Regional sources (groups A, C to F and region-specific employers) are offered only when their region or country is inside the profile `locality`; global sources are always offered.
- Sources are processed one at a time, page by page; `last_page` is checkpointed so a run resumes where it stopped.
- Leads with no URL (`urls: []`) need a careers page found by search and the employer verified before any application.
- ATS entries are aggregators/hosts. Never proceed to Workday (excluded). Skip any ATS flow that needs account creation or login.
- Source status values: `pending`, `in_progress`, `done`, `skipped`, `blocked`. A login wall, registration or CAPTCHA on a source marks it `skipped` with a note.
- National portals for other countries live in `registry/countries.json` under `national_portals`, not as primary sources.
- Search titles and filters come from `registry/search-terms.json`.
- HTTP/JSON-LD sources: a registry entry with `"fetch": "http_jsonld"` (extra fields `pagination`, `card_pattern` are kept in `sources.extra_json`) is a static board whose cards are read over plain HTTP with `job prefetch` (schema.org JobPosting JSON-LD), never in the browser. `speedrun` (a16z talent network, https://speedrun-talent-network.com) is the first: five listing URLs (also its `search_terms`, so progress is kept per listing), `?page=N` pagination (page 0 is the bare URL), cards `/jobs/<slug>-<8 hex>`, apply on the linked ATS. `applicantLocationRequirements` is decisive for geography. `speedrun-companies` lists ~900 portfolio companies whose open roles already appear on `/jobs`: use it only once `/jobs` is exhausted.
