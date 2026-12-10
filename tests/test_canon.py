"""Employer-name normalisation and ATS identity keys (jobsearch_lib.canon)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from jobsearch_lib.canon import norm_employer, ats_keys, canonical_url, norm_title  # noqa: E402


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


class NewAtsKeyTests(unittest.TestCase):
    PUB = "2b09a09b-6092-4d4f-bf4d-07285e0f704d"

    def test_oneclick_success_and_plain_share_key(self):
        base = "https://jobs.smartrecruiters.com/oneclick-ui/company/SeekaTechnology/publication/" + self.PUB
        for u in (base, base + "/success", base + "/success?dcr_ci=SeekaTechnology", base + "?dcr_ci=SeekaTechnology"):
            self.assertIn("srpub:" + self.PUB, ats_keys(u), u)

    def test_oneclick_canonical_url_collides(self):
        base = "https://jobs.smartrecruiters.com/oneclick-ui/company/SeekaTechnology/publication/" + self.PUB
        self.assertEqual(canonical_url(base + "/success?dcr_ci=SeekaTechnology"), canonical_url(base + "?dcr_ci=SeekaTechnology"))
        self.assertEqual(canonical_url(base + "/success?dcr_ci=X"), canonical_url(base))

    def test_success_not_stripped_elsewhere(self):
        self.assertNotEqual(canonical_url("https://x.example/a/success"), canonical_url("https://x.example/a"))

    def test_seeka_job_urls_share_sr_key(self):
        a = ats_keys("https://jobs.smartrecruiters.com/SeekaTechnology/744000160531111-angular-frontend-developer-wfh-remote-work-4-years-exp-needed-at-least-?ref=x")
        b = ats_keys("https://jobs.smartrecruiters.com/SeekaTechnology/744000160531111")
        self.assertEqual(a, ["sr:744000160531111"])
        self.assertEqual(a, b)

    def test_wellfound_id(self):
        self.assertIn("wf:3456789", ats_keys("https://wellfound.com/jobs/3456789-senior-engineer"))
        self.assertIn("wf:3456789", ats_keys("https://wellfound.com/jobs/3456789"))
        self.assertEqual(ats_keys("https://wellfound.com/company/acme/jobs"), [])

    def test_ashby_key(self):
        u = "5f1a2b3c-1111-4222-8333-444455556666"
        self.assertEqual(ats_keys("https://jobs.ashbyhq.com/acme/%s/application" % u), ["ashby:" + u])
        self.assertEqual(ats_keys("https://jobs.ashbyhq.com/acme/" + u.upper()), ["ashby:" + u])

    def test_speedrun_key(self):
        self.assertEqual(ats_keys("https://speedrun-talent-network.com/jobs/senior-engineer-5f1a2b3c"), ["srn:5f1a2b3c"])
        self.assertEqual(ats_keys("https://speedrun-talent-network.com/jobs/senior-engineer"), [])


class NormTitleGroupTests(unittest.TestCase):
    def test_trailing_parentheticals_stripped(self):
        self.assertEqual(norm_title("Angular Frontend Developer - WFH/Remote Work (4 Years Exp Needed At least)"),
                         norm_title("Angular Frontend Developer - WFH/Remote Work"))
        self.assertEqual(norm_title("Backend Engineer [Contract]"), "backend engineer")
        self.assertEqual(norm_title("Backend Engineer (Contract) (Remote)"), "backend engineer")

    def test_specialisation_group_is_kept(self):
        self.assertNotEqual(norm_title("Senior Engineer (Angular)"), norm_title("Senior Engineer"))

    def test_role_naming_groups_are_kept(self):
        for g in ("Full Stack", "Angular 9", "React 18", "L5", "Web3", "Level 2", "New Grad", "Intern", "Internship", "Angular", "Full", "Part",
                  "Paid", "Salary", "Opening", "Vacancy"):
            self.assertNotEqual(norm_title("Engineer (%s)" % g), norm_title("Engineer"), g)
        for g in ("3+ yrs", "6 months", "4 Years Exp Needed At least", "Full-Time", "Part time", "Urgent", "Remote", "Contract"):
            self.assertEqual(norm_title("Engineer (%s)" % g), "engineer", g)

    def test_keys_version_bumped(self):
        from jobsearch_lib.canon import KEYS_VERSION
        self.assertGreaterEqual(KEYS_VERSION, 3)

    def test_title_never_emptied(self):
        self.assertEqual(norm_title("(Contract)"), "contract")
