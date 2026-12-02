import unittest

from tests.helpers import BaseCase, T0


def opp(**kw):
    d = {"employer": "Acme Inc.", "title": "Senior Frontend Engineer", "job_url": "https://careers.acme.com/jobs/42"}
    d.update(kw)
    return d


class OpportunityDedupeTests(BaseCase):
    def test_url_forms_share_one_job_id(self):
        base = self.run_cli("opp", "upsert", json={"job_url": "https://careers.acme.com/jobs/42"})
        self.assertTrue(base["created"])
        forms = ["https://www.careers.acme.com/jobs/42/", "http://careers.acme.com/jobs/42?utm_source=x&utm_medium=y",
                 "https://CAREERS.acme.com/jobs/42#apply", "careers.acme.com/jobs/42/?gclid=abc&ref=li", "https://careers.acme.com//jobs/42"]
        for u in forms:
            r = self.run_cli("opp", "upsert", json={"job_url": u})
            self.assertEqual(r["job_id"], base["job_id"], u)
            self.assertFalse(r["created"])
            self.assertEqual(r["merged_into"], base["job_id"])
        self.assertTrue(base["job_id"].startswith("J-") and len(base["job_id"]) == 14)
        self.assertEqual(self.run_cli("opp", "list")["count"], 1)

    def test_meaningful_query_params_are_kept(self):
        a = self.run_cli("opp", "upsert", json={"job_url": "https://x.example/jobs?id=1"})
        b = self.run_cli("opp", "upsert", json={"job_url": "https://x.example/jobs?id=2"})
        self.assertNotEqual(a["job_id"], b["job_id"])

    def test_stable_id_across_runs(self):
        a = self.run_cli("opp", "upsert", json={"job_url": "https://x.example/j/1"})
        again = self.run_cli("opp", "upsert", json={"job_url": "https://x.example/j/1"})
        self.assertEqual(a["job_id"], again["job_id"])

    def test_employer_title_match_merges_and_fills_empty_fields(self):
        a = self.run_cli("opp", "upsert", json=opp())
        b = self.run_cli("opp", "upsert", json={"employer": "ACME", "title": "Senior Front-End Engineer", "job_url": "https://linkedin.com/jobs/view/999",
                                                  "location": "Remote", "salary": "5000 USD"})
        self.assertEqual(b["job_id"], a["job_id"])
        self.assertFalse(b["created"])
        self.assertTrue(any(k.startswith("et:") for k in b["duplicate_keys"]))
        got = self.run_cli("opp", "get", "--job-id", a["job_id"])["opportunity"]
        self.assertEqual(got["location"], "Remote")
        self.assertEqual(got["salary"], "5000 USD")
        self.assertEqual(got["job_url"], "https://careers.acme.com/jobs/42")  # existing job_url is never replaced (8B)
        self.assertEqual(got["duplicate_status"], "DUPLICATE_MERGED")
        # the new URL is now an alias for the same job
        c = self.run_cli("opp", "upsert", json={"job_url": "https://linkedin.com/jobs/view/999/?utm_x=1"})
        self.assertEqual(c["job_id"], a["job_id"])

    def test_ats_requisition_match(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Globex", "title": "Platform Engineer", "ats_req_id": "REQ-77", "job_url": "https://globex.example/a"})
        b = self.run_cli("opp", "upsert", json={"employer": "Globex Ltd", "title": "Cloud Platform Eng (m/f/d)", "ats_req_id": "req-77", "job_url": "https://board.example/b"})
        self.assertEqual(a["job_id"], b["job_id"])

    def test_different_roles_same_employer_stay_separate(self):
        a = self.run_cli("opp", "upsert", json=opp())
        b = self.run_cli("opp", "upsert", json=opp(title="DevOps Engineer", job_url="https://careers.acme.com/jobs/43"))
        self.assertNotEqual(a["job_id"], b["job_id"])


class ApplicationDedupeTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.jid = self.run_cli("opp", "upsert", json=opp(status="QUALIFIED"))["job_id"]

    def submit(self, **kw):
        d = {"job_id": self.jid, "cv_filename": "Jane_Doe_Resume.pdf", "result": "SUBMITTED", "confirmation_evidence": "Thank you page: 'Application received'"}
        d.update(kw)
        return self.run_cli("app", "record", json=d)

    def test_second_submitted_is_rejected(self):
        r1 = self.submit()
        self.assertTrue(r1["recorded"], r1)
        r2 = self.submit(confirmation_evidence="again")
        self.assertFalse(r2["recorded"])
        self.assertEqual(r2["code"], "SKIPPED_DUPLICATE_APPLICATION")
        self.assertEqual(len(self.env.sql("SELECT * FROM applications WHERE result='SUBMITTED'")), 1)
        o = self.run_cli("opp", "get", "--job-id", self.jid)["opportunity"]
        self.assertEqual((o["status"], o["application_status"]), ("APPLIED", "SUBMITTED"))

    def test_submitted_requires_evidence(self):
        r = self.submit(confirmation_evidence="")
        self.assertFalse(r["recorded"])
        self.assertEqual(r["code"], "EVIDENCE_REQUIRED")
        self.assertEqual(self.run_cli("opp", "get", "--job-id", self.jid)["opportunity"]["application_status"], "")

    def test_failed_then_submitted_is_allowed(self):
        self.assertTrue(self.submit(result="FAILED", confirmation_evidence="", reason="form crashed")["recorded"])
        self.assertEqual(self.run_cli("opp", "get", "--job-id", self.jid)["opportunity"]["application_status"], "FAILED")
        self.assertTrue(self.submit()["recorded"])

    def test_dedupe_application_command(self):
        self.assertFalse(self.run_cli("dedupe", "application", json={"job_id": self.jid})["duplicate"])
        self.submit()
        r = self.run_cli("dedupe", "application", json={"canonical_url": "https://www.careers.acme.com/jobs/42/?utm_source=z"})
        self.assertTrue(r["duplicate"], r)
        r = self.run_cli("dedupe", "application", json={"employer": "Acme", "title": "Senior Frontend Engineer"})
        self.assertTrue(r["duplicate"], r)
        self.assertFalse(self.run_cli("dedupe", "application", json={"employer": "Other", "title": "Senior Frontend Engineer"})["duplicate"])


class OutreachDedupeTests(BaseCase):
    def send(self, n, **kw):
        d = {"job_id": "J-%d" % n, "employer": "Employer %d" % n, "email": "p%d@emp%d.example" % (n, n), "subject": "Hello", "body": "Body",
             "cv_filename": "Jane_Doe_Resume.pdf", "gmail_message_ref": "gmail-%d" % n, "sent_at": T0, "status": "SENT"}
        d.update(kw)
        return self.run_cli("outreach", "record", json=d)

    def test_sent_requires_gmail_evidence(self):
        r = self.send(1, gmail_message_ref="")
        self.assertFalse(r["recorded"])
        self.assertEqual(r["code"], "EVIDENCE_REQUIRED")
        self.assertTrue(self.send(1, gmail_message_ref="", gmail_confirmation="Message sent banner + Sent folder url")["recorded"])

    def test_duplicate_by_email_across_jobs(self):
        self.assertTrue(self.send(1)["recorded"])
        d = self.run_cli("dedupe", "outreach", json={"job_id": "J-2", "employer": "Different Co", "email": "P1@emp1.example"})
        self.assertEqual(d["code"], "SKIPPED_DUPLICATE_OUTREACH")
        self.assertEqual(d["matches"][0]["type"], "email_already_emailed")
        r = self.send(2, email="P1@emp1.example", employer="Different Co", gmail_message_ref="g-x")
        self.assertTrue(r["recorded"])  # it was really sent: recorded with a violation
        self.assertEqual(r["violations"], ["DUPLICATE_OUTREACH"])
        self.assertEqual(r["violation_details"][0]["matches"][0]["type"], "email_already_emailed")

    def test_duplicate_by_linkedin(self):
        self.send(1, linkedin_url="https://www.linkedin.com/in/jane-doe/?trk=abc")
        r = self.run_cli("dedupe", "outreach", json={"job_id": "J-9", "employer": "Other", "email": "other@x.example", "linkedin_url": "https://linkedin.com/in/jane-doe"})
        self.assertTrue(r["duplicate"])
        self.assertEqual(r["matches"][0]["type"], "linkedin_already_contacted")

    def test_duplicate_same_job(self):
        self.send(1)
        r = self.run_cli("dedupe", "outreach", json={"job_id": "J-1", "employer": "Whoever", "email": "someone-else@z.example"})
        self.assertTrue(r["duplicate"])
        self.assertIn("job_already_has_outreach", [m["type"] for m in r["matches"]])

    def test_duplicate_same_employer_within_30_days_only(self):
        self.send(1, employer="Initech Inc")
        probe = {"job_id": "J-77", "employer": "INITECH", "email": "new@initech.example"}
        r = self.run_cli("dedupe", "outreach", "--now", "2026-04-01T00:00:00Z", json=probe)  # 22 days later
        self.assertTrue(r["duplicate"])
        self.assertEqual(r["matches"][0]["type"], "employer_contacted_within_30_days")
        self.assertFalse(self.run_cli("dedupe", "outreach", "--now", "2026-04-12T00:00:00Z", json=probe)["duplicate"])  # 33 days later
        self.assertFalse(self.run_cli("dedupe", "outreach", "--now", "2026-04-01T00:00:00Z", "--override-reason", "different team, documented", json=probe)["duplicate"])
        self.assertTrue(self.run_cli("dedupe", "outreach", "--now", "2026-04-01T00:00:00Z", json=dict(probe, reason="free text is not an override"))["duplicate"])
        self.assertTrue(self.env.sql("SELECT * FROM events WHERE type='employer_window_override'"))

    def test_dnc_blocks_email_domain_and_employer(self):
        self.run_cli("dnc", "add", json={"email": "Nope@Blocked.example", "reason": "asked to stop"})
        self.run_cli("dnc", "add", json={"domain": "blocked2.example", "reason": "policy"})
        self.run_cli("dnc", "add", json={"employer": "Evil Corp LLC"})
        for probe in ({"email": "nope@blocked.example"}, {"email": "anyone@mail.blocked2.example"}, {"employer": "Evil Corp", "email": "x@clean.example"}):
            r = self.run_cli("dedupe", "outreach", json=dict({"job_id": "J-5"}, **probe))
            self.assertTrue(r["dnc"] and r["duplicate"], probe)
            self.assertEqual(r["code"], "SKIPPED_DO_NOT_CONTACT")
        rec = self.send(5, email="nope@blocked.example")
        self.assertTrue(rec["recorded"])
        self.assertEqual(rec["violations"], ["DNC_CONTACTED"])
        self.assertTrue(self.run_cli("dnc", "check", json={"email": "nope@blocked.example"})["dnc"])
        self.assertFalse(self.run_cli("dnc", "check", json={"email": "ok@fine.example"})["dnc"])

    def test_idempotent_retry_with_same_gmail_ref(self):
        a = self.send(1)
        b = self.send(1)
        self.assertTrue(b["recorded"] and b.get("idempotent"))
        self.assertEqual(a["outreach_id"], b["outreach_id"])
        self.assertEqual(len(self.env.sql("SELECT * FROM outreach")), 1)
        self.assertEqual(len(self.env.sql("SELECT * FROM followups")), 1)


if __name__ == "__main__":
    unittest.main()
