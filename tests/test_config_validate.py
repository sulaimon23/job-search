import json
import os
import unittest

from tests.helpers import Env


def _swap_identity(text):
    """Replace the example identity of the fixture so the placeholder check does not fire."""
    for old, new in (("jane@example.com", "ada@mail.test"), ("Jane Doe", "Ada Tester"), ("Jane_Doe", "Ada_Tester"),
                     ("Jane", "Ada"), ("Doe", "Tester"), ("janedoe", "adatester"), ("jane-doe", "ada-tester"),
                     ("Example University", "Real University"), ("example\\\\s+university", "real\\\\s+university"),
                     ("Example Corp", "Real Corp"), ("Sample Contract Work", "Real Contract Work"),
                     ("Example Cloud Practitioner", "Real Cloud Practitioner"), ("Example Issuer", "Real Issuer")):
        text = text.replace(old, new)
    return text


class ConfigValidateTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(with_cvs=False, with_config=True)
        self.addCleanup(self.env.cleanup)
        self.cfg = os.path.join(self.env.ws, "job-search-config")
        for name in ("candidate-profile.json", "cv-selection.json"):
            self._rewrite(name, _swap_identity(self._read(name)))
        os.makedirs(os.path.join(self.env.ws, "cvs"))
        for f in ("Ada_Tester_AI.pdf", "Ada_Tester_DevOps.pdf", "Ada_Tester_Resume.pdf"):
            with open(os.path.join(self.env.ws, "cvs", f), "wb") as fh:
                fh.write(b"%PDF-1.4\n")

    def _read(self, name):
        with open(os.path.join(self.cfg, name), encoding="utf-8") as fh:
            return fh.read()

    def _rewrite(self, name, text):
        with open(os.path.join(self.cfg, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def _edit(self, name, fn):
        obj = json.loads(self._read(name))
        fn(obj)
        self._rewrite(name, json.dumps(obj))

    def validate(self):
        r = self.env.run("config", "validate")
        self.assertEqual(self.env.last_code, 0)
        return r

    def assertFails(self, needle):
        r = self.validate()
        self.assertFalse(r["ok"], r)
        self.assertTrue(any(needle in e for e in r["errors"]), r["errors"])
        return r

    def test_fixture_passes(self):
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["errors"], [])

    def test_does_not_create_state(self):
        self.validate()
        self.assertFalse(os.path.exists(os.path.join(self.env.ws, ".job-search-state")))

    def test_missing_file(self):
        os.remove(os.path.join(self.cfg, "cv-selection.json"))
        self.assertFails("cv-selection.json: file not found")

    def test_example_fallback_is_not_accepted(self):
        os.remove(os.path.join(self.cfg, "candidate-profile.json"))
        self.assertFails("candidate-profile.json: file not found")

    def test_bad_json(self):
        self._rewrite("candidate-profile.json", "{not json")
        self.assertFails("cannot parse JSON")

    def test_missing_key(self):
        self._edit("candidate-profile.json", lambda o: o["identity"].pop("email"))
        self.assertFails("identity: missing required key 'email'")

    def test_missing_top_level_key(self):
        self._edit("cv-selection.json", lambda o: o.pop("tie_breaker"))
        self.assertFails("missing required key 'tie_breaker'")

    def test_wrong_type(self):
        self._edit("candidate-profile.json", lambda o: o.update(years_experience="seven"))
        self.assertFails("years_experience: expected number")

    def test_missing_pdf(self):
        os.remove(os.path.join(self.env.ws, "cvs", "Ada_Tester_AI.pdf"))
        self.assertFails("Ada_Tester_AI.pdf not found")

    def test_not_a_pdf(self):
        with open(os.path.join(self.env.ws, "cvs", "Ada_Tester_AI.pdf"), "wb") as fh:
            fh.write(b"hello")
        self.assertFails("not a valid PDF")

    def test_cv_key_mismatch(self):
        self._edit("cv-selection.json", lambda o: o["cvs"].pop("ai"))
        self.assertFails("cv key mismatch")

    def test_bad_tie_breaker(self):
        self._edit("cv-selection.json", lambda o: o.update(tie_breaker="nope"))
        self.assertFails("tie_breaker")

    def test_bad_regex_known_answers(self):
        self._edit("candidate-profile.json", lambda o: o["known_answers"][0]["patterns"].append("(unclosed"))
        self.assertFails("invalid regex '(unclosed'")

    def test_bad_regex_cv_selection(self):
        self._edit("cv-selection.json", lambda o: o["cvs"]["ai"]["evidence_keywords"].update({"[bad": 1}))
        self.assertFails("invalid regex '[bad'")

    def test_bad_timezone(self):
        self._edit("candidate-profile.json", lambda o: o["timezone"].update(name="Mars/Olympus"))
        self.assertFails("not a valid IANA timezone")

    def test_leftover_placeholder(self):
        self._edit("candidate-profile.json", lambda o: o["identity"].update(email="jane@example.com"))
        self.assertFails("placeholder values")

    def test_raw_fixture_identity_is_placeholder(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "job-search-config", "candidate-profile.json"),
                  encoding="utf-8") as fh:
            self._rewrite("candidate-profile.json", fh.read())
        self.assertFails("placeholder values")

    def test_stale_home_country_warns(self):
        def edit(o):
            o["location"].update(country="Germany")
            o["known_answers"][0]["patterns"].append("(do you )?live in (kenya|nairobi)")
        self._edit("candidate-profile.json", edit)
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self.assertTrue(any("Kenya" in w for w in r["warnings"]), r["warnings"])

    def test_preflight_message_points_to_setup(self):
        env = Env(with_cvs=False, with_config=False)
        self.addCleanup(env.cleanup)
        r = env.run("preflight", "--mode", "run")
        self.assertTrue(any("/job-search-setup" in w for w in r["warnings"]), r["warnings"])


    def test_minimum_compensation_basis_must_be_gross(self):
        self._edit("candidate-profile.json", lambda o: o["minimum_compensation"].update(basis="net"))
        self.assertFails("enter the gross amount")
        self._edit("candidate-profile.json", lambda o: o["minimum_compensation"].pop("basis"))
        self.assertTrue(self.validate()["ok"])

    def test_run_settings_optional_and_valid_values(self):
        self._edit("candidate-profile.json", lambda o: o.pop("run_settings", None))
        self.assertTrue(self.validate()["ok"])
        for rs in ({}, {"max_parallel_browser_agents": 1}, {"max_parallel_browser_agents": 5}, {"max_parallel_browser_agents": 10}):
            self._edit("candidate-profile.json", lambda o: o.__setitem__("run_settings", rs))
            r = self.validate()
            self.assertTrue(r["ok"], (rs, r["errors"]))

    def test_run_settings_invalid_values(self):
        for v in (0, 11, -1, True, "5", 2.5, None):
            self._edit("candidate-profile.json", lambda o: o.__setitem__("run_settings", {"max_parallel_browser_agents": v}))
            self.assertFails("run_settings.max_parallel_browser_agents")
        self._edit("candidate-profile.json", lambda o: o.__setitem__("run_settings", 5))
        r = self.assertFails("run_settings: expected object")
        self.assertEqual(len([e for e in r["errors"] if "run_settings" in e]), 1)

    def test_emails_as_drafts_valid_and_invalid(self):
        for v in (True, False):
            self._edit("candidate-profile.json", lambda o: o.__setitem__("run_settings", {"emails_as_drafts": v}))
            r = self.validate()
            self.assertTrue(r["ok"], (v, r["errors"]))
        for v in (0, 1, "false", "true", None, 2):
            self._edit("candidate-profile.json", lambda o: o.__setitem__("run_settings", {"emails_as_drafts": v}))
            self.assertFails("run_settings.emails_as_drafts")

    def _set(self, **kw):
        self._edit("candidate-profile.json", lambda o: o.update(kw))

    def test_facts_and_answers_policy_optional_and_valid(self):
        self.assertIn("facts", json.loads(self._read("candidate-profile.json")))
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self._edit("candidate-profile.json", lambda o: (o.pop("facts"), o.pop("answers_policy")))
        self.assertTrue(self.validate()["ok"])
        for facts in ({}, {"nationality": "Nigerian"}, {"expected_compensation": {"amount": 50.5, "currency": "eur", "period": "year"}},
                      {"skill_years": {"react": 0, "node.js": 2.5}}, {"availability": {"notice_period": "1 month"}},
                      {"work_authorization": {"countries": []}}, {"local_eligibility": {"nimc_slip": False}},
                      {"current_role": {"employer": "Acme"}},
                      {"over_18": True, "willing_to_travel": False, "standard_hours_ok": True,
                       "skills": [{"name": "React", "years": 4.5}, {"name": "Jest"}, {"name": "Docker"}]}):
            self._set(facts=facts, answers_policy={"generate_narratives": True})
            r = self.validate()
            self.assertTrue(r["ok"], (facts, r["errors"]))

    def test_experience_dates_and_technologies(self):
        base = json.loads(self._read("candidate-profile.json"))["experience"]
        self.assertTrue(self.validate()["ok"])  # fixture roles carry title/start/end/technologies
        bad = [({"start": "March 2021"}, "experience[0].start"), ({"start": "2021-03", "end": "now"}, "experience[0].end"),
               ({"end": "2021-03"}, "experience[0].start"), ({"start": "2022-01", "end": "2021-01"}, "experience[0].end"),
               ({"technologies": "React"}, "experience[0].technologies"), ({"title": 5}, "experience[0].title")]
        for extra, needle in bad:
            e0 = {k: v for k, v in base[0].items() if k not in ("start", "end", "technologies", "title")}
            e0.update(extra)
            self._set(experience=[e0] + base[1:])
            self.assertFails(needle)

    def test_facts_invalid_values(self):
        cases = [
            ({"local_eligibility": {"nysc_status": "pending"}}, "facts.local_eligibility.nysc_status"),
            ({"local_eligibility": {"nimc_slip": "yes"}}, "facts.local_eligibility.nimc_slip"),
            ({"expected_compensation": {"amount": 1000, "currency": "US", "period": "month"}}, "facts.expected_compensation.currency"),
            ({"expected_compensation": {"amount": 1000, "currency": "USD", "period": "week"}}, "facts.expected_compensation.period"),
            ({"expected_compensation": {"amount": 0, "currency": "USD", "period": "month"}}, "facts.expected_compensation.amount"),
            ({"expected_compensation": {"amount": "1000", "currency": "USD", "period": "month"}}, "facts.expected_compensation.amount"),
            ({"expected_compensation": {"amount": 1000, "currency": "USD", "period": "month", "by_employment_type": {"contract": {"amount": 5, "currency": "dollar", "period": "hour"}}}},
             "by_employment_type.contract.currency"),
            ({"expected_compensation": {"amount": 1000, "currency": "USD", "period": "month", "by_employment_type": []}}, "by_employment_type"),
            ({"current_role": {"employer": 5}}, "facts.current_role.employer"),
            ({"current_role": {"since": "March 2021"}}, "facts.current_role.since"),
            ({"skill_years": {"react": -1}}, "facts.skill_years.react"),
            ({"skill_years": {"react": "5"}}, "facts.skill_years.react"),
            ({"skill_years": []}, "facts.skill_years"),
            ({"availability": {"notice_period": 2}}, "facts.availability.notice_period"),
            ({"work_authorization": {"countries": ["NGA"]}}, "facts.work_authorization.countries"),
            ({"work_authorization": {"countries": "NG"}}, "facts.work_authorization.countries"),
            ({"nationality": 5}, "facts.nationality"),
            ({"over_18": "yes"}, "facts.over_18"),
            ({"willing_to_travel": 1}, "facts.willing_to_travel"),
            ({"standard_hours_ok": None}, "facts.standard_hours_ok"),
            ({"skills": "React"}, "facts.skills"),
            ({"skills": [{"years": 3}]}, "facts.skills[0].name"),
            ({"skills": [{"name": "React", "years": -1}]}, "facts.skills[0].years"),
            ({"skills": [{"name": "React", "years": "5"}]}, "facts.skills[0].years"),
        ]
        for facts, needle in cases:
            self._set(facts=facts)
            self.assertFails(needle)
        self._set(facts=[])
        self.assertFails("facts: expected object")

    def test_facts_unknown_key_warns(self):
        self._set(facts={"shoe_size": 42})
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self.assertTrue(any("facts.shoe_size" in w for w in r["warnings"]), r["warnings"])

    def test_answers_policy_invalid(self):
        for ap in ({"generate_narratives": "true"}, {"generate_narratives": 1}):
            self._set(answers_policy=ap)
            self.assertFails("answers_policy.generate_narratives")
        self._set(answers_policy=True)
        self.assertFails("answers_policy: expected object")


    def test_new_optional_keys_have_type_checks(self):
        cases = (
            (lambda o: o["work_preferences"].update(apply_if_geo_unverified="yes"), "work_preferences.apply_if_geo_unverified"),
            (lambda o: o.update(outreach=[]), "outreach: expected object"),
            (lambda o: o.update(outreach={"experience_line": 5}), "outreach.experience_line"),
            (lambda o: o.update(outreach={"experience_line": "  "}), "outreach.experience_line"),
            (lambda o: o["facts"]["work_authorization"].update(complete="yes"), "facts.work_authorization.complete"),
            (lambda o: o["location"].update(address=12), "location.address"),
            (lambda o: o["location"].update(postal_code=100001), "location.postal_code"),
        )
        for fn, needle in cases:
            self.setUp()
            self._edit("candidate-profile.json", fn)
            self.assertFails(needle)

    def test_new_optional_keys_accepted(self):
        def edit(o):
            o["work_preferences"]["apply_if_geo_unverified"] = True
            o["facts"]["work_authorization"]["complete"] = True
            o["location"].update(address="1 Marina Road", postal_code="100001")
        self._edit("candidate-profile.json", edit)
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self.assertFalse(any("outreach.experience_line" in w for w in r["warnings"]), r["warnings"])

    def test_missing_experience_line_warns(self):
        for fn in (lambda o: o["outreach"].pop("experience_line"), lambda o: o.pop("outreach")):
            self.setUp()
            self._edit("candidate-profile.json", fn)
            r = self.validate()
            self.assertTrue(r["ok"], r["errors"])
            self.assertTrue(any("outreach.experience_line: not set" in w for w in r["warnings"]), r["warnings"])

    def test_empty_known_answers_is_valid(self):
        self._edit("candidate-profile.json", lambda o: o.update(known_answers=[]))
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        # present entries keep their shape checks
        self._edit("candidate-profile.json", lambda o: o.update(known_answers=[{"key": "x", "patterns": ["x"]}]))
        self.assertFails("known_answers[0]: missing required key")

    def test_form_patterns_are_optional_but_checked_when_present(self):
        self._edit("candidate-profile.json", lambda o: (o.pop("known_answers"), o.pop("unknown_patterns"), o.pop("form_matching_note", None)))
        self.assertTrue(self.validate()["ok"])
        self._edit("candidate-profile.json", lambda o: o.update(unknown_patterns=[{"category": "x", "patterns": ["(bad"]}]))
        self.assertFails("invalid regex")
        self._edit("candidate-profile.json", lambda o: o.update(unknown_patterns=[{"patterns": ["x"]}]))
        self.assertFails("missing required key 'category'")
        self._edit("candidate-profile.json", lambda o: o.update(unknown_patterns="x"))
        self.assertFails("unknown_patterns: expected an array")

    def test_minimal_profile_links_phone_last_name_optional(self):
        def edit(o):
            o.pop("links")
            for k in ("last_name", "phone", "phone_country_code", "phone_national"):
                o["identity"].pop(k, None)
            o["identity"].update(first_name="Ada", full_name="Ada")
            o["location"].pop("city")
            o["location"].pop("display")
            o.pop("work_preferences")
        self._edit("candidate-profile.json", edit)
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self.assertTrue(any("identity.phone" in w for w in r["warnings"]), r["warnings"])
        self._edit("candidate-profile.json", lambda o: o["identity"].pop("email"))
        self.assertFails("missing required key 'email'")
        self._edit("candidate-profile.json", lambda o: o["identity"].update(email="nope"))
        self.assertFails("is not an email address")

    def test_new_profile_keys_valid_and_invalid(self):
        def ok(o):
            o["target_roles"] = ["Data Engineer"]
            o["work_preferences"].update(apply_if_sponsorship_needed=True, apply_if_office_abroad=False)
            o["identity"].update(honorific="Dr", phone_type="Mobile")
            o["facts"].update(languages=[{"name": "English", "level": "native", "cefr": "C2", "rating_10": 9}], languages_complete=True,
                              skills_complete=False, employment_history_complete=True, employment_types_ok=["permanent", "contract"],
                              attend_events_ok=True, on_call_ok=False, overlap_regions_ok=["europe"], restrictive_agreements=False,
                              current_compensation={"amount": 1, "currency": "EUR", "period": "year"}, in_full_time_education=False,
                              degree_result="2:1", school_results={"mathematics": "A"}, criminal_record=False, background_check_ok=True,
                              security_clearance="none", drivers_license=True, date_of_birth="1990-01-31", ai_tools=["Claude Code"],
                              experience_topics={"startup": True, "fintech": False})
            o["facts"]["work_authorization"].update(status="Citizen", sponsorship_later=False)
            o["setup"] = {"version": 1, "declined": ["referees"], "answered_at": {"over_18": "2026-01-01"}}
        self._edit("candidate-profile.json", ok)
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        self.assertFalse(any("unknown key" in w for w in r["warnings"]), r["warnings"])
        bad = [
            (lambda o: o.update(target_roles="x"), "target_roles"),
            (lambda o: o["work_preferences"].update(apply_if_office_abroad="no"), "work_preferences.apply_if_office_abroad"),
            (lambda o: o["facts"].update(languages=[{"name": "X", "level": "godlike"}]), "facts.languages[0].level"),
            (lambda o: o["facts"].update(languages=[{"name": "X", "level": "basic", "cefr": "D9"}]), "cefr"),
            (lambda o: o["facts"].update(employment_types_ok=["slave"]), "facts.employment_types_ok"),
            (lambda o: o["facts"].update(overlap_regions_ok=["mars"]), "facts.overlap_regions_ok"),
            (lambda o: o["facts"].update(experience_topics={"astronomy": True}), "unknown topic"),
            (lambda o: o["facts"].update(experience_topics={"startup": "yes"}), "facts.experience_topics.startup"),
            (lambda o: o["facts"].update(date_of_birth="31/01/1990"), "facts.date_of_birth"),
            (lambda o: o["facts"].update(criminal_record="no"), "facts.criminal_record"),
            (lambda o: o["facts"].update(restrictive_agreements=0), "facts.restrictive_agreements"),
            (lambda o: o["facts"].update(current_compensation={"amount": 0, "currency": "EUR", "period": "year"}), "facts.current_compensation.amount"),
            (lambda o: o["facts"].update(ai_tools="Claude"), "facts.ai_tools"),
            (lambda o: o["facts"]["work_authorization"].update(status=5), "facts.work_authorization.status"),
            (lambda o: o["facts"]["work_authorization"].update(sponsorship_later="no"), "facts.work_authorization.sponsorship_later"),
            (lambda o: o.update(setup=[]), "setup: expected an object"),
            (lambda o: o.update(setup={"declined": "x"}), "setup.declined"),
        ]
        for fn, needle in bad:
            self.setUp()
            self._edit("candidate-profile.json", fn)
            self.assertFails(needle)

    def test_unanswered_important_questions_warn_in_one_line(self):
        self._edit("candidate-profile.json", lambda o: o.pop("facts"))
        r = self.validate()
        self.assertTrue(r["ok"], r["errors"])
        lines = [w for w in r["warnings"] if w.startswith("setup:")]
        self.assertEqual(len(lines), 1, r["warnings"])
        self.assertIn("important question(s) unanswered", lines[0])

    def test_regional_profiles_validate(self):
        for country, iso, region, tz, off in (("United States", "US", "americas", "America/New_York", -5), ("Germany", "DE", "europe", "Europe/Berlin", 1),
                                              ("India", "IN", "asia", "Asia/Kolkata", 5.5), ("Brazil", "BR", "americas", "America/Sao_Paulo", -3),
                                              ("Japan", "JP", "asia", "Asia/Tokyo", 9)):
            def edit(o):
                o["location"].update(country=country, country_iso2=iso, region=region, display=country)
                o["timezone"].update(name=tz, utc_offset_hours=off, label="UTC")
                o["facts"].pop("local_eligibility", None)
                o["facts"]["work_authorization"] = {"countries": [iso]}
                o["known_answers"], o["unknown_patterns"] = [], []
            self.setUp()
            self._edit("candidate-profile.json", edit)
            r = self.validate()
            self.assertTrue(r["ok"], (country, r["errors"]))


if __name__ == "__main__":
    unittest.main()
