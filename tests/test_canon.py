"""Employer-name normalisation and ATS identity keys (jobsearch_lib.canon)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from jobsearch_lib.canon import norm_employer, ats_keys  # noqa: E402


class NormEmployerParentheticalTests(unittest.TestCase):
    def test_client_suffix_matches_plain_name(self):
        self.assertEqual(norm_employer("Pavago (client)"), norm_employer("Pavago"))

    def test_confidential_suffix_matches_plain_name(self):
        self.assertEqual(norm_employer("Acme (confidential)"), norm_employer("Acme"))

    def test_company_suffix_still_stripped(self):
        self.assertEqual(norm_employer("Acme Inc."), norm_employer("Acme"))

    def test_parenthetical_in_the_middle_is_dropped_too(self):
        self.assertEqual(norm_employer("Acme (formerly Widgets) Corp"), "acme")


class WorkableAtsKeysTests(unittest.TestCase):
    def test_apply_workable_j_code(self):
        self.assertIn("workable:704ac18a49", ats_keys("https://apply.workable.com/pavago/j/704AC18A49"))

    def test_apply_workable_j_code_with_apply_suffix(self):
        self.assertIn("workable:704ac18a49", ats_keys("https://apply.workable.com/pavago/j/704AC18A49/apply"))

    def test_jobs_workable_view_token(self):
        keys = ats_keys(
            "https://jobs.workable.com/view/qFvBPcHBe9c4jmDfnJAR4C/"
            "remote-ai-engineer-/-ai-automation-specialist-in-nigeria-at-pavago"
        )
        self.assertIn("workable_view:qfvbpchbe9c4jmdfnjar4c", keys)

    def test_jobs_workable_view_token_repeat_dedupes(self):
        url = "https://jobs.workable.com/view/qFvBPcHBe9c4jmDfnJAR4C/some-slug"
        self.assertEqual(ats_keys(url), ats_keys(url))

    def test_view_and_apply_formats_are_distinct_namespaces(self):
        view_keys = ats_keys("https://jobs.workable.com/view/qFvBPcHBe9c4jmDfnJAR4C/slug")
        apply_keys = ats_keys("https://apply.workable.com/pavago/j/704AC18A49")
        self.assertFalse(set(view_keys) & set(apply_keys))


if __name__ == "__main__":
    unittest.main()
