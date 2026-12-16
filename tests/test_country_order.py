"""``locality.excluded_countries`` / ``last_countries`` / ``priority_regions``: place reading and tiers."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from jobsearch_lib import jobflow, locality  # noqa: E402

PROFILE = {"locality": {"scope": "worldwide", "excluded_countries": ["IN", "PK", "BD"], "last_countries": ["NG"],
                        "priority_regions": ["europe", "americas"]}}


class CountryOrderTest(unittest.TestCase):
    def setUp(self):
        self.res = locality.resolve(PROFILE, locality.country_regions())

    def tier(self, location, country=""):
        return locality.job_tier(self.res, country, location)

    def test_excluded_only_places_are_dropped(self):
        for text in ("India", "Remote, India", "Bengaluru", "Remote; India", "Karachi, Pakistan", "Dhaka"):
            self.assertIsNone(self.tier(text), text)
        self.assertIsNone(self.tier("", "BD"))

    def test_an_allowed_alternative_keeps_the_job(self):
        self.assertEqual(self.tier("Austin, TX; Bengaluru, India"), 0)
        self.assertEqual(self.tier("Singapore; India"), 1)
        self.assertEqual(self.tier("Indianapolis, IN"), 0)

    def test_tiers(self):
        for text in ("", "Remote", "Home based - Worldwide", "Lisbon, Portugal", "Remote, Brazil", "Nigeria; United Kingdom"):
            self.assertEqual(self.tier(text), 0, text)
        self.assertEqual(self.tier("Remote · Egypt, South Africa"), 1)
        for text in ("Lagos, Nigeria", "Victoria Island Lagos, Nigeria", "Abuja"):
            self.assertEqual(self.tier(text), locality.LAST, text)

    def test_sources(self):
        self.assertEqual(locality.source_tier(self.res, "africa", "NG"), locality.LAST)
        self.assertEqual(locality.source_tier(self.res, "africa", None), locality.LAST)
        self.assertEqual(locality.source_tier(self.res, "global", None), 0)
        self.assertEqual(locality.source_tier(self.res, "europe", None), 0)
        self.assertEqual(locality.source_tier(self.res, "asia", None), 1)
        self.assertFalse(locality.source_allowed(self.res, "asia", "IN"))
        self.assertFalse(locality.country_allowed(self.res, "PK"))

    def test_positions_take_the_regions_in_turn(self):
        pos = locality.country_positions()
        self.assertEqual((pos["GB"], pos["US"]), (0, 0))
        self.assertEqual((pos["IE"], pos["CA"]), (1, 1))

    def test_a_country_is_due_after_a_board_search(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE dispatches(id INTEGER PRIMARY KEY, kind TEXT)")
        self.assertFalse(jobflow._country_turn(conn))
        conn.execute("INSERT INTO dispatches(kind) VALUES('source')")
        conn.execute("INSERT INTO dispatches(kind) VALUES('job')")
        self.assertTrue(jobflow._country_turn(conn))
        conn.execute("INSERT INTO dispatches(kind) VALUES('country')")
        self.assertFalse(jobflow._country_turn(conn))

    def test_a_board_serves_only_its_own_countries(self):
        def board(country=None, countries=None):
            return {"country": country, "extra": {"countries": countries} if countries else {}}
        self.assertTrue(jobflow._serves(board(), "US"))
        self.assertTrue(jobflow._serves(board(country="US"), "US"))
        self.assertFalse(jobflow._serves(board(country="CA"), "US"))
        self.assertFalse(jobflow._serves(board(countries=["BR", "CL"]), "US"))
        self.assertTrue(jobflow._serves(board(countries=["BR", "CL"]), "BR"))

    def test_board_languages(self):
        res = locality.resolve({"locality": {"board_languages": ["en"]}}, {})
        self.assertTrue(locality.language_allowed(res, None))
        self.assertFalse(locality.language_allowed(res, "fr"))
        self.assertTrue(locality.language_allowed(locality.resolve({}, {}), "fr"))

    def test_no_settings_changes_nothing(self):
        res = locality.resolve({}, locality.country_regions())
        self.assertEqual(locality.job_tier(res, "IN", "India"), 0)
        self.assertEqual(locality.source_tier(res, "africa", "NG"), 0)


if __name__ == "__main__":
    unittest.main()
