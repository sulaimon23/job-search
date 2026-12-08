"""BLOCKED_MANUAL_VERIFICATION: a fully-filled application blocked only by a CAPTCHA/verification wall."""
from tests.helpers import BaseCase

OWNER = "R1:job-pipeline"
GOOD_GEO = {"work_mode": "remote", "explicit_worldwide": True, "visa_sponsorship": False}
GOOD_COMP = {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": True}


class ManualVerificationTests(BaseCase):
    def job(self, n, **kw):
        d = {"employer": "Emp%d" % n, "title": "Frontend Engineer %d" % n, "job_url": "https://emp%d.example/jobs/%d" % (n, 1000 + n),
             "application_url": "https://emp%d.example/apply/%d" % (n, 1000 + n), "country": "NG", "source_id": "globalboard",
             "description": "Build UIs"}
        d.update(kw)
        return self.run_cli("opp", "upsert", json=d)["job_id"]

    def qualify(self, jid):
        return self.run_cli("job", "qualify", "--mode", "run",
                             json={"job_id": jid, "run_id": "R1", "urls": ["https://emp.example/jobs/1"], "access": {}, "geo": GOOD_GEO,
                                   "compensation": GOOD_COMP, "technical_fit": {"score": 0.9, "notes": "ok"}})

    def start(self, jid):
        return self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": "R1", "owner": OWNER, "urls": []})

    def fin(self, jid, outcome, expect=0, **kw):
        d = {"job_id": jid, "run_id": "R1", "owner": OWNER, "outcome": outcome}
        d.update(kw)
        return self.run_cli("job", "finish", "--mode", "run", json=d, expect=expect)

    def status(self, jid):
        o = self.run_cli("opp", "get", "--job-id", jid)["opportunity"]
        return o["status"], o["application_status"]

    def captcha_block(self, jid, form_filled=True):
        self.qualify(jid)
        self.start(jid)
        return self.fin(jid, "skip", skip={"code": "SKIPPED_CAPTCHA_OR_VERIFICATION", "form_filled": form_filled,
                                           "reason": "CAPTCHA appeared after every field was filled"})

    def test_form_filled_captcha_is_blocked_not_skipped(self):
        jid = self.job(1)
        r = self.captcha_block(jid)
        self.assertTrue(r["manual_verification"])
        self.assertFalse(r["transient"])
        self.assertFalse(r["retryable"])
        self.assertEqual(self.status(jid), ("BLOCKED_MANUAL_VERIFICATION", "BLOCKED_MANUAL_VERIFICATION"))
        row = self.env.sql("SELECT code, transient FROM skipped_items WHERE job_id=?", (jid,))[0]
        self.assertEqual((row["code"], row["transient"]), ("SKIPPED_CAPTCHA_OR_VERIFICATION", 0))

    def test_captcha_before_filling_is_still_a_permanent_skip(self):
        jid = self.job(2)
        self.qualify(jid)
        self.start(jid)
        r = self.fin(jid, "skip", skip={"code": "SKIPPED_CAPTCHA_OR_VERIFICATION", "reason": "CAPTCHA on page load"})
        self.assertFalse(r["manual_verification"])
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

    def test_blocked_job_is_never_reqeueued_by_qualify_or_start_apply(self):
        jid = self.job(3)
        self.captcha_block(jid)
        r = self.run_cli("job", "qualify", "--mode", "run", json={"job_id": jid, "run_id": "R2"})
        self.assertEqual(r["decision"], "not_qualifiable")
        r = self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": "R2", "owner": "R2:job-pipeline", "urls": []})
        self.assertFalse(r["proceed"])
        self.assertEqual(self.status(jid), ("BLOCKED_MANUAL_VERIFICATION", "BLOCKED_MANUAL_VERIFICATION"))

    def test_manual_completion_via_app_record_resolves_it(self):
        jid = self.job(4)
        self.captcha_block(jid)
        r = self.run_cli("app", "record", "--mode", "run",
                          json={"job_id": jid, "run_id": "R2", "result": "SUBMITTED", "confirmation_evidence": "Thanks for applying",
                                "cv_filename": "Jane_Doe_Resume.pdf"})
        self.assertTrue(r["recorded"])
        self.assertEqual(self.status(jid), ("APPLIED", "SUBMITTED"))

    def test_giving_up_converts_it_to_a_permanent_skip(self):
        jid = self.job(5)
        self.captcha_block(jid)
        r = self.run_cli("skip", "record", json={"code": "SKIPPED_CAPTCHA_OR_VERIFICATION", "phase": "application", "url": "https://emp5.example/apply/1005",
                                                  "employer": "Emp5", "title": "Frontend Engineer 5", "source_id": "globalboard", "country": "NG",
                                                  "job_id": jid, "run_id": "R2", "owner": "R2:x", "lock_key": "",
                                                  "reason": "gave up on the CAPTCHA"})
        self.assertFalse(r["manual_verification"])
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

    def test_report_keeps_showing_it_in_a_later_run_not_just_the_one_that_blocked_it(self):
        jid = self.job(6)
        self.captcha_block(jid)
        self.run_cli("run", "finish", "--run-id", "R1", "--status", "completed")
        self.run_cli("init")  # new run R2 starts clean
        rep = self.run_cli("report", "--mode", "run", "--run-id", "R2")
        ids = [h["job_id"] for h in rep["manual_handoff"]]
        self.assertIn(jid, ids)
        entry = next(h for h in rep["manual_handoff"] if h["job_id"] == jid)
        self.assertEqual(entry["code"], "SKIPPED_CAPTCHA_OR_VERIFICATION")

    def test_report_handoff_has_no_duplicate_when_blocked_in_the_same_run(self):
        jid = self.job(7)
        self.captcha_block(jid)
        rep = self.run_cli("report", "--mode", "run", "--run-id", "R1")
        ids = [h["job_id"] for h in rep["manual_handoff"]]
        self.assertEqual(ids.count(jid), 1)

    def test_source_with_only_a_blocked_job_is_not_retired_as_zero_qualified(self):
        jid = self.job(8)
        self.captcha_block(jid)
        from jobsearch_lib import maintenance
        y = maintenance.source_yield(self.env_conn())["globalboard"]
        self.assertGreater(y["qualified"], 0)

    def test_stale_blocked_job_is_flagged_by_audit(self):
        jid = self.job(9)
        self.captcha_block(jid)
        self.env.sql("UPDATE opportunities SET updated_at='2000-01-01T00:00:00Z' WHERE job_id=?", (jid,))
        a = self.run_cli("audit")
        codes = [i["code"] for i in a["issues"]]
        self.assertIn("STALE_BLOCKED_MANUAL_VERIFICATION", codes)

    def env_conn(self):
        import sqlite3
        conn = sqlite3.connect(self.env.db_path)
        conn.row_factory = sqlite3.Row
        return conn
