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


if __name__ == "__main__":
    unittest.main()
