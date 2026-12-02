import unittest

from tests.helpers import BaseCase

RUN_ORDER = ["preflight", "chrome_check", "gmail_check", "job_discovery", "job_qualification", "application_execution",
             "hiring_signal_discovery", "outreach", "followups", "audit", "export", "report"]


class RouteTests(BaseCase):
    def phases(self, mode):
        return [p["phase"] for p in self.run_cli("route", "--mode", mode)["phases"]]

    def test_run_contains_both_pipelines_in_spec_order(self):
        ph = self.phases("run")
        self.assertEqual(ph, RUN_ORDER)
        self.assertLess(ph.index("application_execution"), ph.index("hiring_signal_discovery"))
        self.assertEqual(self.run_cli("route", "--mode", "run")["forbidden"], [])

    def test_agents_are_namespaced(self):
        by = {p["phase"]: p["agent"] for p in self.run_cli("route", "--mode", "run")["phases"]}
        self.assertEqual(by["job_discovery"], "job-search:job-discovery")
        self.assertEqual(by["hiring_signal_discovery"], "job-search:hiring-signal-discovery")
        self.assertEqual(by["job_qualification"], "job-search:job-qualification")
        self.assertEqual(by["application_execution"], "job-search:application-execution")
        self.assertEqual(by["outreach"], "job-search:outreach")
        self.assertEqual(by["audit"], "job-search:database-auditor")
        self.assertIsNone(by["preflight"])

    def test_emails_route_has_no_application_phases(self):
        ph = self.phases("emails")
        self.assertNotIn("job_discovery", ph)
        self.assertNotIn("application_execution", ph)
        self.assertEqual(ph, ["preflight", "chrome_check", "gmail_check", "hiring_signal_discovery", "outreach", "followups", "audit", "export", "report"])
        self.assertEqual(self.run_cli("route", "--mode", "emails")["forbidden"], ["formal_application"])

    def test_emails_mode_forbids_app_record(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "B", "job_url": "https://a.example/b"})["job_id"]
        r = self.run_cli("app", "record", "--mode", "emails", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "x"})
        self.assertEqual(r["code"], "SKIPPED_MODE_FORBIDDEN")
        self.assertFalse(r["recorded"])
        self.assertEqual(self.env.sql("SELECT count(*) c FROM applications")[0]["c"], 0)
        self.assertEqual(self.run_cli("opp", "get", "--job-id", jid)["opportunity"]["application_status"], "")

    def test_job_board_route_has_no_outreach_phases(self):
        ph = self.phases("job-board")
        for p in ("hiring_signal_discovery", "outreach", "followups"):
            self.assertNotIn(p, ph)
        self.assertEqual(ph, ["preflight", "chrome_check", "job_discovery", "job_qualification", "application_execution", "audit", "export", "report"])
        self.assertEqual(self.run_cli("route", "--mode", "job-board")["forbidden"], ["send_email", "followup_email"])

    def test_job_board_mode_forbids_outreach_and_followup_record(self):
        p = {"job_id": "J-1", "employer": "A", "email": "a@a.example", "gmail_message_ref": "g1", "status": "SENT"}
        r = self.run_cli("outreach", "record", "--mode", "job-board", json=p)
        self.assertEqual(r["code"], "SKIPPED_MODE_FORBIDDEN")
        self.assertEqual(self.env.sql("SELECT count(*) c FROM outreach")[0]["c"], 0)
        r = self.run_cli("followup", "record", "--mode", "job-board", json={"outreach_id": 1, "gmail_message_ref": "x"})
        self.assertEqual(r["code"], "SKIPPED_MODE_FORBIDDEN")
        # allowed in run mode
        self.assertTrue(self.run_cli("outreach", "record", "--mode", "run", json=p)["recorded"])

    def test_preflight_returns_route_and_opens_run(self):
        r = self.run_cli("preflight", "--mode", "emails")
        self.assertTrue(r["ok"], r)
        self.assertEqual([p["phase"] for p in r["route"]["phases"]][3], "hiring_signal_discovery")
        self.assertEqual(r["email_quota_remaining"], 10)
        self.assertEqual(set(r["cv_status"]), {"ai", "devops", "generalist"})
        self.assertTrue(all(v["exists"] and v["valid_pdf"] for v in r["cv_status"].values()))
        self.assertEqual(r["cv_unavailable"], [])
        self.assertEqual(r["cv_warnings"], [])
        self.assertEqual(self.env.sql("SELECT status FROM runs WHERE run_id=?", (r["run_id"],))[0]["status"], "running")
        self.assertEqual(self.run_cli("run", "finish", "--run-id", r["run_id"], "--status", "partial")["status"], "partial")


class PreflightFailureTests(BaseCase):
    with_cvs = False

    def test_missing_cvs_are_reported_not_fatal(self):
        r = self.run_cli("preflight", "--mode", "run")
        self.assertTrue(r["ok"])
        self.assertEqual(sorted(r["cv_unavailable"]), ["ai", "devops", "generalist"])

    def test_non_pdf_cv_is_rejected(self):
        with open(self.env.ws + "/Jane_Doe_AI.pdf", "wb") as fh:
            fh.write(b"not a pdf")
        r = self.run_cli("preflight", "--mode", "run")
        self.assertFalse(r["cv_status"]["ai"]["valid_pdf"])
        self.assertIn("ai", r["cv_unavailable"])


if __name__ == "__main__":
    unittest.main()
