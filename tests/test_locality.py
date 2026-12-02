import json
import os
import unittest

from tests.helpers import BaseCase

EXTRA_SOURCES = [
    {"id": "eu-board", "name": "EU Board", "kind": "job_board", "region": "europe", "country": None, "urls": ["https://euboard.example/"]},
    {"id": "fr-board", "name": "FR Board", "kind": "job_board", "region": "europe", "country": "FR", "urls": ["https://frboard.example/"]},
    {"id": "jp-board", "name": "JP Board", "kind": "job_board", "region": "asia", "country": "JP", "urls": ["https://jpboard.example/"]},
    {"id": "asia-board", "name": "Asia Board", "kind": "job_board", "region": "asia", "country": None, "urls": ["https://asiaboard.example/"]},
    {"id": "us-board", "name": "US Board", "kind": "job_board", "region": "americas", "country": "US", "urls": ["https://usboard.example/"]},
    {"id": "ke-board", "name": "KE Board", "kind": "job_board", "region": "africa", "country": "KE", "urls": ["https://keboard.example/"]},
]
ONSITE = {"work_mode": "onsite", "relocation_support": True}


class LocalityBase(BaseCase):
    def setUp(self):
        super().setUp()
        path = os.path.join(self.env.reg, "job-sources.json")
        with open(path) as fh:
            reg = json.load(fh)
        reg["sources"].extend(EXTRA_SOURCES)
        with open(path, "w") as fh:
            json.dump(reg, fh)
        path = os.path.join(self.env.reg, "countries.json")
        with open(path) as fh:
            cs = json.load(fh)
        cs["countries"] += [{"iso2": "FR", "name": "France", "region": "europe", "subregion": "Western Europe", "national_portals": []},
                            {"iso2": "JP", "name": "Japan", "region": "asia", "subregion": "Eastern Asia", "national_portals": []}]
        with open(path, "w") as fh:
            json.dump(cs, fh)
        self.assertTrue(self.run_cli("init")["ok"])

    def set_locality(self, loc):
        path = os.path.join(self.env.ws, "job-search-config", "candidate-profile.json")
        with open(path) as fh:
            prof = json.load(fh)
        if loc is None:
            prof.pop("locality", None)
        else:
            prof["locality"] = loc
        with open(path, "w") as fh:
            json.dump(prof, fh)

    def offered(self, kind="job_board", mark=True):
        """Walk `source next`, marking each offered source done; return the ids in order."""
        ids = []
        for _ in range(50):
            r = self.run_cli("source", "next", "--kind", kind)
            if not r["found"]:
                return ids
            ids.append(r["source"]["id"])
            self.run_cli("source", "update", "--id", r["source"]["id"], "--status", "done")
        self.fail("source next never ran out")

    def statuses(self):
        return {r["id"]: r["status"] for r in self.env.sql("SELECT id, status FROM sources")}


class SourceLocalityTests(LocalityBase):
    ALL = ["globalboard", "workafro", "ng-board", "eu-board", "fr-board", "jp-board", "asia-board", "us-board", "ke-board"]

    def test_missing_locality_offers_everything_in_seq_order(self):
        self.set_locality(None)
        self.assertEqual(self.offered(), self.ALL)

    def test_worldwide_offers_everything(self):
        self.set_locality({"scope": "worldwide"})
        self.assertEqual(self.offered(), self.ALL)

    def test_regions_without_home_offers_only_global_and_listed_regions(self):
        self.set_locality({"scope": "regions", "regions": ["europe"], "countries": [], "include_home_country": False})
        r = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(r["source"]["id"], "globalboard")  # global first
        self.assertEqual(r["remaining"], 3)
        self.assertEqual(self.offered(), ["globalboard", "eu-board", "fr-board"])
        st = self.statuses()
        for sid in ("workafro", "ng-board", "jp-board", "asia-board", "us-board", "ke-board"):
            self.assertEqual(st[sid], "pending", sid)  # hidden, never marked done/skipped

    def test_include_home_country_adds_home_region_boards(self):
        self.set_locality({"scope": "regions", "regions": ["europe"], "include_home_country": True})  # fixture home: Nigeria (africa)
        got = self.offered()
        self.assertEqual(got, ["globalboard", "workafro", "ng-board", "eu-board", "fr-board"])  # ke-board: other African country, not listed

    def test_countries_scope_allows_regions_of_those_countries(self):
        self.set_locality({"scope": "countries", "countries": ["FR"], "include_home_country": False})
        self.assertEqual(self.offered(), ["globalboard", "eu-board", "fr-board"])

    def test_source_country_follows_country_rule(self):
        self.set_locality({"scope": "countries", "countries": ["JP"], "include_home_country": False})
        self.assertEqual(self.offered(), ["globalboard", "jp-board", "asia-board"])

    def test_changing_locality_changes_offering_without_touching_status(self):
        self.set_locality({"scope": "regions", "regions": ["europe"], "include_home_country": False})
        self.assertEqual(self.offered(), ["globalboard", "eu-board", "fr-board"])
        before = self.statuses()
        self.set_locality({"scope": "regions", "regions": ["asia", "europe"], "include_home_country": False})
        self.assertEqual(self.statuses(), before)
        self.assertEqual(self.offered(), ["jp-board", "asia-board"])  # europe ones are already done

    def test_other_kinds_are_filtered_too(self):
        self.set_locality({"scope": "regions", "regions": ["asia"], "include_home_country": False})
        self.assertFalse(self.run_cli("source", "next", "--kind", "employer")["found"])  # acme-careers is europe/DE
        self.assertEqual(self.offered("ats"), ["ats-one"])

    def test_coverage_status_follows_locality(self):
        self.set_locality({"scope": "regions", "regions": ["europe"], "include_home_country": False})
        self.assertEqual([c["iso2"] for c in self.run_cli("coverage", "status")["countries"]], ["DE", "FR"])
        self.assertEqual([c["iso2"] for c in self.run_cli("coverage", "status", "--region", "africa")["countries"]], ["KE", "NG"])
        self.set_locality(None)
        self.assertEqual(self.run_cli("coverage", "status")["count"], 7)


class RuleLocalityTests(LocalityBase):
    def geo(self, locality, geo, **extra):
        self.set_locality(locality)
        return self.run_cli("rules", "evaluate", json=dict({"checks": ["geography"], "geo": geo}, **extra))

    EUROPE = {"scope": "regions", "regions": ["europe"], "include_home_country": False}

    def test_onsite_outside_locality_is_skipped(self):
        r = self.geo(self.EUROPE, dict(ONSITE, role_country="US"))
        self.assertEqual((r["decision"], r["code"]), ("skip", "SKIPPED_LOCALITY_OUT_OF_SCOPE"))

    def test_onsite_inside_locality_proceeds(self):
        r = self.geo(self.EUROPE, dict(ONSITE, role_country="Germany"))
        self.assertEqual(r["decision"], "proceed", r)

    def test_hybrid_and_top_level_country_field(self):
        r = self.geo(self.EUROPE, dict(ONSITE, work_mode="hybrid"), country="JP")
        self.assertEqual(r["code"], "SKIPPED_LOCALITY_OUT_OF_SCOPE")

    def test_home_country_in_scope_by_default_only(self):
        loc = {"scope": "regions", "regions": ["europe"]}
        self.assertEqual(self.geo(loc, dict(ONSITE, role_country="NG"))["decision"], "proceed")
        self.assertEqual(self.geo(dict(loc, include_home_country=False), dict(ONSITE, role_country="NG"))["code"], "SKIPPED_LOCALITY_OUT_OF_SCOPE")

    def test_countries_scope(self):
        loc = {"scope": "countries", "countries": ["FR"], "include_home_country": False}
        self.assertEqual(self.geo(loc, dict(ONSITE, role_country="FR"))["decision"], "proceed")
        self.assertEqual(self.geo(loc, dict(ONSITE, role_country="DE"))["code"], "SKIPPED_LOCALITY_OUT_OF_SCOPE")

    def test_remote_roles_are_unaffected(self):
        remote = {"work_mode": "remote", "accepted_countries": ["NG"], "role_country": "US"}
        self.assertEqual(self.geo(self.EUROPE, remote)["decision"], "proceed")
        plain = {"work_mode": "remote", "role_country": "DE"}  # still needs explicit eligibility
        self.assertEqual(self.geo(self.EUROPE, plain)["code"], "SKIPPED_GEO_UNVERIFIED")

    def test_unknown_role_country_uses_existing_path(self):
        self.assertEqual(self.geo(self.EUROPE, dict(ONSITE))["decision"], "proceed")  # relocation support, as before
        self.assertEqual(self.geo(self.EUROPE, {"work_mode": "onsite"})["code"], "SKIPPED_GEO_UNVERIFIED")
        self.assertEqual(self.geo(self.EUROPE, dict(ONSITE, role_country="Atlantis"))["decision"], "proceed")

    def test_missing_or_worldwide_locality_behaves_as_before(self):
        self.assertEqual(self.geo(None, dict(ONSITE, role_country="US"))["decision"], "proceed")
        self.assertEqual(self.geo({"scope": "worldwide"}, dict(ONSITE, role_country="US"))["decision"], "proceed")

    def test_code_is_known_and_permanent(self):
        r = self.run_cli("skip", "record", json={"phase": "qualification", "code": "SKIPPED_LOCALITY_OUT_OF_SCOPE", "employer": "Acme",
                                                  "title": "Dev", "url": "https://acme.example/jobs/1", "reason": "outside locality"})
        self.assertFalse(r["transient"])
        self.assertFalse(r["retryable"])


class RegistryCleanupTests(unittest.TestCase):
    def test_local_employers_removed(self):
        """The 11 country-specific employer entries (all employer kind, region africa) are gone; boards and global employers stay."""
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "registry", "job-sources.json")) as fh:
            sources = json.load(fh)["sources"]
        self.assertEqual([x["id"] for x in sources if x["kind"] == "employer" and x["region"] == "africa"], [])
        ids = {x["id"] for x in sources}
        self.assertTrue({"gitlab", "greenhouse", "weworkremotely", "workafro"} <= ids)
        self.assertEqual(len(sources), len(ids))  # ids unique
        self.assertFalse(any(a.startswith("search_nig") for x in sources for a in x.get("actions", [])))


if __name__ == "__main__":
    unittest.main()
