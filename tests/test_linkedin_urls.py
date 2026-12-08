"""Deterministic LinkedIn URL-shape validator (rules.linkedin_url_kind/check_linkedin_url) and its use in
opp upsert (source_post_url, post_author_linkedin) and contact upsert (linkedin_url)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from jobsearch_lib import rules  # noqa: E402
from tests.helpers import BaseCase


class LinkedinUrlKindTests(unittest.TestCase):
    def test_post_url_is_post(self):
        self.assertEqual(rules.linkedin_url_kind("https://www.linkedin.com/posts/jane-doe_hiring-activity-123456"), "post")

    def test_feed_update_and_pulse_are_post(self):
        self.assertEqual(rules.linkedin_url_kind("https://linkedin.com/feed/update/urn:li:activity:123"), "post")
        self.assertEqual(rules.linkedin_url_kind("https://linkedin.com/pulse/some-article-jane-doe"), "post")

    def test_profile_url_is_profile(self):
        self.assertEqual(rules.linkedin_url_kind("https://www.linkedin.com/in/jane-doe-example/"), "profile")

    def test_company_and_jobs_shapes(self):
        self.assertEqual(rules.linkedin_url_kind("https://www.linkedin.com/company/acme/"), "company")
        self.assertEqual(rules.linkedin_url_kind("https://www.linkedin.com/jobs/view/123456789/"), "jobs")

    def test_aggregator_lookalike_host_is_none(self):
        self.assertIsNone(rules.linkedin_url_kind("https://linkedin.com.fake-jobs-aggregator.io/posts/123"))
        self.assertIsNone(rules.linkedin_url_kind("https://not-linkedin.com/in/jane-doe"))

    def test_unrecognized_linkedin_path_is_none(self):
        self.assertIsNone(rules.linkedin_url_kind("https://www.linkedin.com/search/results/content/?keywords=hiring"))

    def test_empty_and_malformed_are_none(self):
        self.assertIsNone(rules.linkedin_url_kind(""))
        self.assertIsNone(rules.linkedin_url_kind(None))

    def test_check_linkedin_url_matches_expect(self):
        self.assertTrue(rules.check_linkedin_url("https://www.linkedin.com/posts/jane_123", "post"))
        self.assertFalse(rules.check_linkedin_url("https://www.linkedin.com/in/jane-doe", "post"))
        self.assertFalse(rules.check_linkedin_url("https://aggregator.example/posts/123", "post"))


class SignalOpportunityTests(BaseCase):
    def upsert(self, **kw):
        d = {"employer": "Acme", "title": "Frontend Engineer", "job_url": "https://acme.example/careers/frontend-123",
             "source_id": "li-posts-1", "source_platform": "linkedin", "origin": "signal"}
        d.update(kw)
        return self.run_cli("opp", "upsert", json=d)

    def test_valid_post_url_is_kept(self):
        r = self.upsert(source_post_url="https://www.linkedin.com/posts/jane-doe_hiring-123456")
        self.assertNotIn("rejected_linkedin_urls", r)
        opp = self.run_cli("opp", "get", "--job-id", r["job_id"])["opportunity"]
        self.assertEqual(opp["source_post_url"], "https://www.linkedin.com/posts/jane-doe_hiring-123456")

    def test_profile_url_used_as_post_url_is_rejected(self):
        r = self.upsert(source_post_url="https://www.linkedin.com/in/jane-doe-example/")
        self.assertIn("rejected_linkedin_urls", r)
        self.assertEqual(r["rejected_linkedin_urls"][0]["field"], "source_post_url")
        opp = self.run_cli("opp", "get", "--job-id", r["job_id"])["opportunity"]
        self.assertEqual(opp["source_post_url"], "")

    def test_non_linkedin_aggregator_used_as_post_url_is_rejected(self):
        r = self.upsert(source_post_url="https://some-aggregator.example/posts/123")
        self.assertIn("rejected_linkedin_urls", r)
        opp = self.run_cli("opp", "get", "--job-id", r["job_id"])["opportunity"]
        self.assertEqual(opp["source_post_url"], "")

    def test_google_sourced_post_url_is_not_linkedin_checked(self):
        r = self.upsert(source_id="google-1", source_platform="google", origin="signal",
                         source_post_url="https://news.example/hiring-roundup")
        self.assertNotIn("rejected_linkedin_urls", r)
        opp = self.run_cli("opp", "get", "--job-id", r["job_id"])["opportunity"]
        self.assertEqual(opp["source_post_url"], "https://news.example/hiring-roundup")

    def test_valid_author_profile_is_kept(self):
        r = self.upsert(post_author_linkedin="https://www.linkedin.com/in/jane-doe-example/")
        self.assertNotIn("rejected_linkedin_urls", r)

    def test_post_url_used_as_author_profile_is_rejected(self):
        r = self.upsert(post_author_linkedin="https://www.linkedin.com/posts/jane-doe_hiring-123456")
        self.assertIn("rejected_linkedin_urls", r)
        self.assertEqual(r["rejected_linkedin_urls"][0]["field"], "post_author_linkedin")
        opp = self.run_cli("opp", "get", "--job-id", r["job_id"])["opportunity"]
        self.assertEqual(opp["post_author_linkedin"], "")

    def test_linkedin_job_view_url_is_still_a_legitimate_job_url(self):
        r = self.upsert(job_url="https://www.linkedin.com/jobs/view/3912345678/")
        self.assertNotIn("rejected_linkedin_urls", r)


class ContactLinkedinTests(BaseCase):
    def test_valid_profile_linkedin_url_is_kept(self):
        r = self.run_cli("contact", "upsert", json={"employer": "Acme", "name": "Jane Doe", "position": "CTO",
                                                      "linkedin_url": "https://www.linkedin.com/in/jane-doe-example/"})
        self.assertNotIn("rejected_linkedin_urls", r)
        c = self.run_cli("contact", "list", "--employer", "Acme")["contacts"][0]
        self.assertEqual(c["linkedin_url"], "https://linkedin.com/in/jane-doe-example")

    def test_post_url_used_as_contact_linkedin_is_rejected_and_falls_back_to_email(self):
        r = self.run_cli("contact", "upsert", json={"employer": "Acme", "name": "Jane Doe", "position": "CTO",
                                                      "email": "jane@acme.example",
                                                      "linkedin_url": "https://www.linkedin.com/posts/jane-doe_hiring-123"})
        self.assertIn("rejected_linkedin_urls", r)
        c = self.run_cli("contact", "list", "--employer", "Acme")["contacts"][0]
        self.assertEqual(c["linkedin_url"], "")
        self.assertEqual(c["email"], "jane@acme.example")

    def test_post_url_as_the_only_identity_is_a_usage_error(self):
        self.run_cli("contact", "upsert", json={"employer": "Acme", "name": "Jane Doe", "position": "CTO",
                                                 "linkedin_url": "https://www.linkedin.com/posts/jane-doe_hiring-123"}, expect=2)
