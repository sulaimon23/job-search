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


if __name__ == "__main__":
    unittest.main()
