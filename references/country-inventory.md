# Country inventory (explanatory)

Runtime source of truth: `registry/countries.json` (197 entries, ISO 3166-1 alpha-2 codes unique).

| Region | Count | Notes |
|---|---|---|
| Europe | 50 | Includes UK, microstates (Monaco, Andorra, San Marino, Vatican City VA), Ukraine, Belarus, Russia. Transcontinental Türkiye (TR), Georgia (GE), Armenia (AM), Azerbaijan (AZ) and Kazakhstan (KZ, supplementary) are listed once, region `europe`, with `also_regions: ["asia"]`. |
| Americas | 35 | North America (US, CA, MX), Central America (7), South America (12), Caribbean (13). |
| Africa | 54 | All African Union member states recognised as UN members. |
| Asia | 44 | Includes Hong Kong (HK) and Taiwan (TW) as distinct employment markets. |
| Oceania | 14 | Australia, New Zealand and Pacific island states. |

## Coverage definition

A country is `searched` only when at least one global-remote search AND at least one country-specific search (national portal, local-language search, or Google country query) were recorded with `coverage record`. Registry presence never counts as coverage. One run cannot exhaust all countries: the checkpoint records where to resume.

## Eligibility reminder

A country search only yields applications where the listing explicitly accepts the candidate's country (profile `location`), their region or worldwide, or offers relocation/visa sponsorship for hybrid/onsite roles.

`national_portals` list local boards only where the URL is well known; they are secondary to the primary sources.
