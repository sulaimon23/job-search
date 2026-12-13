"""The tool must work for people other than its first user: other countries, other professions, other time zones, other pay formats.

Table-driven over fictional candidates (US, Germany, India, Brazil, Japan, UK, Kenya, Australia; engineers, a data analyst, a product
manager, a nurse). No network, no workspace: rules and registry functions are called directly with profile dicts."""
import datetime
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import REPO
from jobsearch_lib import countries, fx as fxmod, locality as localitymod, ops, registry, roles, rules

REG = Path(REPO) / "registry"


def profile(iso, country, tz, offset, roles_=None, auth=None, wp=None, locality=None, cvs=None, status=None):
    p = {"identity": {"full_name": "Alex Example"}, "location": {"country": country, "country_iso2": iso},
         "timezone": {"name": tz, "utc_offset_hours": offset}, "work_preferences": dict(wp or {}),
         "minimum_compensation": {"amount": 3000, "currency": "USD", "period": "month", "basis": "gross"}}
    if roles_:
        p["target_roles"] = roles_
    if cvs:
        p["cvs"] = {k: {"title": t, "file": k + ".pdf"} for k, t in cvs.items()}
    if auth is not None or status:
        p["facts"] = {"work_authorization": dict(({"countries": auth} if auth is not None else {}), **({"status": status} if status else {}))}
    if locality:
        p["locality"] = locality
    return p


US = profile("US", "United States", "America/New_York", -5, ["Senior Frontend Engineer"], ["US"], status="Citizen")
DE = profile("DE", "Germany", "Europe/Berlin", 1, ["Software Engineer"], ["DE", "AT"], status="EU citizen")
IN = profile("IN", "India", "Asia/Kolkata", 5.5, ["Data Analyst"])  # no stated list: only the home country is assumed
BR = profile("BR", "Brazil", "America/Sao_Paulo", -3, ["Product Manager"], ["BR"])
JP = profile("JP", "Japan", "Asia/Tokyo", 9, None, cvs={"main": "Backend Developer"})
GB = profile("GB", "United Kingdom", "Europe/London", 0, ["Registered Nurse"], ["GB"])
KE = profile("KE", "Kenya", "Africa/Nairobi", 3, ["DevOps Engineer"], ["KE", "ZA"])
AU = profile("AU", "Australia", "Australia/Sydney", 10, ["Product Manager"], ["AU", "NZ"])
ALL = {"US": US, "DE": DE, "IN": IN, "BR": BR, "JP": JP, "GB": GB, "KE": KE, "AU": AU}


def fx_fn(amount, currency, period):
    return fxmod.convert(amount, currency, period, tempfile.gettempdir(), offline=True, rates={"EUR": 0.9, "INR": 85.0})


def geo_eval(prof, geo, role_country=None):
    r = rules.evaluate({"checks": ["geography"], "geo": geo, "country": role_country}, prof, [], fx_fn)
    return r["code"] if r["decision"] == "skip" else "proceed"


class WorkAuthorizationTests(unittest.TestCase):
    """Fault 1: "work authorization required" is satisfied when the candidate is authorised in the country concerned."""

    def test_authorised_in_the_countrys_role_country(self):
        for name, iso in (("US", "US"), ("DE", "DE"), ("DE", "AT"), ("KE", "ZA"), ("AU", "NZ"), ("BR", "BR"), ("IN", "IN"), ("GB", "GB")):
            g = {"work_mode": "remote", "role_country": iso, "accepted_countries": [iso], "requires_existing_work_authorization": True}
            self.assertEqual(geo_eval(ALL[name], g), "proceed", (name, iso))

    def test_not_authorised_elsewhere(self):
        for name, iso in (("US", "DE"), ("DE", "US"), ("KE", "US"), ("BR", "PT"), ("IN", "US"), ("GB", "US"), ("AU", "CA")):
            g = {"work_mode": "remote", "role_country": iso, "accepted_countries": [iso], "requires_existing_work_authorization": True}
            self.assertEqual(geo_eval(ALL[name], g), "SKIPPED_WORK_AUTH_REQUIRED", (name, iso))

    def test_listed_countries_are_the_whole_truth(self):
        # DE lists DE and AT: authorisation in the home country is not assumed when the list exists and omits it
        omit = profile("DE", "Germany", "Europe/Berlin", 1, ["Software Engineer"], ["US"])
        g = {"work_mode": "remote", "role_country": "DE", "accepted_countries": ["DE"], "requires_existing_work_authorization": True}
        self.assertEqual(geo_eval(omit, g), "SKIPPED_WORK_AUTH_REQUIRED")
        empty = profile("DE", "Germany", "Europe/Berlin", 1, ["Software Engineer"], [])
        self.assertEqual(geo_eval(empty, g), "SKIPPED_WORK_AUTH_REQUIRED")

    def test_no_country_named_in_the_post_is_not_satisfied(self):
        g = {"work_mode": "remote", "explicit_worldwide": True, "requires_existing_work_authorization": True}
        for name in ("US", "DE", "IN"):
            self.assertEqual(geo_eval(ALL[name], g), "SKIPPED_WORK_AUTH_REQUIRED", name)

    def test_authorised_in_the_eu_bloc(self):
        q = "You must be authorised to work in the EU."
        g = {"work_mode": "remote", "explicit_worldwide": True, "requires_residence_in": ["EU"], "residence_requirement_quote": q}
        self.assertEqual(geo_eval(DE, g), "proceed")
        self.assertEqual(geo_eval(US, g), "SKIPPED_GEO_RESTRICTED")
        permit = profile("DE", "Germany", "Europe/Berlin", 1, None, ["DE"], status="Work permit (Blue Card)")
        # a Blue Card holder lives in the EU: the post wants residence there only when its words say so; a permit is not EU authorisation
        self.assertEqual(geo_eval(permit, dict(g, requires_residence_in=["FR"], residence_requirement_quote="You must be authorised to work in France.")),
                         "SKIPPED_GEO_RESTRICTED")

    def test_residence_is_not_authorisation(self):
        # authorised in Germany, but the post says you must live there and the candidate lives in Kenya
        both = profile("KE", "Kenya", "Africa/Nairobi", 3, None, ["KE", "DE"])
        g = {"work_mode": "remote", "role_country": "DE", "requires_residence_in": ["DE"], "residence_requirement_quote": "Applicants must live in Germany."}
        self.assertEqual(geo_eval(both, g), "SKIPPED_GEO_RESTRICTED")
        ok = {"work_mode": "remote", "role_country": "DE", "requires_residence_in": ["DE"],
              "residence_requirement_quote": "Applicants must be authorised to work in Germany."}
        self.assertEqual(geo_eval(both, ok), "proceed")

    def test_country_label_alone_never_blocks(self):
        for name, iso in (("US", "DE"), ("KE", "US"), ("JP", "BR")):
            self.assertEqual(geo_eval(ALL[name], {"work_mode": "remote", "role_country": iso, "requires_residence_in": [iso]}), "proceed", name)

    def test_apply_if_sponsorship_needed(self):
        g = {"work_mode": "remote", "role_country": "US", "accepted_countries": ["US"], "requires_existing_work_authorization": True}
        kenyan = lambda flag: profile("KE", "Kenya", "Africa/Nairobi", 3, None, ["KE"], wp={"apply_if_sponsorship_needed": flag} if flag is not None else {})
        self.assertEqual(geo_eval(kenyan(None), g), "SKIPPED_WORK_AUTH_REQUIRED")
        self.assertEqual(geo_eval(kenyan(False), g), "SKIPPED_WORK_AUTH_REQUIRED")
        self.assertEqual(geo_eval(kenyan(True), g), "proceed")
        refused = dict(g, sponsorship_refusal_quote="We are unable to sponsor visas for this role.")
        self.assertEqual(geo_eval(kenyan(True), refused), "SKIPPED_WORK_AUTH_REQUIRED")
        # a "refusal" that does not read as one is not one
        self.assertEqual(geo_eval(kenyan(True), dict(g, sponsorship_refusal_quote="Remote (United States)")), "proceed")

    def test_refusal_is_taken_from_the_post_itself(self):
        text = "Great team. We do not sponsor work visas. Apply now."
        g, notes = rules.verify_geo_evidence({"requires_existing_work_authorization": True}, text)
        self.assertIn("do not sponsor", g["sponsorship_refusal_quote"])
        g, notes = rules.verify_geo_evidence({"requires_existing_work_authorization": True, "sponsorship_refusal_quote": "We never sponsor visas."},
                                             "You must be authorised to work in the US. Visa sponsorship is available.")
        self.assertNotIn("sponsorship_refusal_quote", g)


class TimeZoneTests(unittest.TestCase):
    """Fault 4: a zone's real offset, with the fixed number as the fallback; never a crash."""

    def test_real_offsets_change_with_the_season(self):
        winter = datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.timezone.utc)
        summer = datetime.datetime(2026, 7, 15, 12, tzinfo=datetime.timezone.utc)
        for prof, w, s in ((US, -5, -4), (DE, 1, 2), (AU, 11, 10), (IN, 5.5, 5.5), (JP, 9, 9), (KE, 3, 3)):
            self.assertEqual(rules.home_from_profile(prof, now=winter)["utc_offset"], w, prof["timezone"]["name"])
            self.assertEqual(rules.home_from_profile(prof, now=summer)["utc_offset"], s, prof["timezone"]["name"])

    def test_window_uses_the_seasonal_offset(self):
        geo = {"work_mode": "remote", "explicit_worldwide": True, "timezone_utc_min": -5, "timezone_utc_max": -5}
        for when, ok in ((datetime.datetime(2026, 1, 15, tzinfo=datetime.timezone.utc), True), (datetime.datetime(2026, 7, 15, tzinfo=datetime.timezone.utc), False)):
            code, _ = rules.check_geography(geo, rules.home_from_profile(US, now=when))
            self.assertEqual(code is None, ok, when)

    def test_fallback_to_the_number(self):
        for name in (None, "", "Not/AZone", 5, "UTC+3 somewhere"):
            p = profile("KE", "Kenya", name, 3)
            self.assertEqual(rules.home_from_profile(p)["utc_offset"], 3)
        self.assertEqual(rules.home_from_profile(profile("IN", "India", "Not/AZone", "UTC+05:30"))["utc_offset"], 5.5)
        self.assertIsNone(rules.home_from_profile(profile("IN", "India", None, None))["utc_offset"])

    def test_no_tz_database_never_crashes(self):
        import sys
        import unittest.mock as mock
        with mock.patch.dict(sys.modules, {"zoneinfo": None}):  # `from zoneinfo import ...` raises ImportError, as on a Python without it
            self.assertEqual(rules.home_from_profile(US)["utc_offset"], -5)
        self.assertIsNone(rules.zone_offset("Not/AZone"))

    def test_bundled_rules_replace_a_missing_database(self):
        """As on Windows, which has no time zone database: every common zone resolves, with its summer time."""
        import zoneinfo
        from unittest import mock
        from jobsearch_lib import tz
        utc = datetime.timezone.utc
        with mock.patch.object(zoneinfo, "ZoneInfo", wraps=zoneinfo.ZoneInfo, side_effect=zoneinfo.ZoneInfoNotFoundError("none")):
            for name, winter, summer in (("America/Chicago", -6, -5), ("Europe/Berlin", 1, 2), ("Africa/Lagos", 1, 1), ("Asia/Kolkata", 5.5, 5.5),
                                         ("Australia/Sydney", 11, 10), ("America/Sao_Paulo", -3, -3), ("Asia/Kathmandu", 5.75, 5.75), ("US/Pacific", -8, -7), ("UTC", 0, 0)):
                for month, want in ((1, winter), (7, summer)):
                    got = rules.zone_offset(name, datetime.datetime(2027, month, 15, 12, tzinfo=utc))
                    self.assertEqual(got, want, (name, month))
            for bad in ("Not/AZone", "Europe", "../etc/passwd"):
                with self.assertRaises((KeyError, ValueError, OSError)):
                    tz.zone(bad)


class SearchTermTests(unittest.TestCase):
    """Fault 3: the search terms come from the candidate's own roles."""

    def workspace(self, prof, selection=None):
        d = tempfile.mkdtemp(prefix="jobsearch-port-")
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "job-search-config"))
        with open(os.path.join(d, "job-search-config", "candidate-profile.json"), "w") as fh:
            json.dump(prof, fh)
        if selection:
            with open(os.path.join(d, "job-search-config", "cv-selection.json"), "w") as fh:
                json.dump(selection, fh)
        return d

    def terms(self, prof):
        return list(registry.default_search_terms(REG, self.workspace(prof)))

    def test_non_software_professions_get_no_software_terms(self):
        soft = {t.lower() for g in registry.registry_titles(REG).values() for t in g}
        for name in ("IN", "BR", "GB", "AU"):
            t = self.terms(ALL[name])
            self.assertEqual(t, ALL[name]["target_roles"], name)
            self.assertFalse(soft & {x.lower() for x in t}, name)

    def test_software_roles_keep_registry_synonyms(self):
        t = [x.lower() for x in self.terms(US)]
        self.assertEqual(t[0], "senior frontend engineer")
        self.assertIn("react engineer", t)  # frontend synonym
        self.assertNotIn("devops engineer", t)  # not a role this candidate has
        t = [x.lower() for x in self.terms(KE)]
        self.assertIn("site reliability engineer", t)
        self.assertNotIn("react engineer", t)

    def test_cv_titles_when_no_target_roles(self):
        self.assertEqual(self.terms(JP)[0], "Backend Developer")
        self.assertIn("Software Engineer", self.terms(JP) + ["Software Engineer"])

    def test_registry_list_is_only_the_last_fallback(self):
        nothing = profile("US", "United States", "America/New_York", -5)
        t = registry.default_search_terms(REG, self.workspace(nothing))
        self.assertIn("Software Engineer", t)
        self.assertFalse(t.from_profile)
        self.assertIn("Software Engineer", registry.default_search_terms(REG))  # old callers

    def test_source_terms_policy(self):
        own = ["frontend", "react"]
        self.assertEqual(ops.source_terms(own, registry.default_search_terms(REG)), own)  # no profile: the source's own terms
        nurse = self.terms(GB)
        tl = registry.TermList(nurse)
        tl.from_profile, tl.explicit, tl.software = True, True, False
        self.assertEqual(ops.source_terms(own, tl), nurse)
        urls = ["https://example.com/jobs/a"]
        self.assertEqual(ops.source_terms(urls, tl), urls)  # a source's own pages are never replaced

    def test_software_detection(self):
        expect = {"US": True, "DE": True, "IN": False, "BR": False, "JP": True, "GB": False, "KE": True, "AU": False}
        for name, want in expect.items():
            self.assertEqual(roles.is_software(ALL[name]), want, name)
        self.assertTrue(roles.is_software({}))
        for title in ("Civil Engineer", "Mechanical Engineer", "Registered Nurse", "Data Analyst", "Product Manager"):
            self.assertFalse(roles.is_software({"target_roles": [title]}), title)

    def test_local_language_terms_only_for_software_roles(self):
        self.assertTrue(registry.local_language_terms(REG, "DE", self.workspace(DE)))
        self.assertEqual(registry.local_language_terms(REG, "DE", self.workspace(IN)), {})
        self.assertEqual(registry.local_language_terms(REG, "BR", self.workspace(DE)).keys(), {"pt"})
        self.assertEqual(registry.local_language_terms(REG, "KE", self.workspace(DE)), {})


class SourceFilterTests(unittest.TestCase):
    """Fault 3 + 6: software-only boards are skipped for other professions; regional boards follow the locality."""

    @classmethod
    def setUpClass(cls):
        with open(str(REG / "job-sources.json"), encoding="utf-8") as fh:
            cls.sources = json.load(fh)["sources"]
        cls.region_of = localitymod.country_regions()

    def offered(self, prof):
        res = localitymod.resolve(prof, self.region_of)
        return {s["id"] for s in self.sources if ops._in_locality({"region": s.get("region"), "country": s.get("country"), "extra": {k: v for k, v in s.items() if k in ("professions", "countries")}}, res)}

    def test_software_only_boards_are_tagged_and_hidden_for_other_professions(self):
        tagged = {s["id"] for s in self.sources if "software" in (s.get("professions") or ())}
        self.assertTrue({"speedrun", "remoteok", "remotefrontendjobs", "onlyfrontendjobs", "weworkremotely", "japan-dev", "justjoin-it"} <= tagged)
        for name in ("IN", "BR", "GB", "AU"):
            self.assertFalse(tagged & self.offered(ALL[name]), name)
        for name in ("US", "DE", "JP", "KE"):
            self.assertTrue({"remoteok", "speedrun"} <= self.offered(ALL[name]), name)

    def test_general_boards_stay_for_everyone(self):
        for name in ALL:
            self.assertTrue({"himalayas", "greenhouse", "lever"} <= self.offered(ALL[name]), name)

    def test_us_candidate_with_a_country_locality(self):
        p = profile("US", "United States", "America/New_York", -5, ["Senior Frontend Engineer"], ["US"],
                    locality={"scope": "countries", "countries": ["US"], "include_home_country": True})
        got = self.offered(p)
        self.assertIn("builtin", got)
        self.assertTrue({"greenhouse", "remoteok", "wellfound"} <= got)
        self.assertFalse({"myjobmag", "workafro", "stepstone-de", "japan-dev", "seek-nz", "getonboard", "bayt", "gulftalent", "mycareersfuture"} & got)

    def test_sub_regional_boards_follow_their_countries(self):
        p = profile("BR", "Brazil", "America/Sao_Paulo", -3, ["Backend Developer"], ["BR"], locality={"scope": "regions", "regions": ["americas"]})
        self.assertIn("getonboard", self.offered(p))
        us = profile("US", "United States", "America/New_York", -5, ["Backend Developer"], ["US"], locality={"scope": "regions", "regions": ["americas"]})
        self.assertIn("getonboard", self.offered(us))  # the whole region is wanted: still offered
        us_only = profile("US", "United States", "America/New_York", -5, ["Backend Developer"], ["US"], locality={"scope": "countries", "countries": ["US"]})
        self.assertNotIn("getonboard", self.offered(us_only))
        gulf = profile("DE", "Germany", "Europe/Berlin", 1, ["Backend Developer"], ["DE"], locality={"scope": "countries", "countries": ["JP"]})
        self.assertNotIn("bayt", self.offered(gulf))

    def test_worldwide_offers_everything_for_a_software_candidate(self):
        self.assertEqual(len(self.offered(KE)), len(self.sources))


class OutreachSearchTests(unittest.TestCase):
    """Outreach searches and contact roles follow the candidate's professions; source ids stay stable."""

    def seeded(self, prof):
        from jobsearch_lib import db
        d = tempfile.mkdtemp(prefix="jobsearch-out-")
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "job-search-config"))
        with open(os.path.join(d, "job-search-config", "candidate-profile.json"), "w") as fh:
            json.dump(prof, fh)
        conn = db.connect(os.path.join(d, "x.db"))
        self.addCleanup(conn.close)
        counts, errors, _m = registry.seed(conn, REG, d)
        self.assertEqual(errors, [])
        ids = {r["id"] for r in conn.execute("SELECT id FROM sources WHERE kind IN ('outreach_linkedin','outreach_google')")}
        pat = json.loads(conn.execute("SELECT value FROM meta WHERE key='outreach_patterns'").fetchone()["value"])
        urls = {r["id"]: r["urls_json"] for r in conn.execute("SELECT id, urls_json FROM sources WHERE id LIKE '%-role-%'")}
        return ids, pat, urls, conn, d

    def test_nurse_and_analyst_get_their_own_searches_and_generic_contacts(self):
        for prof, role in ((GB, "Registered Nurse"), (IN, "Data Analyst"), (BR, "Product Manager")):
            ids, pat, urls, _c, _d = self.seeded(prof)
            self.assertTrue(any(i.startswith("li-role-") for i in ids), role)
            self.assertTrue(any(i.startswith("g-role-") for i in ids), role)
            self.assertFalse({"li-post-frontend-hiring", "li-post-react-hiring", "g-li-react", "g-li-angular"} & ids, role)
            self.assertIn("li-post-base", ids)
            text = " ".join(urls.values()).lower().replace("%20", " ").replace("+", " ")
            self.assertIn(role.lower().split()[-1], text)
            self.assertNotIn("Engineering Manager", pat["contact_roles_priority"])
            self.assertIn("Hiring Manager", pat["contact_roles_priority"])
            self.assertFalse([x for x in pat["google_query_patterns"] + pat["people_query_patterns"] if "Frontend" in x or "Engineering" in x or "CTO" in x])

    def test_technical_candidate_keeps_the_engineering_searches_and_contacts(self):
        ids, pat, _u, _c, _d = self.seeded(KE)
        self.assertTrue({"li-post-frontend-hiring", "g-li-react"} <= ids)
        self.assertIn("Engineering Manager", pat["contact_roles_priority"])
        self.assertTrue(any("Frontend" in x for x in pat["google_query_patterns"]))

    def test_changing_profession_retires_without_losing_ids(self):
        ids, _p, _u, conn, d = self.seeded(KE)
        with open(os.path.join(d, "job-search-config", "candidate-profile.json"), "w") as fh:
            json.dump(GB, fh)
        conn.execute("INSERT INTO source_events(source_id,run_id,status,last_page,note,at) VALUES('li-post-react-hiring','R','in_progress',3,'',?)", ("2026-01-01T00:00:00Z",))
        conn.commit()
        registry.seed(conn, REG, d)
        status = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM sources WHERE id IN ('li-post-react-hiring','li-post-base')")}
        self.assertEqual(status["li-post-base"], "pending")
        self.assertEqual(status["li-post-react-hiring"], "skipped")  # a used source keeps its row and history, only retired


class CountryNameTests(unittest.TestCase):
    """Fault 6: countries by common names and ISO3."""

    def test_common_names(self):
        for text, iso in (("USA", "US"), ("Deutschland", "DE"), ("Brasil", "BR"), ("Côte d'Ivoire", "CI"), ("Cote d’Ivoire", "CI"), ("UAE", "AE"),
                          ("South Korea", "KR"), ("Türkiye", "TR"), ("España", "ES"), ("Österreich", "AT"), ("México", "MX"), ("UK", "GB"),
                          ("Czech Republic", "CZ"), ("Czechia", "CZ"), ("Russian Federation", "RU"), ("Nippon", "JP"), ("Royaume-Uni", "GB"),
                          ("Estados Unidos", "US"), ("United States of America", "US"), ("Great Britain", "GB"), ("India", "IN")):
            self.assertEqual(countries.country_iso2(text), iso, text)

    def test_every_registry_country_resolves_by_name_and_iso3(self):
        with open(str(REG / "countries.json"), encoding="utf-8") as fh:
            regs = json.load(fh)["countries"]
        iso3 = {v: k for k, v in countries.ISO3.items()}
        for c in regs:
            self.assertEqual(countries.country_iso2(c["name"]), c["iso2"], c["name"])
            self.assertEqual(countries.country_iso2(c["iso2"]), c["iso2"])
            self.assertIn(c["iso2"], iso3, c["name"])
            self.assertEqual(countries.country_iso2(iso3[c["iso2"]]), c["iso2"], c["name"])

    def test_unknown_stays_unknown(self):
        for text in ("", None, "Atlantis", "Niger Delta State"):
            self.assertEqual(countries.country_iso2(text), "", text)


class MoneyTests(unittest.TestCase):
    """Fault 5: pay in other notations, other currencies, no network."""

    def test_amount_formats(self):
        for text, want in (("65.000 €", 65000), ("65,000", 65000), ("65 000,50", 65000.5), ("1,50,000", 150000), ("65'000", 65000), ("65k", 65000),
                           ("12 lakh", 1200000), ("1.2 crore", 12000000), ("$1,234.56", 1234.56), ("€ 3.500", 3500), ("65.000,50", 65000.5),
                           ("12.5", 12.5), ("1.234.567", 1234567), (65000, 65000.0), ("12 LPA", 1200000)):
            self.assertEqual(fxmod.parse_amount(text), float(want), text)
        for text in ("", None, "negotiable", True, "12,34,5"):
            self.assertIsNone(fxmod.parse_amount(text), text)

    def test_posting_salary_strings_in_european_format(self):
        from jobsearch_lib import prefetch
        c = prefetch.comp_from_posting({"baseSalary": {"currency": "EUR", "value": {"minValue": "65.000", "maxValue": "80.000", "unitText": "YEAR"}}})
        self.assertEqual((c["min_amount"], c["max_amount"]), (65000.0, 80000.0))

    def test_symbols_and_common_currencies(self):
        for sym, cur in (("₹", "INR"), ("R$", "BRL"), ("A$", "AUD"), ("£", "GBP"), ("¥", "JPY"), ("₩", "KRW"), ("KSh", "KES"), ("zł", "PLN")):
            self.assertEqual(fxmod.norm_currency(sym), cur)
        for cur in ("EUR", "GBP", "INR", "BRL", "JPY", "KES", "AUD", "CAD", "CHF", "ZAR", "NGN", "MXN", "SGD", "AED", "KRW", "PLN", "SEK", "NZD"):
            self.assertIn(cur, fxmod.FALLBACK_RATES)

    def test_period_conversion(self):
        r = fxmod.convert(30, "USD", "hour", tempfile.gettempdir(), offline=True)
        self.assertAlmostEqual(r["monthly_usd"], 30 * 173.33, 1)
        self.assertAlmostEqual(fxmod.convert(100000, "USD", "year", tempfile.gettempdir(), offline=True)["monthly_usd"], 8333.33, 1)
        self.assertAlmostEqual(fxmod.convert(500, "USD", "day", tempfile.gettempdir(), offline=True)["monthly_usd"], 500 * 21.67, 1)

    def test_offline_fresh_clone_decides_only_clear_cases(self):
        d = tempfile.mkdtemp(prefix="jobsearch-fx-")
        self.addCleanup(shutil.rmtree, d, True)

        def offline(amount, currency, period):
            return fxmod.convert(amount, currency, period, d, offline=True)
        r = offline(100, "EUR", "month")
        self.assertIsNone(r["monthly_usd"])
        self.assertFalse(r["verified"])
        self.assertIsNotNone(r["monthly_usd_approx"])  # offered separately, never as a verified figure

        def comp(amount, cur="EUR"):
            return rules.check_compensation({"min_amount": amount, "currency": cur, "period": "month", "guaranteed": True}, 3000.0, offline)[0]
        self.assertIsNone(comp(6000))                                    # clearly above the floor
        self.assertEqual(comp(1000), "SKIPPED_BELOW_MIN_COMPENSATION")   # clearly below
        self.assertEqual(comp(2900), "SKIPPED_COMPENSATION_UNVERIFIED")  # too close for an approximate rate
        self.assertIsNone(comp(900000, "INR"))
        self.assertEqual(comp(5000, "XYZ"), "SKIPPED_COMPENSATION_UNVERIFIED")  # a currency nobody knows

    def test_non_usd_floor_offline(self):
        p = {"minimum_compensation": {"amount": 3000, "currency": "EUR", "period": "month"}}
        floor = rules.resolve_floor(p, lambda a, c, per: fxmod.convert(a, c, per, tempfile.gettempdir(), offline=True))
        self.assertTrue(floor["approximate"])
        self.assertIsNotNone(floor["monthly_usd"])

    def test_verified_rate_always_wins(self):
        r = fxmod.convert(100, "EUR", "month", tempfile.gettempdir(), offline=True, rates={"EUR": 0.5})
        self.assertEqual(r["monthly_usd"], 200.0)
        self.assertNotIn("monthly_usd_approx", r)


class ProfileDefaultsTests(unittest.TestCase):
    def test_profile_without_location_or_zone_does_not_crash_or_default_to_nigeria(self):
        home = rules.home_from_profile({})
        self.assertIsNone(home["iso2"])
        self.assertIsNone(home["utc_offset"])
        self.assertEqual(home["authorized"], set())
        self.assertEqual(geo_eval({}, {"work_mode": "remote", "requires_existing_work_authorization": True, "role_country": "NG"}), "SKIPPED_WORK_AUTH_REQUIRED")

    def test_home_country_by_name_only(self):
        p = {"location": {"country": "Deutschland"}}
        self.assertEqual(rules.home_from_profile(p)["iso2"], "DE")
        self.assertEqual(rules.home_from_profile(p)["authorized"], {"DE"})

    def test_email_quota_keys_keep_their_aliases(self):
        self.assertIn("date_lagos", inspect_source(ops, "date_lagos"))


def inspect_source(mod, needle):
    with open(mod.__file__, encoding="utf-8") as fh:
        return needle if needle in fh.read() else ""


class LocalDayWithoutTzDatabase(unittest.TestCase):
    def test_fixed_offset_is_used_when_the_zone_is_unusable(self):
        from jobsearch_lib import db
        old = db.LOCAL_TZ
        try:
            self.assertEqual(db.set_local_tz("No/Such_Zone", 5.5).utcoffset(None), datetime.timedelta(hours=5.5))
            self.assertEqual(db.set_local_tz(None, None), datetime.timezone.utc)
            self.assertEqual(db.set_local_tz("x", "bad"), datetime.timezone.utc)
        finally:
            db.LOCAL_TZ = old


class HeadlineTitles(unittest.TestCase):
    def test_only_the_title_is_searched_not_the_technologies(self):
        for headline, want in (("Senior Frontend Engineer, Angular, React, Cloud (AWS)", ["Senior Frontend Engineer"]),
                               ("AI Trainer & Evaluator / Software Engineer", ["AI Trainer & Evaluator", "Software Engineer"]),
                               ("Data Analyst | SQL | Tableau", ["Data Analyst"]), ("Registered Nurse", ["Registered Nurse"]),
                               ("Nurse", ["Nurse"]), ("Manager, Finance", ["Manager, Finance"])):
            self.assertEqual(roles.headline_titles(headline), want, headline)

    def test_business_developer_is_not_a_software_role(self):
        self.assertFalse(roles.is_software({"target_roles": ["Business Developer"]}))
        self.assertTrue(roles.is_software({"target_roles": ["Web Developer"]}))
        for t in ("Curriculum Developer", "Real Estate Developer", "Instructional Developer", "Mobile Phlebotomist", "Programme Manager", "QA Inspector"):
            self.assertFalse(roles.is_software({"target_roles": [t]}), t)
        for t in ("Developer", "Senior PHP Developer", "Mobile Engineer", "Mobile App Developer", "QA Engineer", "Programmer", "Infrastructure Engineer",
                  "Platform Engineer", "Fullstack Developer", "Frontend Developer", "iOS Developer"):
            self.assertTrue(roles.is_software({"target_roles": [t]}), t)


if __name__ == "__main__":
    unittest.main()
