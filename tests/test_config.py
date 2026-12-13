import json
import shutil
import os
import unittest

from tests.helpers import Env, BaseCase, FIXTURE_CONFIG


def write_profile(env, **loc_tz):
    """Rewrite the workspace profile with a different location / timezone."""
    path = os.path.join(env.ws, "job-search-config", "candidate-profile.json")
    with open(path) as fh:
        prof = json.load(fh)
    prof["location"].update(loc_tz.get("location", {}))
    prof["timezone"].update(loc_tz.get("timezone", {}))
    with open(path, "w") as fh:
        json.dump(prof, fh)


class ConfigResolutionTests(unittest.TestCase):
    def test_empty_workspace_uses_example_and_asks_for_setup(self):
        env = Env(with_cvs=False, with_config=False)
        self.addCleanup(env.cleanup)
        r = env.run("preflight", "--mode", "run")
        self.assertTrue(r["setup_required"], r)
        self.assertFalse(r["ok"], r)
        self.assertTrue(r["config"]["using_example"])
        self.assertTrue(r["config"]["candidate-profile.json"]["path"].endswith("candidate-profile.example.json"))
        self.assertTrue(any("Setup required" in w for w in r["warnings"]), r["warnings"])
        self.assertEqual(r["cv_unavailable"], [])  # no CV noise before setup
        self.assertIn("/job-search-setup", r["setup_message"])
        self.assertEqual(len(r["warnings"]), 1)

    def test_commands_refuse_without_config(self):
        env = Env(with_cvs=False, with_config=False)
        self.addCleanup(env.cleanup)
        for argv in (("profile", "brief"), ("run", "step", "--mode", "run", "--run-id", "R-1"), ("job", "check", "--json", "{}"),
                     ("cv", "select", "--json", "{}")):
            r = env.run(*argv, expect=1)
            self.assertTrue(r["setup_required"], (argv, r))
            self.assertIn("/job-search-setup", r["error"])
        self.assertFalse(os.path.exists(env.db_path))

    def test_unchanged_example_copy_needs_setup(self):
        env = Env(with_cvs=False, with_config=False)
        self.addCleanup(env.cleanup)
        cfg = os.path.join(env.ws, "job-search-config")
        os.makedirs(cfg)
        for name in ("candidate-profile", "cv-selection"):
            shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", name + ".example.json"), os.path.join(cfg, name + ".json"))
        r = env.run("preflight", "--mode", "run")
        self.assertTrue(r["setup_required"], r)
        self.assertFalse(r["ok"], r)
        self.assertTrue(any("unchanged example" in e for e in r["registry"]["errors"]), r["registry"])

    def test_workspace_config_wins_over_example(self):
        env = Env()
        self.addCleanup(env.cleanup)
        r = env.run("preflight", "--mode", "run")
        self.assertFalse(r["setup_required"], r)
        self.assertEqual(r["config"]["candidate-profile.json"]["source"], "workspace")
        self.assertEqual(r["cv_unavailable"], [])

    def test_cvs_are_read_from_cvs_dir_and_error_names_it(self):
        env = Env(with_cvs=False)
        self.addCleanup(env.cleanup)
        r = env.run("preflight", "--mode", "run")
        self.assertEqual(len(r["cv_unavailable"]), 3)
        self.assertTrue(all(os.path.join(os.path.realpath(env.ws), "cvs") in v["error"] for v in r["cv_status"].values()), r["cv_status"])

    def test_no_owner_files_in_config(self):
        cfg = os.path.join(os.path.dirname(FIXTURE_CONFIG), "..", "..", "config")
        self.assertEqual(sorted(os.listdir(cfg)), ["candidate-profile.example.json", "cv-selection.example.json"])


class HomeCountryTests(BaseCase):
    def ev(self, geo):
        return self.run_cli("rules", "evaluate", json={"checks": ["geography"], "geo": geo})

    def test_geography_follows_profile_country(self):
        write_profile(self.env, location={"country": "Kenya", "country_iso2": "KE", "city": "Nairobi"},
                      timezone={"name": "Africa/Nairobi", "utc_offset_hours": 3})
        self.assertEqual(self.ev({"work_mode": "remote", "accepted_countries": ["KE"]})["decision"], "proceed")
        r = self.ev({"work_mode": "remote", "accepted_countries": ["NG"]})
        self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED")
        self.assertIn("Kenya", " ".join(r["reasons"]))
        self.assertEqual(self.ev({"work_mode": "remote", "explicit_worldwide": True, "excluded_countries": "Kenya"})["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.ev({"work_mode": "remote", "accepted_regions": ["africa"]})["decision"], "proceed")
        self.assertEqual(self.ev({"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": "KE", "accepted_countries": "KE"})["decision"], "proceed")
        self.assertEqual(self.ev({"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": "NG", "accepted_countries": "KE"})["code"], "SKIPPED_GEO_RESTRICTED")

    def test_timezone_window_uses_profile_offset(self):
        write_profile(self.env, location={"country": "Germany", "country_iso2": "DE", "region": "europe"},
                      timezone={"name": "Europe/Berlin", "utc_offset_hours": 1})
        base = {"work_mode": "remote", "accepted_countries": ["DE"]}
        self.assertEqual(self.ev(dict(base, timezone_utc_min=-1, timezone_utc_max=3))["decision"], "proceed")
        write_profile(self.env, timezone={"name": "America/New_York", "utc_offset_hours": -5})  # the zone name decides: Berlin's +1/+2 no longer wins over a stated number
        self.assertEqual(self.ev(dict(base, timezone_utc_min=-1, timezone_utc_max=3))["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.ev(dict(base, accepted_regions=["europe"], accepted_countries=[]))["decision"], "proceed")


class LocalDayTests(BaseCase):
    def quota_day(self, now):
        return self.run_cli("email", "quota", "--now", now)["date_lagos"]

    def test_day_uses_profile_timezone(self):
        write_profile(self.env, timezone={"name": "Asia/Tokyo"})
        self.assertEqual(self.quota_day("2026-03-10T23:30:00Z"), "2026-03-11")
        write_profile(self.env, timezone={"name": "America/Los_Angeles"})
        self.assertEqual(self.quota_day("2026-03-10T05:30:00Z"), "2026-03-09")

    def test_unusable_zone_name_falls_back_to_the_stated_offset(self):
        write_profile(self.env, timezone={"name": "Not/AZone", "utc_offset_hours": 1})
        self.assertEqual(self.quota_day("2026-03-10T23:30:00Z"), "2026-03-11")

    def test_invalid_or_missing_timezone_defaults_to_utc(self):
        write_profile(self.env, timezone={"name": "Not/AZone", "utc_offset_hours": None})
        self.assertEqual(self.quota_day("2026-03-10T23:30:00Z"), "2026-03-10")
        write_profile(self.env, timezone={"name": None, "utc_offset_hours": None})
        self.assertEqual(self.quota_day("2026-03-10T23:30:00Z"), "2026-03-10")
        self.assertEqual(self.quota_day("2026-03-10T23:30:00"), "2026-03-10")

class PreflightLocationTests(BaseCase):
    """Review item 14: preflight reports the candidate's home location."""
    def test_preflight_includes_home_location(self):
        r = self.run_cli("preflight", "--mode", "run")
        self.assertEqual(r["location"], {"country_iso2": "NG", "region": "africa"})
        write_profile(self.env, location={"country": "Kenya", "country_iso2": "KE", "region": "Africa"})
        self.assertEqual(self.run_cli("preflight", "--mode", "run")["location"], {"country_iso2": "KE", "region": "africa"})
        write_profile(self.env, location={"country_iso2": "", "country": "Germany", "region": "europe"})
        self.assertEqual(self.run_cli("preflight", "--mode", "run")["location"], {"country_iso2": "DE", "region": "europe"})


if __name__ == "__main__":
    unittest.main()
