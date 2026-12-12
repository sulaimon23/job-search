"""Deterministic outreach template: compose, template enforcement in `outreach record`, CLI round-trip."""
import json
import os
import unittest

from tests.helpers import BaseCase, FIXTURE_CONFIG, T0
from jobsearch_lib import outreach

with open(os.path.join(FIXTURE_CONFIG, "candidate-profile.json")) as fh:
    PROFILE = json.load(fh)

EXPECTED = (
    "Hi Jane,\n\n"
    "I came across the opportunity at Acme and thought it would be a good fit for my experience.\n\n"
    "I've spent the last 7 years building web applications, and I'd be interested in bringing that experience to your team.\n\n"
    "I've attached my resume for you to have a look. You can also check out my work here:\n\n"
    "Portfolio: https://janedoe.example.com/\n"
    "LinkedIn: https://www.linkedin.com/in/jane-doe-example/\n"
    "GitHub: https://github.com/janedoe-example\n\n"
    "Thanks for your time. I look forward to hearing from you."
)
OPP = {"employer": "Acme", "title": "Frontend Engineer"}


def prof(**kw):
    p = json.loads(json.dumps(PROFILE))
    for k, v in kw.items():
        if v is None:
            p.pop(k, None)
        else:
            p[k] = v
    return p


class ComposeTests(unittest.TestCase):
    def test_exact_rendering(self):
        r = outreach.compose(PROFILE, OPP, "Jane Smith")
        self.assertEqual(r["body"], EXPECTED)
        self.assertEqual(r["subject"], "Application: Frontend Engineer — Jane Doe")
        self.assertEqual(r["greeting_name"], "Jane")

    def test_greeting_fallback(self):
        for name in (None, "", "   "):
            r = outreach.compose(PROFILE, OPP, name)
            self.assertTrue(r["body"].startswith("Hi Hiring Manager,\n\n"))
            self.assertEqual(r["greeting_name"], "Hiring Manager")

    def test_greeting_honorific_and_email(self):
        self.assertEqual(outreach.compose(PROFILE, OPP, "Dr. Jane Smith")["greeting_name"], "Jane")
        self.assertTrue(outreach.compose(PROFILE, OPP, "Prof Jane Smith")["body"].startswith("Hi Jane,"))
        for bad in ("jane.smith@acme.com", "1234", "Dr."):
            r = outreach.compose(PROFILE, OPP, bad)
            self.assertEqual(r["greeting_name"], "Hiring Manager")
            self.assertTrue(r["body"].startswith("Hi Hiring Manager,\n\n"))

    def test_missing_link_lines_omitted(self):
        r = outreach.compose(prof(links={"portfolio": "https://p.example/", "linkedin": "", "github": "https://g.example/"}), OPP)["body"]
        self.assertIn("Portfolio: https://p.example/\nGitHub: https://g.example/\n\nThanks", r)
        self.assertNotIn("LinkedIn", r)

    def test_website_alias_for_portfolio(self):
        r = outreach.compose(prof(links={"website": "https://w.example/"}), OPP)["body"]
        self.assertIn("Portfolio: https://w.example/", r)

    def test_all_links_missing_drops_sentence_and_block(self):
        r = outreach.compose(prof(links={}), OPP)["body"]
        self.assertIn("I've attached my resume for you to have a look.\n\nThanks for your time.", r)
        self.assertNotIn("check out", r)
        self.assertNotIn("Portfolio", r)

    def test_years_missing_renders_several(self):
        for y in (None, 0):
            self.assertIn("I've spent the last several years building web applications,", outreach.compose(prof(years_experience=y), OPP)["body"])

    def test_experience_line_fallback(self):
        p = prof()
        p["outreach"] = {}
        self.assertIn("last 7 years working in software development, and", outreach.compose(p, OPP)["body"])

    def test_no_trailing_whitespace_or_signoff(self):
        b = outreach.compose(PROFILE, OPP)["body"]
        self.assertEqual(b, b.strip())
        self.assertFalse(any(l != l.rstrip() for l in b.split("\n")))
        self.assertTrue(b.endswith("hearing from you."))

    def test_whitespace_normalised_matching(self):
        self.assertTrue(outreach.body_matches(EXPECTED, EXPECTED.replace("\n\n", "\r\n\r\n ").replace("experience.", "experience. ") + "\n"))
        self.assertFalse(outreach.body_matches(EXPECTED, EXPECTED.replace("Acme", "acme")))
        self.assertFalse(outreach.body_matches(EXPECTED, EXPECTED + "\n\nBest,\nJane"))


class RecordEnforcementTests(BaseCase):
    def rec(self, **kw):
        d = {"job_id": "J-1", "employer": "Acme", "email": "a@acme.example", "subject": "s", "cv_filename": "Jane_Doe_Resume.pdf", "status": "DRAFTED",
             "gmail_confirmation": "draft saved"}
        d.update(kw)
        return self.run_cli("outreach", "record", json=d)

    def rows(self):
        return self.env.sql("SELECT count(*) n FROM outreach")[0]["n"]

    def test_drafted_mismatch_rejected_no_row(self):
        r = self.rec(body="Hello, I saw your post.")
        self.assertEqual((r["recorded"], r["code"]), (False, "TEMPLATE_MISMATCH"))
        self.assertEqual(r["expected_body"], self.env.body("Acme"))
        self.assertTrue(r["expected_subject"].startswith("Application"))
        self.assertEqual(self.rows(), 0)

    def test_drafted_without_body_rejected(self):
        r = self.rec()
        self.assertEqual((r["recorded"], r["code"]), (False, "BODY_REQUIRED"))
        self.assertEqual(self.rows(), 0)

    def test_drafted_exact_and_whitespace_variant_accepted(self):
        body = self.env.body("Acme", "Jane Smith")
        r = self.rec(body=body.replace("\n\n", "\n \n"), contact_name="Jane Smith")
        self.assertTrue(r["recorded"])
        self.assertEqual(self.rows(), 1)

    def test_contact_name_changes_expected_greeting(self):
        r = self.rec(body=self.env.body("Acme", "Carl Day"), contact_name="Bob Ray")
        self.assertEqual(r["code"], "TEMPLATE_MISMATCH")

    def test_hiring_manager_body_accepted_for_named_contact_id(self):
        c = self.run_cli("contact", "upsert", json={"email": "jane@acme.example", "employer": "Acme", "name": "Jane Smith", "job_id": "J-1", "email_source": "team page"})
        cid = c.get("contact_id") or self.env.sql("SELECT contact_id FROM contacts")[0]["contact_id"]
        for body in (self.env.body("Acme"), self.env.body("Acme", "Jane Smith")):
            r = self.rec(body=body, contact_id=cid, gmail_confirmation="draft saved " + str(len(body)))
            self.assertTrue(r["recorded"], r)

    def test_sent_mismatch_recorded_with_violation(self):
        r = self.run_cli("outreach", "record", json={"job_id": "J-1", "employer": "Acme", "email": "a@acme.example", "subject": "s", "body": "freehand",
                                                        "gmail_message_ref": "gm-1", "sent_at": T0, "status": "SENT"})
        self.assertTrue(r["recorded"])
        self.assertEqual(r["violations"], ["TEMPLATE_DEVIATION"])
        self.assertEqual(self.rows(), 1)

    def test_sent_matching_has_no_violation(self):
        r = self.run_cli("outreach", "record", json={"job_id": "J-1", "employer": "Acme", "email": "a@acme.example", "subject": "s", "body": self.env.body("Acme"),
                                                        "gmail_message_ref": "gm-1", "sent_at": T0, "status": "SENT"})
        self.assertEqual(r["violations"], [])


class ComposeCliTests(BaseCase):
    def test_compose_with_overrides(self):
        r = self.run_cli("outreach", "compose", json={"employer": "Acme", "title": "Frontend Engineer", "contact_name": "Jane Smith"})
        self.assertEqual(r["body"], EXPECTED)
        self.assertEqual(r["subject"], "Application: Frontend Engineer — Jane Doe")
        self.assertIsNone(r["job_id"])

    def test_compose_from_db_row_beats_overrides(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Frontend Engineer", "job_url": "https://acme.example/j/1"})["job_id"]
        r = self.run_cli("outreach", "compose", json={"job_id": jid, "employer": "Other", "contact_name": "Jane"})
        self.assertEqual(r["body"], EXPECTED)
        self.assertEqual(r["job_id"], jid)

    def test_compose_default_greeting(self):
        r = self.run_cli("outreach", "compose", json={"employer": "Acme", "title": "X"})
        self.assertEqual(r["greeting_name"], "Hiring Manager")


if __name__ == "__main__":
    unittest.main()


class ComposeNeedsEmployerTests(unittest.TestCase):
    def test_cli_refuses_blank_employer(self):
        from jobsearch_lib.cli import h_out_compose, UsageError
        class Ctx:
            workspace = None
            class conn:
                @staticmethod
                def execute(*a):
                    class R:
                        @staticmethod
                        def fetchone():
                            return None
                    return R()
        with self.assertRaises(UsageError):
            h_out_compose(Ctx(), None, {"title": "Engineer"})


class ConnectorWriteDeniedTests(unittest.TestCase):
    """The Gmail connector rewrites links into google.com/url redirects, so it must never write mail."""
    def test_connector_write_tools_denied(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".claude", "settings.json")
        with open(path) as fh:
            denied = json.load(fh)["permissions"]["deny"]
        for tool in ("create_draft", "update_draft", "send_message", "reply", "forward"):
            self.assertIn("mcp__claude_ai_Gmail__" + tool, denied)
