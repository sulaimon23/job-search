"""What a form answer must never claim: for every rule that once produced a false statement, the wording that now waits for the user and the
ordinary wording that still gets its answer. Profiles are fictional."""
import unittest

from tests.test_form_coverage import YN, FormCoverageBase, answer, make_profile, run
from jobsearch_lib import rules

NO = object()  # parked


def skills(*names, **facts):
    """A software profile whose only stated skills are ``names``, declared complete."""
    p = make_profile("GB", skills=[{"name": n, "years": 5} for n in names], **facts)
    p["experience"] = []
    return p


def langs(*pairs):
    return make_profile("GB", languages=[{"name": n, "level": lv} for n, lv in pairs])


def education(*pairs):
    p = make_profile("GB")
    p["education"] = [{"qualification": q, "institution": "Example University %d" % i, "year": y} for i, (q, y) in enumerate(pairs)]
    return p


class TruthBase(FormCoverageBase):
    def check(self, p, label, want, options=YN, kind=None, **form):
        got = answer(p, label, kind or ("radio" if options else "text"), options, **form)
        self.assertEqual(got, None if want is NO else want, (label, options, form))

    def bound(self, p, label, options=YN, kind=None, **form):
        f = dict(form, fields=[{"label": label, "required": True, "kind": kind or ("radio" if options else "text"), "options": options or []}])
        return rules._location_bound_form(rules.check_form(f, p)[2]["fields"], f, p)[0]


class EmploymentTruthTests(TruthBase):
    def test_only_a_named_employer_is_answered(self):
        p = make_profile("GB")
        for label in ("Have you worked remotely before?", "Have you worked with Salesforce?", "Have you worked in healthcare?", "Have you worked night shifts?", "Have you worked abroad?",
                      "Have you worked with React before?", "Have you worked for Fortune 500 companies?", "Have you worked at Big 4 firms?", "Have you worked for UK clients?",
                      "Have you worked for government?", "Have You Worked At Night Before?", "Have you worked for a competitor?", "Have you worked in the United Kingdom before?"):
            self.check(p, label, NO)
        for label in ("Have you previously worked at GitLab?", "Have you ever worked for JPMorgan?", "Have you previously been employed by Stripe?", "Have you worked at Google or any of its subsidiaries?"):
            self.check(p, label, "No")
        self.check(p, "Have you previously worked at Example Corp?", "Yes")

    def test_spelling_and_short_forms_of_an_employer(self):
        p = make_profile("GB")
        p["experience"] += [{"name": n, "kind": "employment", "title": "Engineer", "start": "2016-01", "end": "2017-01"} for n in ("J.P. Morgan", "PwC")]
        self.check(p, "Have you ever worked for JPMorgan?", "Yes")
        self.check(p, "Have you ever worked for PricewaterhouseCoopers?", NO)
        self.check(p, "Have you ever worked for JPMorgan Chase?", NO)


class AuthorizationTruthTests(TruthBase):
    def test_the_country_is_the_country_of_the_job(self):
        p = make_profile("NG")
        self.check(p, "Will you require sponsorship to work in the country?", "Yes", country="Canada")
        self.check(p, "Are you legally authorized to work in the country?", "No", country="Canada")
        self.check(p, "Are you legally authorized to work in your country of residence?", "Yes", country="Canada")
        self.check(p, "Will you require sponsorship to work in your current location?", "No", country="Canada")

    def test_blocs_second_questions_and_restrictions_wait(self):
        p = make_profile("GB")
        for label in ("Are you authorized to work for any employer in Europe?", "Do you have the right to work for any employer in the EU?", "Are you legally authorized to work in the UK and EU?",
                      "Do you have the right to work in the UK or do you require sponsorship?", "Do you have the right to work in the UK or do you need a visa?",
                      "Do you have any restrictions to your right to work in the United Kingdom?", "Are you eligible for visa sponsorship in the UK?"):
            self.check(p, label, NO, country="United Kingdom")
            self.assertIsNone(self.bound(p, label, country="United Kingdom"), label)  # a question for the user, not a block
        self.check(p, "Are you authorized to work for any employer in the UK?", "Yes", country="United Kingdom")
        self.check(p, "Are you authorized to work in the UK without sponsorship?", "Yes", country="United Kingdom")

    def test_who_sponsors_is_not_who_is_authorised(self):
        label = "Do you currently need, or will you someday require, Initech to sponsor work authorization for you to work in the country of employment?"
        self.check(make_profile("US"), label, "No", country="United States")
        self.check(make_profile("GB"), label, "Yes", country="United States")
        self.assertIsNone(self.bound(make_profile("US"), label, country="United States"))
        self.assertEqual(self.bound(make_profile("GB"), label, country="United States"), "SKIPPED_WORK_AUTH_REQUIRED")

    def test_a_permit_leaves_the_future_open(self):
        future = "Will you now or in the future require visa sponsorship to work in the UK?"
        wa = {"countries": ["GB"], "complete": True, "status": "Graduate visa until 2027-06"}
        p = make_profile("GB", work_authorization=wa)
        for label in (future, "Do you require sponsorship to work in the UK?", "Are you authorized to work for any employer in the UK?", "Are you authorized to work in the UK without restrictions?",
                      "Do you currently have authorization to work in the country where you are located without employer sponsorship?"):
            self.check(p, label, NO)
        self.check(p, "Are you legally authorized to work in the UK?", "Yes")
        self.check(p, "Are you legally authorized to work in the United States?", "No")
        for later, want in ((True, "Yes"), (False, "No")):
            self.check(make_profile("GB", work_authorization=dict(wa, sponsorship_later=later)), future, want)
        self.check(make_profile("GB", work_authorization=dict(wa, countries=["GB", "DE"], sponsorship_later=True)), future, NO)
        for status in ("Citizen", "Permanent resident", "Indefinite leave to remain", "Settled status", "Green card holder", None):
            self.check(make_profile("GB", work_authorization=dict(wa, status=status)), future, "No")
        for status in ("Pre-settled status", "Permanent residence pending", "Not a citizen"):
            self.check(make_profile("GB", work_authorization=dict(wa, status=status)), future, NO)
        # a citizen of the country needs no sponsor there, whatever permit is held elsewhere
        ng = make_profile("GB", nationality="Nigerian", work_authorization={"countries": ["GB", "NG"], "complete": True, "status": "Graduate visa"})
        self.check(ng, "Will you now or in the future require sponsorship?", "No", country="Nigeria")

    def test_visa_status_only_where_it_applies_and_it_blocks_nothing(self):
        p = make_profile("GB")
        self.check(p, "Visa status", "Citizen", options=None, country="United Kingdom")
        self.assertIsNone(self.bound(p, "Visa status", options=None, country="United Kingdom"))
        q = make_profile("GB", nationality="British", work_authorization={"countries": ["GB", "NG"], "complete": True, "status": "Skilled Worker visa"})
        self.check(q, "Visa status", NO, options=None, country="Nigeria")
        self.assertIsNone(self.bound(q, "Visa status", options=None, country="Nigeria"))
        c = make_profile("GB", nationality="British", work_authorization={"countries": ["GB", "IE"], "complete": True, "status": "Citizen"})
        self.check(c, "Visa status", "Citizen", options=None, country="United Kingdom")
        self.check(c, "Visa status", NO, options=None, country="Ireland")

    def test_georgia_is_a_state_and_a_country(self):
        us, ge = make_profile("US"), make_profile("US", work_authorization={"countries": ["GE"], "complete": True})
        ge["location"].update(city="Tbilisi", state="", country="Georgia", country_iso2="GE", display="Tbilisi, Georgia")
        self.check(us, "Are you legally authorized to work in Georgia?", NO, country="United States")
        self.assertIsNone(self.bound(us, "Are you legally authorized to work in Georgia?", country="United States"))
        self.assertIsNone(self.bound(us, "Are you legally authorized to work in New Mexico?", country="United States"))
        self.check(ge, "Are you currently located in Georgia?", NO, country="United States")
        self.check(ge, "Are you currently located in Tbilisi, Georgia?", "Yes")
        self.check(ge, "Are you legally authorized to work in Georgia?", "Yes", country="Georgia")

    def test_residence_status_at_home_and_second_residence_questions(self):
        p = make_profile("JP", nationality="American", work_authorization={"countries": ["US"], "complete": True})
        label = "Do you currently hold a valid residence status in Japan?"
        self.check(p, label, NO)
        self.check(make_profile("NG"), label, "No")
        self.check(make_profile("NG"), "Are you located in Germany? If not, are you willing to relocate?", NO)
        self.check(make_profile("NG"), "Are you located in Germany? If no, please stop here", "No")

    def test_regions_whose_borders_are_disputed(self):
        def at(iso, name):
            p = make_profile("GB")
            p["location"].update(city="Exampletown", state="", country=name, country_iso2=iso, display=name)
            return p
        for p, area in ((at("CR", "Costa Rica"), "North America"), (at("TR", "Turkey"), "Asia"), (at("EG", "Egypt"), "Asia"), (make_profile("GB"), "Western Europe")):
            self.check(p, "Are you located in %s?" % area, NO)
        self.check(at("BR", "Brazil"), "Are you located in North America?", "No")
        self.check(at("TR", "Turkey"), "Are you located in Latin America?", "No")
        self.check(make_profile("GB"), "Are you located in the EU?", "No")


class OptionTruthTests(TruthBase):
    def test_a_qualified_option_is_not_a_plain_yes_or_no(self):
        p = make_profile("GB")
        auth, spon = "Are you legally authorized to work in the UK?", "Will you now or in the future require visa sponsorship to work in the UK?"
        self.check(p, auth, NO, ["Yes, with sponsorship", "No"])
        self.check(p, spon, NO, ["Yes", "No, but I will in the future"])
        self.check(p, spon, NO, ["Yes, I have the right to work in the UK", "No, I do not have the right to work in the UK"])
        self.check(p, "Do you have experience with React?", NO, ["Yes, 10+ years", "No"])
        self.check(p, "Do you have experience with React?", NO, ["Yes - expert", "No"])
        self.check(p, "Are you willing to relocate?", NO, ["Yes, with relocation assistance", "No"])
        self.check(p, auth, "Yes, I am", ["Yes, I am", "No, I am not"])
        self.check(p, auth, "Yes, I am legally authorized to work in the UK", ["Yes, I am legally authorized to work in the UK", "No, I am not authorized to work in the UK"])
        self.check(p, "Are you open to relocation?", "Yes - I can relocate.", ["Yes - I can relocate.", "No - I am looking for remote only."])


class LegalTruthTests(TruthBase):
    def test_clearance_text(self):
        for text in ("No clearance", "nil", "None.", "I do not hold one", "none", "N/A"):
            self.check(make_profile("GB", security_clearance=text), "Do you hold an active security clearance?", "No")
        for text, label in (("SC (expired 2021)", "Do you have an active security clearance?"), ("UK BPSS", "Do you hold an active DV clearance?"), ("NATO Secret", "Do you currently hold a Secret clearance?"),
                            ("Eligible for SC", "Do you hold a security clearance?")):
            self.check(make_profile("GB", security_clearance=text), label, NO)
        self.check(make_profile("GB", security_clearance="SC"), "Do you have an active security clearance?", "Yes")
        self.check(make_profile("GB", security_clearance="DV"), "Do you hold an active DV clearance?", "Yes")

    def test_criminal_record(self):
        clean, rec = make_profile("GB", criminal_record=False), make_profile("GB", criminal_record=True)
        for label in ("Have you ever been arrested?", "Have you ever been charged with a crime?", "Are you charged with any criminal offence?"):
            self.check(clean, label, NO)
            self.check(rec, label, NO)
        self.check(rec, "Have you ever been convicted of a felony?", NO)  # a record of which kind?
        self.check(clean, "Have you ever been convicted of a felony?", "No")  # no record at all
        for p, want in ((clean, "No"), (rec, "Yes")):
            self.check(p, "Do you have a criminal record?", want)
            self.check(p, "Have you ever been convicted of a crime?", want)

    def test_a_kind_of_restrictive_agreement(self):
        self.check(make_profile("GB", restrictive_agreements=True), "Are you subject to any non-solicitation agreements?", NO)
        self.check(make_profile("GB", restrictive_agreements=True), "Are you bound by any restrictive covenants?", "Yes")
        self.check(make_profile("GB", restrictive_agreements=False), "Are you subject to any non-solicitation agreements?", "No")

    def test_consent_is_given_for_data_terms_and_accuracy_only(self):
        p = make_profile("GB")
        for label, kind, opts in (("I certify that I hold an active nursing license", "checkbox", None), ("I confirm and agree that I have the right to work in the United States", "checkbox", None),
                                  ("I certify that I am a U.S. citizen", "checkbox", None), ("I attest that I have at least 5 years of experience with Kubernetes", "checkbox", None),
                                  ("Do you agree to work weekends and public holidays?", "radio", YN), ("Do you agree to a salary of $15 per hour?", "radio", YN), ("Do you agree to relocate to Berlin?", "radio", YN),
                                  ("Do you acknowledge that you have never been convicted of a felony?", "radio", YN), ("Do you agree to a drug test?", "radio", YN),
                                  ("I agree to the terms of employment", "checkbox", None), ("I do not consent to the processing of my data", "checkbox", None),
                                  ("How familiar are you with GDPR?", "text", None), ("AI writing tools declaration", "declaration", ["I confirm I have not used and will not use AI writing tools"])):
            code, d = run(p, label, kind, opts)
            self.assertEqual(d["answers"], {}, label)
            self.assertIsNotNone(code, label)
        for label in ("I agree to the privacy policy", "I certify that the information in this application is true", "I agree to the Terms of Service and Privacy Policy",
                      "I consent to the processing of my personal data", "I have read and understood the Candidate Privacy Notice",
                      "I certify that my answers are true and complete. I understand that false information may result in termination of employment."):
            self.check(p, label, "Yes", options=None, kind="checkbox")

    def test_confirming_accuracy_but_no_other_fact(self):
        p = make_profile("GB")
        for label in ("By submitting this application, I confirm that the information given is true and complete.", "I confirm that the information I have provided is accurate"):
            self.check(p, label, "Yes")
        for label in ("I confirm the details of my nursing registration are correct", "Please confirm that all information is correct and that you hold a US passport",
                      "I certify that my answers are true and that I possess a forklift permit", "I confirm my answers will be used in court"):
            self.check(p, label, NO)

    def test_common_wordings_about_working_without_sponsorship(self):
        for country, can, needs in (("GB", "Yes", "No"), ("US", "No", "Yes")):
            p = make_profile("GB")
            place = {"GB": "the United Kingdom", "US": "the United States"}[country]
            self.check(p, "Can you work in %s without sponsorship?" % place, can, job_country=country)
            self.check(p, "Do you require sponsorship either now or at a later date?", needs, job_country=country)
            self.check(p, "Are you currently authorised to work in the country where this job is based?", can, job_country=country)
            self.check(p, "Can you work in %s without supervision?" % place, NO, job_country=country)

    def test_background_check_consent_follows_the_stated_fact(self):
        label = "Do you consent to a background check?"
        self.check(make_profile("GB", background_check_ok=True), label, "Yes")
        self.check(make_profile("GB", background_check_ok=False), label, "No")
        self.check(make_profile("GB", background_check_ok=None), label, NO)

    def test_a_parked_declaration_can_be_answered_by_the_user(self):
        p = make_profile("GB")
        label = "Do you agree to work weekends and public holidays?"
        code, d = run(p, label, "radio", YN)
        self.assertTrue(d["unknown_fields"][0]["question_key"].startswith("label:"))
        p["known_answers"] = [{"key": "weekends", "patterns": ["do you agree to work weekends and public holidays"], "value": "No", "boolean": True, "source": "user"}]
        self.check(p, label, "No")
        self.check(p, "Do you agree to work weekends and night shifts?", NO)


class OwnAnswerFallbackTests(TruthBase):
    """A categorised question the facts cannot answer takes the user's own answer to exactly that label, unless it is legal."""

    LABEL = "How many years of experience do you have with COBOL?"
    PATTERN = "how many years of experience do you have with cobol"

    def mine(self, value, pattern=PATTERN, **kw):
        p = make_profile("GB", skills_complete=False)
        p["known_answers"] = [dict({"key": "mine", "patterns": [pattern], "value": value, "source": "user"}, **kw)]
        return p

    def test_exact_label_is_answered(self):
        self.check(make_profile("GB", skills_complete=False), self.LABEL, NO, None)
        self.check(self.mine("4"), self.LABEL, "4", None)

    def test_choice_needs_a_matching_option(self):
        self.check(self.mine("3-5 years"), self.LABEL, "3-5 years", ["0-2 years", "3-5 years"])
        self.check(self.mine("lots"), self.LABEL, NO, ["0-2 years", "3-5 years"])

    def test_reworded_label_is_not_answered(self):
        self.check(self.mine("4"), "How many years of experience do you have with COBOL today?", NO, None)

    def test_yes_no_needs_a_boolean_entry(self):
        label, pattern = "Are you willing to be on call?", "are you willing to be on call"
        self.check(self.mine("Yes", pattern), label, NO)
        self.check(self.mine("Yes", pattern, boolean=True), label, "Yes")

    def test_legal_and_identity_questions_ignore_it(self):
        for label, pattern in (("Will you require visa sponsorship in Narnia?", "will you require visa sponsorship in narnia"),
                               ("What is your passport number?", "what is your passport number")):
            self.check(self.mine("X1", pattern, boolean=True), label, NO)


class LanguageTruthTests(TruthBase):
    def test_other_names_of_a_listed_language(self):
        for listed, label in (("Mandarin Chinese", "Do you speak Mandarin?"), ("Mandarin", "Do you speak Chinese?"), ("Farsi", "Do you speak Persian?"), ("Brazilian Portuguese", "Are you fluent in Portuguese?"),
                              ("English (British)", "Are you fluent in English?"), ("Deutsch", "Do you speak German?")):
            self.check(langs((listed, "native")), label, "Yes")
        for listed, label in (("Chinese", "Do you speak Mandarin?"), ("Swiss German", "Do you speak German?"), ("Portugese", "Do you speak Portuguese?")):
            self.check(langs((listed, "native")), label, NO)
        self.check(langs(("English", "fluent")), "Do you speak German?", "No")

    def test_levels(self):
        self.check(langs(("English", "fluent")), "English level", NO, ["Non-fluent", "Basic", "Native"])
        self.check(langs(("English", "native")), "English level", NO, ["Not proficient", "Conversational"])
        self.check(langs(("English", "fluent")), "English level", "Fluent", ["Not fluent", "Fluent", "Native"])
        self.check(langs(("English", "professional")), "Are you proficient in English?", "Yes")
        self.check(langs(("English", "professional")), "Are you fluent in English?", NO)
        self.check(langs(("French", "basic")), "Do you speak French?", NO)

    def test_which_languages(self):
        p = langs(("English", "fluent"), ("French", "intermediate"), ("Spanish", "basic"))
        self.check(p, "Which languages do you speak?", "English, French, Spanish (basic)", options=None)
        self.check(p, "Which languages do you speak fluently?", "English", options=None)
        self.check(p, "Which languages can you speak natively?", NO, options=None)
        self.check(p, "What other languages do you speak?", "French, Spanish (basic)", options=None)
        self.check(p, "What foreign languages do you speak?", NO, options=None)
        self.check(p, "Which languages do you speak?", NO, ["English", "Spanish", "German"], kind="checkbox")
        self.check(p, "Which languages do you speak?", ["English", "French"], ["English", "French", "German"], kind="checkbox")


class SkillTruthTests(TruthBase):
    def test_software_years_belong_to_software_candidates(self):
        nurse = make_profile("GB", skills=[{"name": "Patient care", "years": 10}])
        nurse["target_roles"] = ["Registered Nurse"]
        nurse["experience"] = [{"name": "Example Hospital", "kind": "employment", "title": "Registered Nurse", "start": "2016-01", "end": "present"}]
        for label, opts in (("Do you have at least 5 years of software development experience?", YN), ("Do you have 8+ years of experience in software engineering?", YN),
                            ("How many years of software development experience do you have?", None), ("Years of software engineering experience", None)):
            self.check(nurse, label, NO, opts)
        self.check(nurse, "How many years of experience do you have?", "7", None)
        self.check(nurse, "Do you have at least 5 years of experience?", "Yes")
        self.check(make_profile("GB"), "How many years of software development experience do you have?", "7", None)

    def test_a_listed_technology_is_evidence_for_the_one_it_is_built_on(self):
        for have, asked in (("Laravel", "PHP"), ("Spring Boot", "Java"), ("EKS", "Kubernetes"), ("BigQuery", "GCP"), ("AngularJS", "Angular"), ("PySpark", "Spark"), ("Nuxt", "Vue"), ("Flutter", "Dart"),
                            (".NET", "C#"), ("C#", ".NET"), ("Cosmos DB", "Azure"), ("Keras", "TensorFlow"), ("MariaDB", "MySQL"), ("Apollo", "GraphQL"), ("iOS", "Swift"), ("Android", "Kotlin"), ("Hadoop", "Spark"), ("C", "C++")):
            self.check(skills(have), "Do you have experience with %s?" % asked, NO)
            self.check(skills(have), "How many years of experience do you have with %s?" % asked, NO, None)
            self.check(skills(have), "Which of these have you used?", NO, [asked, "None of the above"], kind="checkbox")
        self.check(skills("Laravel"), "Do you have experience with Rust?", "No")
        for asked in (".NET", "dotnet", ".NET Core"):
            self.check(skills(".NET"), "Do you have experience with %s?" % asked, "Yes")
            self.check(skills(".NET"), "How many years of experience do you have with %s?" % asked, "5", None)

    def test_zero_years_is_not_experience(self):
        for complete, want in ((True, "No"), (False, NO)):
            self.check(make_profile("GB", skill_years={"kotlin": 0}, skills_complete=complete), "Do you have experience with Kotlin?", want)
        for p in (make_profile("GB", skill_years={"kotlin": 0}), make_profile("GB", skills=[{"name": "React", "years": 5}, {"name": "Kotlin", "years": 0}])):
            self.check(p, "Do you have experience with Kotlin?", "No")
            self.check(p, "Which of the following languages have you used?", NO, ["Kotlin", "Java"], kind="checkbox")
        self.check(make_profile("GB", skill_years={"kotlin": 2}), "Do you have experience with Kotlin?", "Yes")

    def test_a_language_is_not_a_domain(self):
        self.check(skills("JavaScript", "Python"), "Do you have 5+ years of experience with frontend development?", NO)
        self.check(skills("JavaScript", "Python"), "Do you have 5+ years of experience with backend development?", NO)
        self.check(skills("React"), "Do you have 5+ years of experience with frontend development?", "Yes")
        self.check(skills("Django"), "Do you have 5+ years of experience with backend development?", "Yes")
        self.check(skills("React", "Next.js"), "Do you have 5+ years of experience with full stack development?", NO)

    def test_multi_select_with_a_condition(self):
        p, q = make_profile("GB"), "Which of the following technologies have you used?"
        self.check(p, q + " Only select those with 10+ years of experience.", NO, ["React", "AWS", "Java"], kind="checkbox")
        self.check(p, q, NO, ["React (8+ years)", "AWS (certified)", "Java"], kind="checkbox")
        self.check(p, q, NO, ["React", "Python (Django)"], kind="checkbox")
        self.check(p, q + " Select all that apply.", ["React", "AWS"], ["React", "AWS", "Java"], kind="checkbox")

    def test_years_from_the_cv_are_a_lower_bound(self):
        p = make_profile("GB", skills=[{"name": "React"}], skills_complete=False)
        p["experience"] = [{"name": "Example Corp", "kind": "employment", "title": "Software Engineer", "start": "2024-01", "end": "2026-01", "technologies": ["React"]}]
        self.check(p, "Do you have 5+ years of experience with React?", NO)
        self.check(p, "Do you have 2+ years of experience with React?", "Yes")
        self.check(make_profile("GB", skills=[{"name": "React", "years": 2}]), "Do you have 5+ years of experience with React?", "No")

    def test_swift_the_payments_network(self):
        p = skills("Swift")
        self.check(p, "Do you have experience with SWIFT?", NO)
        self.check(p, "Which of these have you used?", NO, ["SWIFT", "Kafka", "None of these"], kind="checkbox")
        self.check(p, "Do you have experience with Swift?", "Yes")


class ArrangementTruthTests(TruthBase):
    def test_named_time_zones(self):
        self.check(make_profile("BR"), "Are you in the EST timezone?", "No")
        self.check(make_profile("GB"), "Are you in the CET timezone?", "No")
        self.check(make_profile("DE"), "Are you in the CET timezone?", "Yes")
        self.check(make_profile("US"), "Are you in the Central time zone?", "Yes")
        self.check(make_profile("GB"), "Are you in a European time zone?", "Yes")

    def test_us_the_pronoun_and_work_in_a_place(self):
        p = make_profile("GB", overlap_regions_ok=["americas"])
        for label in ("Are you willing to work with us?", "Can you work with us?", "Are you able to work in Europe?", "Are you able to work in the US?", "Are you able to work PST hours?"):
            self.check(p, label, NO)
        self.check(p, "Are you able to work US hours?", "Yes")
        self.check(p, "Are you able to overlap at least 4 hours with EST?", "Yes")
        self.check(p, "Are you able to work in the Asian time zone?", "No")

    def test_full_time_is_not_a_contract_type(self):
        self.check(make_profile("GB", employment_types_ok=["contract", "freelance"]), "Are you willing to work full-time?", NO)
        self.check(make_profile("GB", employment_types_ok=["permanent"]), "Are you open to a full-time role?", "Yes")
        self.check(make_profile("GB", employment_types_ok=["contract"]), "Are you open to a permanent role?", "No")

    def test_topics_wider_or_narrower_than_the_question(self):
        yes = make_profile("GB", experience_topics={"people_management": True, "customer_facing": True, "fintech": True, "startup": True})
        no = make_profile("GB", experience_topics={"people_management": False, "customer_facing": False, "fintech": False, "startup": False})
        for label, a, b in (("Have you ever managed engineers?", NO, "No"), ("Do you have experience in customer-facing technical roles?", NO, "No"),
                            ("Do you have experience in fintech, payments, or financial services engineering?", "Yes", NO), ("Have you worked at high-growth companies?", NO, NO),
                            ("Do you have experience in fintech?", "Yes", "No"), ("Have you worked at a startup?", "Yes", "No")):
            self.check(yes, label, a)
            self.check(no, label, b)

    def test_profile_links(self):
        p = make_profile("GB")
        p["links"] = {"linkedin": "https://www.linkedin.com/in/candidate-example/"}
        self.check(p, "Do you have a GitHub profile?", NO)
        self.check(p, "Do you have a GitHub and LinkedIn profile?", NO)
        self.check(p, "Do you have a LinkedIn profile?", "Yes")
        self.check(p, "Do you have a GitHub or LinkedIn profile?", "Yes")

    def test_lives_there_or_would_relocate(self):
        p, q = make_profile("NG"), "Do you currently live or are you willing to relocate to the job\u2019s location?"
        self.check(p, q, "Yes")
        self.check(p, q.replace("?", " at your own expense?"), NO)
        p["work_preferences"]["relocation"] = False
        self.check(p, q, NO)

    def test_if_not_there_would_you_relocate(self):
        p, q = make_profile("NG"), "If you are not based in Austin, Lisbon or London, are you willing to relocate to one of these cities?"
        self.check(p, q, "Yes")
        self.check(p, q.replace("?", " at your own expense?"), NO)
        self.check(p, "If you are not based in Austin, are you legally able to work there?", NO)

    def test_relocation_on_a_condition(self):
        p = make_profile("GB")
        self.check(p, "Are you willing to relocate to Berlin at your own expense?", NO)
        self.check(p, "Are you willing to relocate to Berlin within 2 weeks?", NO)
        self.check(p, "Are you willing to relocate to Berlin?", "Yes")


class EducationTruthTests(TruthBase):
    LEVELS = ["High school diploma", "Bachelor's degree", "Master's degree", "Doctorate"]

    def test_highest_level(self):
        q = "Highest level of education"
        self.check(education(("BSc Computer Science", 2012), ("MSc Computer Science", 2014)), q, "Master's degree", self.LEVELS)
        self.check(education(("BSc Computer Science", 2012), ("MSc Computer Science", 2014)), "Bachelor's degree graduation year", "2012", None)
        self.check(education(("BSc Computer Science", 2012), ("MSc Computer Science", 2014)), "Highest degree year of graduation", "2014", None)
        self.check(education(("Diploma in Nursing", 2012)), q, NO, self.LEVELS)
        self.check(education(("Master Electrician", 2012)), q, NO, self.LEVELS)
        self.check(education(("Master of Arts in History", 2012)), q, "Master's degree", self.LEVELS)
        self.check(education(("BSc Computer Science", 2012)), q, "Bachelor's degree", self.LEVELS)

    def test_having_a_degree(self):
        bsc, msc = education(("BSc Biology", 2012)), education(("MSc Biology", 2014))
        self.check(bsc, "Do you have a Bachelor's degree?", "Yes")
        self.check(msc, "Do you have a bachelor's degree or higher?", "Yes")
        for p, label in ((msc, "Do you have a Bachelor's degree?"), (bsc, "Do you have a Master's degree?"), (bsc, "Do you have a Bachelor's degree in Computer Science?"),
                         (bsc, "Do you not have a Bachelor's degree?"), (education(("BSc Biology", 2099)), "Do you have a Bachelor's degree?")):
            self.check(p, label, NO)

    def test_an_unfinished_degree_is_not_the_highest_one(self):
        for entry in (("BSc Computer Science", 2099), ("BSc Computer Science (incomplete)", 2019)):
            self.check(education(entry), "Highest level of education completed", NO, self.LEVELS)
        self.check(education(("BSc Computer Science", 2012), ("MSc Computer Science (in progress)", None)), "Highest level of education", "Bachelor's degree", self.LEVELS)


class SalaryTruthTests(TruthBase):
    def test_another_currency_or_net_pay(self):
        p = make_profile("US")
        for label in ("Expected annual salary (₹)", "Expected annual salary in HUF", "Expected annual salary (THB)", "Expected monthly salary (zł)", "Expected monthly salary (kr)", "Expected monthly salary (RM)",
                      "Expected annual salary (¥)", "Expected annual salary (Rs.)", "Expected annual salary in local currency", "Expected monthly salary (after tax)", "Expected net monthly salary"):
            self.check(p, label, NO, None)
        self.check(p, "Expected annual salary (USD)", "48000", None)
        self.check(p, "Expected gross monthly salary ($)", "4000", None)
        self.check(make_profile("IN"), "Expected monthly salary (₹)", "4000", None)
        self.check(make_profile("JP"), "Expected monthly salary (¥)", "4000", None)


class AnswerMatchingDec18Tests(TruthBase):
    """Questions the profile answers that used to park (2026-12-18), with the wording that must keep parking."""
    BANDS = ["3\u20135 years", "5\u20138 years", "8\u201312 years", "12+ years"]
    OWNERSHIP = ["5+ years (including ownership of features/systems)", "3\u20135 years", "1\u20133 years", "Less than 1 year"]

    def domains(self, **years):
        sy = {"backend": 3, "full-stack": 2, "devops": 2}
        sy.update(years)
        return make_profile("NG", skills=[], skills_complete=False, skill_years=sy)

    def test_sponsorship_with_no_country_on_a_remote_role(self):
        p = make_profile("NG")
        for label in ("Will you now or in the future require visa sponsorship?", "Do you require visa sponsorship?",
                      "Do you now, or will you at any point in the future, require sponsorship?", "Will you now or in the future require sponsorship?"):
            self.check(p, label, "No")
            self.check(p, label, "No", country="Remote")
            self.check(p, label, "No", country="Worldwide")
            self.check(p, label, NO, country="Europe")  # a region may require living there
            self.check(p, label, "Yes", country="United States")
            self.check(p, label, "No", country="Nigeria")
            self.assertIsNone(self.bound(p, label))
        self.check(p, "Will you now or in the future require visa sponsorship?", "NO", ["YES", "NO"])
        self.check(p, "Will you require sponsorship for a US work visa?", "Yes")  # a named country keeps the country rule
        self.check(p, "Do you require sponsorship to work in Nigeria?", "No")

    def test_sponsorship_wording_that_still_parks(self):
        p = make_profile("NG")
        for label in ("Visa", "Do you require sponsorship? (only for US-based roles)",
                      "Will you now, or in the future, require sponsorship for employment visa status (e.g. H-1B visa status)? (Applicable to roles posted in the US only)",
                      "Will you now or in the future require sponsorship from anyone other than your current employer?",
                      "Are you authorized to work in the country of employment?", "Are you eligible to work in the intended location (without sponsorship)?",
                      "Are you legally authorized to work and do you require sponsorship?"):
            self.check(p, label, NO, ["Yes", "No", "Not applicable"] if "Applicable" in label else YN)
        visas = ["No", "Yes, Netherlands Highly Skilled Migrant Visa", "Yes, EU Blue Card", "Yes, but not one of the visas listed here"]
        self.check(p, "Will you now or in the future require sponsorship for a visa to remain in your current location?", NO, visas, kind="select")
        # the home country is not one the candidate is authorised in: no answer from home
        self.check(make_profile("NG", work_authorization={"countries": ["GB"], "complete": True, "status": "Citizen"}),
                   "Will you now or in the future require visa sponsorship?", NO)

    def test_domain_years(self):
        p = self.domains()
        self.check(p, "How many years of professional backend engineering experience do you have?", "3\u20135 years", self.BANDS)
        self.check(p, "How many years of professional backend engineering experience do you have?", "3", None)
        self.check(p, "How many years of professional full-stack engineering experience do you have?", "2", None)
        self.check(p, "How many years of front-end development experience do you have?", NO, None)  # no years stored
        self.check(p, "How many years of hands-on DevOps experience do you have, and which cloud platforms have you worked with?", NO, None, kind="textarea")
        self.check(p, "How many years of professional backend engineering experience do you have in fintech?", NO, None)
        for label in ("How many years of experience do you have building software in production environments?",
                      "How many years of professional software engineering experience do you have? Please describe in detail.",
                      "How many years of experience do you have with Python?", "How many years of experience do you have with Java?"):
            self.check(p, label, NO, None, kind="textarea" if "detail" in label else None)

    def test_year_bands(self):
        label = "How many years of professional backend engineering experience do you have?"
        self.check(self.domains(backend=5), label, NO, self.BANDS)  # on the boundary of two bands
        self.check(self.domains(backend=12), label, NO, self.BANDS)
        self.check(self.domains(backend=13), label, "12+ years", self.BANDS)
        self.check(self.domains(backend=2), label, NO, self.BANDS)  # below every band
        self.check(self.domains(backend=0.5), label, "Less than 1 year", ["Less than 1 year", "1\u20133 years", "3\u20135 years", "5+ years"])
        self.check(self.domains(backend=4), label, "3\u20145 years", ["Less than 1 year", "1 \u2014 3 years", "3\u20145 years", "5+ years"])
        # a numeric option that cannot be read may hold the figure too: never a guess
        for y in (4, 5, 6):
            self.check(self.domains(backend=y), label, NO, self.OWNERSHIP)

    def test_domain_threshold(self):
        p = self.domains()
        self.check(p, "Do you have 2+ years of experience as a Full-Stack Developer?", "Yes")
        self.check(p, "Do you have at least 3 years of professional backend engineering experience?", "Yes")
        self.check(p, "Do you have 2 years of experience as a backend engineer?", "Yes")
        for label in ("Do you have 3+ years of experience as a Full-Stack Developer?",  # short of it: never No
                      "Do you have 2+ years of experience as a Full-Stack Developer and team lead?",
                      "Do you have 2+ years of experience managing full-stack developers?",
                      "Do you have 2+ years of experience as a Frontend Developer?",
                      "Do you have 6 years of Python?", "Do you have 3+ years of experience leading backend teams?"):
            self.check(p, label, NO)

    def test_english_cefr_minimum(self):
        def cefr(level, **e):
            return make_profile("NG", languages=[dict({"name": "English", "level": "professional", "cefr": level}, **e)])
        c1, b2 = cefr("C1"), cefr("B2")
        for label in ("Do you have advanced English proficiency (C1 or higher) in both written and spoken forms?", "Do you have advanced English (C1 or higher)?",
                      "Do you have English proficiency (C1 or higher)?"):
            self.check(c1, label, "Yes")
            self.check(b2, label, NO)  # never No
        self.check(c1, "Do you have English (C2 or higher)?", NO)
        self.check(b2, "Do you have English proficiency (B2 or higher)?", "Yes")
        self.check(b2, "Do you have advanced English (B2 or higher)?", NO)  # "advanced" is C1
        self.check(make_profile("NG", languages=[{"name": "English", "level": "fluent"}]), "Do you have advanced English (C1 or higher)?", NO)
        self.check(c1, "Do you have advanced English proficiency (C1 or higher) and an IELTS certificate?", NO)
        levels = ["Advanced", "Upper Intermediate", "Intermediate", "Elementary", "Beginner"]
        self.check(c1, "What is your English conversation level?", "Advanced", levels, kind="select")
        self.check(b2, "What is your English conversation level?", "Upper Intermediate", levels, kind="select")
        ilr = ["Native Language", "Full Professional Proficiency.", "Professional Working Proficiency", "Limited Working Proficiency", "No Proficiency"]
        self.check(c1, "How is your proficiency in communicating in English?", NO, ilr, kind="select")
        self.check(c1, "On a scale of 1 to 10, with 1 being basic and 10 being native-like fluency, how would you rate your English proficiency?", NO, None)

    def test_experience_from_profile(self):
        p = make_profile("NG")
        for label in ("Have you worked on a distributed team?", "Have you worked at a startup?", "Do you use AI coding tools?", "Are you comfortable being on-call?",
                      "Are you happy being on call?"):
            self.check(p, label, "Yes")
        self.check(make_profile("NG", on_call_ok=None), "Are you comfortable being on-call?", NO)
        for label in ("Are you comfortable being on-call 24/7?", "Are you comfortable being on-call on weekends?",
                      "Have you worked on a distributed team of more than 50 engineers?", "Describe your experience working at a startup."):
            self.check(p, label, NO)
        self.check(p, "Have you worked on a globally distributed engineering team \u2014 with colleagues or stakeholders in multiple countries, communicating primarily in English?", NO,
                   ["Yes \u2014 distributed across multiple regions with English as the primary work language",
                    "Yes \u2014 some international teammates but my core team was local", "No \u2014 I have worked only on locally based teams"])
        self.check(p, "Have you worked at a startup or high-growth company (Series A\u2013D, fewer than ~500 employees)?", NO,
                   ["Yes \u2014 startup or early-stage company", "Yes \u2014 growth-stage or scale-up company", "No \u2014 primarily at large enterprises"])
        self.check(p, "Do you currently use AI coding tools (e.g., GitHub Copilot, Claude, Cursor, ChatGPT) as a regular part of your engineering workflow?", NO,
                   ["Yes \u2014 daily use, core part of how I work", "Yes \u2014 regular use for specific tasks (code generation, debugging, reviews)",
                    "Occasionally \u2014 I have tried them but do not use them consistently", "I have not used AI coding tools"])

    def test_notice_options(self):
        p = make_profile("NG", availability={"notice_period": "Immediately", "earliest_start": "Immediately"})
        for label in ("What is your notice period?", "When can you start?"):
            self.check(p, label, "Immediately (0 days)", ["Immediately (0 days)", "2 weeks", "1 month"], kind="select")
            self.check(p, label, "Immediately / 0 days", ["Immediately / 0 days", "1-2 weeks", "1 month"], kind="select")
            self.check(p, label, "2 weeks or less", ["2 weeks or less", "1 month", "2 months+"], kind="select")
            self.check(p, label, "Available immediately", ["Available immediately", "1 month"], kind="select")
            self.check(p, label, NO, ["Immediately (2 weeks)", "1 month"], kind="select")  # the two halves disagree
            self.check(p, label, NO, ["1 month", "2 months", "3 months+"], kind="select")
            self.check(p, label, NO, ["Immediately (subject to visa)", "1 month"], kind="select")


class StateResidenceTests(unittest.TestCase):
    def test_states_in_a_residence_requirement(self):
        def code(state, where, key="requires_residence_in"):
            p = make_profile("US")
            p["location"]["state"] = state
            geo = {"work_mode": "remote", key: where, "residence_requirement_quote": "Applicants must reside in %s" % " or ".join(where)}
            return rules._check_geography(geo, rules.home_from_profile(p))[0]
        for state in ("Texas", "TX"):
            self.assertNotEqual(code(state, ["California", "Texas"]), "SKIPPED_GEO_RESTRICTED")
            self.assertNotEqual(code(state, ["TX", "NY"]), "SKIPPED_GEO_RESTRICTED")
            self.assertEqual(code(state, ["California"]), "SKIPPED_GEO_RESTRICTED")
            self.assertEqual(code(state, ["Canada"]), "SKIPPED_GEO_RESTRICTED")
            self.assertEqual(code(state, ["Texas"], "excluded_countries"), "SKIPPED_GEO_RESTRICTED")
            self.assertNotEqual(code(state, ["United States"]), "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(code("California", ["CA"]), "SKIPPED_GEO_RESTRICTED")  # an ISO code alone is Canada


class StoredChoiceAnswerTests(TruthBase):
    """A question that opens like a yes/no one but offers descriptive options is a choice question: the user's own stored answer to exactly
    that label is used when it is word for word one of the options, so it is not asked again on every run."""
    LABEL = "Do you have professional experience with Rust, including systems work in production?"
    OPTS = ["Yes - Rust is my main language", "Some production experience with Rust", "No - I use other languages", "No systems experience"]

    def profile(self, value, **kw):
        p = make_profile("GB")
        p["known_answers"] = [dict({"key": "rust", "patterns": ["do you have professional experience with rust.{0,5}including systems work in production"],
                                    "value": value, "source": "user"}, **kw)]
        return p

    def test_a_stored_option_answers_the_choice_question(self):
        self.check(self.profile("Some production experience with Rust"), self.LABEL, "Some production experience with Rust", self.OPTS)

    def test_a_stored_answer_that_is_not_an_option_stays_parked(self):
        self.check(self.profile("Some experience with Rust"), self.LABEL, NO, self.OPTS)

    def test_a_bare_yes_is_not_taken_for_a_descriptive_option(self):
        self.check(self.profile("Yes"), self.LABEL, NO, self.OPTS)

    def test_a_reworded_label_is_never_matched(self):
        self.check(self.profile("Some production experience with Rust"), "Do you have experience with Rust in production systems?", NO, self.OPTS)


if __name__ == "__main__":
    unittest.main()
