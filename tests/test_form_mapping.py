"""BUILD-SPEC 8F: form mapping must never fabricate an answer. One test per label so failures name the label."""
import copy
import json
import os
import re
import unittest
import unittest.mock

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
        self.assertUnknown("Favourite colour", "select", [])  # a choice field without options cannot be answered
        self.assertAnswer("Phone country code", "select", ["+353", "+44"], "+44")
        self.assertAnswer("Email", "select", ["JANE@example.com"], "JANE@example.com")  # the option's own text is returned

    def test_yes_no_only_from_profile_booleans(self):
        self.assertAnswer("Are you open to working remotely?", "radio", ["Yes", "No"], "Yes")
        self.assertAnswer("Do you currently reside in Nigeria?", "radio", ["Yes", "No"], "Yes")
        for label in ("Do you have a valid passport?", "Are you currently on a notice period?", "Do you have experience with Kubernetes?"):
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

    def test_plain_company_field_is_never_answered_but_parks(self):
        # A broad third_party word ("company") with no other person in the label is the candidate's own question: it is
        # never auto-answered, but it parks the job for /job-search-answers instead of skipping it for good.
        code, _, d = self.run_form("Company name", profile=self.policy_on())
        self.assertEqual(d["answers"], {})
        self.assertEqual(d["unknown_fields"][0]["category"], "unmapped")
        self.assertTrue(d["unknown_fields"][0]["resolvable"])
        self.assertTrue(d["all_resolvable"])

    def test_loose_third_party_words_do_not_make_a_form_unanswerable(self):
        # real labels that used to skip the whole application as "third_party"
        for label in ("Where is your home office?", "What was the company stage of your best project?",
                      "Which location and timezone will you be working from?",
                      "How many years of experience do you have in the role you are applying to?",
                      "Will you require employer sponsorship for a visa or work authorization, either now or in the future?",
                      "We require all colleagues to meet in person 2-4 times a year at company events. Are you willing and able to commit to this?",
                      "Were you referred by a current employee?", "Do you know anyone at our company?"):
            code, _, d = self.run_form(label, profile=self.policy_on())
            for u in d["unknown_fields"]:
                self.assertNotEqual(u["category"], "third_party", label)
                self.assertTrue(u["resolvable"], label)

    def test_another_partys_details_stay_third_party(self):
        for label in ("Hiring manager name", "Emergency contact", "Previous employer's phone", "Company address", "Supervisor email",
                      "Referee first name", "Referrer's email"):
            code, _, d = self.run_form(label, profile=self.policy_on())
            self.assertEqual(d["answers"], {}, label)
            self.assertEqual(d["unknown_fields"][0]["category"], "third_party", label)
            self.assertFalse(d["unknown_fields"][0]["resolvable"], label)

    # ---- referees: answered only from facts.referees, parked when missing
    REFEREES = [{"name": "Ada Example", "email": "ada@example.org", "phone": "+1 555 0100", "address": "1 Example Road, Lagos",
                 "relationship": "Former manager", "company": "Example Corp", "title": "Engineering Manager"},
                {"name": "Bola Sample", "email": "bola@example.org"}]

    def test_referee_fields_without_referees_park_instead_of_skipping(self):
        for label in ("Referee Name 1", "Referee Email 2", "Referee Mobile Number 1", "Referee Address 2"):
            code, _, d = self.run_form(label, profile=self.policy_on())
            u = d["unknown_fields"][0]
            self.assertEqual((d["answers"], u["category"], u["question_key"], u["resolvable"]), ({}, "referee", "references", True), label)
            self.assertTrue(d["all_resolvable"], label)

    def test_referee_fields_are_answered_from_the_profile_referees(self):
        prof = self.profile(facts={"referees": self.REFEREES})
        want = {"Referee Name 1": "Ada Example", "Referee Email 1": "ada@example.org", "Referee Mobile Number 1": "+1 555 0100",
                "Referee Address 1": "1 Example Road, Lagos", "Referee Name 2": "Bola Sample", "Referee Email 2": "bola@example.org",
                "Second referee's e-mail address": "bola@example.org", "Job title of referee 1": "Engineering Manager",
                "Referee 1 position": "Engineering Manager",
                "Reference #1 company": "Example Corp", "Referee relationship to you": "Former manager"}
        fields = [{"label": k, "required": True, "kind": "text"} for k in want]
        code, _, d = rules.check_form({"fields": fields}, prof)
        self.assertEqual((code, d["answers"]), (None, want))
        self.assertTrue(all(f["category"] == "referee" and "facts.referees" in f["source"] for f in d["fields"]))

    def test_a_referee_or_detail_the_profile_lacks_parks_and_is_never_filled_with_the_candidates_own(self):
        prof = self.profile(facts={"referees": self.REFEREES})
        for label in ("Referee Mobile Number 2", "Referee Name 3", "Referee Email 3"):  # no phone for the second, no third referee
            code, _, d = self.run_form(label, profile=prof)
            self.assertEqual(d["answers"], {}, label)
            self.assertEqual((d["unknown_fields"][0]["question_key"], d["unknown_fields"][0]["resolvable"]), ("references", True), label)
        # the candidate's own e-mail/phone/name never lands in a referee field, with or without referees configured
        for prof in (self.profile(), self.profile(facts={"referees": []})):
            for label in ("Referee Email 1", "Referee Name 1", "Reference phone number"):
                code, _, d = self.run_form(label, profile=prof)
                self.assertEqual(d["answers"], {}, label)

    def test_a_repeated_referee_label_is_never_filled(self):
        # review regression: two unnumbered blocks would both get referee 1
        prof = self.profile(facts={"referees": self.REFEREES})
        fields = [{"label": l, "required": True, "kind": "text"} for l in ("Reference name", "Reference email", "Reference name", "Reference email")]
        code, _, d = rules.check_form({"fields": fields}, prof)
        self.assertEqual(d["answers"], {})
        self.assertEqual({u["question_key"] for u in d["unknown_fields"]}, {"references"})
        code, _, d = self.run_form("Referee title", profile=prof)  # may be an honorific: not answered with a job title
        self.assertEqual(d["answers"], {})

    def test_optional_or_non_text_referee_fields_are_not_filled(self):
        prof = self.profile(facts={"referees": self.REFEREES})
        code, _, d = rules.check_form({"fields": [{"label": "Referee Email 1", "required": False, "kind": "text"}]}, prof)
        self.assertEqual((code, d["answers"], d["blank_optional"]), (None, {}, ["Referee Email 1"]))
        code, _, d = self.run_form("Please upload a file containing 2-3 professional references", "file", profile=prof)
        self.assertEqual(d["answers"], {})  # an upload is never produced from the profile
        code, _, d = self.run_form("Please list two professional references", "textarea", profile=prof)
        self.assertEqual((d["answers"], d["unknown_fields"][0]["question_key"]), ({}, "references"))  # free-form: parked, not composed
        code, _, d = self.run_form("Referee relationship to you", "select", ["Manager", "Colleague"], profile=prof)
        self.assertEqual((d["answers"], d["unknown_fields"][0]["resolvable"]), ({}, False))  # a choice is never guessed

    # ---- self-identification: decline when possible, the user's stated answer when not, otherwise parked
    def test_required_self_identification_without_a_decline_option_parks_per_topic(self):
        for label, opts, key in (("Gender", ["Male", "Female"], "eeo:gender"), ("Sex", ["Male", "Female", "Other"], "eeo:gender"),
                                 ("Pronouns", ["Him/Mr.", "Her/Ms."], "eeo:pronouns"), ("What is your gender identity?", ["Man", "Woman"], "eeo:gender"),
                                 ("Veteran Status", ["I am a veteran", "I am not a veteran"], "eeo:veteran"),
                                 ("Please indicate your race or ethnicity", ["Asian", "Black or African", "White / European"], "eeo:ethnicity")):
            u = self.unknown(label, key, "select", opts, category="eeo")
            self.assertTrue(u["resolvable"], label)
        # anything that is not the bare question (several topics, a yes/no question, a sentence) stays as it was: never parked
        for label, opts in (("Gender and ethnicity", ["A", "B"]), ("Self-identification", ["A", "B"]), ("Veteran Status", ["Yes", "No"]),
                            ("Do you have a disability?", ["Yes", "No"]), ("Are you the spouse of a military service member?", ["Yes", "No"])):
            self.assertFalse(self.unknown(label, "eeo", "select", opts, category="eeo")["resolvable"], label)

    def test_a_stated_self_identification_never_answers_a_different_question(self):
        # review regression: the value is a statement about the person; a label that only contains the word is another question
        prof = self.profile(facts={"self_identification": {"disability": ["Yes", "I have a disability"], "veteran": "No", "gender": "Male",
                                                           "ethnicity": "No"}})
        for label, kind, opts in (
                ("Describe your experience building tools for users with disabilities", "textarea", None),
                ("Is gender equality important to you? Tell us about it", "textarea", None),
                ("Have you worked on accessibility for people with a disability?", "radio", ["Yes", "No"]),
                ("Do you require any accommodations due to a disability?", "radio", ["Yes", "No"]),
                ("Do you have a disability or health condition that requires adjustments at interview?", "radio", ["Yes", "No"]),
                ("Do you have any military service obligations that may affect your availability?", "radio", ["Yes", "No"]),
                ("Are you the spouse of a military service member?", "radio", ["Yes", "No"]),
                ("Are you Hispanic or Latino?", "radio", ["Yes", "No"]),
                ("Do you have a disability?", "radio", ["Yes", "No"]),
                ("Gender", "textarea", None)):
            code, _, d = self.run_form(label, kind, opts, profile=prof)
            self.assertEqual(d["answers"], {}, label)

    def test_every_way_of_declining_beats_the_stated_answer(self):
        prof = self.profile(facts={"self_identification": {"gender": "Male"}})
        for decline in ("I do not want to answer", "I don't want to answer", "Not specified", "No answer", "Undisclosed", "I prefer to not answer",
                        "Opt out", "Prefer not to say", "Decline to self-identify", "I'd rather not say", "Choose not to disclose"):
            code, _, d = self.run_form("Gender", "select", ["Male", "Female", decline], profile=prof)
            self.assertEqual((code, d["answers"]), (None, {"Gender": decline}), decline)

    def test_decline_option_always_wins_over_a_stated_answer(self):
        prof = self.profile(facts={"self_identification": {"gender": "Male"}})
        code, _, d = self.run_form("Gender", "select", ["Male", "Female", "Prefer not to say"], profile=prof)
        self.assertEqual((code, d["answers"]), (None, {"Gender": "Prefer not to say"}))
        code, _, d = rules.check_form({"fields": [{"label": "Gender", "required": False, "kind": "select", "options": ["Male", "Female"]}]}, prof)
        self.assertEqual((code, d["answers"]), (None, {}))  # optional: left blank, nothing disclosed

    def test_stated_self_identification_answers_a_required_question_with_no_decline_option(self):
        prof = self.profile(facts={"self_identification": {"gender": "male", "pronouns": ["he/him", "Him/Mr."]}})
        code, _, d = self.run_form("Gender", "select", ["Male", "Female"], profile=prof)
        self.assertEqual((code, d["answers"]), (None, {"Gender": "Male"}))
        self.assertIn("facts.self_identification.gender", d["fields"][0]["source"])
        code, _, d = self.run_form("Pronouns", "select", ["Him/Mr.", "Her/Ms."], profile=prof)
        self.assertEqual(d["answers"], {"Pronouns": "Him/Mr."})
        code, _, d = self.run_form("What are your pronouns?", "text", profile=prof)
        self.assertEqual(d["answers"], {"What are your pronouns?": "he/him"})
        # a stated value that is none of the options is never forced onto one
        u = self.unknown("Gender", "eeo:gender:options", "select", ["Man", "Woman"], category="eeo", profile=prof)
        self.assertTrue(u["resolvable"])
        # other topics the user did not state are still asked, never inferred
        u = self.unknown("Disability Status", "eeo:disability", "select", ["I have a disability", "I do not have a disability"], category="eeo", profile=prof)
        self.assertTrue(u["resolvable"])

    def test_essay_prompts_hidden_by_third_party_words_are_narratives(self):
        for label in ("Please share your reason for applying for this position.",
                      "What measurable results have you achieved in your previous role or personal projects?",
                      "Why did you apply to our company?"):
            code, _, d = self.run_form(label, "textarea", profile=self.policy_on())
            self.assertEqual([g["label"] for g in d["generate"]], [label.rstrip("*").strip()], label)
            self.assertEqual(d["unknown_fields"], [], label)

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
        self.unknown("Previous employer's phone", "third_party")
        u = self.unknown("Previous employer", "label:previous employer")  # the candidate's own history: asked, never guessed
        self.assertTrue(u["resolvable"])
        self.assertEqual(self.answer("Please list your most recent Employer here."), "Example Corp")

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
        for label, key in (("Expected salary in euros", "EUR"), ("Expected salary in Kenyan shillings", "KES"), ("Expected salary in Indian rupees", "INR"), ("Expected salary in rupees", "Rs"),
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
        self.assertTrue(self.unknown("Gender", "eeo:gender", "select", ["Male", "Female"], category="eeo")["resolvable"])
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
        u = self.unknown("Which team are you interested in?", "label:which team are you interested in",
                         "radio", ["Forward Deployed AI Engineer", "Product Designer (UX/UI)", "Open application"], profile=profile)
        self.assertEqual(u["category"], "unmapped")

    def test_short_common_word_does_not_trivially_match(self):
        # "Name" must not fuzzy-match into an unrelated longer known_answers entry sharing that one word
        profile = self.profile(known_answers=[{
            "key": "team_name_amtello", "patterns": ["name of the team you would like to join"],
            "value": "Platform", "source": "user answer 2026-12-05",
        }])
        self.unknown("Name", "label:name", profile=dict(profile, identity={}))  # identity-derived answers would otherwise answer "Name"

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

    def field_unverified(self, label="Preferred office mascot", kind="select", required=True, options_unverified=True):
        f = {"label": label, "required": required, "kind": kind, "options": [], "options_unverified": options_unverified}
        return rules.check_form({"fields": [f]}, self.profile())

    def test_unverified_empty_options_is_its_own_category_not_a_question(self):
        code, _, d = self.field_unverified()
        self.assertEqual(code, "SKIPPED_FORM_EXTRACTION_UNVERIFIED")
        u = d["unknown_fields"][0]
        self.assertEqual(u["category"], "options_unverified")
        self.assertFalse(u["resolvable"])
        self.assertFalse(d["all_resolvable"])  # never parked for the user to answer

    def test_unverified_options_next_to_answerable_unknowns_is_a_retry_not_a_rejection(self):
        # PayPay case: unread dropdowns plus a question the user could answer used to be a permanent skip
        fields = [{"label": "Preferred office mascot", "required": True, "kind": "select", "options": [], "options_unverified": True},
                  {"label": "Favourite colour", "required": True, "kind": "text"}]
        code, _, d = rules.check_form({"fields": fields}, self.profile())
        self.assertEqual(code, "SKIPPED_FORM_EXTRACTION_UNVERIFIED")
        self.assertFalse(d["all_resolvable"])  # a half-read form is never parked

    def test_unverified_options_next_to_a_truly_unanswerable_field_stays_a_permanent_skip(self):
        fields = [{"label": "Preferred office mascot", "required": True, "kind": "select", "options": [], "options_unverified": True},
                  {"label": "Emergency contact phone", "required": True, "kind": "text"}]
        code, _, d = rules.check_form({"fields": fields}, self.profile())
        self.assertEqual(code, "SKIPPED_UNKNOWN_MANDATORY_FIELD")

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
        fields = [{"label": "Preferred office mascot", "required": True, "kind": "select", "options": [], "options_unverified": True},
                  {"label": "Referrer's email", "required": True}]
        code, _, d = rules.check_form({"fields": fields}, self.profile())
        self.assertEqual(code, "SKIPPED_UNKNOWN_MANDATORY_FIELD")
        self.assertFalse(d["all_resolvable"])

    def test_populated_options_after_retry_are_matched_normally(self):
        # once the agent's retry succeeds and real options come back, matching proceeds as usual
        v = self.answer("Are you willing to relocate?", "select", ["Yes", "No"])
        self.assertEqual(v, "Yes")


class DerivedAnswersTests(unittest.TestCase):
    """Identity/location/link/education answers come from the profile itself; built-in categories need no setup."""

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

    def unknown(self, label, key, kind="text", options=None, **kw):
        code, _, d = self.run_form(label, kind, options, **kw)
        self.assertEqual(d["answers"], {}, (label, d["answers"]))
        self.assertEqual(len(d["unknown_fields"]), 1, (label, d))
        self.assertEqual(d["unknown_fields"][0]["question_key"], key, d["unknown_fields"][0])
        return d["unknown_fields"][0]

    # ---- labels from real forms
    def test_real_form_labels(self):
        gh, loc = "https://github.com/janedoe-example", "Lagos, Nigeria"
        for label, want in (
            ("GitHub account", gh), ("GitHub profile URL", gh), ("Link to your GitHub", gh),
            ("Location (city/country)", loc), ("Where are you currently based (City, State if applicable, Country)", loc),
            ("Where do you live currently?", loc), ("Current city and country", loc), ("City, Country", loc),
            ("Country of residence", "Nigeria"), ("What country do you live in?", "Nigeria"), ("Home country", "Nigeria"),
            ("How many years experience do you have ?", "7"), ("Years of relevant experience", "7"),
            ("How many years of relevant experience do you have?", "7"),
            ("What time zone are you primarily working from?", "Africa/Lagos (UTC+1)"),
            ("Time zone", "Africa/Lagos (UTC+1, WAT)"),  # the fixture's own known answer wins over the derived one
            ("Are you open to working hybrid?", "Yes"),
        ):
            self.assertEqual(self.answer(label), want, label)

    def test_github_username_is_not_answered_with_the_url(self):
        self.assertEqual(self.answer("GitHub username"), "janedoe-example")

    def test_work_authorization_in_country_of_residence(self):
        label = "Are you legally authorized to work in your country of residence?"
        self.assertEqual(self.answer(label, "radio", ["Yes", "No"]), "Yes")
        elsewhere = self.profile(location=dict(self.base["location"], country="Germany", country_iso2="DE"))
        self.unknown(label, "work_authorization", "radio", ["Yes", "No"], profile=elsewhere)
        complete = copy.deepcopy(elsewhere)
        complete["facts"]["work_authorization"]["complete"] = True
        self.assertEqual(self.answer(label, "radio", ["Yes", "No"], profile=complete), "No")

    def test_sponsorship_needs_complete_authorization_list(self):
        us = "Do you currently require sponsorship to work in the United States?"
        self.unknown(us, "visa_sponsorship", "radio", ["Yes", "No"])
        done = self.profile()
        done["facts"]["work_authorization"]["complete"] = True
        self.assertEqual(self.answer(us, "radio", ["Yes", "No"], profile=done), "Yes")
        self.assertEqual(self.answer("Do you require sponsorship to work in Nigeria?", "radio", ["Yes", "No"], profile=done), "No")
        self.assertEqual(self.answer("Do you require sponsorship for an H-1B visa?", "radio", ["Yes", "No"], profile=done), "Yes")
        self.assertEqual(self.answer("Are you currently requiring sponsorship in the US?", "radio", ["Yes", "No"], profile=done), "Yes")
        # common ATS phrasings that name the visa class instead of the country
        for label in ("Will you now or in the future require H-1B sponsorship?", "Do you require H-1B visa sponsorship?",
                      "Will you now or in the future require sponsorship for employment visa status (e.g., H-1B visa status)?"):
            self.assertEqual(self.answer(label, "radio", ["Yes", "No"], profile=done), "Yes")
        # no country: the role's country decides (see SponsorshipAndFactsTests); other-person or negated phrasing stays unknown
        for label in ("Would you require sponsorship for anyone else to work in the United States?",
                      "Have you never required sponsorship to work in the United States?"):
            self.unknown(label, "visa_sponsorship", "radio", ["Yes", "No"], profile=done)
        # complete=false/absent never answers
        done["facts"]["work_authorization"]["complete"] = False
        self.unknown(us, "visa_sponsorship", "radio", ["Yes", "No"], profile=done)

    def test_authorisation_for_unlisted_country_is_no_only_when_complete(self):
        label = "Are you legally authorized to work in the United States?"
        self.unknown(label, "work_authorization", "radio", ["Yes", "No"])
        done = self.profile()
        done["facts"]["work_authorization"]["complete"] = True
        self.assertEqual(self.answer(label, "radio", ["Yes", "No"], profile=done), "No")
        self.assertEqual(self.answer("Are you legally authorized to work in Nigeria?", "radio", ["Yes", "No"], profile=done), "Yes")

    def test_timezone_commitment_wording_stays_unknown(self):
        for label in ("Can you overlap at least 4 hours with US Pacific Time zone?", "What time zone are you in and can you work EST hours?"):
            u = self.unknown(label, "timezone_commitment")
            self.assertEqual(u["category"], "timezone_commitment")

    def test_timezone_choice_field(self):
        label = "What time zone are you primarily working from?"
        self.assertEqual(self.answer(label, "select", ["America/New_York", "Africa/Lagos", "Asia/Tokyo"]), "Africa/Lagos")
        self.assertEqual(self.answer(label, "select", ["(UTC-05:00) Eastern", "(UTC+01:00) West Africa", "(UTC+09:00) Tokyo"]), "(UTC+01:00) West Africa")
        self.unknown(label, "timezone_commitment:options", "select", ["Eastern", "Pacific"])
        self.assertEqual(self.answer("Time zone", "select", ["GMT+1", "GMT+2"]), "GMT+1")

    def test_pick_timezone_option(self):
        pick = rules._pick_timezone_option
        self.assertEqual(pick("Africa/Lagos", 1, ["Europe/Paris", "africa/lagos (WAT)"]), "africa/lagos (WAT)")
        for opt in ("UTC+1", "UTC+01:00", "GMT+1", "GMT+01:00", "(GMT+01:00) West Africa"):
            self.assertEqual(pick("Africa/Lagos", 1, ["UTC+2", opt, "UTC-1"]), opt, opt)
        self.assertIsNone(pick("Africa/Lagos", 1, ["UTC+10", "UTC+11"]))      # +1 is not +10
        self.assertEqual(pick("America/New_York", -5, ["UTC-5", "UTC+5"]), "UTC-5")
        self.assertEqual(pick("Asia/Kolkata", 5.5, ["UTC+05:30", "UTC+05:00"]), "UTC+05:30")
        self.assertIsNone(pick("Africa/Lagos", 1, ["UTC+1", "GMT+1"]))        # two candidates
        self.assertIsNone(pick("Africa/Lagos", 1, ["Eastern", "Pacific"]))    # none
        self.assertEqual(pick("Africa/Lagos", 1, ["Africa/Lagos", "Africa/Kinshasa (UTC+1)"]), "Africa/Lagos")
        self.assertIsNone(pick(None, None, ["UTC+1"]))

    # ---- applied role
    def test_applied_role_labels(self):
        for label in ("Which role?", "Position applying for", "Position applied for", "Role you are applying for", "Desired position",
                      "Which position are you applying for?", "Job title applying for", "Position of interest"):
            u = self.unknown(label, "applied_role")
            self.assertEqual(u["category"], "applied_role", label)
            self.assertTrue(u["resolvable"])
            self.assertEqual(self.answer(label, job_title="Senior Backend Engineer"), "Senior Backend Engineer", label)
        code, _, d = self.run_form("Position applying for", job_title="Senior Backend Engineer")
        self.assertEqual(d["fields"][0]["source"], "vacancy title")
        # still unknown (never the vacancy title) when it is not the role question
        self.unknown("Which location are you applying for?", "label:which location are you applying for")

    def test_applied_role_choice_field(self):
        opts = ["Frontend Engineer", "Senior Backend Engineer", "Designer"]
        self.assertEqual(self.answer("Which role?", "select", opts, job_title="senior backend engineer"), "Senior Backend Engineer")
        self.unknown("Which role?", "applied_role:options", "select", opts, job_title="Designer (Remote)")  # no containment matching
        self.unknown("Which role?", "applied_role:options", "select", opts, job_title="Backend")
        self.unknown("Which role?", "applied_role:options", "select", opts, job_title="Product Manager")
        self.unknown("Which role?", "applied_role:options", "select", ["Backend Engineer", "Senior Backend Engineer"], job_title="Backend")
        self.unknown("Which role?", "applied_role", "select", opts)
        code, _, d = self.run_form("Which role?", required=False)
        self.assertIsNone(code)
        self.assertEqual(d["blank_optional"], ["Which role?"])

    # ---- consent
    def test_consent_mentioning_the_company_is_a_declaration_not_third_party(self):
        for label in ("I consent to the Company processing my personal data for recruitment purposes",
                      "I agree that the company may retain my data (GDPR)"):
            code, _, d = self.run_form(label, "checkbox")
            self.assertIsNone(code, (label, d["unknown_fields"]))
            self.assertEqual(d["fields"][0]["category"], "consent_declaration")
        # a person-related consent stays third_party
        self.unknown("I consent to the recruiter sharing my data", "third_party", "checkbox")

    # ---- merge
    def test_user_entry_with_same_key_and_value_gets_the_union_of_patterns(self):
        url = self.base["links"]["github"]
        user = [{"key": "github", "patterns": ["my code"], "value": url, "source": "user"}]
        merged = rules.merge_known_answers(user, rules.derived_known_answers(self.base))
        self.assertEqual(merged[0]["key"], "github")
        self.assertEqual(merged[0]["patterns"][0], "my code")
        self.assertIn(rules._P_GITHUB[0], merged[0]["patterns"])
        self.assertEqual(sum(1 for e in merged if e["key"] == "github"), 1)
        prof = self.profile(known_answers=user)
        self.assertEqual(self.answer("My code", profile=prof), url)
        self.assertEqual(self.answer("GitHub", profile=prof), url)

    def test_user_entry_with_same_key_and_different_value_shadows_the_derived_one(self):
        user = [{"key": "github", "patterns": ["my code"], "value": "https://github.com/other", "source": "user"}]
        merged = rules.merge_known_answers(user, rules.derived_known_answers(self.base))
        self.assertEqual([e["value"] for e in merged if e["key"] == "github"], ["https://github.com/other"])
        prof = self.profile(known_answers=user)
        self.assertEqual(self.answer("My code", profile=prof), "https://github.com/other")
        self.unknown("GitHub", "label:github", profile=prof)
        # user entries come first, derived ones after
        self.assertEqual(merged[0]["key"], "github")
        self.assertEqual(self.answer("City", profile=prof), "Lagos")

    def test_derived_entries_skip_missing_values(self):
        p = self.profile(links={"linkedin": "", "github": None}, known_answers=[])
        keys = {e["key"] for e in rules.derived_known_answers(p)}
        self.assertNotIn("github", keys)
        self.assertNotIn("linkedin", keys)
        self.assertNotIn("github_username", keys)
        self.assertIn("first_name", keys)
        p["location"].pop("city")
        self.assertNotIn("city", {e["key"] for e in rules.derived_known_answers(p)})
        q = self.profile(work_preferences={"relocation": "maybe"})
        self.assertNotIn("willing_to_relocate", {e["key"] for e in rules.derived_known_answers(q)})

    def test_derived_education_and_location_extras(self):
        d = {e["key"]: e["value"] for e in rules.derived_known_answers(self.base)}
        self.assertEqual(d["highest_education"], "BSc Computer Science, Example University")
        self.assertEqual(d["field_of_study"], "Computer Science")
        self.assertEqual(d["school"], "Example University")
        self.assertEqual(d["graduation_year_bachelor"], "2018")
        self.assertEqual(d["timezone"], "Africa/Lagos (UTC+1)")
        self.assertNotIn("state", d)
        self.assertNotIn("address", d)
        edu = [dict(self.base["education"][0], qualification="MBA in Finance", year=None)]
        d2 = {e["key"]: e["value"] for e in rules.derived_known_answers(self.profile(education=edu))}
        self.assertEqual(d2["field_of_study"], "Finance")
        self.assertNotIn("graduation_year_bachelor", d2)
        loc = dict(self.base["location"], state="Lagos State", address="1 Marina Road", postal_code="100001")
        d3 = {e["key"]: e["value"] for e in rules.derived_known_answers(self.profile(location=loc))}
        self.assertEqual((d3["state"], d3["address"], d3["postal_code"]), ("Lagos State", "1 Marina Road", "100001"))

    def test_resides_in_home_country_is_built_from_the_profile(self):
        p = self.profile(known_answers=[])
        self.assertEqual(self.answer("Do you currently live in Nigeria?", "radio", ["Yes", "No"], profile=p), "Yes")
        self.assertEqual(self.answer("Are you based in Lagos, Nigeria?", "radio", ["Yes", "No"], profile=p), "Yes")
        p["unknown_patterns"] = [e for e in p["unknown_patterns"] if not e["category"].startswith("residence_outside")]  # built-in only
        # superseded (second pass): a plain yes/no about places that all resolve to countries/states/blocs and exclude the home country is a certain No
        for label in ("Do you currently live in Kenya?", "Are you currently based in Germany?"):
            self.assertEqual(self.answer(label, "radio", ["Yes", "No"], profile=p), "No", label)
        for label in ("Are you a resident of the United States?", "Do you currently live in Kenya or plan to?", "Do you live in a city called Nairobi?"):
            self.unknown(label, "residence_outside_home", "radio", ["Yes", "No"], profile=p)

    def test_empty_known_answers_still_answers_the_basics(self):
        p = self.profile(known_answers=[])
        for label, kind, opts, want in (
            ("First name", "text", None, "Jane"), ("Email", "text", None, "jane@example.com"), ("Phone", "text", None, "+44 7700 900123"),
            ("City", "text", None, "Lagos"), ("Country", "text", None, "Nigeria"), ("Location", "text", None, "Lagos, Nigeria"),
            ("LinkedIn Profile", "text", None, "https://www.linkedin.com/in/jane-doe-example/"),
            ("GitHub", "text", None, "https://github.com/janedoe-example"), ("Portfolio URL", "text", None, "https://janedoe.example.com/"),
            ("Total years of professional experience", "text", None, "7"), ("Are you willing to relocate?", "radio", ["Yes", "No"], "Yes"),
            ("Resume/CV", "file", None, "<CV>"), ("How did you hear about us?", "text", None, "<SOURCE>"),
            ("Time zone", "text", None, "Africa/Lagos (UTC+1)"),
        ):
            self.assertEqual(self.answer(label, kind, opts, profile=p), want, label)

    # ---- narratives and cover letters
    def test_about_you_is_a_narrative(self):
        self.unknown("About you", "narrative", "textarea")
        on = self.profile(answers_policy={"generate_narratives": True})
        code, _, d = self.run_form("About you", "textarea", profile=on)
        self.assertIsNone(code)
        self.assertEqual([g["label"] for g in d["generate"]], ["About you"])
        for label in ("Introduce yourself", "Short bio"):
            self.assertEqual(self.run_form(label, "textarea", profile=on)[2]["fields"][0]["status"], "generate", label)

    def test_cover_letter_is_generated_only_when_narratives_are_allowed(self):
        self.unknown("Cover letter", "cover_letter", "textarea")
        on = self.profile(answers_policy={"generate_narratives": True})
        code, _, d = self.run_form("Cover letter", "textarea", profile=on)
        self.assertIsNone(code)
        self.assertEqual(d["fields"][0]["status"], "generate")
        self.assertEqual(d["fields"][0]["question_key"], "narrative")
        self.assertEqual([g["label"] for g in d["generate"]], ["Cover letter"])
        # optional stays blank, a file upload is never generated
        code, _, d = self.run_form("Cover letter", "textarea", required=False, profile=on)
        self.assertEqual(d["blank_optional"], ["Cover letter"])
        code, _, d = self.run_form("Cover letter", "file", profile=on)
        self.assertEqual(d["generate"], [])
        self.assertEqual(code, "SKIPPED_UNKNOWN_MANDATORY_FIELD")

    # ---- technology years
    def test_domain_skill_years_from_titles_are_capped_at_total_experience(self):
        exp = [
            {"name": "A", "kind": "employment", "title": "Full-Stack Developer", "start": "2010-01", "end": "2014-01", "technologies": []},
            {"name": "B", "kind": "employment", "title": "Front End Engineer", "start": "2019-01", "end": "2021-01", "technologies": []},
            {"name": "C", "kind": "contract", "title": "Backend Contractor", "start": "2021-01", "end": "2021-06", "technologies": []},
            {"name": "D", "kind": "employment", "title": "DevOps Engineer", "start": "2022-01", "end": "present", "technologies": []},
        ]
        p = self.profile(experience=exp, facts=dict(self.base["facts"], skill_years={"devops": 2}))
        with unittest.mock.patch.dict(os.environ, {"JOBSEARCH_TODAY": "2026-12"}):
            sy = rules.merged_facts(p)["skill_years"]
            self.assertEqual(sy["fullstack"], 4)
            self.assertEqual(sy["frontend"], 2)
            self.assertNotIn("backend", sy)         # 5 months
            self.assertEqual(sy["devops"], 2)       # facts.skill_years overrides the derived 4 (capped at 7 anyway)
            self.assertEqual(self.answer("Years of full-stack experience", profile=p), "4")
            self.assertEqual(self.answer("How many years of front-end experience do you have?", profile=p), "2")
            self.unknown("Years of back end experience", "skill_years:backend", profile=p)
            capped = dict(p, years_experience=3)
            self.assertEqual(rules.merged_facts(capped)["skill_years"]["fullstack"], 3)
            self.assertEqual(self.answer("Years of full stack development experience", profile=capped), "3")
            # a technology named in the CV is never overridden by the title-derived span
            exp[1]["technologies"] = ["Frontend"]
            exp[1]["end"] = "2019-07"
            self.assertNotIn("frontend", rules.merged_facts(p)["skill_years"])
            exp[1]["end"] = "2021-01"
            exp[1]["technologies"] = ["Front-End"]
            exp[1]["start"] = "2020-01"
            self.assertEqual(rules.merged_facts(p)["skill_years"]["frontend"], 1)

    def test_fullstack_label_without_recorded_years_is_keyed_per_domain(self):
        u = self.unknown("Years of full-stack experience", "skill_years:fullstack")
        self.assertEqual(u["category"], "years_experience_technology")
        self.assertEqual(self.unknown("Years of frontend experience", "skill_years:frontend")["category"], "years_experience_technology")


def _add(name, fn):
    assert not hasattr(FormMappingTests, name), name
    setattr(FormMappingTests, name, fn)


for _label in FABRICATION_LABELS:
    _add("test_fabrication_unknown__" + _slug(_label), (lambda lb: lambda self: self.assertUnknown(lb))(_label))
for _i, (_label, _kind, _opts, _want) in enumerate(POSITIVE_LABELS):
    _add("test_legit_answer__%02d_%s" % (_i, _slug(_label)), (lambda a: lambda self: self.assertAnswer(*a))((_label, _kind, _opts, _want)))


class AuditFixTests(unittest.TestCase):
    """Regressions: single-country work-auth capture, tech over domain years, exact-only derived answers, job-title options, hybrid/remote."""

    # reuse the DerivedAnswersTests helpers without re-running its tests
    setUpClass = DerivedAnswersTests.__dict__["setUpClass"]
    profile, answer, unknown, run_form = (DerivedAnswersTests.profile, DerivedAnswersTests.answer, DerivedAnswersTests.unknown,
                                          DerivedAnswersTests.run_form)

    def facts_profile(self, countries, complete=True):
        p = self.profile()
        p["facts"] = dict(p.get("facts") or {}, work_authorization={"countries": countries, "complete": complete})
        return p

    def test_work_auth_alternatives_and_regions_are_unknown(self):
        yn = ["Yes", "No"]
        p = self.facts_profile(["FR"])
        for label in ("Are you authorized to work in the country in which you reside or the US?",
                      "Are you authorized to work in the EU or the UK?", "Are you authorized to work in the EU?",
                      "Are you authorized to work in Europe?", "Are you authorized to work in France or Germany?",
                      "Are you authorized to work in France/Germany?", "Are you authorized to work in the EEA?"):
            self.unknown(label, "work_authorization", "radio", yn, profile=p)
        self.assertEqual(self.answer("Are you authorized to work in France?", "radio", yn, profile=p), "Yes")
        self.assertEqual(self.answer("Are you authorized to work in the United Kingdom?", "radio", yn, profile=p), "No")

    def test_sponsorship_alternatives_are_not_answered(self):
        p = self.facts_profile(["FR"])
        for label in ("Do you require sponsorship to work in the EU or the UK?", "Do you require sponsorship to work in the EU?",
                      "Will you require sponsorship in France or the US?"):
            code, _, d = self.run_form(label, "radio", ["Yes", "No"], profile=p)
            self.assertEqual(d["answers"], {}, label)
        self.assertEqual(self.answer("Do you require sponsorship to work in France?", "radio", ["Yes", "No"], profile=p), "No")

    def test_domain_label_with_technology(self):
        for label in ("Years of frontend experience using Vue", "Years of front end experience with React",
                      "Years of full stack experience with Python"):
            techs = rules._label_techs(rules.norm_label(label))
            self.assertEqual(len(techs), 1, label)
            self.assertNotIn(techs[0], ("frontend", "fullstack"), label)
        self.assertEqual(rules._label_techs("years of front end experience with react"), ["react"])
        self.assertEqual(rules._label_techs("years of frontend experience"), ["frontend"])
        code, _, d = self.run_form("Years of frontend experience using Vue")
        self.assertEqual(d["answers"], {})
        self.assertNotIn(d["unknown_fields"][0]["question_key"], ("skill_years:frontend", "skill_years:fullstack"))
        self.assertEqual(self.answer("Years of full stack experience with Python"), "3")  # python's own skill_years, not the domain years

    def test_derived_answers_are_exact_only(self):
        for label in ("Field of study (Master's)", "Second field of study", "Minor field of study", "Preferred city of residence",
                      "Father's given name", "Father's home country", "Willingness to relocate at your own expense"):
            code, _, d = self.run_form(label, profile=self.profile(known_answers=[]))  # only derived entries, no user-authored ones
            self.assertEqual(d["answers"], {}, (label, d["answers"]))
        # the exact derived label still answers
        self.assertEqual(self.answer("Field of study", profile=self.profile(known_answers=[])), "Computer Science")

    def test_job_title_option_exact_only(self):
        pick = rules._pick_job_title_option
        self.assertIsNone(pick("Internal Tools Engineer", ["Intern", "Designer"]))
        self.assertIsNone(pick("Frontend Engineer", ["Senior Frontend Engineer", "Designer"]))
        self.assertIsNone(pick("Senior Frontend Engineer", ["Frontend Engineer"]))
        self.assertIsNone(pick("Staff Frontend Engineer (React)", ["Frontend Engineer"]))
        self.assertEqual(pick("Senior Frontend Engineer", ["Frontend Engineer", "Senior Frontend Engineer"]), "Senior Frontend Engineer")
        self.assertEqual(pick("frontend  engineer", ["Frontend Engineer"]), "Frontend Engineer")

    def test_open_to_hybrid_and_remote_role(self):
        yn = ["Yes", "No"]
        for label in ("Are you open to a hybrid role?", "Are you willing to work hybrid?", "Are you comfortable with a hybrid arrangement?"):
            self.assertEqual(self.answer(label, "radio", yn), "Yes", label)
        self.assertEqual(self.answer("Are you open to a remote role?", "radio", yn), "Yes")
        self.assertEqual(self.answer("Are you open to a remote role?", "radio", yn), "Yes")


class EasyAnswerCoverageTests(unittest.TestCase):
    """Deterministic coverage of common easy questions (synthetic fixture profile, never the real one)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(FIXTURE_CONFIG, "candidate-profile.json"), encoding="utf-8") as fh:
            base = json.load(fh)
        base["answers_policy"] = {"generate_narratives": True}
        base["years_experience"] = 7
        base["experience"] = [
            {"name": "Example Corp", "kind": "employment", "cvs": ["generalist"], "title": "Frontend Developer", "start": "2021-03", "end": "present",
             "technologies": ["React", "Node.js"]},
            {"name": "Acme Labs", "kind": "employment", "cvs": ["generalist"], "title": "Frontend Developer, later Full Stack Developer",
             "start": "2018-03", "end": "2021-03", "technologies": ["TypeScript", "AWS"]},
        ]
        base["facts"] = {
            "expected_compensation": {"amount": 4000, "currency": "USD", "period": "month"},
            "work_authorization": {"countries": ["NG"], "complete": True},
            "over_18": True, "willing_to_travel": True, "standard_hours_ok": True,
            "skills": [{"name": "Full-stack", "years": 1}, {"name": "Backend", "years": 1}, {"name": "React"}, {"name": "TypeScript"},
                       {"name": "Jest"}, {"name": "Playwright"}],
        }
        cls.base = base
        cls._env = unittest.mock.patch.dict(os.environ, {"JOBSEARCH_TODAY": "2026-12"})
        cls._env.start()

    @classmethod
    def tearDownClass(cls):
        cls._env.stop()

    def run_form(self, label, kind="text", options=None, profile=None, **form):
        f = {"label": label, "required": True, "kind": kind}
        if options is not None:
            f["options"] = options
        return rules.check_form(dict(form, fields=[f]), profile or self.base)

    def answer(self, label, kind="text", options=None, **kw):
        code, _, d = self.run_form(label, kind, options, **kw)
        self.assertIsNone(code, (label, d["unknown_fields"]))
        self.assertEqual(len(d["answers"]), 1, (label, d))
        return list(d["answers"].values())[0]

    def assertUnknown(self, label, kind="text", options=None, profile=None, **kw):
        code, _, d = self.run_form(label, kind, options, profile=profile, **kw)
        self.assertEqual(d["answers"], {}, (label, d["answers"]))
        self.assertTrue(d["unknown_fields"], label)
        return d

    YN = ["Yes", "No"]

    def test_link_and_name_phrasings(self):
        self.assertEqual(self.answer("Please provide a link to your LinkedIn profile, if available:"), "https://www.linkedin.com/in/jane-doe-example/")
        self.assertEqual(self.answer("Please leave your GitHub or portfolio link if you have one:"), "https://janedoe.example.com/")
        self.assertEqual(self.answer("First Name & Surname"), "Jane Doe")

    def test_location_and_country_phrasings(self):
        self.assertEqual(self.answer("Where are you located? (city and country)"), "Lagos, Nigeria")
        self.assertEqual(self.answer("From which country will you work?"), "Nigeria")
        self.assertEqual(self.answer("Considering this is a remote role, from which country will you be working?"), "Nigeria")
        self.assertEqual(self.answer("Location", "select", ["Berlin, Germany", "Lagos, Nigeria"]), "Lagos, Nigeria")
        self.assertEqual(self.answer("Location", "select", ["Berlin, Germany", "Lagos, Lagos State, Nigeria"]), "Lagos, Lagos State, Nigeria")
        self.assertEqual(self.answer("From which country will you work?", "select", ["Berlin, Germany", "Lagos, Lagos, Nigeria"]), "Lagos, Lagos, Nigeria")
        self.assertUnknown("Location", "select", ["Berlin, Germany", "Paris, France"])

    def test_phone_country_picker_options(self):
        for opts in (["Niger +227", "Nigeria +234", "Norway +47"], ["+227 Niger", "+234 Nigeria"], ["Niger (+227)", "\U0001F1F3\U0001F1EC Nigeria (+234)"]):
            self.assertIn("Nigeria", self.answer("Country", "select", opts), opts)

    def test_expected_salary_variants(self):
        self.assertEqual(self.answer("Expected Gross monthly salary in USD"), "4000")
        self.assertEqual(self.answer("What is your expected annual salary for this role? (in USD)"), "48000")
        self.assertEqual(self.answer("Expected gross annual salary in USD"), "48000")
        self.assertUnknown("Expected Gross monthly salary in EUR")

    def test_narrative_and_headline(self):
        for label in ("Your message", "Cover note", "Additional information"):
            code, _, d = self.run_form(label, "textarea")
            self.assertIsNone(code, label)
            self.assertEqual([g["label"] for g in d["generate"]], [label], label)
        self.assertEqual(self.answer("Headline"), "Frontend Developer")
        off = dict(self.base, answers_policy={"generate_narratives": False})
        self.assertUnknown("Your message", "textarea", profile=off)

    def test_simple_yes_no_facts(self):
        self.assertEqual(self.answer("Are you over the age of 18?", "radio", self.YN), "Yes")
        self.assertEqual(self.answer("Are you at least 18 years old?", "radio", self.YN), "Yes")
        self.assertEqual(self.answer("Are you currently employed?", "radio", self.YN), "Yes")
        self.assertEqual(self.answer("If hired, are you willing to travel?", "radio", self.YN), "Yes")
        self.assertEqual(self.answer("Are you comfortable working a Monday to Friday schedule (with Saturday and Sunday off), from 9:00 AM to 5:00 PM?",
                                     "radio", ["YES", "NO"]), "YES")
        # without the stated facts the same questions stay unknown
        bare = copy.deepcopy(self.base)
        for k in ("over_18", "willing_to_travel", "standard_hours_ok"):
            bare["facts"].pop(k)
        for label in ("Are you over the age of 18?", "If hired, are you willing to travel?",
                      "Are you comfortable working a Monday to Friday schedule, from 9:00 AM to 5:00 PM?"):
            self.assertUnknown(label, "radio", self.YN, profile=bare)
        # timezone-overlap questions keep the timezone rules
        self.assertUnknown("Are you comfortable working a Monday to Friday schedule, 9 AM to 5 PM EST?", "radio", self.YN)
        # no dated role ending "present": not employed-answerable
        past = copy.deepcopy(self.base)
        for e in past["experience"]:
            e["end"] = "2024-01"
        self.assertUnknown("Are you currently employed?", "radio", self.YN, profile=past)

    def test_years_of_experience_questions(self):
        for label, want in (("How many years of professional experience with full-stack development do you have?", "1"),
                            ("How many years of professional experience with frontend-focused development do you have?", "7"),
                            ("How many years of professional experience with backend-focused development do you have?", "1"),
                            ("How many years of professional experience with AWS products do you have?", "3"),
                            ("How many years of active experience do you have?", "7")):
            self.assertEqual(self.answer(label), want, label)
        self.assertEqual(self.answer("How many years of active experience do you have?", "select", ["Less than 1 year", "3 years", "5+ years"]), "5+ years")
        # no recorded years for the technology -> unknown, never a guess
        self.assertUnknown("How many years of professional experience with Kubernetes do you have?")

    def test_range_options(self):
        for opts, want in ((["0 - 3 years", "4 - 6 years", "7 - 10 years", "> 10 years"], "7 - 10 years"),
                           (["1 to 3 years", "3-5 years", "5 or more years"], "5 or more years"),
                           (["Under 2 years", "2-5 yrs", "More than 5 years"], "More than 5 years")):
            self.assertEqual(self.answer("Years of relevant experience", "radio", opts), want, opts)
        self.assertUnknown("Years of relevant experience", "radio", ["1 to 3 years", "3 to 7 years", "7 to 10 years"])  # 7 is in two ranges

    def test_threshold_questions(self):
        for label in ("Do you have at least 3 years of professional experience in frontend or full-stack software engineering?",
                      "Do you have 5+ years of professional experience in frontend engineering?",
                      "Do you have 5+ years of professional experience?"):
            self.assertEqual(self.answer(label, "radio", ["YES", "NO"]), "YES", label)
        # below the threshold or no recorded years: unknown, never No
        for label in ("Do you have at least 5 years of professional experience in full-stack engineering?",
                      "Do you have 3+ years of professional experience with Kubernetes?",
                      "Do you have 3+ years of professional experience with AWS and Kubernetes?",
                      "Do you have 3+ years of experience managing engineering teams?"):
            self.assertUnknown(label, "radio", self.YN)

    def test_capability_questions(self):
        for label in ("Do you have experience with Playwright or Selenium?",
                      "Do you have experience with React and TypeScript?",
                      "Have you used React, TypeScript and Jest?",
                      "Are you familiar with react?",
                      "Do you have professional experience with React and TypeScript applications?"):
            self.assertEqual(self.answer(label, "radio", ["YES", "NO"]), "YES", label)
        # a technology the profile does not list, joined with "and", or no listed technology: unknown, never No
        for label in ("Have you architected or managed complex application state at scale using Redux Toolkit, Zustand, or a similar state management library?",
                      "Do you have experience building React and Vue applications?",
                      "Do you have experience with Jest and Mocha?",
                      "Are you familiar with TOGAF?",
                      "Do you have architect experience with mobile development?",
                      "Have you actively optimized frontend rendering performance for large lists and data-heavy screens?",
                      # previously answered Yes by the loose matcher; no longer fits the whole-label shape, so it must stay unknown
                      "Do you have professional experience building React and TypeScript applications, including interactive forms or multi-step user workflows?",
                      "Do you write automated unit and end-to-end tests using Jest alongside Playwright or Cypress?"):
            self.assertUnknown(label, "radio", self.YN)

    def test_capability_whole_label_only(self):
        for label in ("Do you have no experience with React?", "Have you never used React?", "Do you lack experience with React?",
                      "Do you have experience with React without TypeScript?",
                      "Have you previously worked for MongoDB?", "Have you worked at Docker?", "Have you worked for React?",
                      "Do you have experience with React and vue?", "Do you have experience with react and kubernetes?",
                      "Do you have experience with Playwright and selenium?", "Do you have experience with React and machine learning?",
                      "Do you have experience with React in production on Kubernetes clusters?", "Do you have experience with React (EKS)?",
                      "Do you have experience with TypeScript as a DBA?", "Did you use React to submit this application?",
                      "Have you used React? If yes, are you willing to be on call?",
                      "Do you have experience with React or TypeScript and Jest?"):
            self.assertUnknown(label, "radio", self.YN)

    def test_sponsorship_and_citizenship(self):
        label = "Will you now or in the future require visa sponsorship?"
        # no job country, or a remote/worldwide one: the role is done from home, where the candidate is authorised (policy 2026-12-18)
        self.assertEqual(self.answer(label, "radio", self.YN), "No")
        self.assertEqual(self.answer(label, "radio", self.YN, country="US"), "Yes")
        self.assertEqual(self.answer(label, "radio", self.YN, country="Germany"), "Yes")
        self.assertEqual(self.answer(label, "radio", self.YN, country="NG"), "No")
        self.assertEqual(self.answer(label, "radio", self.YN, country="Nigeria"), "No")
        for remote in ("Remote", "Worldwide", "Anywhere"):
            self.assertEqual(self.answer(label, "radio", self.YN, country=remote), "No", remote)
        for region in ("EU", "Europe", "Americas"):  # a region may require living there: the user decides
            self.assertUnknown(label, "radio", self.YN, country=region)
        for phrase in ("your country of residence", "your current country", "the country where you live", "where you live", "your location"):
            q = "Do you require sponsorship to work in %s?" % phrase if phrase != "where you live" else "Do you require sponsorship to work where you live?"
            self.assertEqual(self.answer(q, "radio", self.YN), "No", q)                      # profile country (NG), no job country needed
            self.assertEqual(self.answer(q, "radio", self.YN, country="US"), "No", q)
        self.assertEqual(self.answer("Will you now or in the future need sponsorship to work in your location?", "radio", self.YN, country="NG"), "No")
        self.assertEqual(self.answer("Do you require sponsorship to work in Nigeria?", "radio", self.YN, country="US"), "No")   # named country wins
        # via rules.evaluate the top-level payload country is used
        out = rules.evaluate({"checks": ["form"], "country": "NG", "form": {"fields": [{"label": label, "required": True, "kind": "radio", "options": self.YN}]}},
                             self.base, [], lambda *a, **k: None)
        self.assertEqual(list(out["answers"].values()), ["No"])
        citizen = "Are you a Citizen of Nigeria, or are you otherwise authorized to work in Nigeria without any restriction?"
        self.assertEqual(self.answer(citizen, "radio", self.YN), "Yes")
        self.assertUnknown("Are you a Citizen of Germany, or are you otherwise authorized to work in Germany without any restriction?", "radio", self.YN)
        self.assertUnknown("Are you a citizen of Nigeria, or are you otherwise authorized to work in Ghana?", "radio", self.YN)
        self.assertUnknown("Are you a US citizen?", "radio", self.YN)

    def test_privacy_notice_is_consent_not_third_party(self):
        for label in ("I acknowledge the Employee and Candidate Privacy Notice", "Privacy notice for applicants referred by employees: I consent"):
            self.assertEqual(self.answer(label, "checkbox", ["I agree"]), "I agree", label)
        d = self.assertUnknown("Referrer's email")
        self.assertEqual(d["unknown_fields"][0]["category"], "third_party")

    def test_privacy_notice_text_fields_keep_their_category(self):
        for label, kind, options in (("Name of your referee (see our privacy notice)", "text", None),
                                     ("Reference contact (privacy notice applies)", "text", None),
                                     ("Has your referee read our privacy policy?", "radio", self.YN)):
            self.assertUnknown(label, kind, options)
            _, _, d = self.run_form(label, kind, options)
            self.assertEqual(d["unknown_fields"][0]["category"], "third_party", label)
        self.assertEqual(self.answer("I have read and accept the privacy policy", "checkbox", ["I agree"]), "I agree")

    def test_location_option_bare_city_is_ambiguous_when_countries_are_listed(self):
        self.assertEqual(rules._pick_location_option(self.base, ["Lagos", "Abuja"]), "Lagos")
        self.assertEqual(rules._pick_location_option(self.base, ["Lagos, Nigeria", "Lagos, Portugal"]), "Lagos, Nigeria")
        self.assertIsNone(rules._pick_location_option(self.base, ["Lagos", "Lagos, Portugal"]))
        self.assertIsNone(rules._pick_location_option(self.base, ["Lagos", "Porto, Portugal"]))

    def test_standard_hours_only_plain_schedule(self):
        for label in ("Are you comfortable working a Monday to Friday schedule (with Saturday and Sunday off), from 9:00 AM to 5:00 PM?",
                      "Are you comfortable working Monday to Friday, 9-5?",
                      "Are you comfortable working a Monday to Friday schedule, 9am-5pm?",
                      "Are you comfortable working a Monday to Friday work week with weekends off?"):
            self.assertEqual(self.answer(label, "radio", self.YN), "Yes", label)
        for label in ("Are you comfortable working a Monday to Friday schedule in Austin, Texas?",
                      "Are you comfortable working Monday to Friday 9am-5pm onsite in our office?",
                      "Are you comfortable working a Monday to Friday schedule, 9 to 5 Berlin time?",
                      "Are you comfortable working Monday to Friday, 9 to 5 London hours?"):
            self.assertUnknown(label, "radio", self.YN)

    def test_conservative_questions_stay_unknown(self):
        no_local = copy.deepcopy(self.base)
        no_local["facts"].pop("local_eligibility", None)
        for label, kind, options in (("Current Salary", "text", None), ("Government ID", "text", None),
                                     ("Have you ever been involuntarily terminated or asked to resign from any position of employment?", "radio", self.YN),
                                     ("What is your NYSC status?", "text", None), ("What is your date of birth?", "text", None),
                                     ("Please provide two professional references", "text", None)):
            self.assertUnknown(label, kind, options, profile=no_local)


if __name__ == "__main__":
    unittest.main()
