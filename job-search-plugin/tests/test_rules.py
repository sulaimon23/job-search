import copy
import unittest

from tests.helpers import BaseCase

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
        self.assertSkip(self.ev(form=f), "SKIPPED_UNKNOWN_LEGAL_DECLARATION")
        f = {"fields": [{"label": "I certify the above is true", "required": True, "kind": "declaration"}]}
        self.assertSkip(self.ev(form=f), "SKIPPED_UNKNOWN_LEGAL_DECLARATION")

    def test_optional_unknown_left_blank(self):
        f = {"fields": [{"label": "Expected salary", "required": False, "kind": "text"}, {"label": "Full name", "required": True}]}
        r = self.ev(form=f)
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(r["blank_optional"], ["Expected salary"])
        self.assertNotIn("Expected salary", r["answers"])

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
        g = {"work_mode": "remote", "accepted_countries": ["NG"], "requires_existing_work_authorization": True}
        self.assertSkip(self.ev(geo=g), "SKIPPED_WORK_AUTH_REQUIRED")

    def test_us_residents_only_remote(self):
        g = {"work_mode": "remote", "requires_residence_in": ["US"]}
        self.assertSkip(self.ev(geo=g), "SKIPPED_GEO_RESTRICTED")
        g["relocation_support"] = True
        self.assertSkip(self.ev(geo=g), "SKIPPED_GEO_RESTRICTED")  # remote role: relocation does not help

    def test_hybrid_with_relocation_support_proceeds(self):
        g = {"work_mode": "hybrid", "requires_residence_in": ["DE"], "relocation_support": True}
        self.assertEqual(self.ev(geo=g)["decision"], "proceed")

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
                 "How did you hear about us?": "<SOURCE>", "Do you currently reside in Nigeria?": "Yes", "Time zone": "Africa/Lagos (UTC+1, WAT)"}
        for label, value in known.items():
            r = self.label(label)
            self.assertEqual(list(r["answers"].values()), [value], (label, r["answers"], r["unknown_fields"]))
        unknown = ["Nationality", "Are you a citizen of the United States?", "Passport number", "Do you require visa sponsorship?",
                   "Security clearance level", "Have you ever been convicted of a crime?", "Please provide two references", "Notice period",
                   "Earliest start date", "Current salary", "Expected salary", "Degree classification", "What was your GPA?", "Graduation year",
                   "Year of graduation", "Graduation year (Associate degree)", "Master's graduation year", "Example University graduation date", "Did you graduate from Example University?",
                   "Date of birth", "Ethnicity", "Disability status", "Years of experience with Terraform", "Do you currently reside in Germany?",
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


if __name__ == "__main__":
    unittest.main()
