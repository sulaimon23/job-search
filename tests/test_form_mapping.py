"""BUILD-SPEC 8F: form mapping must never fabricate an answer. One test per label so failures name the label."""
import copy
import json
import os
import re
import unittest

from tests.helpers import FIXTURE_CONFIG, BaseCase
from jobsearch_lib import rules  # noqa: E402  (tests.helpers puts scripts/ on sys.path)

# Labels that were answered with the candidate's own data by v1.0. Each must now be unknown (required => skip).
FABRICATION_LABELS = [
    "Years of professional React experience",
    "How many years of experience do you have managing teams?",
    "Years of professional experience outside Nigeria",
    "Referrer's email",
    "Recruiter email",
    "Hiring manager email",
    "LinkedIn of referrer",
    "Full name of your previous manager",
    "Legal name of your employer",
    "First name of referrer",
    "Company website",
    "Website where you saw this job",
    "Emergency contact phone",
    "Which location are you applying for?",
    "Job location",
    "Preferred work location",
    "Office location preference",
    "Are you currently enrolled in a university?",
    "Did you attend a university?",
    "High school",
    "Degree in Computer Science?",
    "Do you consent to receive text messages about your application?",
    "Are you okay with us contacting you by phone?",
    "Email preference: may we email you about other roles?",
    "Can you work in the EST time zone?",
    "Are you able to overlap at least 4 hours with US Pacific Time zone?",
    "Major accomplishments",
    "Is your resume up to date?",
]

# Legit labels: (label, kind, options, expected answer)
POSITIVE_LABELS = [
    ("First name", "text", None, "Jane"),
    ("Last Name *", "text", None, "Doe"),
    ("Email", "text", None, "jane@example.com"),
    ("Email address", "text", None, "jane@example.com"),
    ("Phone", "text", None, "+44 7700 900123"),
    ("Phone number", "text", None, "+44 7700 900123"),
    ("LinkedIn Profile", "text", None, "https://www.linkedin.com/in/jane-doe-example/"),
    ("LinkedIn URL", "text", None, "https://www.linkedin.com/in/jane-doe-example/"),
    ("GitHub", "text", None, "https://github.com/janedoe-example"),
    ("Website", "text", None, "https://janedoe.example.com/"),
    ("Portfolio URL", "text", None, "https://janedoe.example.com/"),
    ("City", "text", None, "Lagos"),
    ("Country", "text", None, "Nigeria"),
    ("Location", "text", None, "Lagos, Nigeria"),
    ("Current location", "text", None, "Lagos, Nigeria"),
    ("How many years of experience do you have?", "text", None, "7"),
    ("Total years of professional experience", "text", None, "7"),
    ("Are you willing to relocate?", "radio", ["Yes", "No"], "Yes"),
    ("Resume/CV", "file", None, "<CV>"),
    ("Phone (mobile) - do not include the country code", "text", None, "7700 900123"),
    ("Country", "select", ["Ghana", "Nigeria", "Kenya"], "Nigeria"),
]


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:60]


class FormMappingTests(BaseCase):
    def field(self, label, kind="text", options=None, required=True):
        f = {"label": label, "required": required, "kind": kind}
        if options is not None:
            f["options"] = options
        return self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": {"fields": [f]}})

    def assertUnknown(self, label, kind="text", options=None):
        r = self.field(label, kind, options)
        self.assertEqual(r["answers"], {}, (label, r["answers"]))
        self.assertEqual(r["decision"], "skip", r)
        self.assertIn(r["code"], ("SKIPPED_UNKNOWN_MANDATORY_FIELD", "SKIPPED_UNKNOWN_LEGAL_DECLARATION"))
        self.assertEqual([u["label"] for u in r["unknown_fields"]], [label.strip().rstrip("*").strip()])
        # optional => left blank, never answered
        opt = self.field(label, kind, options, required=False)
        self.assertEqual(opt["answers"], {})
        self.assertEqual(opt["decision"], "proceed")

    def assertAnswer(self, label, kind, options, want):
        r = self.field(label, kind, options)
        self.assertEqual(r["decision"], "proceed", (label, r["unknown_fields"]))
        self.assertEqual(list(r["answers"].values()), [want], (label, r["answers"]))

    # ---- choice fields
    def test_choice_answer_must_be_one_of_the_options(self):
        self.assertUnknown("Country", "radio", ["United States", "Canada"])
        self.assertAnswer("How many years of experience do you have?", "select", ["0-2", "3-5", "5+"], "5+")
        self.assertUnknown("How many years of experience do you have?", "select", ["0-10", "5-15"])  # ambiguous overlap
        self.assertUnknown("Phone country code", "select", ["United Kingdom (+44)", "Ireland (+353)"])
        self.assertUnknown("Location", "select", [])  # a choice field without options cannot be answered
        self.assertAnswer("Phone country code", "select", ["+353", "+44"], "+44")
        self.assertAnswer("Email", "select", ["JANE@example.com"], "JANE@example.com")  # the option's own text is returned

    def test_yes_no_only_from_profile_booleans(self):
        self.assertAnswer("Are you willing to relocate?", "text", None, "Yes")
        self.assertAnswer("Are you open to working remotely?", "radio", ["Yes", "No"], "Yes")
        self.assertAnswer("Do you currently reside in Nigeria?", "radio", ["Yes", "No"], "Yes")
        for label in ("Are you willing to relocate to New York at your own expense?", "Do you have a valid passport?",
                      "Are you currently employed?", "Do you have experience with React?"):
            self.assertUnknown(label, "radio", ["Yes", "No"])
        # a profile value that is not a yes/no answer can never fill a yes/no field
        self.assertUnknown("Email", "radio", ["Yes", "No"])

    def test_file_fields(self):
        self.assertAnswer("Upload your resume", "file", None, "<CV>")
        self.assertAnswer("CV (PDF)", "file", None, "<CV>")
        self.assertUnknown("Resume", "text")        # a text field is not a file upload
        self.assertUnknown("Portfolio", "file")     # a URL is not a file
        self.assertUnknown("Cover letter", "file")

    def test_label_decoration_is_ignored(self):
        self.assertAnswer("Your email (required)", "text", None, "jane@example.com")
        self.assertAnswer("  First   Name:  *", "text", None, "Jane")
        self.assertAnswer("LinkedIn Profile URL", "text", None, "https://www.linkedin.com/in/jane-doe-example/")

    def test_declaration_kind_without_a_consent_label_is_never_answered(self):
        r = self.field("Email", "declaration")
        self.assertEqual(r["code"], "SKIPPED_UNKNOWN_LEGAL_DECLARATION")

    def test_privacy_consent_checkboxes_are_auto_accepted(self):
        self.assertAnswer("I agree to the privacy policy", "checkbox", ["I agree"], "I agree")
        self.assertAnswer("I've read the Privacy Notice and consent to the processing of my data", "checkbox", None, "Yes")
        self.assertAnswer("Recruitment Privacy Notice", "declaration", None, "Yes")
        self.assertAnswer("Do you consent to the processing of your data?", "radio", ["Yes", "No"], "Yes")
        # a multi-choice declaration with no clear affirmative option is still left for review
        self.assertUnknown("Select your consent preference", "select", ["Full consent", "Partial consent", "No consent"])

    def test_mixed_form_answers_only_known_and_reports_each_unknown(self):
        fields = [{"label": "First name", "required": True}, {"label": "Recruiter email", "required": True},
                  {"label": "Phone", "required": True}, {"label": "Company website", "required": False}]
        r = self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": {"fields": fields}})
        self.assertEqual(r["answers"], {"First name": "Jane", "Phone": "+44 7700 900123"})
        self.assertEqual([u["label"] for u in r["unknown_fields"]], ["Recruiter email"])
        self.assertEqual(r["blank_optional"], ["Company website"])


class FactsFormTests(unittest.TestCase):
    """check_form answering from profile.facts / answers_policy (fixture profile: expected 4000 USD/month, contract 30 USD/hour,
    react 5y, node.js 6y, nationality Nigerian, NYSC completed, NIMC slip held, authorised in NG)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(FIXTURE_CONFIG, "candidate-profile.json"), encoding="utf-8") as fh:
            cls.base = json.load(fh)

    def profile(self, **over):
        p = copy.deepcopy(self.base)
        for k, v in over.items():
            if v is None:
                p.pop(k, None)
            else:
                p[k] = v
        return p

    def run_form(self, label, kind="text", options=None, required=True, profile=None, **form):
        f = {"label": label, "required": required, "kind": kind}
        if options is not None:
            f["options"] = options
        return rules.check_form(dict(form, fields=[f]), profile or self.profile())

    def answer(self, label, kind="text", options=None, **kw):
        code, _, d = self.run_form(label, kind, options, **kw)
        self.assertIsNone(code, (label, d["unknown_fields"]))
        return list(d["answers"].values())[0]

    def unknown(self, label, key, kind="text", options=None, category=None, **kw):
        code, _, d = self.run_form(label, kind, options, **kw)
        self.assertEqual(d["answers"], {}, (label, d["answers"]))
        self.assertEqual(len(d["unknown_fields"]), 1, (label, d))
        u = d["unknown_fields"][0]
        self.assertEqual(u["question_key"], key, u)
        if category:
            self.assertEqual(u["category"], category)
        self.assertEqual(d["fields"][0]["question_key"], key)
        self.assertEqual(d["fields"][0]["resolvable"], u["resolvable"])
        return u

    # ---- orchestrator additions: essay prompts mentioning the company, people stay third_party, thousands separators
    def policy_on(self):
        return self.profile(answers_policy={"generate_narratives": True})

    def test_company_essay_prompt_is_narrative_not_third_party(self):
        for label in ("Why do you want to work at our company?", "What excites you about our company?"):
            code, _, d = self.run_form(label, "textarea", profile=self.policy_on())
            self.assertIsNone(code, (label, d["unknown_fields"]))
            self.assertEqual([g["label"] for g in d["generate"]], [label])

    def test_essay_prompt_about_a_person_stays_third_party(self):
        for label in ("Tell us about your referrer", "Describe your relationship with your manager",
                      "Describe your company's emergency contact"):
            code, _, d = self.run_form(label, "textarea", profile=self.policy_on())
            self.assertEqual(d["generate"], [], label)
            self.assertEqual(d["unknown_fields"][0]["category"], "third_party", label)
            self.assertFalse(d["unknown_fields"][0]["resolvable"])

    def test_plain_company_field_stays_third_party(self):
        code, _, d = self.run_form("Company name", profile=self.policy_on())
        self.assertEqual(d["unknown_fields"][0]["category"], "third_party")

    def test_tech_years_keyed_per_technology_without_any_facts(self):
        bare = self.profile(facts=None, experience=[{"name": "Example Corp", "kind": "employment", "cvs": ["generalist"]}])
        u = self.unknown("Years of experience with Node.js", "skill_years:node.js", profile=bare)
        self.assertTrue(u["resolvable"])

    def test_salary_buckets_with_thousands_separators(self):
        v = self.answer("Expected annual salary (USD)", "select", ["30,000-40,000", "40,001-50,000", "50,001+"])
        self.assertEqual(v, "40,001-50,000")

    # ---- facts derived from the CV-extracted experience (dated roles); the user's stated facts only fill gaps or override
    def test_cv_derivation(self):
        d = rules.cv_facts(self.profile(), today=(2026, 12))
        self.assertEqual(d["current_role"], {"employer": "Example Corp", "title": "Senior Software Engineer"})
        # node.js: Acme 2020-03..2021-03 + Example Corp 2021-03..now, merged = 81 months; typescript/aws overlap-free 12 + 39 months
        self.assertEqual(d["skill_years"], {"react": 5, "node.js": 6, "typescript": 4, "aws": 4, "python": 3})

    def test_cv_derivation_rules(self):
        exp = [{"name": "A", "kind": "employment", "start": "2020-01", "end": "2023-01", "technologies": ["React"]},
               {"name": "B", "kind": "contract", "start": "2022-01", "end": "2024-01", "technologies": ["react"]},   # overlaps A: not double counted
               {"name": "P", "kind": "project", "start": "2010-01", "end": "2020-01", "technologies": ["React"]},   # projects never count
               {"name": "U", "kind": "employment", "technologies": ["Go"]},                                         # undated: never counts
               {"name": "S", "kind": "employment", "start": "2024-01", "end": "2024-08", "technologies": ["Vue"]}]  # < 1 year: omitted
        d = rules.cv_facts({"experience": exp}, today=(2026, 12))
        self.assertEqual(d.get("skill_years"), {"react": 4})
        self.assertNotIn("current_role", d)  # no "present" employment
        two = exp + [{"name": "X", "kind": "employment", "title": "Dev", "start": "2025-01", "end": "present"},
                     {"name": "Y", "kind": "employment", "title": "Dev", "start": "2025-06", "end": "present"}]
        self.assertNotIn("current_role", rules.cv_facts({"experience": two}, today=(2026, 12)))  # two current jobs: ambiguous, ask

    def test_stated_facts_override_and_fill_gaps(self):
        p = self.profile(facts=dict(self.base["facts"], skill_years={"Vue": 2, "react": 3}))
        self.assertEqual(self.answer("Years of experience with Vue", profile=p), "2")      # not on the CV: the user's answer
        self.assertEqual(self.answer("Years of experience with React", profile=p), "3")    # user's figure wins
        self.assertEqual(self.answer("Years of experience with Node.js", profile=p), "6")  # still from the CV
        self.unknown("Years of experience with Terraform", "skill_years:terraform")      # neither: asked via /job-search-answers

    # ---- no facts: exactly the old behaviour
    def test_profile_without_facts_keeps_old_answers_and_codes(self):
        bare = self.profile(facts=None, answers_policy=None, experience=[{"name": "Example Corp", "kind": "employment", "cvs": ["generalist"]}])  # no facts, no dated CV roles
        for label in ("Expected salary", "Notice period", "Nationality", "Years of experience with React", "Current employer",
                      "Have you completed NYSC?", "Why do you want to work here?"):
            code, _, d = self.run_form(label, profile=bare)
            self.assertEqual(d["answers"], {}, label)
            self.assertIn(code, ("SKIPPED_UNKNOWN_MANDATORY_FIELD", "SKIPPED_UNKNOWN_LEGAL_DECLARATION"), label)
            self.assertEqual(d["generate"], [])
        code, _, d = self.run_form("Are you authorized to work in Nigeria?", "radio", ["Yes", "No"], profile=bare)
        self.assertEqual(code, "SKIPPED_UNKNOWN_LEGAL_DECLARATION")
        code, _, d = self.run_form("First name", profile=bare)
        self.assertEqual((code, d["answers"], d["all_resolvable"]), (None, {"First name": "Jane"}, False))

    # ---- expected salary
    def test_expected_salary_plain_period_and_conversion(self):
        self.assertEqual(self.answer("Expected salary"), "4000 USD per month")  # no period on the form: state it explicitly
        self.assertEqual(self.answer("Expected monthly salary"), "4000")
        self.assertEqual(self.answer("Expected annual salary (USD)"), "48000")
        self.assertEqual(self.answer("Salary expectations per year"), "48000")
        p = self.profile(facts=dict(self.base["facts"], expected_compensation={"amount": 60000, "currency": "USD", "period": "year"}))
        self.assertEqual(self.answer("Expected monthly salary", profile=p), "5000")
        self.assertEqual(self.answer("Expected salary", profile=p), "60000 USD per year")
        self.unknown("Expected salary", "expected_salary:period", "number", profile=p)  # a bare number field cannot say the period

    def test_expected_salary_hour_conversion_is_unknown(self):
        self.unknown("Expected hourly rate", "expected_salary", category="expected_salary")
        p = self.profile(facts=dict(self.base["facts"], expected_compensation={"amount": 30, "currency": "USD", "period": "hour"}))
        self.unknown("Expected annual salary", "expected_salary", profile=p)
        self.unknown("Expected day rate", "expected_salary")

    def test_expected_salary_currency_mismatch(self):
        self.assertEqual(self.unknown("Expected salary (EUR)", "expected_salary:EUR")["resolvable"], True)
        self.unknown("Expected salary in \u20a6", "expected_salary:NGN")
        self.unknown("Expected salary in naira", "expected_salary:NGN")
        self.assertEqual(self.answer("Expected salary ($)"), "4000 USD per month")
        self.assertEqual(self.answer("Expected monthly salary (USD)"), "4000")
        p = self.profile(facts=dict(self.base["facts"], expected_compensation={"amount": 3000, "currency": "EUR", "period": "month"}))
        self.unknown("Expected salary ($)", "expected_salary:USD", profile=p)

    def test_expected_salary_by_employment_type_and_buckets(self):
        self.assertEqual(self.answer("Expected hourly rate", employment_type="contract"), "30")
        self.assertEqual(self.answer("Expected salary", employment_type="full_time"), "4000 USD per month")
        self.assertEqual(self.answer("Expected monthly salary", "select", ["1000-3000", "3001-5000", "5001+"]), "3001-5000")
        self.unknown("Expected salary", "expected_salary:period", "select", ["1000-3000", "3001-5000", "5001+"])  # monthly or annual? unknown
        u = self.unknown("Expected monthly salary", "expected_salary:options", "select", ["Negotiable", "Competitive"])
        self.assertEqual(u["category"], "answer_not_in_options")
        self.assertEqual(self.answer("Expected monthly salary", "select", ["4000", "5000"]), "4000")

    def test_current_salary_is_never_answered(self):
        for label in ("Current salary", "Current compensation", "Salary history"):
            self.unknown(label, "current_salary", category="current_salary")

    # ---- availability
    def test_availability(self):
        self.assertEqual(self.answer("Notice period"), "2 weeks")
        self.assertEqual(self.answer("Earliest start date"), "Immediately")
        self.assertEqual(self.answer("When can you start?"), "Immediately")
        self.assertEqual(self.answer("Notice period", "select", ["Immediately", "2 weeks", "1 month"]), "2 weeks")
        self.unknown("Notice period", "availability_notice:options", "select", ["1 month", "3 months"])
        p = self.profile(facts={"availability": {"notice_period": "1 month"}})
        self.unknown("Earliest start date", "availability_notice", profile=p)

    # ---- skill years
    def test_skill_years(self):
        self.assertEqual(self.answer("Years of experience with React"), "5")
        self.assertEqual(self.answer("How many years of experience do you have with Node.js?"), "6")
        self.assertEqual(self.answer("How many years of experience do you have using NodeJS?"), "6")
        self.assertEqual(self.answer("Years of React.js experience"), "5")
        self.assertEqual(self.answer("Years of experience with ts"), "4")
        self.assertEqual(self.answer("Years of experience with React", "select", ["0-2", "3-5", "6+"]), "3-5")
        self.unknown("Years of experience with React", "years_experience_technology:options", "select", ["0-2", "7+"])

    def test_skill_years_unknown_cases(self):
        self.unknown("Years of experience with React/Preact", "skill_years:react+preact")
        self.unknown("Years of experience with React and Vue", "skill_years:react+vue")
        self.unknown("Years of experience with Terraform", "skill_years:terraform")
        self.unknown("Years of experience with Rust in production", "skill_years:rust")
        # a label naming a technology and something else is never guessed
        self.unknown("Years of experience with React in a Node.js codebase", "skill_years:react in a node.js codebase")
        self.unknown("How many years of experience do you have managing teams?", "total_experience_qualified")
        self.assertEqual(self.answer("How many years of experience do you have?"), "7")  # total years: known_answers, untouched

    # ---- work authorization
    def test_work_authorization(self):
        yn = ["Yes", "No"]
        self.assertEqual(self.answer("Are you legally authorized to work in Nigeria?", "radio", yn), "Yes")
        self.assertEqual(self.answer("Are you authorized to work in Nigeria?", "text"), "Yes")
        for label in ("Are you legally authorized to work in the United States?", "Are you eligible to work in the UK?",
                      "Are you authorized to work in Nigeria or Ghana?", "Are you legally authorized to work in the country of this role?",
                      "Are you authorized to work in Nigeria without sponsorship?", "Do you require work authorization in Nigeria?"):
            u = self.unknown(label, "work_authorization", "radio", yn, category="work_authorization")
            self.assertTrue(u["legal"])
        self.unknown("Work authorization status", "work_authorization", "text")
        self.unknown("Work authorization", "work_authorization", "select", ["Citizen", "Visa holder"])
        self.unknown("Do you require visa sponsorship?", "visa_sponsorship", "radio", yn, category="visa_sponsorship")
        self.unknown("Are you legally authorized to work in the United States?", "work_authorization", "radio", yn,
                     profile=self.profile(facts={"work_authorization": {"countries": []}}))

    # ---- nationality / current role
    def test_nationality(self):
        self.assertEqual(self.answer("Nationality"), "Nigerian")
        self.assertEqual(self.answer("Nationality", "select", ["Ghanaian", "nigerian"]), "nigerian")
        self.unknown("Nationality", "nationality_citizenship:options", "select", ["Ghana", "Kenya"])
        self.unknown("Are you a citizen of the United States?", "nationality_citizenship", "radio", ["Yes", "No"])

    def test_current_role(self):
        self.assertEqual(self.answer("Current employer"), "Example Corp")
        self.assertEqual(self.answer("Current company"), "Example Corp")
        self.assertEqual(self.answer("Current job title"), "Senior Software Engineer")
        self.assertEqual(self.answer("Most recent position"), "Senior Software Engineer")
        self.unknown("Current employer", "current_role", profile=self.profile(facts={"current_role": {"title": "Dev"}}), category="current_role")
        # a real third party is still a third party
        u = self.unknown("Referrer's email", "third_party", category="third_party")
        self.assertFalse(u["resolvable"])
        self.unknown("Hiring manager name", "third_party")
        self.unknown("Previous employer", "third_party")

    def test_current_role_without_facts_is_resolvable_not_third_party(self):
        u = self.unknown("Current employer", "current_role", profile=self.profile(facts=None, experience=[{"name": "Example Corp", "kind": "employment", "cvs": ["generalist"]}]), category="current_role")
        self.assertTrue(u["resolvable"])

    # ---- local eligibility
    def test_nysc(self):
        yn = ["Yes", "No"]
        self.assertEqual(self.answer("Have you completed NYSC?", "radio", yn), "Yes")
        self.assertEqual(self.answer("Have you completed the National Youth Service Corps (NYSC)?"), "Yes")
        self.assertEqual(self.answer("NYSC status", "select", ["Completed", "Exempted", "Not completed"]), "Completed")
        self.assertEqual(self.answer("NYSC status", "select", ["Discharged / completed", "Exempted", "Not yet completed"]), "Discharged / completed")
        self.assertEqual(self.answer("NYSC status"), "Completed")
        for status, want in (("exempted", "Exemption granted"), ("not_completed", "Not yet completed")):
            p = self.profile(facts={"local_eligibility": {"nysc_status": status}})
            self.assertEqual(self.answer("NYSC status", "select", ["Completed", want], profile=p), want)
            self.unknown("Have you completed NYSC?", "local_eligibility", "radio", yn, profile=p, category="local_eligibility")
        p = self.profile(facts={"local_eligibility": {"nysc_status": "exempted"}})
        self.assertEqual(self.answer("Are you exempted from NYSC?", "radio", yn, profile=p), "Yes")
        self.unknown("NYSC certificate number", "local_eligibility", profile=self.profile(facts={"local_eligibility": {"nimc_slip": True}}))
        u = self.unknown("NYSC status", "local_eligibility", profile=self.profile(facts={"nationality": "Nigerian"}))
        self.assertTrue(u["legal"] and u["resolvable"])

    def test_nimc(self):
        yn = ["Yes", "No"]
        self.assertEqual(self.answer("Do you have a NIMC slip?", "radio", yn), "Yes")
        p = self.profile(facts={"local_eligibility": {"nimc_slip": False}})
        self.assertEqual(self.answer("Do you have a NIMC slip?", "radio", yn, profile=p), "No")
        self.unknown("NIMC number", "local_eligibility")
        self.unknown("National identity number", "local_eligibility")
        self.unknown("Do you have a NIMC slip?", "local_eligibility", "radio", yn, profile=self.profile(facts={"nationality": "Nigerian"}))
        self.unknown("Upload your NIMC slip", "local_eligibility", "file")

    def test_passport_identity_unchanged(self):
        self.unknown("Passport number", "passport_identity", category="passport_identity")
        self.unknown("National ID", "passport_identity", category="passport_identity")
        self.unknown("ID number", "passport_identity", category="passport_identity")

    # ---- narratives, external tasks
    def test_narrative_policy_false_is_unknown_or_blank(self):
        for label in ("Why do you want to work here?", "Describe a challenging project", "Tell us about yourself", "What excites you about this role?",
                      "Is there anything else you'd like to add?", "Walk us through your approach", "Share an example of your work"):
            u = self.unknown(label, "narrative", "textarea", category="narrative")
            self.assertTrue(u["resolvable"] and not u["legal"])
            code, _, d = self.run_form(label, "textarea", required=False)
            self.assertEqual((code, d["blank_optional"], d["generate"]), (None, [label], []))

    def test_narrative_policy_true_generates(self):
        p = self.profile(answers_policy={"generate_narratives": True})
        code, reasons, d = self.run_form("Why do you want to work here?", "textarea", profile=p)
        self.assertIsNone(code)
        self.assertEqual(d["unknown_fields"], [])
        self.assertEqual(d["answers"], {})
        self.assertEqual(d["generate"], [{"label": "Why do you want to work here?", "kind": "textarea", "required": True}])
        e = d["fields"][0]
        self.assertEqual((e["status"], e["category"]), ("generate", "narrative"))
        self.assertEqual(e["grounding"], {"sources": ["cv_text", "profile.experience", "listing_text"], "max_words": 150})
        code, _, d = self.run_form("Describe a project you are proud of", "text", required=False, profile=p)
        self.assertEqual((code, d["generate"][0]["required"], d["blank_optional"]), (None, False, []))
        for kind, options in (("select", ["A", "B"]), ("file", None), ("radio", ["Yes", "No"])):
            self.unknown("Describe your experience", "narrative", kind, options, profile=p)

    def test_narrative_does_not_swallow_known_labels(self):
        p = self.profile(answers_policy={"generate_narratives": True})
        for label, value in (("How did you hear about us?", "<SOURCE>"), ("First name", "Jane"), ("Highest level of education", "BSc Computer Science, Example University")):
            code, _, d = self.run_form(label, profile=p)
            self.assertEqual((code, list(d["answers"].values()), d["generate"]), (None, [value], []), label)
        # more specific categories keep priority over narrative
        self.unknown("Describe your notice period", "availability_notice", profile=self.profile(facts=None), category="availability_notice")

    # ---- false-answer regressions: a wrong answer under the candidate's name is worse than a skipped job
    def assertNotAnswered(self, label, kind="text", options=None, key=None):
        code, _, d = self.run_form(label, kind, options, profile=self.policy_on())
        self.assertEqual(d["answers"], {}, (label, d["answers"]))
        self.assertEqual(d["generate"], [], label)
        if key:
            self.assertEqual(d["fields"][0].get("question_key"), key, (label, d["fields"][0]))

    def test_current_role_only_answers_the_bare_question(self):
        for label in ("Current employer's address", "Current employer phone number", "Reason for leaving current employer", "Current company size",
                      "Present organization city", "Latest company website", "Why are you leaving your current role?",
                      "How long have you been in your current role?", "Current role start date", "Current role responsibilities"):
            self.assertNotAnswered(label)
        self.assertNotAnswered("Current salary at present employer", key="current_salary")
        code, _, d = self.run_form("Describe your current role", "textarea", profile=self.policy_on())  # an essay, grounded in the CV, never the employer fact
        self.assertEqual((d["answers"], d["fields"][0]["category"]), ({}, "narrative"))
        self.assertEqual(self.answer("Current or most recent employer"), "Example Corp")
        self.assertEqual(self.answer("Current/most recent job title"), "Senior Software Engineer")
        self.assertEqual(self.answer("Name of your current employer"), "Example Corp")

    def test_work_authorization_refuses_negated_or_other_questions(self):
        yn = ["Yes", "No"]
        for label in ("Are you NOT authorized to work in Nigeria?", "Have you ever been denied the right to work in Nigeria?",
                      "Has your right to work in Nigeria been revoked?", "Are you authorised to work in any country other than Nigeria?",
                      "Are you authorized to work in countries outside Nigeria?", "Is anyone in your household authorized to work in Nigeria?",
                      "Were you previously authorized to work in Nigeria?"):
            self.assertNotAnswered(label, "radio", yn, key="work_authorization")
        self.assertEqual(self.answer("Do you have the right to work in Nigeria?", "radio", yn), "Yes")
        self.assertEqual(self.answer("Are you currently legally authorized to work in Nigeria without restrictions?", "radio", yn), "Yes")

    def test_nysc_nimc_only_unambiguous_questions(self):
        yn = ["Yes", "No"]
        for label in ("Have you not completed NYSC?", "Are you yet to complete NYSC?", "Is your NYSC still ongoing? (not completed)",
                      "Do you have a NIMC card that has expired?", "Do you have an identity card from NIMC? Not a slip"):
            self.assertNotAnswered(label, "radio", yn, key="local_eligibility")
        for label in ("NYSC certificate number", "NYSC state code", "Year of NYSC completion", "NYSC completion date"):
            self.assertNotAnswered(label, key="local_eligibility")
        self.assertEqual(self.answer("NYSC completion status"), "Completed")
        self.assertEqual(self.answer("Do you have a NIMC NIN?", "radio", yn), "Yes")

    def test_expected_salary_foreign_units_and_periods(self):
        for label, key in (("Expected salary in euros", "EUR"), ("Expected salary in Kenyan shillings", "KES"), ("Expected salary in rupees", "INR"),
                           ("Expected salary in pounds sterling", "GBP"), ("Expected salary in Canadian dollars", "CAD"), ("Expected salary (A$)", "AUD"),
                           ("Expected salary (C$)", "CAD"), ("Expected CTC (in lakhs)", "units"), ("Expected salary (k)", "units"),
                           ("Expected annual salary in thousands (USD)", "units"), ("Expected monthly salary in thousands of USD", "units"),
                           ("Expected salary (biweekly)", None), ("Expected salary per 2 weeks", None)):
            self.assertNotAnswered(label, key="expected_salary" + (":" + key if key else ""))
        self.assertNotAnswered("Expected salary in shillings", key="expected_salary:other_currency")
        self.assertEqual(self.answer("Expected monthly salary in dollars"), "4000")
        self.assertEqual(self.answer("Expected monthly salary (USD)"), "4000")

    def test_narrative_never_generates_sensitive_or_person_prompts(self):
        for label in ("Describe any disciplinary actions taken against you", "Describe any pending litigation", "Describe any conflicts of interest",
                      "Describe any non-compete agreements you are bound by", "Describe your medical history", "Describe your health conditions",
                      "Tell us about any accommodations you need", "Describe your religious beliefs", "Describe your political affiliations",
                      "Tell us about your family", "Describe your home address"):
            self.assertNotAnswered(label, "textarea")
        for label in ("Tell us about your former boss", "Tell us about your team lead"):
            self.assertNotAnswered(label, "textarea", key="third_party")
        for label in ("Why do you want to work at our company?", "What excites you about our company?", "Tell us about yourself",
                      "Describe a challenging project you worked on", "Describe your experience with Node.js and Next.js",
                      "Anything else you'd like to add?", "What makes you a good fit for this role?"):
            code, _, d = self.run_form(label, "textarea", profile=self.policy_on())
            self.assertEqual([g["label"] for g in d["generate"]], [label])

    def test_minor_label_precision(self):
        self.assertNotAnswered("Other nationalities")
        self.assertNotAnswered("Notice period (in days)", key="availability_notice")
        self.assertNotAnswered("Years of experience with Python (Django)", key="skill_years:python+django")
        self.assertEqual(self.answer("What is your nationality?"), "Nigerian")
        self.assertEqual(self.answer("Years of experience with React"), "5")

    def test_external_task_is_not_resolvable(self):
        for label in ("Have you completed the take-home assessment?", "Please confirm you have completed the coding test",
                      "Record a Loom video introducing yourself", "Link to your completed assignment", "Take-home project submission"):
            u = self.unknown(label, "external_task", category="external_task")
            self.assertFalse(u["resolvable"], label)
        code, _, d = self.run_form("Have you completed the online assessment?", "radio", ["Yes", "No"])
        self.assertFalse(d["all_resolvable"])

    # ---- question_key / resolvable / all_resolvable
    def test_question_keys_and_resolvable(self):
        u = self.unknown("Favourite colour", "label:favourite colour", category="unmapped")
        self.assertTrue(u["resolvable"])
        u = self.unknown("", "label:", category="unlabelled")
        self.assertFalse(u["resolvable"])
        u = self.unknown("Country", "country:options", "radio", ["United States", "Canada"], category="answer_not_in_options")
        self.assertTrue(u["resolvable"])
        self.unknown("Years of experience", "years_experience_total:options", "select", ["0-10", "5-15"], category="answer_not_in_options")
        self.assertFalse(self.unknown("Gender", "eeo", "select", ["Male", "Female"], category="eeo")["resolvable"])
        self.assertTrue(self.unknown("Security clearance level", "security_clearance", category="security_clearance")["resolvable"])
        self.assertTrue(self.unknown("Have you ever been convicted of a crime?", "criminal_record", "radio", ["Yes", "No"])["resolvable"])

    def test_all_resolvable(self):
        fields = [{"label": "Favourite colour", "required": True}, {"label": "Date of birth", "required": True}]
        code, _, d = rules.check_form({"fields": fields}, self.profile())
        self.assertTrue(d["all_resolvable"])
        fields.append({"label": "Referrer's email", "required": True})
        code, _, d = rules.check_form({"fields": fields}, self.profile())
        self.assertFalse(d["all_resolvable"])
        self.assertEqual([x["resolvable"] for x in d["unknown_fields"]], [True, True, False])
        code, _, d = rules.check_form({"fields": [{"label": "First name", "required": True}]}, self.profile())
        self.assertFalse(d["all_resolvable"])  # nothing unknown
        # optional blank fields are not unknown_fields
        code, _, d = rules.check_form({"fields": [{"label": "Favourite colour", "required": False}]}, self.profile())
        self.assertEqual((d["unknown_fields"], d["all_resolvable"]), ([], False))

    def test_evaluate_output_carries_new_keys(self):
        fields = [{"label": "Why do you want to work here?", "required": True, "kind": "textarea"}, {"label": "Expected salary", "required": True},
                  {"label": "Favourite colour", "required": True}]
        r = rules.evaluate({"checks": ["form"], "form": {"fields": fields}}, self.profile(answers_policy={"generate_narratives": True}), {}, lambda *a: None)
        self.assertEqual(r["answers"], {"Expected salary": "4000 USD per month"})
        self.assertEqual([g["label"] for g in r["generate"]], ["Why do you want to work here?"])
        self.assertEqual([(u["question_key"], u["resolvable"]) for u in r["unknown_fields"]], [("label:favourite colour", True)])
        self.assertTrue(r["all_resolvable"])
        self.assertEqual(r["form_fields"][1]["status"], "answered")
        r = rules.evaluate({"checks": ["platform"], "urls": ["https://x.example/a"]}, self.profile(), {}, lambda *a: None)
        self.assertEqual((r["generate"], r["all_resolvable"]), ([], False))


class KnownAnswerFuzzyReuseTests(FactsFormTests):
    """A reworded repeat of a previously answered known_answers question must reuse the stored answer
    (regression for the audit's Amtello case: the prior run answered the long form of this question;
    a later run shortened the label and the user was asked again). A wrong reuse is worse than asking
    again, so the fallback must stay conservative: unrelated new questions must still park."""

    PROJECT_ANSWER = {
        "key": "relevant_project_amtello",
        "patterns": ["about you - one relevant project, and what you personally built or designed"],
        "value": "Built and shipped a Kafka-based ingestion pipeline at Example Corp.",
        "source": "user answer 2026-12-05",
    }

    def test_shortened_label_reuses_the_stored_answer(self):
        profile = self.profile(known_answers=[self.PROJECT_ANSWER])
        v = self.answer("About you", "textarea", profile=profile)
        self.assertEqual(v, self.PROJECT_ANSWER["value"])

    def test_lengthened_label_reuses_the_stored_answer(self):
        short = {**self.PROJECT_ANSWER, "patterns": ["about you"]}
        profile = self.profile(known_answers=[short])
        v = self.answer("About you - one relevant project, and what you personally designed and shipped",
                        "textarea", profile=profile)
        self.assertEqual(v, self.PROJECT_ANSWER["value"])

    def test_reused_answer_carries_fuzzy_provenance(self):
        profile = self.profile(known_answers=[self.PROJECT_ANSWER])
        code, _, d = self.run_form("About you", "textarea", profile=profile)
        self.assertIsNone(code)
        field = d["fields"][0]
        self.assertEqual(field["status"], "answered")
        self.assertIn("reworded match", field["source"])
        self.assertIn("confidence", field["source"])

    def test_unrelated_new_question_is_not_matched(self):
        # a genuinely new question (never asked before) must still park for the user, never guess
        profile = self.profile(known_answers=[self.PROJECT_ANSWER])
        u = self.unknown("Which role are you interested in?", "label:which role are you interested in",
                         "radio", ["Forward Deployed AI Engineer", "Product Designer (UX/UI)", "Open application"], profile=profile)
        self.assertEqual(u["category"], "unmapped")

    def test_short_common_word_does_not_trivially_match(self):
        # "Name" must not fuzzy-match into an unrelated longer known_answers entry sharing that one word
        profile = self.profile(known_answers=[{
            "key": "team_name_amtello", "patterns": ["name of the team you would like to join"],
            "value": "Platform", "source": "user answer 2026-12-05",
        }])
        self.unknown("Name", "label:name", profile=profile)

    def test_employer_specific_answer_does_not_leak_to_a_differently_worded_question(self):
        # a stored answer written for one employer's generic-sounding phrasing must not satisfy an
        # unrelated question that merely shares a few common words
        profile = self.profile(known_answers=[{
            "key": "role_interested_in_seerbit", "patterns": ["which role are you interested in"],
            "value": "Backend Engineer", "source": "user answer 2026-11-20",
        }])
        u = self.unknown("Which team would you like to join?", "label:which team would you like to join", profile=profile)
        self.assertEqual(u["category"], "unmapped")


class OptionsUnverifiedTests(FactsFormTests):
    """Regression for the audit's FingerprintJS case: a choice field whose options read as empty even
    after the agent's bounded hydration retry (`options_unverified: true`) is a technical extraction
    failure, never a question the user can answer, and never a permanent rejection."""

    def field_unverified(self, label="Country of legal residence", kind="select", required=True, options_unverified=True):
        f = {"label": label, "required": required, "kind": kind, "options": [], "options_unverified": options_unverified}
        return rules.check_form({"fields": [f]}, self.profile())

    def test_unverified_empty_options_is_its_own_category_not_a_question(self):
        code, _, d = self.field_unverified()
        self.assertEqual(code, "SKIPPED_FORM_EXTRACTION_UNVERIFIED")
        u = d["unknown_fields"][0]
        self.assertEqual(u["category"], "options_unverified")
        self.assertFalse(u["resolvable"])
        self.assertFalse(d["all_resolvable"])  # never parked for the user to answer

    def test_unverified_empty_options_optional_field_is_left_blank(self):
        code, _, d = self.field_unverified(required=False)
        self.assertIsNone(code)
        self.assertEqual(d["answers"], {})
        self.assertEqual(d["unknown_fields"], [])

    def test_confirmed_empty_options_without_the_flag_behaves_as_before(self):
        # no options_unverified flag set: an empty-options choice field with no stored answer is the
        # ordinary "unmapped" path (unchanged), not the new technical category
        f = {"label": "Favourite colour", "required": True, "kind": "select", "options": []}
        code, _, d = rules.check_form({"fields": [f]}, self.profile())
        self.assertEqual(code, "SKIPPED_UNKNOWN_MANDATORY_FIELD")
        self.assertEqual(d["unknown_fields"][0]["category"], "unmapped")
        self.assertTrue(d["unknown_fields"][0]["resolvable"])

    def test_unverified_mixed_with_a_real_unknown_keeps_the_mandatory_field_code(self):
        # a genuinely resolvable unknown alongside a technical one must not be masked by the technical code
        fields = [{"label": "Country of legal residence", "required": True, "kind": "select", "options": [], "options_unverified": True},
                  {"label": "Referrer's email", "required": True}]
        code, _, d = rules.check_form({"fields": fields}, self.profile())
        self.assertEqual(code, "SKIPPED_UNKNOWN_MANDATORY_FIELD")
        self.assertFalse(d["all_resolvable"])

    def test_populated_options_after_retry_are_matched_normally(self):
        # once the agent's retry succeeds and real options come back, matching proceeds as usual
        v = self.answer("Are you willing to relocate?", "select", ["Yes", "No"])
        self.assertEqual(v, "Yes")


def _add(name, fn):
    assert not hasattr(FormMappingTests, name), name
    setattr(FormMappingTests, name, fn)


for _label in FABRICATION_LABELS:
    _add("test_fabrication_unknown__" + _slug(_label), (lambda lb: lambda self: self.assertUnknown(lb))(_label))
for _i, (_label, _kind, _opts, _want) in enumerate(POSITIVE_LABELS):
    _add("test_legit_answer__%02d_%s" % (_i, _slug(_label)), (lambda a: lambda self: self.assertAnswer(*a))((_label, _kind, _opts, _want)))


if __name__ == "__main__":
    unittest.main()
