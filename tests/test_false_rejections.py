"""Regression tests for real jobs that were rejected or parked without cause (Dec 12 audit)."""
import copy
import json
import os
import unittest

from helpers import FIXTURE_CONFIG, BaseCase
from jobsearch_lib import rules

GOOD_GEO = {"work_mode": "remote", "explicit_worldwide": True, "visa_sponsorship": False}
GOOD_COMP = {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": True}
US = {"work_mode": "remote", "requires_residence_in": ["US"]}


class QuoteTests(BaseCase):
    def job(self, n, **kw):
        d = {"employer": "Emp%d" % n, "title": "Frontend Engineer %d" % n, "job_url": "https://emp%d.example/jobs/%d" % (n, 1000 + n),
             "country": "NG", "source_id": "globalboard", "description": "Build UIs with React. Remote."}
        d.update(kw)
        return self.run_cli("opp", "upsert", json=d)["job_id"]

    def qualify(self, jid, **kw):
        d = {"job_id": jid, "run_id": "R1", "urls": ["https://emp.example/jobs/1"], "access": {}, "geo": GOOD_GEO, "compensation": GOOD_COMP,
             "technical_fit": {"score": 0.9}}
        d.update(kw)
        return self.run_cli("job", "qualify", "--mode", "run", json=d)

    def edit_profile(self, fn):
        path = os.path.join(self.env.ws, "job-search-config", "candidate-profile.json")
        with open(path) as fh:
            prof = json.load(fh)
        fn(prof)
        with open(path, "w") as fh:
            json.dump(prof, fh)

    def test_invented_quote_never_rejects(self):
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        r = self.qualify(self.job(1), geo=dict(US, residence_requirement_quote="stored geo_facts indicate role requires US residence"))
        self.assertEqual(r["decision"], "proceed", r)
        self.assertIn("not in the stored post", r["ignored_restrictions"][0])

    def test_real_quote_rejects_whatever_the_punctuation(self):
        jid = self.job(2, description="Great team.\nApplicants must be   located in the U.S. — no exceptions, we can’t sponsor.")
        r = self.qualify(jid, geo=dict(US, residence_requirement_quote="applicants must be located in the U.S. - no exceptions ... can't sponsor"))
        self.assertEqual(r["code"], "SKIPPED_GEO_RESTRICTED")

    def test_post_read_in_the_browser_is_evidence_only_when_none_is_stored(self):
        q = dict(US, residence_requirement_quote="You must reside in the United States")
        post = "About us. You must reside in the United States. Apply now."
        empty = self.job(3, description="")
        r = self.qualify(empty, geo=q, post_text=post)
        self.assertEqual(r["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertIn("must reside", self.run_cli("opp", "get", "--job-id", empty)["opportunity"]["description"])
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        self.assertEqual(self.qualify(self.job(4), geo=q, post_text=post)["decision"], "proceed")  # the stored post says otherwise
        self.assertEqual(self.qualify(self.job(5, description=""), geo=q)["decision"], "proceed")  # nothing to check it against

    def test_work_authorization_needs_wording_in_the_post(self):
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        geo = {"work_mode": "remote", "requires_existing_work_authorization": True}
        self.assertEqual(self.qualify(self.job(6), geo=geo)["decision"], "proceed")
        jid = self.job(7, description="Candidates must be authorized to work in the US without sponsorship.")
        self.assertEqual(self.qualify(jid, geo=geo)["code"], "SKIPPED_WORK_AUTH_REQUIRED")

    def test_fit_cutoff_comes_from_the_profile(self):
        self.assertEqual(self.qualify(self.job(8), technical_fit={"score": 0.45})["code"], "SKIPPED_TECHNICAL_MISMATCH")
        self.edit_profile(lambda p: p["work_preferences"].update(min_technical_fit=0.4))
        self.assertEqual(self.qualify(self.job(9), technical_fit={"score": 0.45})["decision"], "proceed")
        self.assertEqual(self.qualify(self.job(10), technical_fit={"score": 0.39})["code"], "SKIPPED_TECHNICAL_MISMATCH")
        self.edit_profile(lambda p: p["work_preferences"].update(min_technical_fit="low"))
        self.assertFalse(self.run_cli("config", "validate", expect=None)["ok"])


class FormAnswerTests(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(FIXTURE_CONFIG, "candidate-profile.json"), encoding="utf-8") as fh:
            self.prof = json.load(fh)
        self.prof["answers_policy"] = {"generate_narratives": True}

    def form(self, label, kind="text", options=None, required=True, **kw):
        f = {"label": label, "kind": kind, "required": required, "options": options or []}
        return rules.check_form(dict(kw, fields=[f]), self.prof)

    def test_free_text_questions_are_answered_from_the_cv(self):
        for label, kind in (("Describe your experience managing Docker and Kubernetes in production", "textarea"),
                            ("Tell us about a system you built that had to automate a workflow", "textarea"),
                            ("What CI/CD tools do you use daily, and how have you used them?", "textarea"),
                            ("How do you monitor system performance and respond to incidents?", "text")):
            code, _, d = self.form(label, kind)
            self.assertIsNone(code, (label, d["unknown_fields"]))
            self.assertEqual([g["label"] for g in d["generate"]], [label])

    def test_sensitive_numeric_and_personal_questions_are_never_generated(self):
        for label in ("What are your compensation expectations?", "What is your current monthly pay?", "Describe your visa status",
                      "Please list two professional references", "Why are you leaving your current role?", "Explain any gap in your employment",
                      "Do you have any legal restrictions on working with us?", "What is your notice period and earliest start date?",
                      "When can you start working with us?", "How many years of experience do you have with Rust?",
                      "On a scale of 1 to 10, how good is your Kafka knowledge?", "Link to something you have built recently",
                      "Describe any health condition we should know about", "What is your national ID number?"):
            for kind in ("text", "textarea"):
                _code, _, d = self.form(label, kind)
                self.assertEqual(d["generate"], [], label)

    def test_reworded_pay_leaving_legal_and_reference_questions_wait_for_the_user(self):
        for label in ("Why are you looking for a new opportunity?", "What are you hoping to earn in your next role?", "Please list two people who can speak to your work",
                      "What package are you looking for?", "What is your desired OTE?", "What do you currently make?", "Why did your last role end?",
                      "Have you ever been dismissed from a job? Please explain", "Please explain any gaps in your resume",
                      "Which countries can you work in without restrictions?", "Describe your work status in the United States",
                      "Do you have any obligations to a previous employer that could limit you?", "Please confirm that all information is accurate",
                      "When are you able to begin?", "Why do you want to move on from your current company?", "What is your favourite colour and why is that?"):
            for kind in ("text", "textarea"):
                self.assertEqual(self.form(label, kind)[2]["generate"], [], label)

    def test_interest_and_work_questions_are_written(self):
        for label in ("Why do you want to work at Acme?", "Why are you interested in this role?", "What excites you about our mission?",
                      "What is the hardest bug you have fixed?", "Tell us about yourself", "Describe a project you are proud of"):
            self.assertEqual(len(self.form(label, "textarea")[2]["generate"]), 1, label)

    def test_a_non_compete_is_never_consented_to(self):
        prof = copy.deepcopy(self.prof)
        prof.setdefault("unknown_patterns", []).append({"patterns": [r"\bagreement\b"], "category": "consent_declaration"})
        for label in ("Do you have a non-compete agreement?", "Are you subject to a non-compete agreement or other restrictive agreement?",
                      "Have you signed an agreement with a former employer?"):
            f = {"label": label, "kind": "select", "options": ["Yes", "No"], "required": True}
            _, _, d = rules.check_form({"fields": [f]}, prof)
            self.assertEqual((d["answers"], len(d["unknown_fields"])), ({}, 1), label)

    def test_office_and_relocation_wordings_end_the_job(self):
        for label in ("Are you able to commute to our London office 3 days a week?", "Are you able to work from our Berlin office?",
                      "Are you open to relocating to San Francisco?", "Are you comfortable coming into the office 4 days per week?",
                      "This role is hybrid in NYC. Is that OK for you?"):
            f = {"label": label, "kind": "select", "options": ["Yes", "No"], "required": True}
            ev = rules.evaluate({"checks": ["form"], "form": {"fields": [f], "country": "US"}}, self.prof, [], None)
            self.assertEqual(ev["code"], "SKIPPED_GEO_RESTRICTED", label)

    def test_links_that_are_not_the_candidates(self):
        for label in ("Share your portfolio password", "Link to your current employer website"):
            self.assertEqual(self.form(label, "text")[2]["answers"], {}, label)

    def test_restrictions_need_a_sentence_that_states_them(self):
        post = "You must love shipping. We work remotely. Our founders are based in the US. We sponsor visas for every hire."
        self.assertFalse(rules.quote_in_text("must ... based in the US", post))
        g, notes = rules.verify_geo_evidence({"excluded_countries": ["NG"], "timezone_utc_min": -8, "timezone_utc_max": -5, "requires_existing_work_authorization": True}, post)
        self.assertEqual((g["excluded_countries"], g.get("timezone_utc_min"), g["requires_existing_work_authorization"], len(notes)), ([], None, False, 3))
        post = "We cannot hire in Nigeria or Iran. You need 4 hours of overlap with Pacific time zones. We are unable to sponsor visas."
        g, notes = rules.verify_geo_evidence({"excluded_countries": ["NG"], "timezone_utc_min": -8, "requires_existing_work_authorization": True}, post)
        self.assertEqual((g["excluded_countries"], g["timezone_utc_min"], g["requires_existing_work_authorization"], notes), (["NG"], -8, True, []))

    def test_short_identifier_fields_are_not_questions(self):
        for label in ("Discord handle", "Employee ID", "Favourite colour"):
            self.assertEqual(self.form(label)[2]["generate"], [], label)

    def test_nothing_is_generated_when_the_policy_is_off(self):
        prof = copy.deepcopy(self.prof)
        prof["answers_policy"] = {"generate_narratives": False}
        f = {"label": "Describe your experience with Docker", "kind": "textarea", "required": True}
        _, _, d = rules.check_form({"fields": [f]}, prof)
        self.assertEqual(d["generate"], [])
        self.assertEqual(len(d["unknown_fields"]), 1)

    def test_how_did_you_hear_picks_the_kind_of_source(self):
        q = "How did you hear about us?"
        a = lambda opts, **kw: self.form(q, "select", opts, **kw)[2]["answers"].get(q)  # noqa: E731
        self.assertEqual(a(["Agency", "Job Board", "LinkedIn", "Other"], source_name="speedrun"), "Job Board")
        self.assertEqual(a(["Agency", "Job Board", "LinkedIn", "Other"], source_name="LinkedIn Jobs"), "LinkedIn")
        self.assertEqual(a(["Company website", "Job Board", "Other"], source_name="Acme", source_kind="ats"), "Company website")
        self.assertEqual(a(["Employee referral", "LinkedIn", "Other"], source_name="speedrun"), "Other")
        self.assertIsNone(a(["Employee referral", "LinkedIn", "Indeed job board"], source_name="speedrun"))  # never an untrue source

    def test_authorization_where_you_live_is_answered_and_never_a_skip(self):
        self.prof["facts"] = {"work_authorization": {"countries": [self.prof["location"]["country_iso2"]], "complete": True}}
        q = "Do you currently have authorization to work in the country where you are located without employer sponsorship?"
        f = {"label": q, "kind": "radio", "required": True, "options": ["Yes", "No"]}
        ev = rules.evaluate({"checks": ["form"], "form": {"fields": [f], "country": "US"}}, self.prof, [], None)
        self.assertEqual((ev["decision"], ev["answers"]), ("proceed", {q: "Yes"}))
        f["label"] = "Are you legally authorized to work in the country where this role is based?"
        ev = rules.evaluate({"checks": ["form"], "form": {"fields": [f], "country": "US"}}, self.prof, [], None)
        self.assertEqual(ev["code"], "SKIPPED_WORK_AUTH_REQUIRED")

    def test_employers_that_forbid_ai_answers_are_left_to_the_user(self):
        policy = ("AI Policy for Application: we ask that applications reflect your own ideas. LLM use is strongly discouraged. "
                  "Please indicate \"Yes\" if you agree")
        fields = [{"label": policy, "kind": "select", "required": True, "options": ["Yes"]}, {"label": "Why do you want to join us?", "kind": "textarea", "required": True}]
        _, _, d = rules.check_form({"fields": fields}, self.prof)
        self.assertEqual((d["answers"], d["generate"], len(d["unknown_fields"])), ({}, [], 2))
        for ok in ("Do you currently use AI coding tools (e.g. GitHub Copilot)?", "Tell us about an AI system you built without a framework",
                   "Have you shipped an LLM application used by real users, not just a prototype?"):
            self.assertFalse(rules.ai_declaration(ok), ok)

    def test_link_questions_use_the_stored_links(self):
        self.prof["links"] = {"github": "https://github.com/jane", "linkedin": "https://linkedin.com/in/jane", "portfolio": None}
        a = lambda label, kind: list(self.form(label, kind)[2]["answers"].values())  # noqa: E731
        self.assertEqual(a("Link to your GitHub, portfolio, or something you have built", "textarea"), ["https://github.com/jane"])
        self.assertEqual(a("Please supply your LinkedIn and/or Github address.", "textarea"), ["https://linkedin.com/in/jane\nhttps://github.com/jane"])
        self.assertEqual(a("Please supply your LinkedIn and/or Github address.", "text"), ["https://linkedin.com/in/jane"])
        self.assertEqual(a("Your manager's LinkedIn profile", "text"), [])

    def test_type_ahead_country_gets_the_stored_country(self):
        for flag in ({}, {"options_unverified": True}):
            f = dict({"label": "What country are you based in?", "kind": "select", "required": True, "options": []}, **flag)
            code, _, d = rules.check_form({"fields": [f]}, self.prof)
            self.assertIsNone(code, d["unknown_fields"])
            self.assertEqual(list(d["answers"].values()), [self.prof["location"]["country"]])
            self.assertTrue(d["fields"][0]["typeahead"])

    def test_type_ahead_place_question_gets_the_users_own_answer(self):
        self.prof["known_answers"] = [{"key": "work_location", "patterns": ["what location do you intend to work from"],
                                       "value": "Nigeria", "source": "user answer"}]
        f = {"label": "What location do you intend to work from?", "kind": "select", "required": True, "options": []}
        code, _, d = rules.check_form({"fields": [f]}, self.prof)
        self.assertIsNone(code, d["unknown_fields"])
        self.assertEqual(list(d["answers"].values()), ["Nigeria"])
        self.assertTrue(d["fields"][0]["typeahead"])
        # a reworded label is not the user's answer to it: still parked
        f2 = dict(f, label="Which location do you plan to work from, and why?")
        code, _, d = rules.check_form({"fields": [f2]}, self.prof)
        self.assertEqual(d["answers"], {})
        # a non-place question with a stored answer is never typed into an option-less dropdown
        self.prof["known_answers"] = [{"key": "fav", "patterns": ["favourite framework"], "value": "React", "source": "user answer"}]
        code, _, d = rules.check_form({"fields": [dict(f, label="Favourite framework")]}, self.prof)
        self.assertEqual(d["answers"], {})

    def test_two_fact_option_mismatches_park_under_separate_keys(self):
        fields = [{"label": "Do you have professional experience in fintech, payments, or financial services engineering?", "kind": "checkbox",
                   "required": True, "options": ["Yes — payments or payment rails", "Yes — fintech product engineering (cards, lending, expense)",
                                                 "Yes — adjacent financial services", "No fintech or financial services experience"]}]
        prof = copy.deepcopy(self.prof)
        prof.setdefault("facts", {}).setdefault("skills", []).append("fintech")
        _, _, d = rules.check_form({"fields": fields}, prof)
        keys = [x["question_key"] for x in d["unknown_fields"]]
        self.assertEqual([x["category"] for x in d["unknown_fields"]], ["answer_not_in_options"], d["unknown_fields"])
        self.assertNotIn("skill_capability:options", keys)
        for k in keys:
            self.assertTrue(k.startswith("label:"), keys)


if __name__ == "__main__":
    unittest.main()
