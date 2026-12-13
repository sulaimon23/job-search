"""Entry point output survives a non-UTF-8 console; title screening is not biased towards engineering."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import REPO
from jobsearch_lib import cv  # noqa: E402


class EntryPointUtf8(unittest.TestCase):
    def test_non_ascii_output_with_an_ascii_console(self):
        env = dict(os.environ, PYTHONIOENCODING="ascii", PYTHONUTF8="0")
        env.pop("PYTHONUTF8")
        with tempfile.TemporaryDirectory() as ws:
            p = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "jobsearch.py"), "--workspace", ws, "--offline",
                                "rules", "platform", "--url", "https://jobs.exämple.com/日本"],
                               capture_output=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.decode("utf-8"))
        self.assertIn("日本", out["urls"][0])


class TitleScreeningIsNotEngineeringOnly(unittest.TestCase):
    NURSE = {"cvs": {"rn": {"category_titles": [r"\bnurse\b"], "evidence_keywords": {r"intensive care": 2}}}}
    DEV = {"cvs": {"dev": {"category_titles": [r"\bsoftware\s+engineer"], "evidence_keywords": {r"python": 2}}}}

    def test_non_technical_user_is_never_rejected_for_lacking_an_engineering_word(self):
        self.assertIsNone(cv.title_off_discipline("Staff Midwife", self.NURSE))
        self.assertIsNone(cv.title_off_discipline("Ward Sister", self.NURSE))

    def test_technical_user_keeps_the_existing_screen(self):
        self.assertEqual(cv.title_off_discipline("Sales Manager", self.DEV), "names no engineering role")
        self.assertIsNone(cv.title_off_discipline("Software Engineer", self.DEV))


if __name__ == "__main__":
    unittest.main()
