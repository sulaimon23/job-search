"""Compound commands: job qualify|start-apply|finish, run next|verify|finish (released_sources), schema v5, neutral naming."""
import os
import sqlite3

from tests.helpers import BaseCase, Env, T0

HERE = os.path.dirname(os.path.abspath(__file__))
OWNER = "R1:job-pipeline"
GOOD_GEO = {"work_mode": "remote", "explicit_worldwide": True, "visa_sponsorship": False}
GOOD_COMP = {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": True}


class FlowBase(BaseCase):
    def job(self, n, **kw):
        d = {"employer": "Emp%d" % n, "title": "Frontend Engineer %d" % n, "job_url": "https://emp%d.example/jobs/%d" % (n, 1000 + n),
             "application_url": "https://emp%d.example/apply/%d" % (n, 1000 + n), "country": "NG", "source_id": "globalboard",
             "description": "Build UIs"}
        d.update(kw)
        return self.run_cli("opp", "upsert", json=d)["job_id"]

    def qualify(self, jid, **kw):
        d = {"job_id": jid, "run_id": "R1", "urls": ["https://emp.example/jobs/1"], "access": {}, "geo": GOOD_GEO, "compensation": GOOD_COMP,
             "technical_fit": {"score": 0.9, "notes": "ok"}, "notes": "looks good"}
        d.update(kw)
        return self.run_cli("job", "qualify", "--mode", "run", json=d)

    def start(self, jid, **kw):
        d = {"job_id": jid, "run_id": "R1", "owner": OWNER, "urls": []}
        d.update(kw)
        return self.run_cli("job", "start-apply", "--mode", "run", json=d)

    def fin(self, jid, outcome, expect=0, **kw):
        d = {"job_id": jid, "run_id": "R1", "owner": OWNER, "outcome": outcome}
        d.update(kw)
        return self.run_cli("job", "finish", "--mode", "run", json=d, expect=expect)

    def opp(self, jid):
        return self.run_cli("opp", "get", "--job-id", jid)

    def lock_live(self, key):
        return bool(self.env.sql("SELECT 1 FROM locks WHERE key=?", (key,)))

    def submitted(self, jid, evidence="Thank you for applying"):
        return {"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": evidence, "cv_filename": "Jane_Doe_Resume.pdf"}


class QualifyTests(FlowBase):
    def test_proceed_stores_facts_and_qualifies(self):
        jid = self.job(1)
        r = self.qualify(jid)
        self.assertEqual((r["decision"], r["code"], r["status"]), ("proceed", None, "QUALIFIED"))
        self.assertEqual(r["cv"]["filename"], "Jane_Doe_Resume.pdf")
        self.assertTrue(r["cv"]["path"].endswith("Jane_Doe_Resume.pdf"))
        self.assertEqual(r["stored"]["home_eligibility"], "Yes")
        self.assertEqual(r["stored"]["salary_qualification"], "meets")
        self.assertEqual(r["stored"]["gross_monthly_usd"], 5000.0)
        o = self.opp(jid)["opportunity"]
        self.assertEqual((o["status"], o["cv_selected"], o["notes"]), ("QUALIFIED", "Jane_Doe_Resume.pdf", "looks good"))
        self.assertEqual((o["home_eligibility"], o["nigeria_eligibility"], o["salary_qualification"], o["work_mode"], o["visa_sponsorship"]),
                         ("Yes", "Yes", "meets", "remote", "No"))
        self.assertEqual((o["technical_fit"], o["gross_monthly_usd"], o["qualified_run_id"]), ("0.9", 5000.0, "R1"))
        self.assertEqual(o["geo_facts"], GOOD_GEO)
        self.assertEqual(o["comp_facts"], GOOD_COMP)

    def test_skip_stores_facts_and_records_skip(self):
        jid = self.job(2)
        r = self.qualify(jid, compensation={"min_amount": 1000, "currency": "USD", "period": "month", "guaranteed": True})
        self.assertEqual((r["decision"], r["code"], r["status"]), ("skip", "SKIPPED_BELOW_MIN_COMPENSATION", "SKIPPED"))
        o = self.opp(jid)["opportunity"]
        self.assertEqual((o["salary_qualification"], o["gross_monthly_usd"], o["home_eligibility"], o["status"]), ("below", 1000.0, "Yes", "SKIPPED"))
        rows = self.env.sql("SELECT code, phase, job_id, run_id, transient FROM skipped_items")
        self.assertEqual([tuple(x) for x in rows], [("SKIPPED_BELOW_MIN_COMPENSATION", "qualification", jid, "R1", 0)])

    def test_unverified_geo_and_missing_values_are_omitted(self):
        jid = self.job(3)
        r = self.qualify(jid, geo={"work_mode": "remote"}, compensation={}, technical_fit={})
        self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED")
        self.assertEqual(r["stored"]["home_eligibility"], "Unverified")
        self.assertNotIn("gross_monthly_usd", r["stored"])
        self.assertNotIn("technical_fit", r["stored"])
        self.assertNotIn("visa_sponsorship", r["stored"])
        self.assertEqual(r["stored"]["salary_qualification"], "unverified")
        o = self.opp(jid)["opportunity"]
        self.assertIsNone(o["gross_monthly_usd"])
        self.assertFalse(o["technical_fit"])

    def test_geo_restricted_is_no(self):
        jid = self.job(4, description="Build UIs. Applicants must be located in this country.")
        r = self.qualify(jid, geo={"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["US"]})
        self.assertEqual((r["code"], r["stored"]["home_eligibility"]), ("SKIPPED_GEO_RESTRICTED", "No"))

    def test_cv_unavailable_is_transient_skip(self):
        os.remove(os.path.join(self.env.ws, "cvs", "Jane_Doe_Resume.pdf"))
        jid = self.job(5)
        r = self.qualify(jid)
        self.assertEqual((r["decision"], r["code"]), ("skip", "SKIPPED_CV_UNAVAILABLE"))
        self.assertEqual(r["stored"]["home_eligibility"], "Yes")  # facts stored whatever the decision
        row = self.env.sql("SELECT code, transient, phase FROM skipped_items")[0]
        self.assertEqual((row["code"], row["transient"], row["phase"]), ("SKIPPED_CV_UNAVAILABLE", 1, "qualification"))
        self.assertNotEqual(self.opp(jid)["opportunity"]["status"], "QUALIFIED")

    def test_forbidden_mode_and_unknown_job(self):
        jid = self.job(6)
        r = self.run_cli("job", "qualify", "--mode", "emails", json={"job_id": jid, "run_id": "R1"})
        self.assertEqual(r["code"], "SKIPPED_MODE_FORBIDDEN")
        self.run_cli("job", "qualify", "--mode", "run", json={"job_id": "J-nope", "run_id": "R1"}, expect=2)

    def test_cv_query_overrides_stored_title(self):
        jid = self.job(7)
        r = self.qualify(jid, cv_query={"title": "DevOps Engineer", "description": "kubernetes terraform aws ci/cd", "required_skills": ["kubernetes"]})
        self.assertEqual(r["cv"]["key"], self.run_cli("cv", "select", json={"title": "DevOps Engineer", "description": "kubernetes terraform aws ci/cd",
                                                                           "required_skills": ["kubernetes"]})["cv_key"])


class StartApplyTests(FlowBase):
    def test_proceed_claims_lock_and_sets_applying(self):
        jid = self.job(1)
        self.qualify(jid)
        r = self.start(jid)
        self.assertEqual((r["proceed"], r["lock_key"]), (True, "job:" + jid))
        self.assertEqual(r["job"]["status"], "APPLYING")
        self.assertTrue(self.lock_live("job:" + jid))

    def test_excluded_platform_skips(self):
        jid = self.job(2)
        self.qualify(jid)
        r = self.start(jid, urls=["https://acme.wd5.myworkdayjobs.com/en-US/ext/job/1"])
        self.assertEqual((r["proceed"], r["code"]), (False, "SKIPPED_EXCLUDED_PLATFORM"))
        row = self.env.sql("SELECT code, phase FROM skipped_items")[0]
        self.assertEqual((row["code"], row["phase"]), ("SKIPPED_EXCLUDED_PLATFORM", "application"))
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "SKIPPED")
        self.assertFalse(self.lock_live("job:" + jid))

    def test_stored_application_url_is_checked(self):
        jid = self.job(3, application_url="https://x.wd3.myworkdayjobs.com/ext/job/9")
        self.qualify(jid)
        r = self.start(jid)
        self.assertEqual(r["code"], "SKIPPED_EXCLUDED_PLATFORM")

    def test_duplicate_application(self):
        a = self.job(4, employer="Same Co", title="Frontend Engineer", job_url="https://same.example/jobs/1", application_url="https://same.example/apply/1")
        self.qualify(a)
        self.start(a)
        self.fin(a, "app", app=self.submitted(a))
        b = self.run_cli("opp", "upsert", json={"employer": "Same Co", "title": "Frontend Engineer", "job_url": "https://board.example/other-listing",
                                                  "application_url": "https://same.example/apply/1"})
        if b["created"]:  # another job id for the same vacancy: start-apply finds the duplicate and records the skip
            self.qualify(b["job_id"])
            r = self.start(b["job_id"])
            self.assertEqual((r["proceed"], r["code"]), (False, "SKIPPED_DUPLICATE_APPLICATION"))
            self.assertTrue(self.env.sql("SELECT 1 FROM skipped_items WHERE code='SKIPPED_DUPLICATE_APPLICATION' AND phase='application'"))
        else:  # merged into the applied job itself: not applyable, nothing written
            r = self.start(a)
            self.assertEqual((r["proceed"], r["code"]), (False, "NOT_APPLYABLE"))
        self.assertEqual(self.opp(a)["opportunity"]["status"], "APPLIED")

    def test_lock_held_by_other_owner(self):
        jid = self.job(5)
        self.qualify(jid)
        self.run_cli("lock", "claim", "--key", "job:" + jid, "--owner", "R0:other")
        r = self.start(jid)
        self.assertEqual((r["proceed"], r["reason"], r["held_by"]), (False, "locked", "R0:other"))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM skipped_items")[0]["c"], 0)
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "QUALIFIED")
        self.assertEqual(self.env.sql("SELECT owner FROM locks WHERE key=?", ("job:" + jid,))[0]["owner"], "R0:other")

    def test_opp_set_refusal_releases_lock(self):
        from jobsearch_lib import jobflow
        jid = self.job(6)
        self.qualify(jid)
        real = jobflow.ops.opp_set
        calls = []

        def refuse(conn, job_id, fields, run_id=None, force=False):
            if fields.get("status") == "APPLYING":
                calls.append(job_id)
                raise jobflow.UsageError("refused for the test")
            return real(conn, job_id, fields, run_id, force)
        jobflow.ops.opp_set = refuse
        self.addCleanup(setattr, jobflow.ops, "opp_set", real)
        r = self.start(jid)
        self.assertEqual((r["proceed"], r["code"], calls), (False, "STATUS_REFUSED", [jid]))
        self.assertFalse(self.lock_live("job:" + jid))
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "QUALIFIED")

    def test_real_unconfirmed_is_not_applyable_without_changes(self):
        jid = self.job(7)
        self.run_cli("app", "record", json={"job_id": jid, "result": "UNCONFIRMED", "reason": "no confirmation"})
        r = self.start(jid)
        self.assertEqual((r["proceed"], r["code"]), (False, "NOT_APPLYABLE"))
        self.assertIn("UNCONFIRMED", r["reason"])
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "UNCONFIRMED")
        self.assertFalse(self.lock_live("job:" + jid))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM skipped_items")[0]["c"], 0)


class FinishTests(FlowBase):
    def applying(self, n):
        jid = self.job(n)
        self.qualify(jid)
        self.assertTrue(self.start(jid)["proceed"])
        return jid

    def test_app_submitted_releases_lock(self):
        jid = self.applying(1)
        r = self.fin(jid, "app", app=self.submitted(jid))
        self.assertEqual((r["recorded"], r["result"], r["lock_released"]), (True, "SUBMITTED", True))
        self.assertFalse(self.lock_live("job:" + jid))
        o = self.opp(jid)["opportunity"]
        self.assertEqual((o["status"], o["application_status"]), ("APPLIED", "SUBMITTED"))

    def test_submitted_without_evidence_keeps_lock_and_changes_nothing(self):
        jid = self.applying(2)
        r = self.fin(jid, "app", app={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": ""})
        self.assertEqual((r["recorded"], r["code"], r["lock_released"]), (False, "EVIDENCE_REQUIRED", False))
        self.assertTrue(self.lock_live("job:" + jid))
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "APPLYING")
        self.assertEqual(self.env.sql("SELECT count(*) c FROM applications")[0]["c"], 0)

    def test_validation_error_keeps_lock(self):
        jid = self.applying(3)
        self.fin(jid, "app", app={"result": "BOGUS"}, expect=2)
        self.fin(jid, "nonsense", expect=2)
        self.assertTrue(self.lock_live("job:" + jid))
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "APPLYING")

    def test_app_mode_forbidden(self):
        jid = self.applying(4)
        r = self.run_cli("job", "finish", "--mode", "emails", json={"job_id": jid, "run_id": "R1", "owner": OWNER, "outcome": "app", "app": self.submitted(jid)})
        self.assertEqual((r["code"], r["lock_released"]), ("SKIPPED_MODE_FORBIDDEN", False))
        self.assertTrue(self.lock_live("job:" + jid))

    def test_skip_releases_lock(self):
        jid = self.applying(5)
        r = self.fin(jid, "skip", skip={"code": "SKIPPED_CAPTCHA_OR_VERIFICATION", "reason": "captcha on submit"})
        self.assertEqual((r["recorded"], r["phase"], r["lock_released"]), (True, "application", True))
        self.assertFalse(self.lock_live("job:" + jid))
        o = self.opp(jid)["opportunity"]
        self.assertEqual((o["status"], o["application_status"]), ("SKIPPED", "SKIPPED"))
        row = self.env.sql("SELECT url, employer, title, source_id, country FROM skipped_items")[0]
        self.assertEqual((row["employer"], row["source_id"], row["country"]), ("Emp5", "globalboard", "NG"))
        self.assertTrue(row["url"])

    def test_transient_skip_requeues(self):
        jid = self.applying(6)
        r = self.fin(jid, "skip", skip={"code": "SKIPPED_ATTACHMENT_FAILED", "reason": "upload failed"})
        self.assertTrue(r["transient"])
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "QUALIFIED")
        self.assertFalse(self.lock_live("job:" + jid))

    def test_park_releases_lock(self):
        jid = self.applying(7)
        form = {"fields": [{"label": "Favourite colour", "required": True, "kind": "select", "options": ["Blue", "Red"]}]}
        ev = self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": form})
        r = self.fin(jid, "park", park={"form": form, "evaluation": ev})
        self.assertEqual((r["ok"], r["lock_released"]), (True, True))
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "NEEDS_INPUT")
        self.assertFalse(self.lock_live("job:" + jid))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM input_requests WHERE status='OPEN'")[0]["c"], 1)

    def test_other_owner_lock_is_not_released(self):
        jid = self.job(8)
        self.run_cli("lock", "claim", "--key", "job:" + jid, "--owner", "R0:other")
        r = self.fin(jid, "skip", skip={"code": "SKIPPED_SITE_INACCESSIBLE", "reason": "down"})
        self.assertFalse(r["lock_released"])
        self.assertTrue(self.lock_live("job:" + jid))


class NextBase(FlowBase):
    def next(self, run="R1", expect=0):
        return self.run_cli("run", "next", "--mode", "run", "--run-id", run, expect=expect)

    def close_sources(self, *ids):
        for sid in ids:
            self.run_cli("source", "update", "--id", sid, "--status", "done")

    def close_all_sources(self):
        self.close_sources("globalboard", "workafro", "ng-board", "acme-careers", "ats-one")

    def keep_only(self, sid):
        """One source on offer, so that it is served again at once (otherwise every other source has its turn first)."""
        self.env.sql("UPDATE sources SET status='skipped' WHERE id<>?", (sid,))

    def reopen(self, sid):
        self.env.sql("UPDATE sources SET status='pending' WHERE id=?", (sid,))

    def verify(self, unit, summary, run="R1"):
        return self.run_cli("run", "verify", "--mode", "run", "--run-id", run, json={"unit": unit, "summary": summary})


class RunNextTests(NextBase):
    def test_stuck_applying_becomes_unconfirmed_once_and_never_touches_live_lock(self):
        stuck, live = self.job(1, status="APPLYING"), self.job(2, status="APPLYING")
        self.run_cli("lock", "claim", "--key", "job:" + live, "--owner", "R9:x")
        r = self.next()
        self.assertEqual(r["unconfirmed_stuck"], [stuck])
        self.assertNotIn("reset_stuck", r)
        o = self.opp(stuck)["opportunity"]
        self.assertEqual((o["status"], o["application_status"]), ("UNCONFIRMED", "UNCONFIRMED"))
        self.assertEqual(self.opp(live)["opportunity"]["status"], "APPLYING")
        self.assertNotEqual(r["action"], "job")  # never served again
        self.assertNotIn("unconfirmed_stuck", self.next())  # first call only

    def test_backlog_order_batch_and_no_redispatch(self):
        q = [self.job(i, status="QUALIFIED") for i in range(1, 5)]
        n = [self.job(i, status="NEW") for i in range(5, 7)]
        for k, jid in enumerate(q + n):  # created_at is second-resolution: make the order explicit
            self.env.sql("UPDATE opportunities SET created_at=? WHERE job_id=?", ("2026-03-10T10:00:%02dZ" % k, jid))
        self.job(7, status="QUALIFIED", application_status="FAILED")  # not backlog
        self.env.sql("UPDATE sources SET status='skipped'")
        for jid in q:
            r = self.next()
            self.assertEqual((r["action"], r["job_ids"]), ("job", [jid]))  # one job per browser agent
        r = self.next()
        self.assertEqual((r["action"], r["job_ids"]), ("triage", n))  # unjudged jobs go out together, without a browser
        self.assertEqual(self.next("R2")["job_ids"], q[:1])  # a new run has its own dispatched set
        self.assertEqual(self.env.sql("SELECT count(*) c FROM dispatches WHERE run_id='R1' AND kind='job'")[0]["c"], 4)
        self.assertNotIn(self.next()["action"], ("job", "triage"))  # backlog exhausted for R1

    def test_sources_by_kind_order_and_resume(self):
        r = self.next()
        self.assertEqual((r["action"], r["source"]["id"], r["kind"]), ("source", "globalboard", "job_board"))
        self.assertIn("urls", r["source"])
        self.assertTrue(self.lock_live("source:globalboard"))
        self.assertEqual(self.env.sql("SELECT owner FROM locks WHERE key='source:globalboard'")[0]["owner"], "R1:pipeline")
        # unfinished: its page is kept, and it continues after every other source had its turn
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--last-page", "2")
        self.run_cli("source", "release", "--id", "globalboard", "--owner", "R1:pipeline")
        seq = []
        for _ in range(6):
            u = self.next()
            if u["action"] != "source":
                break
            last = u
            seq.append((u["kind"], u["source"]["id"]))
            self.close_sources(u["source"]["id"])
            self.run_cli("source", "release", "--id", u["source"]["id"], "--owner", "R1:pipeline")
        self.assertEqual(seq, [("job_board", "workafro"), ("job_board", "ng-board"), ("employer", "acme-careers"), ("ats", "ats-one"), ("job_board", "globalboard")])
        self.assertEqual((last["resumed"], last["last_page"]), (True, 2))

    def test_country_pass_home_first_then_done(self):
        self.close_all_sources()
        r = self.next()
        self.assertEqual((r["action"], r["country"]), ("country", "NG"))
        self.assertEqual(r["source"]["id"], "workafro")
        self.assertIn("national_portals", r)
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "workafro", "--query", "q", "--results", "3", "--scope", "country")
        seen = [r["country"]]
        while True:
            u = self.next()
            if u["action"] != "country":
                break
            seen.append(u["country"])
        self.assertEqual(seen[0], "NG")
        self.assertEqual(seen[1], "KE")  # same region as home next
        self.assertEqual(len(seen), len(set(seen)))  # never twice in a run
        self.assertEqual(u["action"], "done")
        self.assertTrue({"DE", "US", "HK"} <= set(seen[2:]))

    def test_done_when_nothing_left(self):
        self.close_all_sources()
        for c in ("NG", "KE", "DE", "US", "HK"):
            self.run_cli("coverage", "mark", "--country", c, "--status", "searched")
        self.assertEqual(self.next()["action"], "done")

    def test_emails_mode_rejected(self):
        self.run_cli("run", "next", "--mode", "emails", "--run-id", "R1", expect=2)


class RunVerifyTests(NextBase):
    def test_discrepancies_and_job_rows(self):
        ok = self.job(1)
        self.qualify(ok)
        self.start(ok)
        self.fin(ok, "app", app=self.submitted(ok))
        liar = self.job(2, status="QUALIFIED")
        noevid = self.job(3)
        self.env.sql("INSERT INTO applications(job_id,result,confirmation_evidence,created_at) VALUES(?, 'SUBMITTED','',?)", (noevid, T0))
        mism = self.job(4, status="SKIPPED")
        unit = {"action": "job", "job_ids": [ok, liar, noevid, mism, "J-ghost"]}
        summary = {"jobs": [{"job_id": ok, "result": "SUBMITTED"}, {"job_id": liar, "result": "SUBMITTED"}, {"job_id": noevid, "result": "SUBMITTED"},
                            {"job_id": mism, "result": "NEEDS_INPUT"}], "listings_handled": 4, "qualified": 1, "submitted": 1}
        r = self.verify(unit, summary)
        by = {(d["job_id"], d["code"]) for d in r["discrepancies"]}
        self.assertEqual(by, {(liar, "SUBMITTED_NOT_RECORDED"), (noevid, "SUBMITTED_WITHOUT_EVIDENCE"), (mism, "STATUS_MISMATCH"), ("J-ghost", "UNKNOWN_JOB")})
        rows = {x["job_id"]: x for x in r["jobs"]}
        self.assertEqual((rows[ok]["status"], rows[ok]["application_status"]), ("APPLIED", "SUBMITTED"))
        self.assertEqual(r["line"], "listings 4, qualified 1, applied 1")

    def test_clean_run_has_no_discrepancies_and_flags_outreach(self):
        a = self.job(1)
        self.qualify(a)
        self.start(a)
        self.fin(a, "app", app=self.submitted(a))
        b = self.job(2, status="QUALIFIED")
        c = self.job(3, status="SKIPPED")
        r = self.verify({"action": "job", "job_ids": [a, b, c]},
                        {"jobs": [{"job_id": a, "result": "SUBMITTED"}, {"job_id": c, "result": "SKIPPED", "code": "SKIPPED_GEO_RESTRICTED"}]})
        self.assertEqual(r["discrepancies"], [])
        self.assertEqual(sorted(r["outreach_job_ids"]), sorted([a, b]))
        flags = {x["job_id"]: x["outreach_candidate"] for x in r["jobs"]}
        self.assertEqual(flags, {a: True, b: True, c: False})

    def test_still_applying_flagged(self):
        a = self.job(1)
        self.qualify(a)
        self.start(a)
        r = self.verify({"action": "job", "job_ids": [a]}, {"jobs": []})
        self.assertEqual([d["code"] for d in r["discrepancies"]], ["STILL_APPLYING"])

    def test_checkpoint_saved(self):
        a = self.job(1, status="QUALIFIED")
        b = self.job(2, status="QUALIFIED")
        self.verify({"action": "job", "job_ids": [a, b]}, {"jobs": [], "next_action": "continue with b"})
        cp = self.run_cli("checkpoint", "load", "--mode", "run")["checkpoint"]
        self.assertEqual((cp["phase"], cp["run_id"], cp["next_action"]), ("job_pipeline", "R1", "continue with b"))
        self.assertEqual(sorted(cp["pending"]), sorted([a, b]))

    def test_source_in_progress_is_released_and_checkpointed(self):
        u = self.next()
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--last-page", "3", "--run-id", "R1")
        r = self.verify(u, {"source_id": "globalboard", "source_status": "in_progress", "last_page": 3, "listings_handled": 5, "qualified": 1,
                            "consecutive_without_qualified": 2, "next_action": "page 4", "jobs": []})
        self.assertEqual((r["source"]["id"], r["source"]["status"], r["source"]["last_page"], r["source"]["parked"]), ("globalboard", "in_progress", 3, False))
        self.assertFalse(self.lock_live("source:globalboard"))
        cp = self.run_cli("checkpoint", "load", "--mode", "run")["checkpoint"]
        self.assertEqual((cp["source_id"], cp["page"], cp["next_action"]), ("globalboard", 3, "page 4"))

    def test_dry_source_parks_at_30_and_next_moves_on(self):
        self.keep_only("globalboard")
        u = self.next()
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--run-id", "R1")
        s = {"source_id": "globalboard", "listings_handled": 10, "qualified": 0, "consecutive_without_qualified": 10, "jobs": []}
        self.assertFalse(self.verify(u, s)["source"]["parked"])
        u = self.next()
        self.assertEqual(u["source"]["id"], "globalboard")
        self.assertFalse(self.verify(u, s)["source"]["parked"])
        u = self.next()
        r = self.verify(u, s)
        self.assertEqual((r["source"]["parked"], r["source"]["consecutive_without_qualified"], r["source"]["status"]), (True, 30, "in_progress"))
        lock = self.env.sql("SELECT owner, expires_at FROM locks WHERE key='source:globalboard'")[0]
        self.assertEqual(lock["owner"], "R1:pipeline")
        self.reopen("workafro")
        nxt = self.next()
        self.assertEqual(nxt["source"]["id"], "workafro")  # the parked one is not offered again
        self.assertEqual(self.env.sql("SELECT status FROM sources WHERE id='globalboard'")[0]["status"], "parked")  # cross-run park (parked_until in extra_json)

    def test_qualifying_resets_dry_counter(self):
        self.keep_only("globalboard")
        u = self.next()
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--run-id", "R1")
        dry = {"source_id": "globalboard", "listings_handled": 20, "qualified": 0, "consecutive_without_qualified": 20, "jobs": []}
        self.assertEqual(self.verify(u, dry)["source"]["consecutive_without_qualified"], 20)
        good = dict(dry, qualified=1, consecutive_without_qualified=3)
        self.assertEqual(self.verify(self.next(), good)["source"]["consecutive_without_qualified"], 3)  # the tail after the last QUALIFIED
        self.assertEqual(self.verify(self.next(), dict(good, consecutive_without_qualified=None))["source"]["consecutive_without_qualified"], 0)

    def test_excluded_platform_skips_do_not_consume_the_dry_budget(self):
        # regression: the audit found excluded-platform listings (e.g. Lemon.io, Proxify) were counted the
        # same as genuinely non-qualifying ones toward the 30-listing dry-source park threshold, wasting
        # dispatch slots that should have reached qualifying listings further down the page.
        self.keep_only("globalboard")
        u = self.next()
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--run-id", "R1")
        for i in range(6):
            self.run_cli("skip", "record", json={"url": "https://lemon.io/jobs/%d" % i, "code": "SKIPPED_EXCLUDED_PLATFORM",
                                                  "phase": "discovery", "source_id": "globalboard", "run_id": "R1"})
        s = {"source_id": "globalboard", "listings_handled": 10, "qualified": 0, "consecutive_without_qualified": 10, "jobs": []}
        r = self.verify(u, s)
        self.assertEqual(r["source"]["consecutive_without_qualified"], 4)  # only the 4 genuinely non-qualifying listings count
        self.assertFalse(r["source"]["parked"])
        # a second dispatch of 6 more genuine non-qualifying listings (no new platform skips) reaches the limit normally
        u = self.next()
        s2 = {"source_id": "globalboard", "listings_handled": 26, "qualified": 0, "consecutive_without_qualified": 26, "jobs": []}
        r = self.verify(u, s2)
        self.assertEqual((r["source"]["parked"], r["source"]["consecutive_without_qualified"]), (True, 30))

    def test_done_source_is_released(self):
        u = self.next()
        self.run_cli("source", "update", "--id", "globalboard", "--status", "done", "--last-page", "9", "--run-id", "R1")
        r = self.verify(u, {"source_id": "globalboard", "source_status": "done", "listings_handled": 3, "qualified": 0, "jobs": []})
        self.assertEqual(r["source"]["status"], "done")
        self.assertTrue(r["source"]["release"]["released"])
        self.assertFalse(self.lock_live("source:globalboard"))
        self.assertEqual(self.next()["source"]["id"], "workafro")

    def test_run_finish_releases_parked_sources(self):
        run = self.run_cli("preflight", "--mode", "run")["run_id"]
        u = self.run_cli("run", "next", "--mode", "run", "--run-id", run)
        self.run_cli("source", "update", "--id", u["source"]["id"], "--status", "in_progress", "--run-id", run)
        s = {"source_id": u["source"]["id"], "listings_handled": 30, "qualified": 0, "consecutive_without_qualified": 30, "jobs": []}
        self.assertTrue(self.verify(u, s, run)["source"]["parked"])
        self.run_cli("lock", "claim", "--key", "source:other", "--owner", "R-else:x")
        self.run_cli("lock", "claim", "--key", "job:keep", "--owner", run + ":job-pipeline")
        fin = self.run_cli("run", "finish", "--run-id", run, "--status", "partial")
        self.assertEqual((fin["run_id"], fin["status"], fin["updated"]), (run, "partial", True))
        self.assertEqual(fin["released_sources"], [u["source"]["id"]])
        self.assertFalse(self.lock_live("source:" + u["source"]["id"]))
        self.assertTrue(self.lock_live("source:other"))
        self.assertTrue(self.lock_live("job:keep"))



class AdversarialRegressionTests(NextBase):
    """Regressions for the adversarial review: a job is never submitted twice, wrong state is never written."""

    def applied(self, n):
        jid = self.job(n)
        self.qualify(jid)
        self.start(jid)
        self.fin(jid, "app", app=self.submitted(jid))
        return jid

    def snapshot(self, jid):
        o = self.opp(jid)["opportunity"]
        return (o["status"], o["application_status"], o["notes"], self.env.sql("SELECT count(*) c FROM skipped_items")[0]["c"],
                [tuple(r) for r in self.env.sql("SELECT key, owner FROM locks ORDER BY key")])

    # 1a
    def test_start_apply_refuses_non_qualified_jobs_without_writes(self):
        new = self.job(1)
        skipped = self.job(2)
        self.qualify(skipped, compensation={"min_amount": 100, "currency": "USD", "period": "month", "guaranteed": True})
        applied = self.applied(3)
        for jid, status in ((new, "NEW"), (skipped, "SKIPPED"), (applied, "APPLIED")):
            before = self.snapshot(jid)
            r = self.start(jid)
            self.assertEqual((r["proceed"], r["code"]), (False, "NOT_APPLYABLE"), jid)
            self.assertIn(status, r["reason"])
            self.assertEqual(self.snapshot(jid), before)

    def test_start_apply_refuses_reentry_by_same_owner(self):
        jid = self.job(4)
        self.qualify(jid)
        self.assertTrue(self.start(jid)["proceed"])
        r = self.start(jid)
        self.assertEqual((r["proceed"], r["code"]), (False, "NOT_APPLYABLE"))
        self.assertIn("APPLYING", r["reason"])
        self.assertTrue(self.lock_live("job:" + jid))  # the first claim is untouched
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "APPLYING")

    # 1b
    def test_stuck_applying_after_submit_is_unconfirmed_reported_and_resolvable(self):
        a, b = self.job(5), self.job(6)
        for jid in (a, b):
            self.qualify(jid)
            self.start(jid)
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z'")  # agent died after clicking submit
        u = self.next("R2")
        self.assertEqual(sorted(u["unconfirmed_stuck"]), sorted([a, b]))
        self.assertNotEqual(u["action"], "job")
        for jid in (a, b):
            self.assertEqual(self.opp(jid)["opportunity"]["status"], "UNCONFIRMED")
            self.assertEqual(self.start(jid)["code"], "NOT_APPLYABLE")
            self.assertEqual(self.qualify(jid)["decision"], "not_qualifiable")
        rep = self.run_cli("report", "--mode", "run", "--run-id", "R2")
        self.assertEqual(sorted(x["job_id"] for x in rep["unconfirmed"]), sorted([a, b]))
        self.assertIn("submission state unknown", rep["unconfirmed"][0]["reason"])
        # existing resolution path still works
        r = self.run_cli("app", "record", json={"job_id": a, "result": "SUBMITTED", "confirmation_evidence": "confirmation email 2026-12-06"})
        self.assertTrue(r["recorded"])
        self.assertEqual(self.opp(a)["opportunity"]["status"], "APPLIED")
        r = self.run_cli("app", "record", json={"job_id": b, "result": "FAILED", "verified_not_submitted": "portal shows no application"})
        self.assertTrue(r["recorded"])
        o = self.opp(b)["opportunity"]
        self.assertEqual((o["status"], o["application_status"]), ("QUALIFIED", "FAILED"))
        self.assertEqual(self.start(b)["code"], "NOT_APPLYABLE")  # a FAILED application is not auto-retried
        self.assertEqual(self.run_cli("report", "--mode", "run", "--run-id", "R2")["unconfirmed"], [])

    # 2
    def test_qualify_refuses_applied_parked_inflight_and_skipped_jobs(self):
        applied = self.applied(1)
        applying = self.job(2)
        self.qualify(applying)
        self.start(applying)
        unconf = self.job(3)
        self.run_cli("app", "record", json={"job_id": unconf, "result": "UNCONFIRMED", "reason": "no confirmation"})
        parked = self.job(4)
        self.qualify(parked)
        self.start(parked)
        ev = {"unknown_fields": [{"label": "Notice period", "category": "availability", "question_key": "availability_notice"}]}
        self.fin(parked, "park", park={"form": {"fields": [{"label": "Notice period", "required": True, "kind": "text"}]}, "evaluation": ev})
        skipped = self.job(5)
        self.qualify(skipped, compensation={"min_amount": 100, "currency": "USD", "period": "month", "guaranteed": True})
        closed = self.job(6, status="CLOSED")
        waiting = self.run_cli("input", "list")["total_jobs_waiting"]
        for jid, status in ((applied, "APPLIED"), (applying, "APPLYING"), (unconf, "UNCONFIRMED"), (parked, "NEEDS_INPUT"),
                            (skipped, "SKIPPED"), (closed, "CLOSED")):
            before = self.snapshot(jid)
            r = self.qualify(jid, notes="overwrite attempt")
            self.assertEqual((r["decision"], r["code"]), ("not_qualifiable", "NOT_QUALIFIABLE"), jid)
            self.assertEqual(r["status"], status)
            self.assertEqual(self.snapshot(jid), before)
        self.assertEqual(self.run_cli("input", "list")["total_jobs_waiting"], waiting)

    def test_requalify_of_qualified_job_is_allowed(self):
        jid = self.job(7)
        self.qualify(jid)
        r = self.qualify(jid, notes="second look")
        self.assertEqual((r["decision"], r["status"]), ("proceed", "QUALIFIED"))
        self.assertEqual(self.opp(jid)["opportunity"]["notes"], "second look")

    # 3
    def test_no_progress_source_is_parked_after_two_dispatches(self):
        self.keep_only("globalboard")
        u = self.next()
        sid = u["source"]["id"]
        empty = {"source_id": sid, "listings_handled": 0, "qualified": 0, "jobs": [], "notes": "browser error"}
        self.run_cli("source", "update", "--id", sid, "--status", "in_progress", "--run-id", "R1")
        r1 = self.verify(u, empty)
        self.assertEqual((r1["source"]["parked"], r1["source"]["no_progress"]), (False, 1))
        u2 = self.next()
        self.assertEqual(u2["source"]["id"], sid)
        r2 = self.verify(u2, empty)
        self.assertEqual((r2["source"]["parked"], r2["source"]["park_reason"]), (True, "no_progress"))
        for other in ("workafro", "ng-board", "acme-careers"):
            self.reopen(other)
        seen = [self.next()["source"]["id"] for _ in range(3)]
        self.assertNotIn(sid, seen)

    def test_page_progress_resets_no_progress(self):
        self.keep_only("globalboard")
        u = self.next()
        sid = u["source"]["id"]
        self.run_cli("source", "update", "--id", sid, "--status", "in_progress", "--run-id", "R1")
        empty = {"source_id": sid, "listings_handled": 0, "qualified": 0, "jobs": []}
        self.assertEqual(self.verify(u, empty)["source"]["no_progress"], 1)
        u = self.next()
        self.run_cli("source", "update", "--id", sid, "--status", "in_progress", "--last-page", "2", "--run-id", "R1")
        r = self.verify(u, empty)
        self.assertEqual((r["source"]["no_progress"], r["source"]["parked"]), (0, False))

    def test_run_next_terminates_without_verify(self):
        from jobsearch_lib import jobflow
        served = {}
        for i in range(400):
            u = self.next()
            if u["action"] == "done":
                break
            if u["action"] == "source":
                sid = u["source"]["id"]
                served[sid] = served.get(sid, 0) + 1
                self.run_cli("source", "update", "--id", sid, "--status", "in_progress", "--run-id", "R1")  # never verified, never progresses
        self.assertEqual(u["action"], "done")
        self.assertTrue(served)
        self.assertLessEqual(max(served.values()), jobflow.MAX_SOURCE_DISPATCHES)

    # 4
    def test_country_unit_leaves_board_and_lock_alone(self):
        self.close_all_sources()
        self.run_cli("source", "update", "--id", "workafro", "--status", "done", "--last-page", "7")
        u = self.next()
        self.assertEqual((u["action"], u["source"]["id"]), ("country", "workafro"))
        self.run_cli("source", "update", "--id", "workafro", "--status", "in_progress", "--last-page", "2", "--run-id", "R1")
        r = self.verify(u, {"source_id": "workafro", "listings_handled": 15, "qualified": 0, "jobs": []})
        self.assertEqual((r["source"]["status"], r["source"]["last_page"]), ("done", 7))
        self.assertIn("COUNTRY_UNIT_CHANGED_SOURCE", [d["code"] for d in r["discrepancies"]])
        row = self.env.sql("SELECT status, last_page FROM sources WHERE id='workafro'")[0]
        self.assertEqual((row["status"], row["last_page"]), ("done", 7))
        self.assertFalse(self.lock_live("source:workafro"))
        self.assertFalse(self.env.sql("SELECT 1 FROM run_source_stats WHERE source_id='workafro'"))
        self.assertNotEqual(self.next()["action"], "source")

    def test_country_unit_never_takes_another_runs_board_lock(self):
        self.close_sources("workafro", "ng-board", "acme-careers", "ats-one")
        self.run_cli("lock", "claim", "--key", "source:globalboard", "--owner", "Rother:x")
        u = self.next()
        self.assertEqual(u["action"], "country")
        self.verify(u, {"listings_handled": 3, "qualified": 0, "jobs": []})
        self.assertEqual(self.env.sql("SELECT owner FROM locks WHERE key='source:globalboard'")[0]["owner"], "Rother:x")

    # 5
    def test_verify_flags_applying_job_missing_from_summary(self):
        u = self.next()
        a = self.job(8)
        self.qualify(a)
        self.start(a)  # owner R1:job-pipeline
        b = self.job(9)
        self.qualify(b)
        self.start(b, owner="R1:other-agent")
        self.env.sql("DELETE FROM locks WHERE key=?", ("job:" + b,))  # lock gone; set APPLYING in this run
        c = self.job(10)
        self.qualify(c, run_id="R0")
        self.start(c, run_id="R0", owner="R0:job-pipeline")  # another run's job: not this unit's business
        r = self.verify(u, {"source_id": u["source"]["id"], "listings_handled": 1, "qualified": 1, "jobs": []})
        flagged = {d["job_id"] for d in r["discrepancies"] if d["code"] == "STILL_APPLYING"}
        self.assertEqual(flagged, {a, b})

    # 6
    def test_signal_new_jobs_are_not_pipeline_backlog(self):
        self.job(11, origin="signal", status="NEW")
        board = self.job(12, status="NEW")
        u = self.next()
        self.assertEqual((u["action"], u["job_ids"]), ("triage", [board]))
        self.assertEqual(self.next()["action"], "source")

    # 7
    def test_job_board_verify_returns_no_outreach_ids(self):
        b = self.job(13, status="QUALIFIED")
        r = self.run_cli("run", "verify", "--mode", "job-board", "--run-id", "R1", json={"unit": {"action": "job", "job_ids": [b]}, "summary": {"jobs": []}})
        self.assertEqual(r["outreach_job_ids"], [])
        r = self.verify({"action": "job", "job_ids": [b]}, {"jobs": []})
        self.assertEqual(r["outreach_job_ids"], [b])

    # 8
    def test_parked_source_not_served_after_its_lock_expires(self):
        u = self.next()
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--run-id", "R1")
        s = {"source_id": "globalboard", "listings_handled": 30, "qualified": 0, "consecutive_without_qualified": 30, "jobs": []}
        self.assertTrue(self.verify(u, s)["source"]["parked"])
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z' WHERE key='source:globalboard'")
        for _ in range(8):
            n = self.next()
            if n["action"] == "done":
                break
            self.assertNotEqual((n.get("source") or {}).get("id") if n["action"] == "source" else None, "globalboard")
            if n["action"] == "source":
                self.close_sources(n["source"]["id"])
                self.run_cli("source", "release", "--id", n["source"]["id"], "--owner", "R1:pipeline")
        self.assertNotEqual(self.next("R2")["action"], "source")  # parked across runs until parked_until
        self.env.sql("UPDATE sources SET extra_json='{\"parked_until\": \"2000-01-01T00:00:00Z\"}' WHERE id='globalboard'")
        self.assertEqual(self.next("R3")["source"]["id"], "globalboard")  # window passed: another run may take it again

    # 10
    def test_job_commands_require_mode(self):
        jid = self.job(14)
        self.run_cli("job", "qualify", json={"job_id": jid, "run_id": "R1"}, expect=2)
        self.run_cli("job", "start-apply", json={"job_id": jid, "run_id": "R1", "owner": OWNER}, expect=2)
        self.run_cli("job", "finish", json={"job_id": jid, "run_id": "R1", "owner": OWNER, "outcome": "skip",
                                            "skip": {"code": "SKIPPED_SITE_INACCESSIBLE"}}, expect=2)
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "NEW")

class SchemaV5Tests(BaseCase):
    def test_fresh_is_v5_with_new_tables(self):
        self.assertEqual(self.env.sql("SELECT value FROM meta WHERE key='schema_version'")[0]["value"], "6")
        tables = {r["name"] for r in self.env.sql("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"dispatches", "run_source_stats"} <= tables)
        self.assertIn("home_eligibility", {r["name"] for r in self.env.sql("PRAGMA table_info(opportunities)")})

    def test_v4_to_v5_copies_eligibility_and_keeps_old_column(self):
        env = Env()
        self.addCleanup(env.cleanup)
        os.makedirs(os.path.dirname(env.db_path))
        with open(os.path.join(HERE, "legacy_v1_schema.sql")) as fh:
            ddl = fh.read()
        conn = sqlite3.connect(env.db_path)
        conn.executescript(ddl)
        conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO opportunities(job_id,employer,employer_norm,title,title_norm,nigeria_eligibility,created_at,updated_at) "
                     "VALUES('J-old','Acme','acme','Dev','dev','Yes',?,?)", (T0, T0))
        conn.execute("INSERT INTO opportunities(job_id,employer,employer_norm,title,title_norm,created_at,updated_at) "
                     "VALUES('J-none','Acme2','acme2','Dev2','dev2',?,?)", (T0, T0))
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version','4')")
        conn.commit()
        conn.close()
        self.assertTrue(env.run("init")["ok"])
        self.assertEqual(env.sql("SELECT value FROM meta WHERE key='schema_version'")[0]["value"], "6")
        row = env.sql("SELECT home_eligibility, nigeria_eligibility FROM opportunities WHERE job_id='J-old'")[0]
        self.assertEqual((row["home_eligibility"], row["nigeria_eligibility"]), ("Yes", "Yes"))
        self.assertIsNone(env.sql("SELECT home_eligibility FROM opportunities WHERE job_id='J-none'")[0]["home_eligibility"])
        o = env.run("opp", "get", "--job-id", "J-old")["opportunity"]
        self.assertEqual((o["home_eligibility"], o["nigeria_eligibility"]), ("Yes", "Yes"))
        env.run("opp", "set", "--job-id", "J-old", "--home-eligibility", "No")
        self.assertEqual(env.sql("SELECT home_eligibility FROM opportunities WHERE job_id='J-old'")[0]["home_eligibility"], "No")
        self.assertEqual(env.sql("SELECT count(*) c FROM opportunities")[0]["c"], 2)  # no data dropped


class NeutralNamingTests(BaseCase):
    def test_home_eligibility_flag_and_hidden_alias(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "B", "job_url": "https://a.example/jobs/1"})["job_id"]
        self.run_cli("opp", "set", "--job-id", jid, "--home-eligibility", "Yes")
        o = self.run_cli("opp", "get", "--job-id", jid)["opportunity"]
        self.assertEqual((o["home_eligibility"], o["nigeria_eligibility"]), ("Yes", "Yes"))
        self.run_cli("opp", "set", "--job-id", jid, "--nigeria-eligibility", "No")
        self.assertEqual(self.run_cli("opp", "get", "--job-id", jid)["opportunity"]["home_eligibility"], "No")
        self.run_cli("opp", "set", "--job-id", jid, json={"nigeria_eligibility": "Unverified"})
        self.assertEqual(self.run_cli("opp", "list")["opportunities"][0]["home_eligibility"], "Unverified")
        self.assertEqual(self.env.sql("SELECT nigeria_eligibility FROM opportunities")[0]["nigeria_eligibility"], None)

    def test_upsert_accepts_either_name(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "B", "job_url": "https://a.example/jobs/2", "nigeria_eligibility": "Yes"})["job_id"]
        self.assertEqual(self.run_cli("opp", "get", "--job-id", jid)["opportunity"]["home_eligibility"], "Yes")

    def test_date_local_alongside_date_lagos(self):
        q = self.run_cli("email", "quota")
        self.assertEqual(q["date_local"], q["date_lagos"])
        self.assertRegex(q["date_local"], r"^\d{4}-\d\d-\d\d$")


class ApplyChainDuplicateTests(FlowBase):
    def test_start_apply_blocks_when_chain_url_belongs_to_submitted_job(self):
        pub = "https://jobs.smartrecruiters.com/oneclick-ui/company/Seeka/publication/2b09a09b-6092-4d4f-bf4d-07285e0f704d"
        a = self.job(1)
        self.qualify(a)
        self.assertTrue(self.start(a, urls=[pub])["proceed"])
        self.assertTrue(self.fin(a, "app", app=dict(self.submitted(a), application_url=pub + "/success?dcr_ci=Seeka"))["recorded"])
        b = self.job(2)
        self.qualify(b)
        r = self.start(b, urls=["https://elsewhere.example/redirect", pub + "/success"])
        self.assertEqual((r["proceed"], r["code"]), (False, "SKIPPED_DUPLICATE_APPLICATION"))
        self.assertFalse(self.lock_live("job:" + b))
        self.assertEqual(self.opp(b)["opportunity"]["status"], "SKIPPED")

    def test_start_apply_persists_chain_keys(self):
        a = self.job(3)
        self.qualify(a)
        self.assertTrue(self.start(a, urls=["https://jobs.ashbyhq.com/acme/5f1a2b3c-1111-4222-8333-444455556666/application"])["proceed"])
        self.assertIn("ats:ashby:5f1a2b3c-1111-4222-8333-444455556666", self.opp(a)["keys"])
