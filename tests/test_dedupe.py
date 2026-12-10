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


class GenericUrlDedupeTests(BaseCase):
    GENERIC = "https://remoteok.com/remote-dev-jobs"

    def keys(self, jid):
        return [r["key"] for r in self.env.sql("SELECT key FROM opp_keys WHERE job_id=?", (jid,))]

    def test_generic_job_url_never_merges_different_vacancies(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Sanctuary Computer", "title": "Head of Technology", "job_url": self.GENERIC, "source_id": "remoteok"})
        b = self.run_cli("opp", "upsert", json={"employer": "Wrapbook", "title": "Senior Software Engineer II, Applied AI", "job_url": self.GENERIC, "source_id": "remoteok"})
        self.assertNotEqual(a["job_id"], b["job_id"])
        self.assertTrue(b["created"])
        self.assertFalse(any(k.startswith("url:") for k in self.keys(a["job_id"]) + self.keys(b["job_id"])))
        self.assertFalse(any("wrapbook" in k for k in self.keys(a["job_id"])))
        self.assertTrue(any(k.startswith("et:wrapbook") for k in self.keys(b["job_id"])))
        self.assertEqual(self.run_cli("opp", "get", "--job-id", b["job_id"])["opportunity"]["job_url"], self.GENERIC)

    def test_legacy_generic_url_key_does_not_capture_other_vacancy(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Sanctuary Computer", "title": "Head of Technology", "job_url": "https://remoteok.com/remote-jobs/1"})
        self.env.sql("INSERT INTO opp_keys(key,job_id) VALUES(?,?)", ("url:" + self.GENERIC, a["job_id"]))
        b = self.run_cli("opp", "upsert", json={"employer": "Wrapbook", "title": "Senior Software Engineer", "job_url": self.GENERIC})
        self.assertNotEqual(a["job_id"], b["job_id"])
        self.assertTrue(b["created"])

    def test_true_duplicates_still_merge(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Backend Engineer", "job_url": "https://remoteok.com/remote-jobs/remote-backend-acme-123456"})
        same_url = self.run_cli("opp", "upsert", json={"employer": "Other", "title": "Else", "job_url": "https://remoteok.com/remote-jobs/remote-backend-acme-123456?utm_source=x"})
        self.assertEqual(same_url["job_id"], a["job_id"])
        c = self.run_cli("opp", "upsert", json={"employer": "Globex", "title": "Platform Engineer", "job_url": self.GENERIC})
        d = self.run_cli("opp", "upsert", json={"employer": "Globex", "title": "Platform Engineer", "job_url": "https://remoteok.com/remote-python-jobs"})
        self.assertEqual(c["job_id"], d["job_id"])
        e = self.run_cli("opp", "upsert", json={"employer": "Globex", "title": "Platform Engineer", "job_url": "https://globex.example/jobs/98765"})
        self.assertEqual(c["job_id"], e["job_id"])

    def test_reupsert_of_wrongly_merged_vacancy_gets_own_row(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Sanctuary Computer", "title": "Head of Technology", "job_url": self.GENERIC})
        self.env.sql("INSERT INTO opp_keys(key,job_id) VALUES(?,?)", ("url:" + self.GENERIC, a["job_id"]))
        b = self.run_cli("opp", "upsert", json={"employer": "Wrapbook", "title": "Senior Software Engineer II", "job_url": self.GENERIC})
        self.assertTrue(b["created"])


class LegacyForeignKeyTests(BaseCase):
    GENERIC = "https://remoteok.com/remote-dev-jobs"

    def test_stray_foreign_et_key_does_not_capture_other_employer(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Sanctuary Computer", "title": "Head of Technology", "job_url": self.GENERIC})
        for k in ("et:wrapbook|senior software engineer ii applied ai", "url:" + self.GENERIC, "req:wrapbook|r9"):
            self.env.sql("INSERT OR IGNORE INTO opp_keys(key,job_id) VALUES(?,?)", (k, a["job_id"]))
        w = {"employer": "Wrapbook", "title": "Senior Software Engineer II, Applied AI", "job_url": self.GENERIC, "ats_req_id": "R9"}
        b = self.run_cli("opp", "upsert", json=w)
        self.assertTrue(b["created"])
        self.assertNotEqual(a["job_id"], b["job_id"])
        again = self.run_cli("opp", "upsert", json=w)
        self.assertEqual(again["job_id"], b["job_id"])
        s = self.run_cli("opp", "upsert", json={"employer": "Sanctuary Computer", "title": "Head of Technology (Remote)", "job_url": self.GENERIC})
        self.assertEqual(s["job_id"], a["job_id"])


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
        d = {"job_id": "J-%d" % n, "employer": "Employer %d" % n, "email": "p%d@emp%d.example" % (n, n), "subject": "Hello", "body": self.env.body("Employer %d" % n),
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
        r = self.send(2, email="P1@emp1.example", employer="Different Co", body=self.env.body("Different Co"), gmail_message_ref="g-x")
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

class ReviewDedupeFixTests(BaseCase):
    def test_generic_application_url_does_not_merge_distinct_vacancies(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Data Engineer", "job_url": "https://www.linkedin.com/jobs/view/1111111111",
                                                 "application_url": "https://acme.com/careers"})
        b = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Product Designer", "job_url": "https://www.linkedin.com/jobs/view/2222222222",
                                                 "application_url": "https://acme.com/careers/"})
        self.assertNotEqual(a["job_id"], b["job_id"])
        self.assertTrue(b["created"])

    def test_specific_application_url_still_merges(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Data Engineer", "job_url": "https://www.linkedin.com/jobs/view/1111111111",
                                                 "application_url": "https://boards.greenhouse.io/acme/jobs/777001"})
        b = self.run_cli("opp", "upsert", json={"employer": "Other Name", "title": "Something else", "job_url": "https://indeed.example/v?id=9",
                                                 "application_url": "https://boards.greenhouse.io/acme/jobs/777001"})
        self.assertEqual(a["job_id"], b["job_id"])
        c = self.run_cli("opp", "upsert", json={"job_url": "https://x.example/p", "application_url": "https://x.example/p"})
        d = self.run_cli("opp", "upsert", json={"application_url": "https://x.example/p"})
        self.assertEqual(c["job_id"], d["job_id"])

    def test_same_job_from_linkedin_and_greenhouse_merges_on_employer_title(self):
        # cross-namespace (li: vs gh:) employer+title merge needs the same country on both records
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Senior Backend Engineer", "job_url": "https://www.linkedin.com/jobs/view/3912345678",
                                                 "country": "DE"})
        b = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Senior Backend Engineer", "job_url": "https://boards.greenhouse.io/acme/jobs/5550001",
                                                 "country": "Germany"})
        self.assertEqual(a["job_id"], b["job_id"])
        self.assertIn("et:acme|senior backend engineer", b["duplicate_keys"][0] if b["duplicate_keys"] else "")

    def test_same_namespace_different_ids_still_refuse_employer_title_merge(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Senior Backend Engineer", "job_url": "https://boards.greenhouse.io/acme/jobs/5550001"})
        b = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Senior Backend Engineer", "job_url": "https://boards.greenhouse.io/acme/jobs/5550002"})
        self.assertNotEqual(a["job_id"], b["job_id"])

    def test_confirmation_only_outreach_is_idempotent(self):
        d = {"job_id": "J-1", "employer": "Emp", "email": "p@emp.example", "subject": "s", "body": self.env.body("Emp"), "gmail_confirmation": "Sent banner",
             "sent_at": T0, "status": "SENT"}
        first = self.run_cli("outreach", "record", json=d)
        again = self.run_cli("outreach", "record", json=d)
        self.assertTrue(first["recorded"] and not first.get("idempotent"))
        self.assertTrue(again["recorded"] and again["idempotent"], again)
        self.assertEqual(again["outreach_id"], first["outreach_id"])
        self.assertEqual(len(self.env.sql("SELECT * FROM outreach")), 1)
        self.assertEqual(len(self.env.sql("SELECT * FROM followups")), 1)
        self.assertEqual(self.run_cli("email", "quota", "--now", T0)["sent_today"], 1)
        other = self.run_cli("outreach", "record", json=dict(d, sent_at="2026-03-10T11:00:00Z"))  # a different send time is a different send
        self.assertFalse(other.get("idempotent"))



class ApplyUrlNamespaceTests(BaseCase):
    """Review round 3, items 1/6/7: application URLs live in their own ``apply:`` key namespace."""
    SLUG = "https://eps.com/careers/senior-frontend-engineer"

    def up(self, **kw):
        return self.run_cli("opp", "upsert", json=kw)

    def test_job_url_equal_to_an_existing_application_url_merges_and_blocks_second_application(self):
        a = self.up(employer="Eps", title="Senior Frontend Engineer", job_url="https://www.linkedin.com/jobs/view/5550001", application_url=self.SLUG)
        self.assertTrue(self.run_cli("app", "record", json={"job_id": a["job_id"], "result": "SUBMITTED", "confirmation_evidence": "x"})["recorded"])
        d = self.run_cli("dedupe", "application", json={"job_url": self.SLUG})
        self.assertTrue(d["duplicate"], d)
        self.assertEqual(d["matches"][0]["reason"], "same_application_url")
        b = self.up(employer="Eps Ltd", title="Sr Front End Developer", job_url=self.SLUG)
        self.assertEqual(a["job_id"], b["job_id"])
        self.assertIn("apply:" + self.SLUG, b["duplicate_keys"])  # B's job URL hit A's stored application URL
        r = self.run_cli("app", "record", json={"job_id": b["job_id"], "result": "SUBMITTED", "confirmation_evidence": "x"})
        self.assertEqual(r["code"], "SKIPPED_DUPLICATE_APPLICATION", r)

    def test_application_url_equal_to_an_existing_job_url_merges(self):
        a = self.up(employer="Eps", title="Frontend", job_url=self.SLUG)
        b = self.up(employer="Eps", title="Other title", job_url="https://www.linkedin.com/jobs/view/5550002", application_url=self.SLUG)
        self.assertEqual(a["job_id"], b["job_id"])
        self.assertIn("url:" + self.SLUG, b["duplicate_keys"])  # B's application URL hit A's stored job URL

    def test_shared_application_url_is_recorded_for_every_vacancy_using_it(self):
        careers = "https://acme.com/careers"
        a = self.up(employer="Acme", title="Data Engineer", job_url="https://www.linkedin.com/jobs/view/1111111111", application_url=careers)
        c = self.up(employer="Acme", title="Designer", job_url="https://www.linkedin.com/jobs/view/2222222222", application_url=careers)
        self.assertNotEqual(a["job_id"], c["job_id"])
        keys = {r["key"] for r in self.env.sql("SELECT key FROM opp_keys WHERE key LIKE 'apply:%'")}
        self.assertEqual(keys, {"apply:%s %s" % (careers, a["job_id"]), "apply:%s %s" % (careers, c["job_id"])})
        self.run_cli("app", "record", json={"job_id": c["job_id"], "result": "SUBMITTED", "confirmation_evidence": "x"})
        d = self.run_cli("dedupe", "application", json={"job_url": careers})
        self.assertIn(c["job_id"], [m["job_id"] for m in d["matches"]])

    def test_generic_application_urls_never_merge(self):
        for i, au in enumerate(("https://acme.com/careers/2024", "https://beta.com/careers?job=all", "https://gam.io/apply/v2",
                                "https://del.wd1.myworkdayjobs.com/External")):
            a = self.up(employer="E%d" % i, title="QA", job_url="https://www.linkedin.com/jobs/view/%d000001" % (i + 1), application_url=au)
            b = self.up(employer="E%d" % i, title="SRE", job_url="https://www.linkedin.com/jobs/view/%d000002" % (i + 1), application_url=au)
            self.assertNotEqual(a["job_id"], b["job_id"], au)
            self.assertTrue(b["created"], au)

    def test_vacancy_specific_application_urls_merge(self):
        for i, au in enumerate(("https://acme.com/careers/senior-fe-123456", "https://acme.com/apply?jobId=R12345",
                                "https://acme.com/jobs/3f2a9c1e-1b2c-4d5e-8f90-1234567890ab", "https://acme.com/jobs/a1b2c3d4e5")):
            a = self.up(employer="F%d" % i, title="QA", job_url="https://indeed.example/a%d" % i, application_url=au)
            b = self.up(employer="Other %d" % i, title="Different", job_url="https://remote.example/b%d" % i, application_url=au)
            self.assertEqual(a["job_id"], b["job_id"], au)

    def test_vacancy_specific_url_rules(self):
        from jobsearch_lib.ops import vacancy_specific_url as v
        for u in ("https://acme.com/careers", "https://acme.com/careers/2024", "https://gam.io/apply/v2", "https://beta.com/careers?job=all",
                  "https://del.wd1.myworkdayjobs.com/External", "https://acme.com/careers/senior-frontend-engineer", "https://acme.com/jobs/decade"):
            self.assertFalse(v(u), u)
        for u in ("https://boards.greenhouse.io/acme/jobs/777001", "https://acme.com/careers/fe-12345", "https://acme.com/j?id=R-77",
                  "https://acme.com/jobs/3f2a9c1e-1b2c-4d5e-8f90-1234567890ab", "https://acme.com/jobs/deadbeef1"):
            self.assertTrue(v(u), u)

    def test_upgrade_replaces_legacy_url_key_of_shared_application_page(self):
        careers = "https://acme.com/careers/2024"
        a = self.up(employer="Acme", title="QA", job_url="https://www.linkedin.com/jobs/view/7000001", application_url=careers)
        # simulate a DB written by schema v2: application URL stored as url:, no apply: keys
        self.env.sql("DELETE FROM opp_keys WHERE key LIKE 'apply:%'")
        self.env.sql("INSERT INTO opp_keys(key,job_id) VALUES(?,?)", ("url:" + careers, a["job_id"]))
        self.env.sql("UPDATE meta SET value='2' WHERE key='schema_version'")
        keys = set(self.run_cli("opp", "get", "--job-id", a["job_id"])["keys"])
        self.assertIn("apply:%s %s" % (careers, a["job_id"]), keys)
        self.assertNotIn("url:" + careers, keys)
        b = self.up(employer="Acme", title="SRE", job_url="https://www.linkedin.com/jobs/view/7000002", application_url=careers)
        self.assertTrue(b["created"])
        self.assertEqual(self.up(employer="Acme", title="Whatever", job_url=careers)["job_id"], a["job_id"])

    def test_cross_namespace_employer_title_needs_same_country_to_merge(self):
        a = self.up(employer="Acme", title="Software Engineer", job_url="https://www.linkedin.com/jobs/view/3912345678", location="Berlin")
        b = self.up(employer="Acme", title="Software Engineer", job_url="https://boards.greenhouse.io/acme/jobs/4455667", location="Lagos")
        c = self.up(employer="Acme", title="Software Engineer", job_url="https://boards.greenhouse.io/acme/jobs/1122334")
        self.assertEqual(len({a["job_id"], b["job_id"], c["job_id"]}), 3)
        d = self.up(employer="Acme", title="Software Engineer", job_url="https://jobs.lever.co/acme/3f2a9c1e-1b2c-4d5e-8f90-1234567890ab", location="berlin")
        self.assertEqual(d["job_id"], a["job_id"])  # same normalised location, no country on either side

    def test_cross_namespace_dedupe_flags_unless_country_differs(self):
        a = self.up(employer="Acme", title="Platform Engineer", job_url="https://boards.greenhouse.io/acme/jobs/8800001", country="DE")
        self.run_cli("app", "record", json={"job_id": a["job_id"], "result": "SUBMITTED", "confirmation_evidence": "x"})
        probe = {"job_url": "https://www.linkedin.com/jobs/view/8800002", "employer": "Acme", "title": "Platform Engineer"}
        self.assertTrue(self.run_cli("dedupe", "application", json=probe)["duplicate"])
        self.assertFalse(self.run_cli("dedupe", "application", json=dict(probe, country="NG"))["duplicate"])


class JobCheckTests(BaseCase):
    def check(self, urls, **kw):
        return self.run_cli("job", "check", json=dict(kw, urls=urls))

    def skip(self, url, run="R1", code="SKIPPED_GEO_RESTRICTED", phase="discovery", **kw):
        return self.run_cli("skip", "record", json=dict({"url": url, "code": code, "reason": "r", "phase": phase, "run_id": run}, **kw))

    def counts(self):
        return [len(self.env.sql("SELECT 1 FROM %s" % t)) for t in ("opportunities", "opp_keys", "skipped_items", "events", "locks")]

    def test_failed_or_skipped_application_row_still_proceeds(self):
        for res in ("FAILED", "SKIPPED"):
            jid = self.run_cli("opp", "upsert", json=opp(status="QUALIFIED", title="Role " + res, job_url="https://careers.acme.com/jobs/" + res))["job_id"]
            self.env.sql("INSERT INTO applications(job_id,result,created_at) VALUES('%s','%s','2026-01-01T00:00:00Z')" % (jid, res))
            r = self.check(["https://careers.acme.com/jobs/" + res])
            self.assertEqual((r["known"], r["status"], r["action"]), (True, "QUALIFIED", "proceed"), r)
            self.assertIn("retry", r["reason"])

    def test_unknown_url_proceeds_and_writes_nothing(self):
        before = self.counts()
        r = self.check("https://nowhere.example/jobs/90210")
        self.assertEqual((r["known"], r["action"], r["job_id"], r["last_skip"]), (False, "proceed", None, None))
        self.assertEqual(self.check([], employer="A", title="B")["action"], "proceed")
        self.assertEqual(self.counts(), before)

    def test_stored_skipped_job_by_url_and_by_employer_title(self):
        jid = self.run_cli("opp", "upsert", json=opp(status="SKIPPED"))["job_id"]
        self.skip("https://careers.acme.com/jobs/42", job_id=jid, employer="Acme Inc.", title="Senior Frontend Engineer", phase="qualification")
        before = self.counts()
        r = self.check(["https://www.careers.acme.com/jobs/42/?utm_source=x&gclid=1"])
        self.assertEqual((r["known"], r["action"], r["job_id"], r["status"]), (True, "skip", jid, "SKIPPED"))
        self.assertEqual(r["last_skip"]["code"], "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(r["last_skip"]["phase"], "qualification")
        self.assertFalse(r["last_skip"]["transient"])
        self.assertTrue(r["matched_on"])
        r = self.check(["https://board.example/card/777"], employer="acme", title="Senior Frontend Engineer")
        self.assertEqual((r["action"], r["job_id"]), ("skip", jid))
        self.assertIn("et:", r["matched_on"][0])
        self.assertEqual(self.counts(), before)

    def test_new_job_proceeds_with_job_id(self):
        jid = self.run_cli("opp", "upsert", json=opp(status="NEW"))["job_id"]
        r = self.check(["https://careers.acme.com/jobs/42"])
        self.assertEqual((r["known"], r["action"], r["job_id"], r["status"]), (True, "proceed", jid, "NEW"))
        self.run_cli("opp", "set", "--job-id", jid, "--status", "QUALIFIED")
        self.assertEqual(self.check(["https://careers.acme.com/jobs/42"])["action"], "proceed")

    def test_application_record_forces_skip(self):
        jid = self.run_cli("opp", "upsert", json=opp(status="QUALIFIED"))["job_id"]
        self.env.sql("INSERT INTO applications(job_id,result,created_at) VALUES(?,?,?)", (jid, "FAILED", T0))
        self.assertEqual(self.check(["https://careers.acme.com/jobs/42"])["action"], "proceed")
        self.env.sql("INSERT INTO applications(job_id,result,created_at) VALUES(?,?,?)", (jid, "UNCONFIRMED", T0))
        self.assertEqual(self.check(["https://careers.acme.com/jobs/42"])["action"], "skip")

    def test_transient_skip_proceeds(self):
        url = "https://t.example/jobs/55555"
        self.skip(url, code="SKIPPED_BROWSER_UNAVAILABLE", phase="application")
        r = self.check(url)
        self.assertEqual((r["known"], r["action"]), (True, "proceed"))
        self.assertTrue(r["last_skip"]["transient"])

    def test_discovery_skip_on_vacancy_url_is_skip_next_run(self):
        url = "https://remotefrontendjobs.example/jobs/frontend-dev-83211"
        self.skip(url, run="R1")
        r = self.check([url + "?utm_source=feed"])
        self.assertEqual((r["known"], r["action"]), (True, "skip"))
        self.assertEqual(r["last_skip"]["run_id"], "R1")

    def test_listing_page_skip_creates_no_stub_and_is_unknown(self):
        for u in ("https://builtin.com/jobs", "https://www.dice.com/", "remoteyeah.com/remote-full-stack-engineer-jobs"):
            out = self.skip(u)
            self.assertTrue(out["recorded"])
            self.assertIsNone(out["job_id"])
        self.assertEqual(self.counts()[0], 0)
        self.assertEqual(len(self.env.sql("SELECT 1 FROM skipped_items WHERE job_id IS NULL")), 3)
        r = self.check("https://builtin.com/jobs")
        self.assertEqual((r["known"], r["action"]), (False, "proceed"))
        self.run_cli("job", "check", json={"urls": []}, expect=2)

    def test_listing_url_with_employer_title_still_creates_stub_job(self):
        out = self.skip("https://builtin.com/jobs", employer="Acme", title="Dev")
        self.assertTrue(out["job_id"])


if __name__ == "__main__":
    unittest.main()


class ApplyChainKeyTests(BaseCase):
    PUB = "2b09a09b-6092-4d4f-bf4d-07285e0f704d"
    ONECLICK = "https://jobs.smartrecruiters.com/oneclick-ui/company/SeekaTechnology/publication/"

    def test_seeka_pair_dedups_on_upsert(self):
        a = self.run_cli("opp", "upsert", json={
            "employer": "Seeka Technology", "title": "Angular Frontend Developer - WFH/Remote Work",
            "job_url": "https://jobs.smartrecruiters.com/SeekaTechnology/744000160531111-angular-frontend-developer-wfh-remote-work-4-years-exp-needed-at-least-?ref=abc"})
        b = self.run_cli("opp", "upsert", json={
            "employer": "Seeka Technology", "title": "Angular Frontend Developer - WFH/Remote Work (4 Years Exp Needed At least)",
            "job_url": "https://jobs.smartrecruiters.com/SeekaTechnology/744000160531111"})
        self.assertEqual(a["job_id"], b["job_id"])
        self.assertFalse(b["created"])

    def test_title_parenthetical_alone_merges_with_employer(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Seeka", "title": "Angular Dev", "job_url": "https://a.example/1"})
        b = self.run_cli("opp", "upsert", json={"employer": "Seeka", "title": "Angular Dev (4 Years Exp Needed At least)", "job_url": "https://b.example/2"})
        self.assertEqual(a["job_id"], b["job_id"])

    def test_keys_backfill_reruns_when_keys_version_differs(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Seeka", "title": "Dev", "job_url": "https://jobs.smartrecruiters.com/Seeka/744000160531111"})["job_id"]
        key = "ats:sr:744000160531111"
        self.assertTrue(self.env.sql("SELECT 1 FROM opp_keys WHERE key=? AND job_id=?", (key, jid)))
        self.env.sql("DELETE FROM opp_keys WHERE key=?", (key,))
        self.env.sql("UPDATE meta SET value='0' WHERE key='keys_version'")
        self.run_cli("opp", "get", "--job-id", jid)
        self.assertTrue(self.env.sql("SELECT 1 FROM opp_keys WHERE key=? AND job_id=?", (key, jid)))
        from jobsearch_lib.canon import KEYS_VERSION
        self.assertEqual(self.env.sql("SELECT value FROM meta WHERE key='keys_version'")[0][0], str(KEYS_VERSION))
        n = self.env.sql("SELECT count(*) FROM opp_keys")[0][0]
        self.env.sql("UPDATE meta SET value='0' WHERE key='keys_version'")
        self.run_cli("opp", "get", "--job-id", jid)  # idempotent
        self.assertEqual(self.env.sql("SELECT count(*) FROM opp_keys")[0][0], n)

    def test_backfill_drops_stale_et_keys_and_recomputes_title_norm(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Global Talent", "title": "Senior Software Engineer (Full Stack)", "job_url": "https://g.example/1"})["job_id"]
        stale = "et:global talent|senior software engineer"
        self.env.sql("INSERT INTO opp_keys(key,job_id) VALUES(?,?)", (stale, jid))
        self.env.sql("UPDATE opportunities SET title_norm='senior software engineer' WHERE job_id=?", (jid,))
        self.env.sql("UPDATE meta SET value='2' WHERE key='keys_version'")
        self.run_cli("opp", "get", "--job-id", jid)
        self.assertFalse(self.env.sql("SELECT 1 FROM opp_keys WHERE key=?", (stale,)))
        self.assertTrue(self.env.sql("SELECT 1 FROM opp_keys WHERE key LIKE 'et:global talent|%fullstack%' AND job_id=?", (jid,)))
        self.assertIn("fullstack", self.env.sql("SELECT title_norm FROM opportunities WHERE job_id=?", (jid,))[0][0])
        self.assertTrue(self.env.sql("SELECT 1 FROM opp_keys WHERE key=? AND job_id=?", ("url:https://g.example/1", jid)))  # non-et keys untouched

    def test_app_record_persists_application_url_key_without_stealing(self):
        a = self.run_cli("opp", "upsert", json={"employer": "A", "title": "T1", "job_url": "https://a.example/jobs/1001", "status": "QUALIFIED"})["job_id"]
        url = self.ONECLICK + self.PUB + "/success?dcr_ci=X"
        r = self.run_cli("app", "record", json={"job_id": a, "result": "SUBMITTED", "confirmation_evidence": "ok", "application_url": url})
        self.assertTrue(r["recorded"], r)
        self.assertEqual(self.env.sql("SELECT job_id FROM opp_keys WHERE key=?", ("ats:srpub:" + self.PUB,))[0][0], a)
        b = self.run_cli("opp", "upsert", json={"employer": "B", "title": "T2", "job_url": "https://b.example/jobs/2002", "status": "QUALIFIED"})["job_id"]
        r = self.run_cli("app", "record", json={"job_id": b, "result": "FAILED", "reason": "x", "application_url": self.ONECLICK + self.PUB})
        self.assertTrue(r["recorded"])
        self.assertEqual(self.env.sql("SELECT job_id FROM opp_keys WHERE key=?", ("ats:srpub:" + self.PUB,))[0][0], a)
