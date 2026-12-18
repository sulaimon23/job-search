"""Form answers across countries and facts: table-driven positives, negatives and a regression list of ordinary real-world labels.
Profiles are fictional; no unknown_patterns / known_answers are needed (the shipped registry/form-patterns.json supplies the generic ones)."""
import json
import os
import unittest

from tests.helpers import FIXTURE_CONFIG
from jobsearch_lib import rules  # noqa: E402  (tests.helpers puts scripts/ on sys.path)

YN = ["Yes", "No"]
EU27 = sorted(rules.EU27)

# iso, name, city, state, postal, dial code, national number, first, last, tz name, utc offset, currency, honorific
COUNTRIES = {
    "NG": ("Nigeria", "Lagos", "Lagos State", "100001", "+234", "802 555 0142", "Adaeze", "Okonkwo-Eze", "Africa/Lagos", 1, "NGN", "Ms"),
    "US": ("United States", "Austin", "Texas", "78701", "+1", "415 555 0132", "Jordan", "Rivera", "America/Chicago", -6, "USD", "Mr"),
    "DE": ("Germany", "Köln", "Nordrhein-Westfalen", "50667", "+49", "151 2345 6789", "Jürgen", "Schäfer", "Europe/Berlin", 1, "EUR", "Mr"),
    "IN": ("India", "Bengaluru", "Karnataka", "560001", "+91", "98765 43210", "Priya", "Raghavan", "Asia/Kolkata", 5.5, "INR", "Ms"),
    "BR": ("Brazil", "São Paulo", "SP", "01310-100", "+55", "11 91234-5678", "João", "Pereira da Silva", "America/Sao_Paulo", -3, "BRL", "Mr"),
    "JP": ("Japan", "Osaka", "Osaka", "530-0001", "+81", "90 1234 5678", "Yuki", "Nakamura", "Asia/Tokyo", 9, "JPY", "Mx"),
    "GB": ("United Kingdom", "Manchester", "England", "M1 1AE", "+44", "7700 900456", "Oliver", "Smith-Jones", "Europe/London", 0, "GBP", "Mr"),
}


def make_profile(iso, facts=True, **fact_over):
    name, city, state, postal, dial, national, first, last, tz, off, ccy, hon = COUNTRIES[iso]
    p = {
        "version": 1,
        "identity": {"first_name": first, "last_name": last, "full_name": "%s %s" % (first, last), "email": "candidate@example.com",
                     "phone": "%s %s" % (dial, national), "phone_country_code": dial, "phone_national": national, "honorific": hon},
        "links": {"linkedin": "https://www.linkedin.com/in/candidate-example/", "github": "https://github.com/candidate-example",
                  "portfolio": "https://candidate.example.com/"},
        "location": {"city": city, "state": state, "country": name, "country_iso2": iso, "postal_code": postal, "address": "1 Example Street",
                     "display": "%s, %s" % (city, name)},
        "timezone": {"name": tz, "utc_offset_hours": off, "label": "UTC%+g" % off},
        "years_experience": 7,
        "work_preferences": {"fully_remote": True, "international_remote": True, "hybrid": True, "relocation": True,
                             "apply_if_sponsorship_needed": False, "apply_if_office_abroad": False},
        "education": [{"qualification": "BSc Computer Science", "institution": "Example University", "year": 2018}],
        "experience": [{"name": "Example Corp", "kind": "employment", "title": "Senior Software Engineer", "start": "2021-03", "end": "present",
                        "technologies": ["React", "Node.js"]},
                       {"name": "Acme Labs Ltd", "kind": "employment", "title": "Software Engineer", "start": "2019-03", "end": "2021-03",
                        "technologies": ["Node.js", "TypeScript", "AWS"]}],
        "answers_policy": {"generate_narratives": False},
    }
    if facts:
        f = {
            "expected_compensation": {"amount": 4000, "currency": "USD", "period": "month"},
            "current_compensation": {"amount": 2500, "currency": "USD", "period": "month"},
            "availability": {"notice_period": "2 weeks", "earliest_start": "Immediately"},
            "work_authorization": {"countries": [iso], "complete": True, "status": "Citizen"},
            "nationality": "Example", "over_18": True, "willing_to_travel": True, "standard_hours_ok": True,
            "languages": [{"name": "English", "level": "fluent", "cefr": "C1", "rating_10": 9}, {"name": "Yoruba", "level": "native"}],
            "languages_complete": True,
            "skills": [{"name": "React", "years": 5}, {"name": "TypeScript", "years": 5}, {"name": "JavaScript", "years": 7},
                       {"name": "Node.js", "years": 6}, {"name": "Python", "years": 3}, {"name": "AWS", "years": 4}, {"name": "Docker", "years": 4},
                       {"name": "PostgreSQL", "years": 5}, {"name": "Jest"}],
            "skills_complete": True, "employment_history_complete": True,
            "employment_types_ok": ["permanent", "contract", "freelance"], "attend_events_ok": True, "on_call_ok": True,
            "overlap_regions_ok": ["europe", "africa", "americas"], "restrictive_agreements": False,
            "in_full_time_education": False, "degree_result": "2:1", "school_results": {"mathematics": "Top 10% at school", "physics": "Top 20% at school"},
            "criminal_record": False, "background_check_ok": True, "security_clearance": "none", "drivers_license": True, "date_of_birth": "1994-05-17",
            "ai_tools": ["Claude Code", "GitHub Copilot"],
            "experience_topics": {"startup": True, "distributed_team": True, "on_call_rotation": True, "people_management": False, "technical_leadership": True,
                                  "llm_in_production": True, "open_source": True, "customer_facing": True, "compliance_environments": False, "fintech": True,
                                  "remote_work": True},
        }
        f["expected_compensation"]["currency"] = ccy
        f["current_compensation"]["currency"] = ccy
        f.update(fact_over)
        p["facts"] = f
    return p


def run(profile, label, kind="text", options=None, required=True, **form):
    f = {"label": label, "required": required, "kind": kind}
    if options is not None:
        f["options"] = options
    code, _reasons, d = rules.check_form(dict(form, fields=[f]), profile)
    return code, d


def answer(profile, label, kind="text", options=None, **form):
    code, d = run(profile, label, kind, options, **form)
    return list(d["answers"].values())[0] if d["answers"] else None


class FormCoverageBase(unittest.TestCase):
    def assertAnswers(self, profile, cases, tag=""):
        for label, kind, options, want in cases:
            with self.subTest(tag=tag, label=label):
                self.assertEqual(answer(profile, label, kind, options), want)

    def assertParked(self, profile, cases, tag=""):
        for label, kind, options in cases:
            with self.subTest(tag=tag, label=label):
                code, d = run(profile, label, kind, options)
                self.assertEqual(d["answers"], {}, (label, d["answers"]))
                self.assertEqual(len(d["unknown_fields"]), 1)


class ShippedPatternsTests(FormCoverageBase):
    def test_default_form_patterns_shape(self):
        d = rules.default_form_patterns()
        self.assertEqual(d["version"], 1)
        cats = [e["category"] for e in d["unknown_patterns"]]
        self.assertIn("graduation_year", cats)
        self.assertEqual({e["key"] for e in d["known_answers"]}, {"how_did_you_hear", "resume_cv"})
        text = json.dumps(d).lower()
        for word in ("example university", "nigeria", "kenya"):
            self.assertNotIn(word, text)
        self.assertIs(d, rules.default_form_patterns())

    def test_graduation_year_needs_no_school_name(self):
        for iso in COUNTRIES:
            p = make_profile(iso)
            for label in ("Bachelor's degree graduation year", "Highest degree year of graduation", "Graduation year (BSc)"):
                self.assertEqual(answer(p, label), "2018", (iso, label))
            for label in ("Graduation year", "Year of graduation", "Completion year"):  # which degree? stays for the user
                self.assertIsNone(answer(p, label), (iso, label))
            self.assertEqual(answer(p, "Bachelor's graduation year"), "2018")
            self.assertIsNone(answer(p, "Master's graduation year"))
            self.assertIsNone(answer(p, "Graduation Date or Anticipated Graduation Date", "date"))

    def test_profile_without_patterns_equals_a_legacy_full_copy(self):
        with open(os.path.join(FIXTURE_CONFIG, "candidate-profile.json"), encoding="utf-8") as fh:
            legacy = json.load(fh)
        slim = {k: v for k, v in legacy.items() if k not in ("unknown_patterns", "known_answers")}
        labels = [("First name", "text", None), ("Email", "text", None), ("Phone", "text", None), ("Country", "text", None),
                  ("Resume/CV", "file", None), ("How did you hear about us?", "text", None), ("Expected salary (USD per month)", "text", None),
                  ("Are you legally authorized to work in Nigeria?", "radio", YN), ("Do you require visa sponsorship?", "radio", YN),
                  ("Current employer", "text", None), ("Have you completed NYSC?", "radio", YN), ("Years of experience with React", "text", None),
                  ("Graduation year", "text", None), ("Gender", "select", ["Male", "Female", "Decline to self identify"]),
                  ("Why do you want to work here?", "textarea", None), ("Referrer's email", "text", None), ("Company website", "text", None)]
        for label, kind, options in labels:
            with self.subTest(label=label):
                a, b = run(legacy, label, kind, options)[1], run(slim, label, kind, options)[1]
                self.assertEqual(a["answers"], b["answers"])
                self.assertEqual([(u["category"], u["question_key"]) for u in a["unknown_fields"]],
                                 [(u["category"], u["question_key"]) for u in b["unknown_fields"]])

    def test_user_additions_are_merged_over_the_shipped_patterns(self):
        p = make_profile("GB")
        p["unknown_patterns"] = [{"category": "my_extra", "legal": False, "patterns": [r"\bfavourite\s+biscuit\b"]}]
        code, d = run(p, "Favourite biscuit")
        self.assertEqual(d["unknown_fields"][0]["category"], "my_extra")
        self.assertEqual(answer(p, "First name"), "Oliver")


class IdentityAcrossCountriesTests(FormCoverageBase):
    def test_identity_location_and_links_for_every_country(self):
        for iso, c in COUNTRIES.items():
            name, city, state, postal, dial, national, first, last = c[:8]
            p = make_profile(iso)
            cases = [("First name", "text", None, first), ("Given Name(s)", "text", None, first), ("Last name", "text", None, last),
                     ("Family Name", "text", None, last), ("Surname", "text", None, last), ("Email ID", "text", None, "candidate@example.com"),
                     ("E-mail", "text", None, "candidate@example.com"), ("Telephone Phone", "text", None, "%s %s" % (dial, national)),
                     ("Phone No", "text", None, "%s %s" % (dial, national)), ("Contact Number", "text", None, "%s %s" % (dial, national)),
                     ("Full Name (Legal)", "text", None, "%s %s" % (first, last)), ("Please state your full legal name:", "text", None, "%s %s" % (first, last)),
                     ("What is your current country of residence?", "text", None, name), ("State of Residence", "text", None, state),
                     ("Postal code", "text", None, postal), ("What is your current ZIP code?", "text", None, postal), ("City", "text", None, city),
                     ("Current location (City & State)", "text", None, "%s, %s" % (city, state)),
                     ("Where are you based?", "text", None, "%s, %s" % (city, name)),
                     ("Where are you based? Are you interested in remote or hybrid work?", "textarea", None,
                      "Based in %s, %s. Open to both remote and hybrid work." % (city, name)),
                     ("Do you have a Github and/or LinkedIn address to share?", "radio", ["YES", "NO"], "YES"),
                     ("Please provide a link to your GitLab or GitHub profile", "text", None, "https://github.com/candidate-example"),
                     ("Linkedin Profile (www.linkedin.com/in/YOURINFO):", "text", None, "https://www.linkedin.com/in/candidate-example/"),
                     ("Phone Device Type", "select", ["Please Select", "Landline", "Mobile"], "Mobile"),
                     ("University major/degree attained", "text", None, "BSc Computer Science"),
                     ("Degree", "select", ["Associate Degree", "Bachelor's Degree", "Master's Degree"], "Bachelor's Degree"),
                     ("Please choose the country in which you are located.", "select", ["Chile", "Peru", "None of the Above"], "None of the Above"),
                     ("Country of residence", "select", [name, "Chile"], name)]
            self.assertAnswers(p, cases, iso)

    def test_honorific_title_only_when_the_options_are_honorifics(self):
        for iso, c in COUNTRIES.items():
            p = make_profile(iso)
            hon = c[11]
            opts = ["Mr.", "Ms.", "Mrs.", "Mx.", "Dr."]
            self.assertEqual(answer(p, "Title", "select", opts), hon + ".", iso)
        p = make_profile("US")
        for label, kind, opts in (("Title", "text", None), ("Title", "select", ["Engineer", "Designer"]), ("Job Title", "text", None)):
            self.assertIsNone(answer(p, label, kind, opts), (label, opts))
        no_hon = make_profile("US")
        del no_hon["identity"]["honorific"]
        self.assertIsNone(answer(no_hon, "Title", "select", ["Mr.", "Ms."]))

    def test_us_states_by_abbreviation(self):
        p = make_profile("US")
        self.assertEqual(answer(p, "What state will you be working/residing in?", "select", ["AL", "AK", "TX", "NY"]), "TX")
        self.assertEqual(answer(p, "Which state do you reside in?", "select", ["Alabama", "Texas"]), "Texas")


class WorkAuthorizationTests(FormCoverageBase):
    NAMES = {"NG": ["Nigeria"], "US": ["the United States", "US", "U.S.", "USA", "the United States of America"], "DE": ["Germany", "Deutschland"],
             "IN": ["India"], "BR": ["Brazil", "Brasil"], "JP": ["Japan"], "GB": ["the United Kingdom", "UK", "the U.K.", "Great Britain"]}
    OTHER = {"NG": "Ghana", "US": "Canada", "DE": "Japan", "IN": "Germany", "BR": "India", "JP": "Brazil", "GB": "the United States"}

    def test_own_country_questions_for_every_country_and_spelling(self):
        for iso, names in self.NAMES.items():
            p = make_profile(iso)
            for n in names:
                cases = [("Are you legally authorized to work in %s?" % n, "radio", YN, "Yes"),
                         ("Are you eligible to work in %s?" % n, "radio", YN, "Yes"),
                         ("Do you require sponsorship to work in %s?" % n, "radio", YN, "No"),
                         ("Will you now or in the future require visa sponsorship to work in %s?" % n, "radio", YN, "No"),
                         ("Are you authorized to work for any employer in %s?" % n, "radio", YN, "Yes"),
                         ("Are you fully authorized to work in %s without need for sponsorship now or in the future?" % n, "radio", YN, "Yes")]
                self.assertAnswers(p, cases, "%s/%s" % (iso, n))
            other = self.OTHER[iso]
            self.assertAnswers(p, [("Are you legally authorized to work in %s?" % other, "radio", YN, "No"),
                                   ("Do you require visa sponsorship to work in %s?" % other, "radio", YN, "Yes")], iso + "/other")

    def test_role_country_decides_when_the_question_names_none(self):
        for iso in COUNTRIES:
            p = make_profile(iso)
            home, other = COUNTRIES[iso][0], ("Canada" if iso != "NG" else "Ghana")
            for label in ("Will you now or in the future require visa sponsorship?", "Do you now, or will you in the future, require sponsorship?",
                          "Will you now or at any time in the future require visa sponsorship?"):
                self.assertEqual(answer(p, label, "radio", YN, country=home), "No", (iso, label))
                self.assertEqual(answer(p, label, "radio", YN, country=other), "Yes", (iso, label))
                self.assertEqual(answer(p, label, "radio", YN), "No", (iso, label))  # no role country: done from home (policy 2026-12-18)
                self.assertIsNone(answer(p, label, "radio", YN, country="Europe"), (iso, label))  # a region: the user's call
            self.assertEqual(answer(p, "Are you legally eligible to work in the country of employment?", "radio", YN, country=home), "Yes")

    def test_eu_citizen_is_authorised_in_every_listed_country(self):
        p = make_profile("DE", work_authorization={"countries": EU27, "complete": True, "status": "Citizen"})
        for n in ("France", "Germany", "Deutschland", "Spain", "the Netherlands"):
            self.assertEqual(answer(p, "Are you legally authorized to work in %s?" % n, "radio", YN), "Yes", n)
            self.assertEqual(answer(p, "Do you require sponsorship to work in %s?" % n, "radio", YN), "No", n)
        self.assertEqual(answer(p, "Are you legally authorized to work in the United States?", "radio", YN), "No")
        p2 = make_profile("DE", work_authorization={"countries": ["EU"], "complete": True})
        self.assertEqual(answer(p2, "Are you authorized to work in Italy?", "radio", YN), "Yes")

    def test_unlisted_without_complete_stays_unknown(self):
        p = make_profile("NG", work_authorization={"countries": ["NG"]})
        self.assertParked(p, [("Are you legally authorized to work in the United States?", "radio", YN),
                              ("Do you require sponsorship to work in the United States?", "radio", YN),
                              ("Are you authorized to work in Nigeria without sponsorship?", "radio", YN)])

    def test_negated_or_other_person_wording_stays_unknown(self):
        p = make_profile("US")
        self.assertParked(p, [("Are you NOT authorized to work in the United States?", "radio", YN),
                              ("Would you require sponsorship for your spouse to work in the United States?", "radio", YN),
                              ("Are you currently on an OPT or H4 visa?", "radio", YN),
                              ("Have you ever been denied a visa to work in the United States?", "radio", YN),
                              ("Do you require sponsorship to work in the US or any country other than Canada?", "radio", YN)])

    def test_visa_status_in_an_authorised_country(self):
        p = make_profile("GB")
        self.assertEqual(answer(p, "Visa Status", "text", None, country="United Kingdom"), "Citizen")
        self.assertIsNone(answer(p, "Visa Status", "text", None, country="Canada"))
        self.assertIsNone(answer(p, "Visa Status", "text", None))

    def test_apply_flags_keep_the_job_alive(self):
        p = make_profile("NG")
        form = {"country": "United States", "fields": [{"label": "Are you legally authorized to work in the United States?", "required": True, "kind": "radio", "options": YN},
                                                      {"label": "Will you require sponsorship?", "required": True, "kind": "radio", "options": YN}]}
        _c, _r, d = rules.check_form(form, p)
        self.assertEqual(list(d["answers"].values()), ["No", "Yes"])
        code, _ = rules._location_bound_form(d["fields"], form, p)
        self.assertEqual(code, "SKIPPED_WORK_AUTH_REQUIRED")
        p["work_preferences"]["apply_if_sponsorship_needed"] = True
        self.assertEqual(rules._location_bound_form(d["fields"], form, p)[0], None)
        oform = {"country": "United States", "fields": [{"label": "Are you open to relocation to either of our hubs in SF or Singapore?", "required": True,
                                                         "kind": "radio", "options": YN}]}
        _c, _r, d2 = rules.check_form(oform, p)
        self.assertEqual(list(d2["answers"].values()), ["Yes"])
        self.assertEqual(rules._location_bound_form(d2["fields"], oform, p)[0], "SKIPPED_GEO_RESTRICTED")
        p["work_preferences"]["apply_if_office_abroad"] = True
        self.assertIsNone(rules._location_bound_form(d2["fields"], oform, p)[0])
        _c, _r, d3 = rules.check_form({"fields": [{"label": "This position may be based out of our NYC office. Are you able to commute to NYC 2 -3 days per week?",
                                                   "required": True, "kind": "radio", "options": YN}]}, p)
        self.assertEqual(list(d3["answers"].values()), ["Yes"])

    def test_relocation_and_office_questions_have_separate_settings(self):
        def code(p, label):
            form = {"country": "Canada", "fields": [{"label": label, "required": True, "kind": "radio", "options": YN}]}
            d = rules.check_form(form, p)[2]
            return rules._location_bound_form(d["fields"], form, p)[0], list(d["answers"].values())
        moves = ("Are you willing to relocate to Toronto?", "Are you willing to relocate?", "Are you open to relocation?",
                 "Do you currently live or are you willing to relocate to the job\u2019s location?",
                 "If you are not based in Austin, Lisbon or London, are you willing to relocate to one of these cities?")
        offices = ("Are you able to come to the office 3 days a week?", "Are you open to a hybrid role?", "Are you willing to work from our office in Toronto?",
                   "Are you willing to relocate to Toronto and work from our office 3 days a week?",
                   "This role is only open to candidates in Canada. Do you currently live in Canada?")
        p = make_profile("NG")
        for label in moves + offices:
            self.assertEqual(code(p, label)[0], "SKIPPED_GEO_RESTRICTED", label)
        p["work_preferences"]["apply_if_relocation_asked"] = True
        for label in moves:
            self.assertEqual(code(p, label), (None, ["Yes"]), label)
        for label in offices:
            self.assertEqual(code(p, label)[0], "SKIPPED_GEO_RESTRICTED", label)
        p["work_preferences"].update(apply_if_relocation_asked=False, apply_if_office_abroad=True)
        self.assertEqual(code(p, moves[0])[0], "SKIPPED_GEO_RESTRICTED")
        self.assertIsNone(code(p, offices[0])[0])


class LanguageTests(FormCoverageBase):
    def test_languages(self):
        p = make_profile("NG")
        cases = [("Are you fluent in English?", "radio", YN, "Yes"), ("Are you fluent (written and spoken) in English?", "text", None, "Yes"),
                 ("Do you speak English?", "radio", YN, "Yes"), ("Are you fluent in Spanish?", "radio", YN, "No"),
                 ("What is your conversational English Level?", "radio", ["A1 - Elementary", "A2", "B1", "B2 - Upper Intermediate", "C1 - Advanced", "C2 - Proficiency"], "C1 - Advanced"),
                 ("How would you rate your professional English fluency?", "radio",
                  ["Native / Bilingual", "Professional fluency — comfortable in meetings", "Conversational", "Basic or below"], "Professional fluency — comfortable in meetings"),
                 ("English proficiency", "select", ["Native", "Fluent", "Professional", "Basic", "None"], "Fluent"),
                 ("German proficiency (nice to have, not required)", "radio", ["Native", "Fluent", "Professional", "Basic", "None"], "None"),
                 ("On a scale of 1 to 10, with 1 being basic and 10 being native-like fluency, how would you rate your English language skills?", "text", None, "9"),
                 ("Which languages do you speak?", "text", None, "English, Yoruba"),
                 ("English fluency is required for this position, are you fluent in English? Which languages can you work in professionally?", "textarea", None,
                  "Yes. Languages I can work in: English, Yoruba"),
                 ("Which additional language(s) do you speak at a professional level? (Select all that apply)", "checkbox",
                  ["Spanish — professional / native fluency", "Spanish — conversational only", "Neither Spanish nor Portuguese"],
                  ["Neither Spanish nor Portuguese"]),
                 ("Which languages do you speak? (Select all that apply)", "checkbox", ["English", "French", "Yoruba"], ["English", "Yoruba"])]
        self.assertAnswers(p, cases)

    def test_never_above_the_stated_level_and_unlisted_needs_complete(self):
        p = make_profile("GB", languages=[{"name": "English", "level": "native"}, {"name": "French", "level": "intermediate"}], languages_complete=False)
        self.assertEqual(answer(p, "French proficiency", "select", ["Native", "Fluent", "Professional", "Basic"]), "Basic")
        self.assertEqual(answer(p, "Are you fluent in French?", "radio", YN), "No")
        self.assertIsNone(answer(p, "Are you fluent in German?", "radio", YN))  # unlisted and not complete
        self.assertIsNone(answer(p, "On a scale of 1 to 10, how would you rate your English?", "text"))  # no rating_10 stated
        p2 = make_profile("GB", languages=[{"name": "English", "level": "fluent", "rating_10": 8}])
        self.assertEqual(answer(p2, "On a scale of 1 to 10, how would you rate your English?", "text"), "8")
        self.assertIsNone(answer(p2, "On a scale of 1 to 5, how would you rate your English?", "text"))


class SkillTests(FormCoverageBase):
    def test_capability_and_thresholds(self):
        p = make_profile("US")
        cases = [("Do you have experience with React and TypeScript?", "radio", YN, "Yes"), ("Do you have experience with React or Angular?", "radio", YN, "Yes"),
                 ("Do you have experience with Kubernetes?", "radio", YN, "No"), ("Do you have experience with React and Kubernetes?", "radio", YN, "No"),
                 ("Do you have 3+ years commercial experience using PHP?", "radio", YN, "No"),
                 ("Do you have 3+ years of experience using React?", "radio", YN, "Yes"), ("Do you have 8+ years of experience using React?", "radio", YN, "No"),
                 ("5 years of experience building production web applications using TypeScript, JavaScript, React, Angular, or similar", "radio", ["Yes", "No", "Not sure"], "Yes"),
                 ("5 years of experience building production web applications using TypeScript and Kubernetes", "radio", ["Yes", "No", "Not sure"], "No"),
                 ("8 years of software development experience in one or more programming languages (e.g., TypeScript, JavaScript, Python)", "radio", ["Yes", "No", "Not sure"], "No"),
                 ("5 years of software development experience in one or more programming languages (e.g., TypeScript, JavaScript, Python)", "radio", ["Yes", "No", "Not sure"], "Yes"),
                 ("Do you have over 3 years over professional software engineering experience?", "select", YN, "Yes"),
                 ("How many years of experience do you have with Kubernetes?", "text", None, "0"),
                 ("How many years of experience do you have with React?", "text", None, "5")]
        self.assertAnswers(p, cases)

    def test_without_skills_complete_nothing_is_ever_no(self):
        p = make_profile("US", skills_complete=False)
        self.assertParked(p, [("Do you have experience with Kubernetes?", "radio", YN), ("Do you have 3+ years commercial experience using PHP?", "radio", YN),
                              ("How many years of experience do you have with Kubernetes?", "text", None)])
        self.assertEqual(answer(p, "Do you have experience with React?", "radio", YN), "Yes")
        # a known figure below the threshold is a No even without skills_complete
        self.assertEqual(answer(p, "Do you have 8+ years of experience using React?", "radio", YN), "No")

    def test_implied_or_related_technologies_are_not_denied(self):
        p = make_profile("US")
        self.assertParked(p, [("Do you have experience with SQL?", "radio", YN), ("Do you have experience with Git?", "radio", YN),
                              ("Do you have experience with React Native?", "radio", YN), ("Do you have experience with AWS Lambda?", "radio", YN)])

    def test_multi_select_picks_exactly_the_known_options(self):
        p = make_profile("US")
        opts = ["Go", "Python", "Node.js / TypeScript", "Java", "Rust", "Other (please specify in open text)"]
        self.assertEqual(answer(p, "Which of the following server-side languages have you used professionally? (Select all that apply)", "checkbox", opts),
                         ["Python", "Node.js / TypeScript"])
        self.assertEqual(answer(p, "Which cloud platforms have you used professionally? (Select all that apply)", "checkbox",
                                ["AWS", "Google Cloud Platform (GCP)", "Microsoft Azure", "None of the above"]), ["AWS"])
        self.assertEqual(answer(p, "Which cloud platforms have you used professionally?", "checkbox", ["GCP", "Microsoft Azure", "None of the above"]), ["None of the above"])
        # zero matches and no none option: unknown; options that are not technologies are never ticked or denied
        self.assertParked(p, [("Which cloud platforms have you used professionally?", "checkbox", ["GCP", "Microsoft Azure"]),
                              ("Which of these have you built with in production?", "checkbox", ["RAG / vector databases", "Automated evals", "None of these"])])
        p2 = make_profile("US", skills_complete=False)
        self.assertParked(p2, [("Which cloud platforms have you used professionally?", "checkbox", ["GCP", "None of the above"])])

    def test_employment_history(self):
        p = make_profile("US")
        yes = [("Have you previously worked at or consulted for Example Corp?", "Yes"), ("Have you worked at Acme Labs in the past?", "Yes"),
               ("Have you previously worked at or consulted for GitLab?", "No"),
               ("Have you previously been employed by Flexport or any of its entities; or by an agency representing Flexport?", "No")]
        for label, want in yes:
            self.assertEqual(answer(p, label, "radio", YN), want, label)
        self.assertParked(p, [("Have you previously applied to GitLab?", "radio", YN), ("Have you interviewed with Stripe in the last year?", "radio", YN),
                              ("Have you worked at Acme?", "radio", YN)])  # partial name overlap: not No
        p2 = make_profile("US", employment_history_complete=False)
        self.assertParked(p2, [("Have you previously worked at or consulted for GitLab?", "radio", YN)])


class FactTopicTests(FormCoverageBase):
    def test_personal_and_legal_facts(self):
        p = make_profile("GB")
        cases = [("Are you okay with a 4-month contract?", "radio", ["YES", "NO"], "YES"),
                 ("Are you okay with 6-12 months contract with high potential to be extended?", "radio", ["YES", "NO"], "YES"),
                 ("Are you open to a part-time role?", "radio", YN, "No"),
                 ("We require all colleagues to meet in person 2-4 times a year, at internal company events lasting between 1 and 2 weeks. Would you be able to meet this requirement?", "select", ["No", "Yes"], "Yes"),
                 ("This role requires participation in an on-call rotation for production services, including potential night and weekend work. Are you willing and able to meet this requirement?", "select", YN, "Yes"),
                 ("Are you in a European time zone?", "radio", YN, "Yes"), ("Are you in an Americas time zone?", "radio", YN, "No"),
                 ("Are you able to overlap at least 4 hours with the US Pacific time zone?", "radio", YN, None),
                 ("Are you able to work in the European time zone?", "radio", YN, "Yes"), ("Are you able to work in the Asian time zone?", "radio", YN, "No"),
                 ("Are you subject to non-compete agreements with your current employer?", "radio", YN, "No"),
                 ("Current Salary", "text", None, "2500 GBP per month"), ("What is your current salary in GBP per month?", "text", None, "2500"),
                 ("Are you currently in full-time education?", "radio", YN, "No"),
                 ("What was your bachelor's university degree result, or expected result if you have not yet graduated?", "text", None, "2:1"),
                 ("How did you perform in mathematics at high school?", "select", ["Cannot recall", "Top 20% at school", "Top 10% at school"], "Top 10% at school"),
                 ("Maths grade", "text", None, "Top 10% at school"),
                 ("As a part of our hiring process, we run a criminal background check and all offers are contingent on passing that background check. Are you okay with this?", "radio", YN, "Yes"),
                 ("Have you ever been convicted of a felony?", "radio", YN, "No"), ("Do you hold an active security clearance?", "radio", YN, "No"),
                 ("Do you have a valid driving licence?", "radio", YN, "Yes"), ("Date of birth", "date", None, "1994-05-17"),
                 ("Date of birth (dd/mm/yyyy)", "text", None, "17/05/1994"), ("Date of birth - Month", "select", ["January", "May", "June"], "May"),
                 ("Date of birth - Day", "select", [str(i) for i in range(1, 32)], "17"),
                 ("Are you over 21 years old?", "radio", YN, "Yes"), ("At the time of application, are you 18+ years of age", "radio", YN, "Yes"),
                 ("Which AI coding tools do you use regularly?", "text", None, "Claude Code, GitHub Copilot"),
                 ("Do you currently use AI coding tools as a regular part of your workflow?", "radio", YN, "Yes")]
        for label, kind, options, want in cases:
            with self.subTest(label=label):
                self.assertEqual(answer(p, label, kind, options), want)

    def test_experience_topics(self):
        p = make_profile("GB")
        cases = [("Have you worked at a startup?", "Yes"), ("Have you worked on a globally distributed engineering team?", "Yes"),
                 ("Have you been part of an on-call rotation?", "Yes"), ("Do you have previous management experience?", "No"),
                 ("Have you shipped an LLM or generative AI system to production, used by real users and not just a prototype?", "Yes"),
                 ("Have you supported compliance-driven environments (SOC 2, HIPAA, PCI)?", "No"),
                 ("Do you have professional experience in fintech, payments, or financial services engineering?", "Yes"),
                 ("Do you have experience working remotely?", "Yes")]
        for label, want in cases:
            self.assertEqual(answer(p, label, "radio", YN), want, label)
        self.assertEqual(answer(p, "Do you have professional experience in fintech, payments, or financial services engineering?", "checkbox",
                                ["Yes — payments", "Yes — lending", "No fintech experience"]) , None)  # several yes options: not guessed

    def test_negated_and_compound_wording_stays_unknown(self):
        p = make_profile("GB")
        self.assertParked(p, [("Have you NOT been convicted of a felony?", "radio", YN), ("Is anyone in your family convicted of a crime?", "radio", YN),
                              ("Are you subject to any employment agreements and/or post-employment restrictions with your current employer or a past employer?", "radio", YN),
                              ("Have you signed any confidentiality, noncompetition, or non-solicitation agreements with your current or former employer?", "radio", YN),
                              ("Do you require a security clearance?", "radio", YN), ("Are you comfortable completing a live coding interview without AI assistance?", "radio", YN),
                              ("Which AI coding tools do you use regularly, and how do they fit into the way you build?", "text", None)])

    def test_ai_use_declarations_are_never_answered(self):
        p = make_profile("GB")
        for label, kind, opts in (("I have not used AI tools to write this application", "declaration", None),
                                  ("I confirm I will not use AI writing tools for this application", "declaration", ["Yes", "No"]),
                                  ("During this application process I agree to use only my own words and not AI writing tools", "select", ["No", "Yes"]),
                                  ("AI Policy for Application please indicate Yes if you agree", "select", YN)):
            code, d = run(p, label, kind, opts)
            self.assertEqual(d["answers"], {}, label)
            self.assertIsNotNone(code, label)

    def test_salary_currency_and_units_are_respected(self):
        p = make_profile("IN")
        self.assertParked(p, [("Expected CTC in lakhs (INR)", "text", None), ("Current salary in lakhs", "text", None), ("Current salary in USD per month", "text", None),
                              ("Current net salary", "text", None), ("Current salary per day", "text", None)])
        self.assertEqual(answer(p, "Current salary in INR per month", "text"), "2500")
        self.assertEqual(answer(p, "Expected annual salary (INR)", "number"), "48000")
        us = make_profile("US")
        self.assertEqual(answer(us, "What is your expected annual salary for this role? (in USD)", "number"), "48000")

    def test_working_arrangement_select(self):
        p = make_profile("GB")
        self.assertIsNone(answer(p, "Preferred work type", "radio", ["Onsite (Office)", "Hybrid"]))  # superseded: fully remote and no remote option
        self.assertEqual(answer(p, "Preferred work type", "radio", ["Onsite (Office)", "Hybrid", "Remote"]), "Remote")


REGRESSION = [
    ("Full Name", "text", None), ("Email Address", "text", None), ("Phone Number", "text", None), ("LinkedIn profile (optional)", "text", None),
    ("GitHub URL", "text", None), ("Portfolio URL", "text", None), ("Website", "text", None), ("Resume/CV", "file", None), ("Current location", "text", None),
    ("Where are you currently based? (City, State if applicable, Country)", "text", None), ("Country", "text", None), ("City", "text", None),
    ("Current or most recent employer", "text", None), ("Current or most recent job title", "text", None), ("Notice Period", "text", None),
    ("When can you start?", "text", None), ("Expected Salary", "text", None), ("Desired Salary", "text", None), ("Current Salary", "text", None),
    ("What is your salary expectation for this position? (In {CCY} per month)", "text", None), ("Are you willing to relocate?", "radio", YN),
    ("Are you open to a hybrid role?", "radio", ["Yes", "No", "Maybe"]), ("If hired, are you willing to travel?", "radio", YN),
    ("Are you currently employed?", "radio", YN), ("Are you over the age of 18?", "radio", YN), ("Are you currently in full-time education?", "radio", YN),
    ("Are you fluent in English?", "select", YN), ("Are you fluent (written and spoken) in English?", "text", None),
    ("What is your conversational English Level?", "select", ["A1 - Elementary", "A2 - Pre Intermediate", "B1 - Intermediate", "B2 - Upper Intermediate", "C1 - Advanced", "C2 - Proficiency"]),
    ("Do you have a Github and/or LinkedIn address to share?", "radio", YN), ("Years of relevant experience", "radio", ["0 - 3 years", "4 - 6 years", "7 - 10 years", "> 10 years"]),
    ("How many years of professional software engineering experience do you have?", "select", ["Less Than 5 Years", "5 - 9 years", "9- 12 years", "12- 16 years", "16+ years"]),
    ("How many years of experience do you have with React?", "text", None), ("Do you have 3+ years of experience using React?", "radio", YN),
    ("Do you have experience with Kubernetes?", "radio", YN), ("Are you okay with a 4-month contract?", "radio", YN),
    ("Have you worked at a startup or high-growth company?", "radio", YN), ("Have you previously worked at or consulted for Globex?", "radio", YN),
    ("Do you have a valid driving licence?", "radio", YN), ("Date of birth", "date", None), ("Phone Device Type", "select", ["Landline", "Mobile"]),
    ("Title", "select", ["Mr.", "Ms.", "Mrs.", "Dr."]), ("Given Name(s)", "text", None), ("Family Name", "text", None), ("Email ID", "text", None),
    ("Telephone Phone", "text", None), ("State of Residence", "text", None), ("What is your current country of residence?", "select", ["{HOME}", "Ghana", "Kenya"]),
    ("Postal code", "text", None), ("Bachelor's degree graduation year", "text", None), ("School name", "text", None), ("Degree", "select", ["Associate Degree", "Bachelor's Degree", "Master's Degree"]),
    ("Discipline/Field of Study", "text", None), ("What is your highest level of education?", "select", ["High School Diploma", "Bachelor's Degree", "Master's Degree"]),
    ("Do you now or in the future require visa sponsorship?", "radio", YN), ("Are you legally authorized to work in your country of residence?", "radio", YN),
    ("Are you legally authorized to work in the United States?", "radio", YN), ("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?", "radio", YN),
    ("Have you ever been convicted of a felony?", "radio", YN), ("Are you okay with a criminal background check?", "radio", YN),
    ("We require all colleagues to meet in person 2-4 times a year, at internal company events. Would you be able to meet this requirement?", "select", ["No", "Yes"]),
    ("Are you willing to participate in the on-call rotation as part of this role?", "radio", YN), ("Are you in a European time zone?", "radio", YN),
    ("Are you comfortable working a Monday to Friday schedule (with Saturday and Sunday off), from 9:00 AM to 5:00 PM?", "radio", ["YES", "NO"]),
    ("Which languages do you speak?", "text", None), ("Which cloud platforms have you used professionally? (Select all that apply)", "checkbox", ["AWS", "GCP", "None of the above"]),
    ("How did you hear about us?", "text", None), ("Do you have previous management experience?", "radio", YN),
    ("What was your bachelor's university degree result, or expected result if you have not yet graduated?", "text", None),
    ("Are you at least the minimum legal age required to perform this job in the location where the position is based?", "select", YN),
    ("Where are you based? Are you interested in remote or hybrid work?", "textarea", None), ("Preferred First Name", "text", None),
    ("Do you have experience with Python in production?", "radio", YN), ("Have you been part of an on-call rotation?", "radio", YN),
    ("Have you shipped an LLM or generative AI system to production?", "radio", YN), ("Do you have experience working remotely?", "radio", YN),
    ("Please share your LinkedIn Profile URL.", "text", None), ("Are you subject to non-compete agreements with your current employer?", "radio", YN),
    ("Do you hold an active security clearance?", "radio", YN), ("Last Name", "text", None),
]


class SecondPassTests(FormCoverageBase):
    def check_geo(self, p, label):
        code, d = run(p, label, "select", YN)
        return rules._location_bound_form(d["fields"], {}, p)

    def test_date_fields_get_iso_dates(self):
        p = make_profile("NG")
        today = rules._today().isoformat()
        for want, avail in ((today, {"earliest_start": "Immediately"}), (today, {"earliest_start": "ASAP"}), (today, {"earliest_start": "none"}),
                            ("2099-03-01", {"earliest_start": "2099-03-01"}), ("2099-03-01", {"earliest_start": "March 1, 2099"})):
            q = make_profile("NG", availability=avail)
            self.assertEqual(answer(q, "Potential Start Date", "date"), want, avail)
        self.assertIsNone(answer(make_profile("NG", availability={"earliest_start": "after my handover"}), "Potential Start Date", "date"))
        self.assertEqual(answer(p, "Potential Start Date", "text"), "Immediately")  # a text field keeps the stated words

    def test_notice_period_buckets(self):
        opts = ["Immediately", "Less than 2 weeks", "Up to 4 weeks", "5-8 weeks", "More than 8 weeks"]
        for notice, want in (("2 weeks", "Up to 4 weeks"), ("none", "Immediately"), ("1 week", "Less than 2 weeks"), ("6 weeks", "5-8 weeks"), ("30 days", None)):
            p = make_profile("NG", availability={"notice_period": notice, "earliest_start": "Immediately"})
            self.assertEqual(answer(p, "Notice period", "select", opts), want, notice)
        self.assertEqual(answer(make_profile("NG", availability={"notice_period": "1 month"}), "Notice period", "select", ["Up to 2 weeks", "1 month", "2 months"]), "1 month")
        self.assertIsNone(answer(make_profile("NG", availability={"notice_period": "negotiable"}), "Notice period", "select", opts))

    def test_over_is_strict_and_at_least_inclusive(self):
        p = make_profile("NG")  # 7 years in total, React 5
        for label, want in (("Do you have at least 7 years of experience?", "Yes"), ("Do you have 7+ years of experience?", "Yes"), ("Do you have more than 6 years of experience?", "Yes"),
                            ("Do you have over 7 years of experience?", None), ("Do you have more than 7 years of experience?", None),
                            ("Do you have more than 5 years of experience in React?", None), ("Do you have at least 5 years of experience in React?", "Yes"),
                            ("Do you have more than 4 years of experience in React?", "Yes"), ("Do you have more than 9 years of experience?", "No")):
            self.assertEqual(answer(p, label, "select", YN), want, label)

    def test_preferred_work_type_follows_the_work_preferences(self):
        p = make_profile("NG")
        self.assertEqual(answer(p, "Preferred work type", "select", ["Remote", "Hybrid", "On-site"]), "Remote")
        self.assertIsNone(answer(p, "Preferred work type", "select", ["Onsite (Office)", "Hybrid"]))  # fully remote, no remote option: not a hybrid answer
        q = make_profile("NG")
        q["work_preferences"].update(fully_remote=False, hybrid=True)
        self.assertEqual(answer(q, "Preferred work type", "select", ["Remote", "Hybrid", "On-site"]), "Hybrid")
        q["work_preferences"].update(hybrid=False)
        self.assertIsNone(answer(q, "Preferred work type", "select", ["Remote", "Hybrid", "On-site"]))

    def test_nysc_status_wording(self):
        for st, want in (("exempted", "Exempt"), ("completed", "Completed"), ("not_completed", "Yet to Serve")):
            p = make_profile("NG", local_eligibility={"nysc_status": st})
            for opts in (["Completed", "Yet to Serve", "Exempt", "Other"], ["Select option", "Completed", "Yet to Serve", "Exempt", "Other"]):
                self.assertEqual(answer(p, "What is your NYSC status?", "select", opts), want, (st, opts))
        p = make_profile("NG", local_eligibility={"nysc_status": "not_completed"})
        self.assertIsNone(answer(p, "What is your NYSC status?", "select", ["Completed", "Ongoing", "Yet to Serve", "Exempt"]))  # serving or not yet: ask
        self.assertIsNone(answer(p, "What is your NYSC certificate number?", "text"))

    def test_residence_in_other_places_is_a_certain_no(self):
        p = make_profile("NG")
        for label in ("Are you located in Poland?", "Do you reside in the United States or Canada?", "Are you based in the U.S., Canada, or Mexico?",
                      "Are you located in Europe?", "Do you live in California?", "Are you based in the EU?"):
            self.assertEqual(answer(p, label, "select", YN), "No", label)
        for label in ("Do you currently live in Nigeria?", "Are you located in Africa?", "Are you located in Nigeria or Kenya?"):
            self.assertEqual(answer(p, label, "select", YN), "Yes", label)
        for label in ("Do you currently live in Poland or plan to?", "Are you willing to relocate to Poland?", "Do you live in Georgia?",
                      "Do you live in Warsaw?", "Are you not located in Poland?",
                      "Do you live in the U.S. or plan to live in the U.S. by the time you start working?"):
            self.assertNotEqual(answer(p, label, "select", YN), "No", label)
        us = make_profile("US")
        self.assertEqual(answer(us, "Are you based in the U.S., Canada, or Mexico?", "select", YN), "Yes")
        self.assertEqual(answer(us, "Are you located in North America?", "select", YN), "Yes")
        self.assertIsNone(answer(us, "Do you live in California?", "select", YN))  # which US state is the home one is not asked of the profile here

    def test_restricted_residence_closes_the_job(self):
        ng, us = make_profile("NG"), make_profile("US")
        for label in ("This role is open to candidates in the US or Canada. Do you currently live there?",
                      "This role is open to candidates in the US or Canada. Do you currently live there? If no, please stop here",
                      "Candidates must currently live in the US. Do you currently live in the US?"):
            self.assertEqual(self.check_geo(ng, label)[0], "SKIPPED_GEO_RESTRICTED", label)
            self.assertEqual(self.check_geo(us, label), (None, []), label)
        self.assertEqual(self.check_geo(ng, "Are you located in Poland?"), (None, []))  # a plain question restricts nothing

    def test_citizenship_and_residence_status_no(self):
        p = make_profile("NG", nationality="Nigerian")
        for label in ("Are you a US citizen?", "Are you a citizen of the United States?", "Do you currently hold a valid residence status in Japan?"):
            self.assertEqual(answer(p, label, "select", YN), "No", label)
        self.assertIsNone(answer(p, "Are you a Nigerian citizen?", "select", YN))
        self.assertIsNone(answer(make_profile("NG", nationality="Nigerian", work_authorization={"countries": ["NG"], "complete": False}),
                                 "Are you a US citizen?", "select", YN))
        self.assertIsNone(answer(make_profile("NG", nationality="Nigerian", work_authorization={"countries": ["NG", "US"], "complete": True}), "Are you a US citizen?", "select", YN))
        self.assertIsNone(answer(make_profile("NG", nationality=None), "Are you a US citizen?", "select", YN))
        self.assertIsNone(answer(make_profile("NG", nationality="Nigerian/American"), "Are you a US citizen?", "select", YN))
        self.assertIsNone(answer(make_profile("NG", nationality="Nigerian", work_authorization={"countries": ["NG", "JP"], "complete": True}),
                                 "Do you currently hold a valid residence status in Japan?", "select", YN))

    def test_compound_experience_needs_the_named_domain(self):
        p = make_profile("NG")
        stem = "Do you have at least %d years of professional software engineering experience, including %s?"
        for n, tail, want in ((5, "substantial frontend development", "Yes"), (5, "building production web applications", "Yes"), (7, "substantial frontend development", None),
                              (8, "substantial frontend development", None), (5, "substantial mobile development", None), (5, "hands-on devops", None)):
            self.assertEqual(answer(p, stem % (n, tail), "select", YN), want, (n, tail))
        weak = make_profile("NG", skills=[{"name": "Python", "years": 2}], skill_years={})
        weak["experience"] = [{"name": "Example Corp", "kind": "employment", "title": "Engineer", "start": "2015-01", "end": "present", "technologies": ["Python"]}]
        self.assertIsNone(answer(weak, stem % (5, "substantial frontend development"), "select", YN))

    def test_salary_currency_and_period_selects(self):
        p = make_profile("US")
        self.assertEqual(answer(p, "Expected Salary? currency", "select", ["EUR", "USD", "GBP"]), "USD")
        self.assertEqual(answer(p, "Expected Salary? period", "select", ["Hourly", "Monthly", "Yearly"]), "Monthly")
        self.assertEqual(answer(p, "Current Salary? currency", "select", ["US Dollar ($)", "Euro"]), "US Dollar ($)")
        self.assertEqual(answer(p, "Current Salary? period", "select", ["Per Month", "Per Year"]), "Per Month")
        self.assertIsNone(answer(p, "Expected Salary? currency", "select", ["EUR", "GBP"]))
        self.assertIsNone(answer(p, "Expected Salary? period", "select", ["Weekly", "Daily"]))
        self.assertIsNone(answer(make_profile("US", current_compensation=None), "Current Salary? currency", "select", ["USD", "EUR"]))

    def test_text_labels(self):
        p = make_profile("US")
        for label, want in (("Who is your current or previous employer?", "Example Corp"), ("Preferred First & Last Name", "Jordan Rivera"),
                            ("Location (City, State)", "Austin, Texas"), ("Current location (City & State)", "Austin, Texas"),
                            ("City and state that you are based out of", "Austin, Texas"),
                            ("What compensation are you targeting?", "4000 USD per month"), ("What salary range are you targeting?", "4000 USD per month"),
                            ("Website (GitHub, Stack Overflow, ...)", "https://candidate.example.com/"),
                            ("How many years of experience do you have with React and TypeScript", "5"),
                            ("How many years of experience do you have with React and Node.js", "5")):
            self.assertEqual(answer(p, label), want, label)
        self.assertIsNone(answer(p, "Who was your previous employer?"))
        self.assertIsNone(answer(p, "How many years of experience do you have with React or Node.js"))
        self.assertIsNone(answer(p, "How many years of experience do you have with React and Rust"))
        nostate = make_profile("US")
        nostate["location"].pop("state")
        self.assertIsNone(answer(nostate, "Location (City, State)"))

    def test_self_rating_none_option(self):
        p = make_profile("US")
        zero = ["0 (no experience)", "1", "2", "3", "4 (advanced)", "5 (expert)"]
        self.assertEqual(answer(p, "On a scale from 0 to 5, how would you rate yourself in Rust?", "select", zero), "0 (no experience)")
        self.assertEqual(answer(p, "How would you rate your hands-on Go experience?", "select", ["1) No practical experience", "2) Foundational", "3) Working"]),
                         "1) No practical experience")
        self.assertIsNone(answer(p, "On a scale from 0 to 5, how would you rate yourself in Python?", "select", zero))  # listed: the level is the user's
        self.assertIsNone(answer(make_profile("US", skills_complete=False), "On a scale from 0 to 5, how would you rate yourself in Rust?", "select", zero))
        self.assertIsNone(answer(p, "On a scale from 0 to 5, how would you rate yourself in Rust?", "select", ["1", "2", "3"]))

    def test_generate_allowlist(self):
        p = make_profile("US")
        p["answers_policy"]["generate_narratives"] = True
        for label in ("Why Mercury?", "What about this role at Acme aligns with what you're looking for?", "Whats something you disagree with about how most companies build software",
                      "What specifically about this role or Acme's mission makes it a fit for you right now (200 words max)"):
            code, d = run(p, label, "textarea")
            self.assertEqual(d["fields"][0]["status"], "generate", label)
        for label in ("Why now?", "Why do you want to leave your current job?", "Why Braintrust? (DO NOT use AI; 1-2 informal sentences is ideal)", "Do you agree to the terms?"):
            code, d = run(p, label, "textarea")
            self.assertNotEqual(d["fields"][0]["status"], "generate", label)


class RegressionListTests(FormCoverageBase):
    def test_a_completed_profile_answers_ordinary_labels_without_parking(self):
        self.assertGreaterEqual(len(REGRESSION), 80)
        for iso in ("NG", "US", "DE"):
            p = make_profile(iso)
            for label, kind, options in REGRESSION:
                with self.subTest(iso=iso, label=label):
                    label = label.replace("{CCY}", COUNTRIES[iso][10])
                    options = [o.replace("{HOME}", COUNTRIES[iso][0]) for o in options] if options else options
                    code, d = run(p, label, kind, options, country=COUNTRIES[iso][0])
                    self.assertEqual(d["unknown_fields"], [], (label, d["fields"][0].get("why")))
                    self.assertEqual(len(d["answers"]), 1)


if __name__ == "__main__":
    unittest.main()
