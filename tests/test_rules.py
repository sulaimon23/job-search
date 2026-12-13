import copy
import json
import os
import shutil
import unittest

from tests.helpers import REPO, BaseCase
from jobsearch_lib import fx as fxmod
from jobsearch_lib.rules import check_compensation, resolve_floor

BASE = {
    "urls": ["https://careers.example.com/jobs/123", "https://careers.example.com/jobs/123/apply"],
    "access": {},
    "geo": {"work_mode": "remote", "accepted_countries": ["NG"]},
    "compensation": {"min_amount": 5000, "max_amount": 7000, "currency": "USD", "period": "month", "guaranteed": True},
    "form": {"fields": [
        {"label": "Full name", "required": True, "kind": "text"},
        {"label": "Email", "required": True, "kind": "text"},
        {"label": "Resume/CV", "required": True, "kind": "file"},
    ]},
    "technical_fit": {"score": 0.8},
}


class RuleTests(BaseCase):
    def ev(self, **over):
        p = copy.deepcopy(BASE)
        for k, v in over.items():
            if v is None:
                p.pop(k, None)
            else:
                p[k] = v
        return self.run_cli("rules", "evaluate", json=p)

    def assertSkip(self, r, code):
        self.assertEqual(r["decision"], "skip", r)
        self.assertEqual(r["code"], code, r)

    def test_baseline_proceeds(self):
        r = self.ev()
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(r["answers"]["Resume/CV"], "<CV>")
        self.assertEqual(r["answers"]["Email"], "jane@example.com")
        self.assertEqual(set(r["checks"]), {"platform", "access", "geography", "compensation", "technical", "form"})

    def test_workday(self):
        self.assertSkip(self.ev(urls=["https://acme.wd5.myworkdayjobs.com/en-US/External/job/1"]), "SKIPPED_EXCLUDED_PLATFORM")
        self.assertSkip(self.ev(urls=["https://acme.myworkdaysite.com/recruiting/x"]), "SKIPPED_EXCLUDED_PLATFORM")

    def test_proxify(self):
        self.assertSkip(self.ev(urls=["https://proxify.io/jobs/1"]), "SKIPPED_EXCLUDED_PLATFORM")

    def test_proxyfy(self):
        self.assertSkip(self.ev(urls=["https://app.proxyfy.com/jobs/1"]), "SKIPPED_EXCLUDED_PLATFORM")

    def test_micro1(self):
        self.assertSkip(self.ev(urls=["https://micro1.ai/jobs/ai-engineer"]), "SKIPPED_EXCLUDED_PLATFORM")

    def test_mercor_including_redirect_chain(self):
        self.assertSkip(self.ev(urls=["https://work.mercor.com/jobs/1"]), "SKIPPED_EXCLUDED_PLATFORM")
        r = self.ev(urls=["https://jobs.example.com/listing/9", "https://tracker.example.net/r?u=https%3A%2F%2Fwork.mercor.com%2Fjobs%2F1&utm=x"])
        self.assertSkip(r, "SKIPPED_EXCLUDED_PLATFORM")
        self.assertEqual(r["checks"]["platform"]["matches"][0]["via"], "embedded")

    def test_lemon_io(self):
        # regression: audit found Lemon.io listings were not in the registry, so the agent self-labelled
        # them with inconsistent skip codes instead of the deterministic platform check catching them
        self.assertSkip(self.ev(urls=["https://lemon.io/jobs/senior-backend-developer"]), "SKIPPED_EXCLUDED_PLATFORM")

    def test_path_text_is_not_a_platform_match(self):
        r = self.ev(urls=["https://example.com/jobs/workday-engineer-proxify-mercor"])
        self.assertEqual(r["decision"], "proceed", r)

    def test_login_required_without_session(self):
        self.assertSkip(self.ev(access={"login_required": True}), "SKIPPED_LOGIN_REQUIRED")

    def test_login_required_with_session_proceeds(self):
        self.assertEqual(self.ev(access={"login_required": True, "already_logged_in": True})["decision"], "proceed")

    def test_account_creation(self):
        self.assertSkip(self.ev(access={"account_creation_required": True}), "SKIPPED_ACCOUNT_CREATION_REQUIRED")

    def test_captcha(self):
        self.assertSkip(self.ev(access={"captcha": True}), "SKIPPED_CAPTCHA_OR_VERIFICATION")

    def test_mfa(self):
        self.assertSkip(self.ev(access={"mfa": True}), "SKIPPED_CAPTCHA_OR_VERIFICATION")

    def test_inaccessible_and_closed(self):
        self.assertSkip(self.ev(access={"inaccessible": True}), "SKIPPED_SITE_INACCESSIBLE")
        self.assertSkip(self.ev(access={"closed": True}), "SKIPPED_VACANCY_CLOSED")

    def test_unknown_mandatory_field(self):
        f = {"fields": [{"label": "How many years of experience do you have with Kubernetes?", "required": True, "kind": "text"}]}
        self.assertSkip(self.ev(form=f), "SKIPPED_UNKNOWN_MANDATORY_FIELD")

    def test_total_years_is_known(self):
        f = {"fields": [{"label": "Total years of professional software experience", "required": True, "kind": "text"}]}
        r = self.ev(form=f)
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(list(r["answers"].values()), ["7"])

    def test_unknown_mandatory_legal_declaration(self):
        f = {"fields": [{"label": "Are you legally authorized to work in the country of this role?", "required": True, "kind": "radio", "options": ["Yes", "No"]}]}
        self.assertSkip(self.ev(form=f), "SKIPPED_UNKNOWN_LEGAL_DECLARATION")  # no role country known: not location-bound, parked
        f = {"fields": [{"label": "Sign below to proceed", "required": True, "kind": "declaration"}]}
        self.assertSkip(self.ev(form=f), "SKIPPED_UNKNOWN_LEGAL_DECLARATION")

    def test_application_tying_the_job_to_a_place_is_a_skip(self):
        # The user's rule: only the application itself asking about visa/work authorization elsewhere, or office/on-site/
        # relocation, blocks a job; never parked for the user.
        def one(label, **kw):
            return self.ev(form={"fields": [dict({"label": label, "required": True, "kind": "radio", "options": ["Yes", "No"]}, **kw)]})
        for label in ("Are you authorized to work in the United States?", "Will you now or in the future require visa sponsorship to work in the US?",
                      "What is your visa status in the UAE?"):
            self.assertSkip(one(label), "SKIPPED_WORK_AUTH_REQUIRED")
        # no country named: blocks only when the role itself is in a foreign country
        generic = {"label": "Will you now or in the future require visa sponsorship?", "required": True, "kind": "radio", "options": ["Yes", "No"]}
        self.assertSkip(self.ev(form={"fields": [generic], "country": "US"}), "SKIPPED_WORK_AUTH_REQUIRED")
        for country in (None, "Remote", "Worldwide"):
            f = {"fields": [generic]}
            if country:
                f["country"] = country
            self.assertFalse(self.ev(form=f)["checks"]["form"]["location_bound"], country)
        for label in ("Are you willing to come to the office 3 days a week?", "Are you able to work on-site in Cairo?",
                      "Are you willing to relocate?", "Are you open to working in a hybrid model?", "Can you commute to our office in Dubai?"):
            self.assertSkip(one(label), "SKIPPED_GEO_RESTRICTED")
        # an office/hybrid question for a role in the candidate's own country binds nothing
        for label in ("Are you open to a hybrid role?", "Are you willing to come to the office 3 days a week?"):
            f = {"fields": [{"label": label, "required": True, "kind": "radio", "options": ["Yes", "No"]}], "country": "NG"}
            self.assertFalse(self.ev(form=f)["checks"]["form"]["location_bound"], label)
        # questions about the candidate's own country or about remote work do not block
        for label in ("Are you legally authorized to work in your country of residence?", "Will you require sponsorship to work in your current location?",
                      "Are you open to working remotely?", "Are you authorized to work in Nigeria?"):
            r = one(label)
            self.assertNotIn(r["code"], ("SKIPPED_WORK_AUTH_REQUIRED", "SKIPPED_GEO_RESTRICTED"), (label, r))
            self.assertFalse(r["checks"]["form"]["location_bound"], label)

    def test_consent_declaration_is_auto_accepted(self):
        # certifications of truthfulness and privacy/terms acknowledgements are auto-answered, not skipped
        f = {"fields": [{"label": "I certify the above is true", "required": True, "kind": "declaration"}]}
        r = self.ev(form=f)
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(list(r["answers"].values()), ["Yes"])

    def test_optional_unknown_left_blank(self):
        f = {"fields": [{"label": "Current salary", "required": False, "kind": "text"}, {"label": "Full name", "required": True}]}
        r = self.ev(form=f)
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(r["blank_optional"], ["Current salary"])
        self.assertNotIn("Current salary", r["answers"])

    def test_eeo_required_with_decline_option_answered(self):
        f = {"fields": [{"label": "Gender", "required": True, "kind": "select", "options": ["Male", "Female", "I don't wish to answer"]}]}
        r = self.ev(form=f)
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(r["answers"]["Gender"], "I don't wish to answer")
        f = {"fields": [{"label": "Veteran status", "required": True, "kind": "select", "options": ["Yes", "No"]}]}
        self.assertSkip(self.ev(form=f), "SKIPPED_UNKNOWN_MANDATORY_FIELD")

    def test_cover_letter_required_unknown_optional_blank(self):
        self.assertSkip(self.ev(form={"fields": [{"label": "Cover letter", "required": True, "kind": "file"}]}), "SKIPPED_UNKNOWN_MANDATORY_FIELD")
        self.assertEqual(self.ev(form={"fields": [{"label": "Cover letter", "required": False, "kind": "file"}]})["decision"], "proceed")

    def test_country_specific_work_authorisation(self):
        # authorisation in DE is not authorisation in NG (the candidate's own country, the only one in facts.work_authorization)
        g = {"work_mode": "remote", "accepted_countries": ["DE"], "role_country": "DE", "requires_existing_work_authorization": True}
        self.assertSkip(self.ev(geo=g), "SKIPPED_WORK_AUTH_REQUIRED")

    def test_us_residents_only_remote(self):
        g = {"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["US"]}
        self.assertSkip(self.ev(geo=g), "SKIPPED_GEO_RESTRICTED")
        g["relocation_support"] = True
        self.assertSkip(self.ev(geo=g), "SKIPPED_GEO_RESTRICTED")  # remote role: relocation does not help

    def test_hybrid_with_relocation_support_proceeds(self):
        g = {"work_mode": "hybrid", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["DE"], "relocation_support": True}
        self.assertEqual(self.ev(geo=g)["decision"], "proceed")

    def test_onsite_role_in_candidate_home_country_proceeds(self):
        # An onsite/hybrid role located in the candidate's own country needs no accepted_countries,
        # worldwide flag or relocation support to clear geography: the candidate already lives there.
        g = {"work_mode": "onsite", "role_country": "NG"}
        self.assertEqual(self.ev(geo=g)["decision"], "proceed")
        g = {"work_mode": "hybrid", "country": "NG"}
        self.assertEqual(self.ev(geo=g)["decision"], "proceed")

    def test_onsite_role_in_other_country_still_needs_explicit_coverage(self):
        g = {"work_mode": "onsite", "role_country": "DE"}
        self.assertSkip(self.ev(geo=g), "SKIPPED_GEO_UNVERIFIED")

    def test_plain_remote_geo_unverified(self):
        self.assertSkip(self.ev(geo={"work_mode": "remote"}), "SKIPPED_GEO_UNVERIFIED")
        self.assertSkip(self.ev(geo=None), "SKIPPED_GEO_UNVERIFIED")

    def test_explicit_worldwide_proceeds(self):
        self.assertEqual(self.ev(geo={"work_mode": "remote", "explicit_worldwide": True})["decision"], "proceed")
        self.assertEqual(self.ev(geo={"work_mode": "remote", "accepted_regions": ["africa"]})["decision"], "proceed")

    def test_emea_requires_explicit_nigeria(self):
        self.assertSkip(self.ev(geo={"work_mode": "remote", "accepted_regions": ["emea"]}), "SKIPPED_GEO_UNVERIFIED")
        r = self.ev(geo={"work_mode": "remote", "accepted_regions": ["emea"], "region_includes_nigeria_explicitly": True})
        self.assertEqual(r["decision"], "proceed", r)

    def test_nigeria_excluded(self):
        self.assertSkip(self.ev(geo={"explicit_worldwide": True, "excluded_countries": ["NG"]}), "SKIPPED_GEO_RESTRICTED")

    def test_timezone_window_excluding_utc_plus_1(self):
        g = {"work_mode": "remote", "explicit_worldwide": True, "timezone_utc_min": -8, "timezone_utc_max": -5}
        self.assertSkip(self.ev(geo=g), "SKIPPED_GEO_RESTRICTED")
        g.update({"timezone_utc_min": -1, "timezone_utc_max": 3})
        self.assertEqual(self.ev(geo=g)["decision"], "proceed")

    def test_below_minimum_usd(self):
        c = {"min_amount": 2900, "currency": "USD", "period": "month", "guaranteed": True}
        self.assertSkip(self.ev(compensation=c), "SKIPPED_BELOW_MIN_COMPENSATION")
        c["min_amount"] = 3000
        self.assertEqual(self.ev(compensation=c)["decision"], "proceed")

    def test_below_minimum_converted_currency(self):
        # injected rate: 1 USD = 0.9 EUR  ->  2600 EUR = 2888.89 USD < 3000
        c = {"min_amount": 2600, "currency": "EUR", "period": "month", "guaranteed": True}
        r = self.ev(compensation=c)
        self.assertSkip(r, "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertAlmostEqual(r["checks"]["compensation"]["info"]["monthly_usd"], 2888.89, places=2)
        c["min_amount"] = 2800  # 3111.11 USD
        self.assertEqual(self.ev(compensation=c)["decision"], "proceed")

    def test_unverifiable_fx_is_unverified(self):
        c = {"min_amount": 900000, "currency": "XYZ", "period": "month", "guaranteed": True}
        self.assertSkip(self.ev(compensation=c), "SKIPPED_COMPENSATION_UNVERIFIED")

    def test_unknown_compensation(self):
        self.assertSkip(self.ev(compensation=None), "SKIPPED_COMPENSATION_UNVERIFIED")
        self.assertSkip(self.ev(compensation={"currency": "USD", "period": "month"}), "SKIPPED_COMPENSATION_UNVERIFIED")
        self.assertSkip(self.ev(compensation={"min_amount": 5000, "period": "month"}), "SKIPPED_COMPENSATION_UNVERIFIED")

    def test_equity_only(self):
        c = {"min_amount": 10000, "currency": "USD", "period": "month", "guaranteed": False}
        self.assertSkip(self.ev(compensation=c), "SKIPPED_COMPENSATION_UNVERIFIED")

    def test_up_to_only(self):
        c = {"max_amount": 9000, "currency": "USD", "period": "month", "guaranteed": True}
        self.assertSkip(self.ev(compensation=c), "SKIPPED_COMPENSATION_UNVERIFIED")

    def test_hourly_conversion(self):
        self.assertEqual(self.ev(compensation={"min_amount": 25, "currency": "USD", "period": "hour", "guaranteed": True})["decision"], "proceed")  # 4333.25
        self.assertSkip(self.ev(compensation={"min_amount": 15, "currency": "USD", "period": "hour", "guaranteed": True}), "SKIPPED_BELOW_MIN_COMPENSATION")  # 2599.95
        self.assertSkip(self.ev(compensation={"min_amount": 30000, "currency": "USD", "period": "year", "guaranteed": True}), "SKIPPED_BELOW_MIN_COMPENSATION")  # 2500

    def test_below_minimum_acceptance_requirement(self):
        c = {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": True, "requires_accepting_amount": 2000}
        self.assertSkip(self.ev(compensation=c), "SKIPPED_BELOW_MIN_COMPENSATION")

    def test_technical_mismatch_and_first_failure_wins(self):
        self.assertSkip(self.ev(technical_fit={"score": 0.3}), "SKIPPED_TECHNICAL_MISMATCH")
        r = self.ev(urls=["https://proxify.io/x"], access={"captcha": True})
        self.assertEqual(r["code"], "SKIPPED_EXCLUDED_PLATFORM")
        self.assertEqual(r["checks"]["access"]["code"], "SKIPPED_CAPTCHA_OR_VERIFICATION")  # all checks still reported

    def test_rules_platform_command(self):
        r = self.run_cli("rules", "platform", "--url", "https://a.example/x", "--url", "https://b.example/r?next=https://mercor.io/job")
        self.assertTrue(r["excluded"])
        self.assertFalse(self.run_cli("rules", "platform", "--url", "https://a.example/x")["excluded"])

    def test_mode_forbidden_for_rules_evaluate_in_emails_mode(self):
        r = self.run_cli("rules", "evaluate", "--mode", "emails", json=BASE)
        self.assertEqual(r["code"], "SKIPPED_MODE_FORBIDDEN")


class ProfileKnowledgeTests(BaseCase):
    def label(self, text, **kw):
        f = dict({"label": text, "required": True, "kind": "text"}, **kw)
        return self.run_cli("rules", "evaluate", json={"form": {"fields": [f]}})

    def test_known_and_unknown_labels(self):
        known = {"First name": "Jane", "Last name": "Doe", "Phone": "+44 7700 900123", "Phone country code": "+44",
                 "City": "Lagos", "Country": "Nigeria", "Where are you based?": "Lagos, Nigeria", "LinkedIn Profile": "https://www.linkedin.com/in/jane-doe-example/",
                 "GitHub": "https://github.com/janedoe-example", "Portfolio / Website": "https://janedoe.example.com/", "Are you willing to relocate?": "Yes",
                 "Are you open to working remotely?": "Yes", "Highest level of education": "BSc Computer Science, Example University",
                 "How did you hear about us?": "<SOURCE>", "Do you currently reside in Nigeria?": "Yes", "Do you currently reside in Germany?": "No", "Time zone": "Africa/Lagos (UTC+1, WAT)"}
        for label, value in known.items():
            r = self.label(label)
            self.assertEqual(list(r["answers"].values()), [value], (label, r["answers"], r["unknown_fields"]))
        # Nationality, notice period, start date and expected salary are answered from the fixture's facts (see test_form_mapping)
        unknown = ["Are you a citizen of the United States?", "Passport number", "Do you require visa sponsorship?",
                   "Security clearance level", "Have you ever been convicted of a crime?", "Please provide two references",
                   "Current salary", "Degree classification", "What was your GPA?", "Graduation year",
                   "Year of graduation", "Graduation year (Associate degree)", "Master's graduation year", "Example University graduation date", "Did you graduate from Example University?",
                   "Date of birth", "Ethnicity", "Disability status", "Years of experience with Terraform",
                   "List your certifications"]
        for label in unknown:
            r = self.label(label)
            self.assertTrue(r["unknown_fields"], (label, r["answers"]))

    def test_graduation_year_only_for_bachelor_labels(self):
        for label in ["Example University graduation year", "Bachelor's degree graduation year", "BSc year of graduation",
                      "Graduation year (Example University)", "Highest degree graduation year", "Year of graduation (Bachelor's degree)"]:
            r = self.label(label)
            self.assertEqual(list(r["answers"].values()), ["2018"], (label, r["answers"], r["unknown_fields"]))
        for label in ["Graduation year", "Year of graduation", "Graduation year (Diploma)", "Graduation year - Example University or associate diploma"]:
            r = self.label(label)
            self.assertEqual(r["answers"], {}, label)
            self.assertTrue(r["unknown_fields"], label)

    def test_real_config_cv_selection(self):
        sel = lambda t, d, s: self.run_cli("cv", "select", json={"title": t, "description": d, "required_skills": s})["cv_key"]
        self.assertEqual(sel("DevOps Engineer", "AWS ECS Fargate, Lambda, S3, IAM, VPC, Docker, CI/CD with semantic-release", ["AWS", "Docker"]), "devops")
        self.assertEqual(sel("Cloud Engineer (AWS)", "Serverless and containerised workloads on AWS and Azure", []), "devops")
        self.assertEqual(sel("Angular Developer", "Angular, RxJS, TypeScript, Signals, Tailwind", ["Angular"]), "generalist")
        self.assertEqual(sel("React Engineer", "React, Next.js, TypeScript, Tailwind, Docker, CI/CD", ["React"]), "generalist")
        self.assertEqual(sel("AI Trainer", "Evaluate LLM outputs, AI training", []), "ai")

def edit_profile(env, fn):
    import json
    import os
    path = os.path.join(env.ws, "job-search-config", "candidate-profile.json")
    with open(path) as fh:
        prof = json.load(fh)
    fn(prof)
    with open(path, "w") as fh:
        json.dump(prof, fh)


class SalaryFloorTests(BaseCase):
    """Review item 1: the profile floor is converted with the same FX as the role pay."""
    def ev(self, floor, comp, **kw):
        edit_profile(self.env, lambda p: p.__setitem__("minimum_compensation", floor) if floor is not None else p.pop("minimum_compensation", None))
        return self.run_cli("rules", "evaluate", json={"checks": ["compensation"], "compensation": dict(comp, guaranteed=True)}, **kw)

    def test_yearly_usd_floor_vs_yearly_usd_role(self):
        floor = {"amount": 60000, "currency": "USD", "period": "year"}
        r = self.ev(floor, {"min_amount": 60000, "currency": "USD", "period": "year"})
        self.assertEqual(r["decision"], "proceed", r)
        self.assertIn("5000.00 USD/month", r["reasons"][0] + " ".join(r["checks"]["compensation"]["reasons"]))
        r = self.ev(floor, {"min_amount": 59000, "currency": "USD", "period": "year"})
        self.assertEqual(r["code"], "SKIPPED_BELOW_MIN_COMPENSATION", r)
        self.assertIn("5000.00 USD/month", r["reasons"][0])
        self.assertIn("60000 USD/year", r["reasons"][0])

    def test_eur_floor_uses_injected_rate(self):
        floor = {"amount": 3000, "currency": "EUR", "period": "month"}  # 1 USD = 0.9 EUR -> 3333.33 USD
        self.assertEqual(self.ev(floor, {"min_amount": 3200, "currency": "USD", "period": "month"})["code"], "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertEqual(self.ev(floor, {"min_amount": 3400, "currency": "USD", "period": "month"})["decision"], "proceed")
        r = self.ev(floor, {"min_amount": 3000, "currency": "EUR", "period": "month"})
        self.assertEqual(r["decision"], "proceed", r)  # same currency on both sides never trips the floor

    def test_hourly_floor(self):
        floor = {"amount": 20, "currency": "USD", "period": "hour"}  # 20 * 173.33 = 3466.60 USD/month
        self.assertEqual(self.ev(floor, {"min_amount": 3400, "currency": "USD", "period": "month"})["code"], "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertEqual(self.ev(floor, {"min_amount": 3500, "currency": "USD", "period": "month"})["decision"], "proceed")

    def test_default_floor_when_block_absent(self):
        self.assertEqual(self.ev(None, {"min_amount": 2900, "currency": "USD", "period": "month"})["code"], "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertEqual(self.ev(None, {"min_amount": 3000, "currency": "USD", "period": "month"})["decision"], "proceed")

    def test_unconvertible_floor_is_unverified_not_a_crash(self):
        r = self.ev({"amount": 100, "currency": "XYZ", "period": "month"}, {"min_amount": 99999, "currency": "USD", "period": "month"})
        self.assertEqual(r["code"], "SKIPPED_COMPENSATION_UNVERIFIED", r)
        self.assertIn("salary floor", r["reasons"][0])

    def test_usd_month_floor_needs_no_fx(self):
        r = self.ev({"amount": 3000, "currency": "USD", "period": "month"}, {"min_amount": 3000, "currency": "USD", "period": "month"}, rates=False)
        self.assertEqual(r["decision"], "proceed", r)

    def test_malformed_floor_is_a_usage_error(self):
        for bad in ({"amount": None, "currency": "USD", "period": "month"}, {"amount": "lots", "currency": "USD", "period": "month"}, "3000",
                    {"amount": 3000, "currency": "USD", "period": "fortnight"}, {"amount": -5, "currency": "USD", "period": "month"}):
            r = self.ev(bad, {"min_amount": 5000, "currency": "USD", "period": "month"}, expect=2)
            self.assertTrue(r["usage"], bad)
            self.assertIn("minimum_compensation", r["error"])


class RegionAliasTests(BaseCase):
    """Review item 2: sub-region names only match a candidate who lives in that sub-region."""
    def setUp(self):
        super().setUp()
        # sub-regions come from the active --registry-dir: use the full repo country registry here
        shutil.copy(os.path.join(REPO, "registry", "countries.json"), os.path.join(self.env.reg, "countries.json"))

    def geo(self, iso2, country, region, regions=None, **extra):
        edit_profile(self.env, lambda p: p["location"].update(country=country, country_iso2=iso2, region=region))
        g = {"work_mode": "remote"}
        if regions is not None:
            g["accepted_regions"] = regions
        g.update(extra)
        return self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": g})["decision"]

    def test_brazil_is_not_north_america(self):
        self.assertEqual(self.geo("BR", "Brazil", "americas", ["North America"]), "skip")
        self.assertEqual(self.geo("BR", "Brazil", "americas", ["South America"]), "proceed")
        self.assertEqual(self.geo("BR", "Brazil", "americas", ["LATAM"]), "proceed")
        self.assertEqual(self.geo("BR", "Brazil", "americas", ["Americas"]), "proceed")
        self.assertEqual(self.geo("US", "United States", "americas", ["North America"]), "proceed")

    def test_excluded_north_america_does_not_restrict_brazil(self):
        self.assertEqual(self.geo("BR", "Brazil", "americas", None, explicit_worldwide=True, excluded_countries=["North America"]), "proceed")
        self.assertEqual(self.geo("US", "United States", "americas", None, explicit_worldwide=True, excluded_countries=["North America"]), "skip")

    def test_poland_is_not_western_europe_and_japan_not_south_asia(self):
        self.assertEqual(self.geo("PL", "Poland", "europe", ["Western Europe"]), "skip")
        self.assertEqual(self.geo("PL", "Poland", "europe", ["Eastern Europe"]), "proceed")
        self.assertEqual(self.geo("PL", "Poland", "europe", ["EU"]), "proceed")
        self.assertEqual(self.geo("DE", "Germany", "europe", ["Western Europe"]), "proceed")
        self.assertEqual(self.geo("JP", "Japan", "asia", ["South Asia"]), "skip")
        self.assertEqual(self.geo("JP", "Japan", "asia", ["East Asia"]), "proceed")
        self.assertEqual(self.geo("IN", "India", "asia", ["South Asia"]), "proceed")

    def test_africa_sub_regions(self):
        self.assertEqual(self.geo("NG", "Nigeria", "africa", ["West Africa"]), "proceed")
        self.assertEqual(self.geo("NG", "Nigeria", "africa", ["Sub-Saharan Africa"]), "proceed")
        self.assertEqual(self.geo("NG", "Nigeria", "africa", ["North Africa"]), "skip")
        self.assertEqual(self.geo("EG", "Egypt", "africa", ["Sub-Saharan Africa"]), "skip")
        self.assertEqual(self.geo("KE", "Kenya", "africa", ["Africa"]), "proceed")


class WorkModeNormalisationTests(BaseCase):
    """Review item 7."""
    def test_spelling_variants(self):
        for mode in ("on-site", "On Site", "ONSITE", "in-office", "in office", "on_site"):
            r = self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": {"work_mode": mode, "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["DE"], "relocation_support": True}})
            self.assertEqual(r["decision"], "proceed", mode)
        for mode in ("Hybrid ", "HYBRID"):
            r = self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": {"work_mode": mode, "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["DE"], "relocation_support": True}})
            self.assertEqual(r["decision"], "proceed", mode)
        r = self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": {"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["DE"], "relocation_support": True}})
        self.assertEqual(r["code"], "SKIPPED_GEO_RESTRICTED")

    def test_locality_applies_to_variant_spellings(self):
        edit_profile(self.env, lambda p: p.__setitem__("locality", {"scope": "countries", "countries": ["DE"], "include_home_country": False}))
        r = self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": {"work_mode": "On-site", "role_country": "FR", "relocation_support": True}})
        self.assertEqual(r["code"], "SKIPPED_LOCALITY_OUT_OF_SCOPE", r)



class FloorBasisAndHourlyTests(BaseCase):
    """Review round 3, items 4/5."""
    def ev(self, floor, comp, **kw):
        edit_profile(self.env, lambda p: p.__setitem__("minimum_compensation", floor))
        return self.run_cli("rules", "evaluate", json={"checks": ["compensation"], "compensation": dict(comp, guaranteed=True)}, **kw)

    def test_only_gross_basis_is_accepted(self):
        role = {"min_amount": 5000, "currency": "USD", "period": "month"}
        for basis in ("net", "Net", "after tax", 1):
            r = self.ev({"amount": 3000, "currency": "USD", "period": "month", "basis": basis}, role, expect=2)
            self.assertIn("gross", r["error"], basis)
        for floor in ({"amount": 3000, "currency": "USD", "period": "month", "basis": "gross"}, {"amount": 3000, "currency": "USD", "period": "month"}):
            self.assertEqual(self.ev(floor, role)["decision"], "proceed", floor)

    def test_hourly_floor_against_hourly_role_compares_hourly_rates(self):
        floor = {"amount": 50, "currency": "USD", "period": "hour"}
        r = self.ev(floor, {"min_amount": 45, "currency": "USD", "period": "hour", "hours_per_week": 60})
        self.assertEqual(r["code"], "SKIPPED_BELOW_MIN_COMPENSATION", r)
        self.assertIn("45.00 USD/hour", r["reasons"][0])
        r = self.ev(floor, {"min_amount": 60, "currency": "USD", "period": "hour", "hours_per_week": 20})
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(r["checks"]["compensation"]["info"]["compared"], "hourly")
        # currency is still converted (fixture rate EUR=0.9 per USD: 50 EUR/h is about 55.6 USD/h)
        self.assertEqual(self.ev(floor, {"min_amount": 50, "currency": "EUR", "period": "hour"})["decision"], "proceed")
        # an hourly floor against a monthly role keeps the monthly comparison
        self.assertEqual(self.ev(floor, {"min_amount": 8000, "currency": "USD", "period": "month"})["code"], "SKIPPED_BELOW_MIN_COMPENSATION")


class GeographyBlocTests(BaseCase):
    """Review round 3, items 8/9: EU/EEA/APAC membership, broad exclusion blocs, home region from the registry, --registry-dir."""
    def setUp(self):
        super().setUp()
        shutil.copy(os.path.join(REPO, "registry", "countries.json"), os.path.join(self.env.reg, "countries.json"))

    def geo(self, iso2, region, **g):
        edit_profile(self.env, lambda p: p["location"].update(country=iso2, country_iso2=iso2, region=region))
        return self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": dict({"work_mode": "remote"}, **g)})

    def test_eu_and_eea_mean_member_states_only(self):
        self.assertEqual(self.geo("DE", "europe", accepted_regions=["EU"])["decision"], "proceed")
        self.assertEqual(self.geo("NO", "europe", accepted_regions=["EEA"])["decision"], "proceed")
        for iso in ("GB", "TR", "CH", "RU"):
            self.assertEqual(self.geo(iso, "europe", accepted_regions=["EU"])["code"], "SKIPPED_GEO_UNVERIFIED", iso)
        self.assertEqual(self.geo("NO", "europe", accepted_regions=["EU"])["code"], "SKIPPED_GEO_UNVERIFIED")
        self.assertEqual(self.geo("GB", "europe", accepted_regions=["Europe"])["decision"], "proceed")

    def test_apac_excludes_western_and_central_asia(self):
        for iso in ("AE", "KZ", "IL"):
            self.assertEqual(self.geo(iso, "asia", accepted_regions=["APAC"])["code"], "SKIPPED_GEO_UNVERIFIED", iso)
        for iso, reg in (("JP", "asia"), ("IN", "asia"), ("AU", "oceania"), ("SG", "asia")):
            self.assertEqual(self.geo(iso, reg, accepted_regions=["APAC"])["decision"], "proceed", iso)
        # an APAC exclusion is read broadly
        self.assertEqual(self.geo("AE", "asia", explicit_worldwide=True, excluded_countries=["APAC"])["code"], "SKIPPED_GEO_RESTRICTED")

    def test_exclusion_blocs_and_unresolvable_terms(self):
        self.assertEqual(self.geo("NG", "africa", explicit_worldwide=True, excluded_countries=["EMEA"])["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo("AE", "asia", explicit_worldwide=True, excluded_countries=["EMEA"])["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo("EG", "africa", explicit_worldwide=True, excluded_countries=["MENA"])["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo("JM", "americas", explicit_worldwide=True, excluded_countries=["Caribbean"])["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo("BR", "americas", explicit_worldwide=True, excluded_countries=["EMEA", "MENA", "Caribbean"])["decision"], "proceed")
        r = self.geo("NG", "africa", explicit_worldwide=True, excluded_countries=["Middle East", "DE"])
        self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED", r)
        self.assertIn("Middle East", r["reasons"][0])
        # EMEA alone is still not an acceptance
        self.assertEqual(self.geo("NG", "africa", accepted_regions=["EMEA"])["code"], "SKIPPED_GEO_UNVERIFIED")

    def test_home_region_comes_from_registry_when_profile_region_missing_or_unknown(self):
        for reg in (None, "", "West Africa", "Africa"):
            self.assertEqual(self.geo("NG", reg, accepted_regions=["Africa"])["decision"], "proceed", reg)
            self.assertEqual(self.geo("NG", reg, explicit_worldwide=True, excluded_countries=["Africa"])["code"], "SKIPPED_GEO_RESTRICTED", reg)

    def test_subregions_come_from_the_active_registry_dir(self):
        path = os.path.join(self.env.reg, "countries.json")
        with open(path) as fh:
            data = json.load(fh)
        for c in data["countries"]:
            if c["iso2"] == "NG":
                c["subregion"] = "Eastern Africa"
        with open(path, "w") as fh:
            json.dump(data, fh)
        self.assertEqual(self.geo("NG", "africa", accepted_regions=["East Africa"])["decision"], "proceed")
        self.assertEqual(self.geo("NG", "africa", accepted_regions=["West Africa"])["code"], "SKIPPED_GEO_UNVERIFIED")


class GeoLeniencyTests(BaseCase):
    """work_preferences.apply_if_geo_unverified: plain remote that neither confirms nor excludes the candidate proceeds."""
    def geo(self, flag, geo=None, relocation=False, **extra):
        def edit(p):
            if flag is None:
                p["work_preferences"].pop("apply_if_geo_unverified", None)
            else:
                p["work_preferences"]["apply_if_geo_unverified"] = flag
            p["work_preferences"]["relocation"] = relocation
        edit_profile(self.env, edit)
        payload = {"checks": ["geography"]}
        if geo is not None:
            payload["geo"] = geo
        return self.run_cli("rules", "evaluate", json=payload)

    def test_plain_remote_proceeds_and_is_flagged(self):
        r = self.geo(True, {"work_mode": "remote"})
        self.assertEqual(r["decision"], "proceed", r)
        self.assertTrue(r["checks"]["geography"]["unverified_allowed"])

    def test_post_stating_no_location_proceeds_when_lenient(self):
        # No location stated means no explicit restriction: it is applied to, flagged as unverified.
        for geo in (None, {}):
            r = self.geo(True, geo)
            self.assertEqual(r["decision"], "proceed", (geo, r))
            self.assertTrue(r["checks"]["geography"]["unverified_allowed"])

    def test_free_text_onsite_and_hybrid_modes_are_not_lenient(self):
        for mode in ("Office-based", "Onsite - Berlin", "Hybrid (3 days/week)", "In-office", "On-site", "On site"):
            self.assertEqual(self.geo(True, {"work_mode": mode})["code"], "SKIPPED_GEO_UNVERIFIED", mode)
        for mode in ("remote", "Fully remote", "Remote-first"):
            self.assertEqual(self.geo(True, {"work_mode": mode})["decision"], "proceed", mode)

    def test_confirmed_eligibility_is_not_flagged(self):
        r = self.geo(True, {"work_mode": "remote", "accepted_countries": ["NG"]})
        self.assertEqual(r["decision"], "proceed")
        self.assertFalse(r["checks"]["geography"]["unverified_allowed"])

    def test_explicit_exclusion_and_residence_requirements_still_skip(self):
        self.assertEqual(self.geo(True, {"work_mode": "remote", "excluded_countries": ["NG"]})["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo(True, {"work_mode": "remote", "excluded_countries": ["Africa"]})["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo(True, {"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["DE"]})["code"], "SKIPPED_GEO_RESTRICTED")

    def test_work_authorization_requirement_still_skips(self):
        r = self.geo(True, {"work_mode": "remote", "requires_existing_work_authorization": True})
        self.assertEqual(r["code"], "SKIPPED_WORK_AUTH_REQUIRED")

    def test_timezone_window_never_skips_unless_strict(self):
        window = {"work_mode": "remote", "timezone_utc_min": -8, "timezone_utc_max": -5}
        self.assertEqual(self.geo(True, window)["decision"], "proceed")
        self.assertEqual(self.geo(False, window)["code"], "SKIPPED_GEO_RESTRICTED")
        # the window does not hide a real restriction
        self.assertEqual(self.geo(True, dict(window, requires_residence_in=["US"], residence_requirement_quote="Candidates must be within the US"))["code"],
                         "SKIPPED_GEO_RESTRICTED")

    def test_onsite_or_hybrid_abroad_without_relocation_still_unverified(self):
        for mode in ("onsite", "hybrid"):
            r = self.geo(True, {"work_mode": mode, "role_country": "DE"})
            self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED", (mode, r))
            self.assertFalse(r["checks"]["geography"]["unverified_allowed"])

    def test_onsite_or_hybrid_abroad_proceeds_when_candidate_relocates(self):
        # A listing's country alone never blocks: only an explicit requirement does.
        for mode in ("onsite", "hybrid", "On-site", "Hybrid (3 days/week)"):
            r = self.geo(True, {"work_mode": mode, "role_country": "EG"}, relocation=True)
            self.assertEqual(r["decision"], "proceed", (mode, r))
            self.assertTrue(r["checks"]["geography"]["unverified_allowed"])

    def test_relocating_candidate_still_skips_explicit_requirements(self):
        base = {"work_mode": "onsite", "role_country": "DE"}
        self.assertEqual(self.geo(True, dict(base, requires_residence_in=["DE"], residence_requirement_quote="Must be based in Germany"), relocation=True)["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.geo(True, dict(base, requires_existing_work_authorization=True), relocation=True)["code"],
                         "SKIPPED_WORK_AUTH_REQUIRED")
        self.assertEqual(self.geo(True, dict(base, excluded_countries=["NG"]), relocation=True)["code"], "SKIPPED_GEO_RESTRICTED")

    def test_listed_country_without_the_posts_words_is_not_a_restriction(self):
        # "Remote - United States" or "Cairo, Egypt" on a listing names where the role is; it does not disqualify.
        for geo, reloc in (({"work_mode": "remote", "requires_residence_in": ["US"], "accepted_countries": ["US"]}, False),
                           ({"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": "  "}, False),
                           ({"work_mode": "onsite", "requires_residence_in": ["EG"], "role_country": "EG"}, True)):
            r = self.geo(True, geo, relocation=reloc)
            self.assertEqual(r["decision"], "proceed", (geo, r))
            self.assertTrue(r["checks"]["geography"]["unverified_allowed"])

    def test_posts_own_words_requiring_the_country_still_skip(self):
        for quote in ("Applicants must be located in the United States", "This role must be performed within the US"):
            r = self.geo(True, {"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": quote})
            self.assertEqual(r["code"], "SKIPPED_GEO_RESTRICTED", quote)
            self.assertIn(quote, " ".join(r["reasons"]))

    def test_a_location_label_pasted_as_the_quote_is_not_a_restriction(self):
        # Real quotes agents recorded: a label or unrelated text in the quote field names where the role is, nothing more.
        for quote in ("Remote (United States)", "Remote - US", "Remote - Colombia", "Remote, UK", "Remote within Canada or United States",
                      "$153,000 - $210,500 USD", "India location", "This is a remote, US-based role.", "Berlin, Germany"):
            r = self.geo(True, {"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": quote})
            self.assertEqual(r["decision"], "proceed", (quote, r))
            self.assertTrue(r["checks"]["geography"]["unverified_allowed"], quote)

    def test_real_requirement_sentences_still_skip(self):
        for quote in ("Remote opportunity for candidates residing in the United States", "Remote role open to US residents only",
                      "you will need to keep a home base in the country you are hired in", "Must live in a US state where we have an entity.",
                      "This position can be performed remotely from anywhere in Canada or the United States.",
                      "Remote staff must be based in the U.S.", "For this role, we are seeking US-based candidates.",
                      "This role is open to candidates in the United States", "We cannot hire outside the US"):
            r = self.geo(True, {"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": quote})
            self.assertEqual(r["code"], "SKIPPED_GEO_RESTRICTED", quote)

    def test_relocation_without_leniency_stays_strict(self):
        r = self.geo(False, {"work_mode": "onsite", "role_country": "EG"}, relocation=True)
        self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED")

    def test_false_keeps_the_strict_behaviour(self):
        for geo in ({"work_mode": "remote"}, {}):
            r = self.geo(False, geo)
            self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED", (geo, r))
            self.assertFalse(r["checks"]["geography"]["unverified_allowed"])

    def test_absent_key_defaults_to_lenient(self):
        r = self.geo(None, {"work_mode": "remote"})
        self.assertEqual(r["decision"], "proceed", r)
        self.assertTrue(r["checks"]["geography"]["unverified_allowed"])


class UnstatedPayTests(unittest.TestCase):
    def code(self, comp, flag=True):
        floor = resolve_floor({"minimum_compensation": {"amount": 3000, "currency": "USD", "period": "month", "apply_if_unstated": flag}}, None)
        fx = lambda a, c, p: {"monthly_usd": fxmod.monthly_local(a, p) if c == "USD" else None}
        return check_compensation(comp, floor, fx)[0]

    def test_unstated_pay_passes(self):
        for comp in (None, {}, {"currency": "USD"}):
            self.assertIsNone(self.code(comp), comp)
            self.assertEqual(self.code(comp, False), "SKIPPED_COMPENSATION_UNVERIFIED", comp)

    def test_stated_pay_below_floor_is_skipped(self):
        base = {"currency": "USD", "period": "month"}
        for extra in ({"min_amount": 2000}, {"max_amount": 2500}, {"min_amount": 2000, "max_amount": 5000},
                      {"min_amount": 2000, "guaranteed": True}, {"requires_accepting_amount": 1000}):
            self.assertEqual(self.code(dict(base, **extra)), "SKIPPED_BELOW_MIN_COMPENSATION", extra)

    def test_stated_pay_meeting_floor_passes(self):
        base = {"currency": "USD", "period": "month"}
        for extra in ({"min_amount": 4000}, {"max_amount": 5000}, {"requires_accepting_amount": 3500}):
            self.assertIsNone(self.code(dict(base, **extra)), extra)

    def test_uncomparable_or_non_guaranteed_still_skipped(self):
        for comp in ({"guaranteed": False}, {"salary": 2000}, "2000", {"min_amount": 2000}, {"min_amount": "2000"},
                     {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": False},
                     {"min_amount": 5000, "currency": "EUR", "period": "month"}):
            self.assertEqual(self.code(comp), "SKIPPED_COMPENSATION_UNVERIFIED", comp)


if __name__ == "__main__":
    unittest.main()
