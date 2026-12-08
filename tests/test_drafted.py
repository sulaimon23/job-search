"""DRAFTED outreach state: emails saved as Gmail drafts (run_settings.emails_as_drafts)."""
import unittest

from tests.helpers import BaseCase, T0
from tests.test_state import send


def draft(env, n, **kw):
    d = {"job_id": "J-%d" % n, "employer": "Emp %d" % n, "email": "p%d@e%d.example" % (n, n), "subject": "Subj %d" % n, "body": env.body("Emp %d" % n),
         "cv_filename": "Jane_Doe_Resume.pdf", "gmail_confirmation": "draft 'Subj %d' saved 2026-03-10T10:00Z" % n, "status": "DRAFTED"}
    d.update(kw)
    return env.run("outreach", "record", json=d)


class DraftedTests(BaseCase):
    def test_requires_evidence_not_ref(self):
        r = draft(self.env, 1, gmail_confirmation="")
        self.assertEqual((r["recorded"], r["code"]), (False, "EVIDENCE_REQUIRED"))
        self.assertEqual(self.env.sql("SELECT count(*) n FROM outreach")[0]["n"], 0)
        r = draft(self.env, 1)
        self.assertEqual((r["recorded"], r["status"]), (True, "DRAFTED"))
        row = self.env.sql("SELECT * FROM outreach")[0]
        self.assertEqual((row["status"], row["sent_at"], row["sent_day"], row["gmail_message_ref"]), ("DRAFTED", None, None, None))

    def test_not_counted_in_quota_and_no_followup(self):
        for n in range(1, 13):
            self.assertTrue(draft(self.env, n)["recorded"], n)
        self.assertEqual(self.run_cli("email", "quota")["sent_today"], 0)
        self.assertEqual(self.env.sql("SELECT count(*) n FROM followups")[0]["n"], 0)
        self.assertEqual(self.run_cli("followup", "due", "--now", "2030-01-01T00:00:00Z")["count"], 0)
        self.assertEqual(self.run_cli("audit")["issues"], [])

    def test_dedupe_blocks_after_draft_and_after_sent(self):
        draft(self.env, 1)
        for probe in ({"email": "p1@e1.example"}, {"job_id": "J-1"}, {"employer": "Emp 1", "job_id": "J-other"}):
            self.assertTrue(self.run_cli("dedupe", "outreach", json=probe)["duplicate"], probe)
        self.assertFalse(self.run_cli("dedupe", "outreach", json={"email": "other@x.example", "job_id": "J-9", "employer": "Zed"})["duplicate"])
        send(self.env, 2)
        self.assertTrue(self.run_cli("dedupe", "outreach", json={"email": "p2@e2.example"})["duplicate"])
        self.assertTrue(self.run_cli("dedupe", "outreach", json={"job_id": "J-2"})["duplicate"])

    def test_opportunity_status_and_candidates(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Emp1", "title": "T", "job_url": "https://e1.example/j", "status": "QUALIFIED"})["job_id"]
        self.assertEqual([c["job_id"] for c in self.run_cli("opp", "outreach-candidates")["candidates"]], [jid])
        draft(self.env, 1, job_id=jid, body=self.env.body("Emp1"))
        self.assertEqual(self.env.sql("SELECT outreach_status s FROM opportunities WHERE job_id=?", (jid,))[0]["s"], "DRAFTED")
        self.assertEqual(self.run_cli("opp", "outreach-candidates")["candidates"], [])
        self.run_cli("opp", "set", "--job-id", jid, "--outreach-status", "DRAFTED")  # enum accepts DRAFTED

    def test_drafted_never_downgrades_sent(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Emp1", "title": "T", "job_url": "https://e1.example/j", "status": "QUALIFIED"})["job_id"]
        send(self.env, 1, job_id=jid)
        draft(self.env, 5, job_id=jid)
        self.assertEqual(self.env.sql("SELECT outreach_status s FROM opportunities WHERE job_id=?", (jid,))[0]["s"], "SENT")

    def test_report_counts_drafted_separately(self):
        run_id = self.run_cli("preflight", "--mode", "run")["run_id"]
        draft(self.env, 1, run_id=run_id)
        draft(self.env, 2, run_id=run_id)
        send(self.env, 3, run_id=run_id, sent_at=self.run_cli("email", "quota")["date_lagos"] + "T08:00:00Z")
        rep = self.run_cli("report", "--mode", "run", "--run-id", run_id)
        self.assertEqual((rep["emails_drafted"], rep["emails_sent"]), (2, 1))
        rep = self.run_cli("report", "--mode", "emails", "--run-id", run_id)
        self.assertEqual((rep["emails_drafted"], rep["emails_sent"]), (2, 1))

    def test_audit_flags_drafted_without_evidence(self):
        draft(self.env, 1)
        self.env.sql("UPDATE outreach SET gmail_confirmation=''")
        self.assertIn("DRAFTED_WITHOUT_EVIDENCE", [i["code"] for i in self.run_cli("audit")["issues"]])

    def test_sent_unchanged(self):
        r = send(self.env, 1)
        self.assertEqual((r["recorded"], r["followup_due_at"], r["sent_today"]), (True, "2026-03-17T10:00:00Z", 1))
        self.assertEqual(send(self.env, 2, gmail_message_ref="", gmail_confirmation="")["code"], "EVIDENCE_REQUIRED")


if __name__ == "__main__":
    unittest.main()


class DraftSentLaterTests(BaseCase):
    def test_sent_after_draft_upgrades_the_draft_row(self):
        draft(self.env, 1)
        r = self.env.run("outreach", "record", json={"job_id": "J-1", "employer": "Emp 1", "email": "p1@e1.example", "subject": "Subj 1",
                                                    "body": self.env.body("Emp 1"), "cv_filename": "Jane_Doe_Resume.pdf",
                                                    "gmail_confirmation": "Gmail Sent: Subj 1 to p1@e1.example, Dec 4",
                                                    "sent_at": "2026-03-11T10:00:00Z", "status": "SENT"})
        self.assertEqual((r["recorded"], r["status"], r.get("upgraded_from_draft")), (True, "SENT", True))
        self.assertEqual(r["violations"], [])  # the draft row is this send, not a duplicate of it
        self.assertIsNotNone(r["followup_due_at"])
        rows = self.env.sql("SELECT status, sent_at FROM outreach")
        self.assertEqual([(x["status"], x["sent_at"]) for x in rows], [("SENT", "2026-03-11T10:00:00Z")])
        self.assertEqual(self.env.sql("SELECT outreach_status s FROM opportunities WHERE job_id='J-1'"), [] )  # no opp row in this fixture
        self.assertEqual(self.run_cli("email", "quota", "--now", "2026-03-11T12:00:00Z")["sent_today"], 1)
