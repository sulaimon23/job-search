"""The shipped registry/job-sources.json: structure every source must have, and the speedrun entries."""
import json
import os
import re
import unittest

from tests.helpers import REPO
from jobsearch_lib import jobflow  # noqa: E402


def load():
    with open(os.path.join(REPO, "registry", "job-sources.json")) as fh:
        return json.load(fh)["sources"]


class RegistrySchemaTests(unittest.TestCase):
    def test_every_source_is_well_formed(self):
        sources = load()
        ids = [s["id"] for s in sources]
        self.assertEqual(len(ids), len(set(ids)), "duplicate source ids")
        for s in sources:
            self.assertTrue(s.get("id") and s.get("name"), s)
            self.assertIn(s.get("kind"), jobflow.SOURCE_KINDS, s["id"])
            self.assertTrue(isinstance(s.get("urls"), list) and s["urls"], "%s needs a non-empty urls list" % s["id"])
            for u in s["urls"]:
                self.assertTrue(isinstance(u, str) and re.match(r"^https?://\S+$", u), "%s: bad url %r" % (s["id"], u))

    def test_speedrun_entries(self):
        sources = load()
        sp = sources[0]
        self.assertEqual((sp["id"], sp["kind"], sp["region"], sp["country"]), ("speedrun", "job_board", "global", None))
        self.assertEqual(len(sp["urls"]), 5)
        self.assertEqual((sp["fetch"], sp["pagination"]), ("http_jsonld", "?page=N"))
        rx = re.compile(sp["card_pattern"])
        self.assertTrue(rx.search("/jobs/staff-software-engineer-serverless-runware-6253fe16"))
        self.assertFalse(rx.search("/jobs/frontend-engineer"))
        self.assertEqual(sources[-1]["id"], "speedrun-companies")
        self.assertEqual(sources[-1]["kind"], "employer")
        self.assertEqual(sources[-1]["urls"], ["https://speedrun-talent-network.com/companies"])
