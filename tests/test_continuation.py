"""Simulations: processing must never stop early; every item gets a recorded outcome."""
import copy
import unittest

from tests.helpers import BaseCase, T0

GOOD_FORM = {"fields": [{"label": "Full name", "required": True}, {"label": "Email", "required": True}, {"label": "Resume/CV", "required": True, "kind": "file"}]}


def job(n, title="Senior Frontend Engineer", url=None, expect=None, **over):
    ev = {"urls": [url or "https://jobs.emp%d.example/apply/%d" % (n, n)], "access": {}, "geo": {"work_mode": "remote", "explicit_worldwide": True},
          "compensation": {"min_amount": 4500, "currency": "USD", "period": "month", "guaranteed": True}, "form": copy.deepcopy(GOOD_FORM),
          "technical_fit": {"score": 0.9}}
    ev.update(over)
    return {"n": n, "employer": "Employer %d" % n, "title": title, "url": ev["urls"][0], "eval": ev, "expect": expect}


class JobSimulation(BaseCase):
    def items(self):
        return [
            job(1, expect="SUBMITTED", title="Senior Frontend Engineer (Angular)"),
            job(2, url="https://emp2.wd3.myworkdayjobs.com/External/job/2", expect="SKIPPED_EXCLUDED_PLATFORM"),
            job(3, url="https://proxify.io/jobs/3", expect="SKIPPED_EXCLUDED_PLATFORM"),
            job(4, url="https://careers.proxyfy.net/jobs/4", expect="SKIPPED_EXCLUDED_PLATFORM"),
            job(5, url="https://micro1.ai/jobs/5", expect="SKIPPED_EXCLUDED_PLATFORM"),
            job(6, url="https://t.example.net/click?to=https%3A%2F%2Fwork.mercor.com%2Fj%2F6", expect="SKIPPED_EXCLUDED_PLATFORM"),
            job(7, access={"login_required": True}, expect="SKIPPED_LOGIN_REQUIRED"),
            job(8, access={"account_creation_required": True}, expect="SKIPPED_ACCOUNT_CREATION_REQUIRED"),
            job(9, access={"captcha": True}, expect="SKIPPED_CAPTCHA_OR_VERIFICATION"),
            job(10, form={"fields": [{"label": "Years of experience with Kubernetes", "required": True}]}, expect="SKIPPED_UNKNOWN_MANDATORY_FIELD"),
            job(11, form={"fields": [{"label": "Are you authorized to work in the US?", "required": True}]}, expect="SKIPPED_WORK_AUTH_REQUIRED"),
            job(12, geo={"work_mode": "remote"}, expect="SKIPPED_GEO_UNVERIFIED"),
            job(13, geo={"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["US"]}, expect="SKIPPED_GEO_RESTRICTED"),
            job(14, compensation={"min_amount": 1500, "currency": "USD", "period": "month", "guaranteed": True}, expect="SKIPPED_BELOW_MIN_COMPENSATION"),
            # same listing as #1 through a different URL form -> duplicate application
            dict(job(1, title="Senior Frontend Engineer (Angular)"), n=15, url="https://www.jobs.emp1.example/apply/1/?utm_source=x#top", expect="SKIPPED_DUPLICATE_APPLICATION"),
            job(16, title="DevOps Engineer AWS ECS", expect="SUBMITTED"),
        ]

    def process(self, it, run_id):
        env = self.env
        up = env.run("opp", "upsert", json={"employer": it["employer"], "title": it["title"], "job_url": it["url"], "run_id": run_id})
        jid = up["job_id"]
        claim = env.run("lock", "claim", "--key", jid, "--owner", "sim")
        if not claim["claimed"]:
            env.run("skip", "record", json={"url": it["url"], "employer": it["employer"], "title": it["title"], "code": "SKIPPED_SITE_INACCESSIBLE",
                                            "reason": "locked", "phase": "application_execution", "job_id": jid, "run_id": run_id})
            return "SKIPPED_SITE_INACCESSIBLE"
        try:
            ev = env.run("rules", "evaluate", "--mode", "job-board", json=it["eval"])
            code = ev["code"] if ev["decision"] == "skip" else None
            if not code:
                dd = env.run("dedupe", "application", json={"job_id": jid, "canonical_url": it["url"], "employer": it["employer"], "title": it["title"]})
                if dd["duplicate"]:
                    code = "SKIPPED_DUPLICATE_APPLICATION"
            if not code:
                sel = env.run("cv", "select", json={"title": it["title"], "description": "angular react aws ecs docker", "required_skills": []})
                if sel["decision"] == "skip":
                    code = sel["code"]
            if code:
                r = env.run("skip", "record", json={"url": it["url"], "employer": it["employer"], "title": it["title"], "source_id": "globalboard", "country": "NG",
                                                    "code": code, "reason": "sim", "alternative_source_used": "", "job_id": jid, "phase": "application_execution", "run_id": run_id})
                assert r == dict(r, recorded=True, next="continue"), r
                return code
            rec = env.run("app", "record", "--mode", "job-board", json={"job_id": jid, "application_url": it["url"], "cv_filename": sel["filename"], "result": "SUBMITTED",
                                                                       "confirmation_evidence": "confirmation page text", "run_id": run_id})
            assert rec["recorded"], rec
            return "SUBMITTED"
        finally:
            env.run("lock", "release", "--key", jid, "--owner", "sim")

    def test_every_item_gets_an_outcome_and_valid_ones_submit(self):
        run_id = self.run_cli("preflight", "--mode", "job-board")["run_id"]
        items = self.items()
        self.assertGreaterEqual(len(items), 15)
        outcomes = []
        for it in items:  # an exception here would be the "stopped early" failure
            outcomes.append((it["n"], self.process(it, run_id), it["expect"]))
        for n, got, want in outcomes:
            self.assertEqual(got, want, "item %d" % n)
        self.assertEqual(len(outcomes), len(items))
        submitted = self.env.sql("SELECT job_id FROM applications WHERE result='SUBMITTED'")
        self.assertEqual(len(submitted), 2)
        n_skips = sum(1 for _n, got, _w in outcomes if got != "SUBMITTED")
        self.assertEqual(len(self.env.sql("SELECT * FROM skipped_items WHERE run_id=?", (run_id,))), n_skips)
        self.assertEqual(len(self.env.sql("SELECT * FROM locks")), 0)
        # the duplicate skip must not downgrade the already-applied job
        first = self.env.sql("SELECT status, application_status FROM opportunities WHERE employer='Employer 1'")[0]
        self.assertEqual((first["status"], first["application_status"]), ("APPLIED", "SUBMITTED"))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM opportunities")[0]["c"], len(items) - 1)  # #15 merged into #1
        skipped_opps = self.env.sql("SELECT count(*) c FROM opportunities WHERE status='SKIPPED'")[0]["c"]
        self.assertEqual(skipped_opps, n_skips - 1)
        self.assertTrue(self.run_cli("audit")["ok"])
        rep = self.run_cli("report", "--mode", "job-board", "--run-id", run_id)
        self.assertEqual(rep["applications_completed"], 2)
        self.assertEqual(rep["skips_by_reason"]["SKIPPED_EXCLUDED_PLATFORM"], 5)
        self.assertEqual(rep["skips_by_reason"]["SKIPPED_DUPLICATE_APPLICATION"], 1)
        self.assertGreaterEqual(rep["duplicates_prevented"], 1)

    def test_stale_lock_expires_and_blocks_while_live(self):
        self.assertTrue(self.run_cli("lock", "claim", "--key", "k1", "--owner", "a", "--ttl", "60")["claimed"])
        self.assertFalse(self.run_cli("lock", "claim", "--key", "k1", "--owner", "b")["claimed"])
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z'")
        self.assertFalse(self.run_cli("audit")["ok"])  # orphan lock reported
        self.assertTrue(self.run_cli("lock", "claim", "--key", "k1", "--owner", "b")["claimed"])  # expired lock auto-replaced
        self.assertTrue(self.run_cli("lock", "release", "--key", "k1", "--owner", "b")["released"])

    def test_skip_record_rejects_unknown_code(self):
        r = self.run_cli("skip", "record", json={"url": "https://a.example/1", "code": "SKIPPED_MADE_UP", "phase": "application_execution"}, expect=2)
        self.assertIn("unknown skip code", r["error"])


    def test_skip_record_joins_list_reason_and_stringifies_scalars(self):
        r = self.run_cli("skip", "record", json={"url": "https://a.example/1", "code": "SKIPPED_TECHNICAL_MISMATCH", "phase": "job_qualification",
                                                  "employer": "A", "title": "T", "reason": ["no remote", "onsite only", 3]})
        self.assertTrue(r["recorded"])
        self.assertEqual(self.env.sql("SELECT reason FROM skipped_items WHERE id=?", (r["skip_id"],))[0][0], "no remote; onsite only; 3")
        r2 = self.run_cli("skip", "record", json={"url": "https://a.example/2", "code": "SKIPPED_TECHNICAL_MISMATCH", "phase": "job_qualification",
                                                   "employer": "A", "title": "T2", "reason": 42})
        self.assertEqual(self.env.sql("SELECT reason FROM skipped_items WHERE id=?", (r2["skip_id"],))[0][0], "42")


class OutreachSimulation(BaseCase):
    def test_outreach_list_with_duplicates_dnc_no_email_and_quota(self):
        env = self.env
        run_id = self.run_cli("preflight", "--mode", "emails")["run_id"]
        self.run_cli("dnc", "add", json={"email": "blocked@dnc.example", "reason": "requested"})
        items = []

        def it(n, email=None, verified=True, employer=None, **kw):
            d = {"n": n, "job_id": "JOB-%d" % n, "employer": employer or "Company %d" % n, "email": email if email is not None else "hm%d@company%d.example" % (n, n), "verified": verified}
            d.update(kw)
            items.append(d)
        it(1)
        it(2, email="hm1@company1.example", employer="Company 2")   # same recipient as #1  -> duplicate
        it(3, email="blocked@dnc.example")                          # DNC
        it(4, email="", verified=False)                             # no verified email
        it(5, employer="Company 1", email="other@company1.example")  # same employer within 30 days -> duplicate
        for n in range(6, 15):                                      # 9 more valid -> 10 sent in total
            it(n)
        it(15)                                                      # 11th valid -> quota
        it(16, email="hm15@company15.example")                      # duplicate of the quota-blocked one? no: never sent -> still quota
        it(17, email="hm6@company6.example", employer="Company 17")  # duplicate after quota hit -> duplicate wins, still processed
        expected = {1: "SENT", 2: "SKIPPED_DUPLICATE_OUTREACH", 3: "SKIPPED_DO_NOT_CONTACT", 4: "SKIPPED_NO_VERIFIED_EMAIL", 5: "SKIPPED_DUPLICATE_OUTREACH",
                    15: "SKIPPED_EMAIL_QUOTA_REACHED", 16: "SKIPPED_EMAIL_QUOTA_REACHED", 17: "SKIPPED_DUPLICATE_OUTREACH"}
        for n in range(6, 15):
            expected[n] = "SENT"

        def process(item):
            n = item["n"]
            ref = "gmail-msg-%d" % n
            if not item["email"] or not item["verified"]:
                code = "SKIPPED_NO_VERIFIED_EMAIL"
            else:
                d = env.run("dedupe", "outreach", "--now", T0, json={"job_id": item["job_id"], "employer": item["employer"], "email": item["email"]})
                if d["duplicate"]:
                    code = d["code"]
                elif env.run("email", "quota", "--now", T0)["remaining"] <= 0:
                    code = "SKIPPED_EMAIL_QUOTA_REACHED"
                else:
                    code = None
            if code:
                env.run("skip", "record", json={"url": "", "employer": item["employer"], "title": "outreach", "code": code, "reason": "sim", "phase": "outreach",
                                                "job_id": item["job_id"], "run_id": run_id})
                return code
            claim = env.run("lock", "claim", "--key", "outreach:" + item["job_id"], "--owner", "sim")
            assert claim["claimed"]
            try:
                r = env.run("outreach", "record", "--mode", "emails", json={"job_id": item["job_id"], "employer": item["employer"], "email": item["email"], "subject": "Hi",
                                                                            "body": env.body(item["employer"]), "cv_filename": "Jane_Doe_Resume.pdf", "gmail_message_ref": ref,
                                                                            "sent_at": T0, "status": "SENT", "run_id": run_id})
                assert r["recorded"], r
                return "SENT"
            finally:
                env.run("lock", "release", "--key", "outreach:" + item["job_id"], "--owner", "sim")

        got = {}
        for item in items:
            got[item["n"]] = process(item)
        self.assertEqual(got, expected)
        self.assertEqual(len(got), len(items))
        q = self.run_cli("email", "quota", "--now", T0)
        self.assertEqual((q["sent_today"], q["remaining"]), (10, 0))
        self.assertEqual(len(env.sql("SELECT * FROM locks")), 0)
        self.assertEqual(len(env.sql("SELECT * FROM skipped_items WHERE run_id=?", (run_id,))), len(items) - 10)
        self.assertTrue(self.run_cli("audit")["ok"])
        rep = self.run_cli("report", "--mode", "emails", "--run-id", run_id)
        self.assertEqual(rep["emails_sent"], 10)
        self.assertEqual(rep["emails_skipped"], len(items) - 10)
        # an 11th email that really went out is still recorded (truthful log) but flagged; audit reports the overrun (BUILD-SPEC 8H)
        r = self.run_cli("outreach", "record", json={"job_id": "JOB-99", "employer": "Z", "email": "z@z.example", "subject": "s", "body": self.env.body("Z"),
                                                       "gmail_message_ref": "gmail-msg-99", "sent_at": T0, "status": "SENT", "run_id": run_id})
        self.assertTrue(r["recorded"], r)
        self.assertEqual(r["violations"], ["QUOTA_EXCEEDED"])
        a = self.run_cli("audit")
        self.assertFalse(a["ok"])
        self.assertIn("QUOTA_EXCEEDED", [i["code"] for i in a["issues"]])
        self.assertEqual(self.run_cli("report", "--mode", "emails", "--run-id", run_id)["emails_sent"], 11)


if __name__ == "__main__":
    unittest.main()
