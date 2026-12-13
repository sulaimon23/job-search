"""Config-change requalification sweep (`requalify`): SKIPPED jobs re-checked against the current profile."""
import json
import os

from tests.helpers import BaseCase

OWNER = "R1:job-pipeline"
GOOD_GEO = {"work_mode": "remote", "explicit_worldwide": True, "visa_sponsorship": False}
GOOD_COMP = {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": True}


class RequalifyTests(BaseCase):
    def job(self, n, **kw):
        d = {"employer": "Emp%d" % n, "title": "Frontend Engineer %d" % n, "job_url": "https://emp%d.example/jobs/%d" % (n, 1000 + n),
             "application_url": "https://emp%d.example/apply/%d" % (n, 1000 + n), "country": "NG", "source_id": "globalboard",
             "description": "Build UIs"}
        d.update(kw)
        return self.run_cli("opp", "upsert", json=d)["job_id"]

    def qualify(self, jid, **kw):
        d = {"job_id": jid, "run_id": "R1", "urls": ["https://emp.example/jobs/1"], "access": {}, "geo": GOOD_GEO, "compensation": GOOD_COMP,
             "technical_fit": {"score": 0.9, "notes": "ok"}}
        d.update(kw)
        return self.run_cli("job", "qualify", "--mode", "run", json=d)

    def status(self, jid):
        o = self.run_cli("opp", "get", "--job-id", jid)["opportunity"]
        return o["status"], o["application_status"]

    def edit_profile(self, fn):
        path = os.path.join(self.env.ws, "job-search-config", "candidate-profile.json")
        with open(path) as fh:
            prof = json.load(fh)
        fn(prof)
        with open(path, "w") as fh:
            json.dump(prof, fh)

    def sweep(self, *a):
        return self.run_cli("requalify", *a)

    def test_lowered_floor_requalifies_a_compensation_skip(self):
        jid = self.job(1)
        r = self.qualify(jid, compensation={"min_amount": 1000, "currency": "USD", "period": "month", "guaranteed": True})
        self.assertEqual(r["code"], "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

        self.edit_profile(lambda p: p["minimum_compensation"].update(amount=500))

        # dry run: reports the flip but changes nothing
        out = self.sweep("--dry-run")
        self.assertEqual(out["requeued"], [jid])
        self.assertEqual(out["dry_run"], True)
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

        out = self.sweep()
        self.assertEqual(out["requeued"], [jid])
        self.assertEqual(out["dry_run"], False)
        self.assertEqual(self.status(jid), ("QUALIFIED", ""))

    def test_unchanged_when_the_floor_is_not_lowered(self):
        jid = self.job(2)
        self.qualify(jid, compensation={"min_amount": 1000, "currency": "USD", "period": "month", "guaranteed": True})
        out = self.sweep()
        self.assertEqual(out["requeued"], [])
        self.assertEqual([u["job_id"] for u in out["unchanged"]], [jid])
        self.assertEqual(out["unchanged"][0]["still_failing"], "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

    def test_relocation_requalifies_a_geo_unverified_skip(self):
        jid = self.job(3)
        r = self.qualify(jid, geo={"work_mode": "remote", "accepted_countries": ["US"]})
        self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED")

        self.edit_profile(lambda p: p["location"].update(country="United States", country_iso2="US"))
        out = self.sweep()
        self.assertEqual(out["requeued"], [jid])
        self.assertEqual(self.status(jid), ("QUALIFIED", ""))

    def test_unverified_skip_with_nothing_recorded_is_read_after_all(self):
        a, b = self.job(20), self.job(21)
        for jid, code in ((a, "SKIPPED_GEO_UNVERIFIED"), (b, "SKIPPED_GEO_RESTRICTED")):
            self.env.sql("UPDATE opportunities SET status='SKIPPED', application_status='SKIPPED' WHERE job_id=?", (jid,))
            self.env.sql("INSERT INTO skipped_items(skip_key,url,code,reason,job_id,phase,run_id,created_at) VALUES(?,'u',?,'x',?,'discovery','R1','2026-01-01T00:00:00Z')",
                         (jid, code, jid))
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=False))
        self.assertEqual(self.sweep()["requeued"], [])
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        out = self.sweep()
        self.assertEqual((out["requeued"], out["no_facts"]), ([a], [b]))
        self.assertEqual(self.status(a), ("NEW", ""))

    def test_legacy_country_label_skip_is_requeued_as_new_for_a_fresh_read(self):
        # Before residence_requirement_quote existed, "Remote - US" labels and real "must reside in the US" sentences were
        # both stored as a bare requires_residence_in. Such a job must be re-read by job qualify, never applied to blind.
        quoted = {"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": "Must live in the US"}
        legacy, explicit = (self.job(n, description="Build UIs. Must live in the US.") for n in (5, 6))
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        for jid in (legacy, explicit):
            self.assertEqual(self.qualify(jid, geo=quoted)["code"], "SKIPPED_GEO_RESTRICTED")
        self.env.sql("UPDATE opportunities SET geo_facts=? WHERE job_id=?",
                     (json.dumps({"work_mode": "remote", "requires_residence_in": ["US"]}), legacy))
        out = self.sweep()
        self.assertEqual(out["requeued"], [legacy], out)
        self.assertEqual(out["requeued_for_geo_recheck"], [legacy])
        self.assertEqual(self.status(legacy), ("NEW", ""))
        self.assertEqual(self.status(explicit), ("SKIPPED", "SKIPPED"))

    def test_later_application_skip_is_never_undone(self):
        # Skipped on geo at qualify time, later requeued and then found closed at apply time: requalify must leave it.
        jid = self.job(7)
        self.assertEqual(self.qualify(jid, geo={"work_mode": "onsite", "role_country": "EG"})["code"], "SKIPPED_GEO_UNVERIFIED")
        self.run_cli("skip", "record", json={"job_id": jid, "url": "https://emp7.example/jobs/1007", "code": "SKIPPED_VACANCY_CLOSED",
                                             "reason": "closed", "phase": "application", "run_id": "R1"})
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True, relocation=True))
        out = self.sweep()
        self.assertNotIn(jid, out["requeued"])
        self.assertEqual(self.status(jid)[0], "SKIPPED")

    def test_a_job_its_own_form_ruled_out_is_never_requeued(self):
        # the loop behind Dec 11's 428 requeued jobs: geo facts pass, the form asks for a US visa, and every sweep sent it out again
        jid = self.job(9)
        self.qualify(jid)
        reason = "the application asks about work authorization/visa status outside NG: 'Are you authorized to work in the US?'"
        self.env.sql("INSERT INTO skipped_items(skip_key,url,code,reason,job_id,phase,run_id,created_at) VALUES('k','u','SKIPPED_WORK_AUTH_REQUIRED',?,?,'application','R1','2026-01-01T00:00:00Z')", (reason, jid))
        self.env.sql("UPDATE opportunities SET status='SKIPPED', application_status='SKIPPED' WHERE job_id=?", (jid,))
        out = self.sweep()
        self.assertEqual((out["requeued"], len(out["unchanged"])), ([], 1))

    def test_relocation_question_skip_returns_once_the_candidate_applies_to_those(self):
        said = "the application asks about office attendance / on-site, hybrid or relocation: %r"
        jobs = {}
        for n, q in ((30, "Are you willing to relocate to the job\u2019s location?"), (31, "Are you able to come to the office 3 days a week?"),
                     (32, "Are you open to relocation?")):
            jid = jobs[n] = self.job(n)
            if n != 32:  # 32 was ruled out by its form before anybody judged it
                self.qualify(jid)
            self.env.sql("INSERT INTO skipped_items(skip_key,url,code,reason,job_id,phase,run_id,created_at) VALUES(?,'u','SKIPPED_GEO_RESTRICTED',?,?,'application','R1','2026-01-01T00:00:00Z')",
                         (jid, said % q, jid))
            self.env.sql("UPDATE opportunities SET status='SKIPPED', application_status='SKIPPED' WHERE job_id=?", (jid,))
        self.assertEqual(self.sweep()["requeued"], [])
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_relocation_asked=True, apply_if_geo_unverified=True))
        self.assertEqual(sorted(self.sweep()["requeued"]), sorted([jobs[30], jobs[32]]))
        self.assertEqual(self.status(jobs[32]), ("NEW", ""))

    def test_an_invented_quote_and_a_lower_cutoff_are_reconsidered(self):
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        a, b = self.job(10), self.job(11)
        self.assertEqual(self.qualify(b, technical_fit={"score": 0.45})["code"], "SKIPPED_TECHNICAL_MISMATCH")
        self.qualify(a, geo={"work_mode": "remote"})
        self.env.sql("UPDATE opportunities SET status='SKIPPED', application_status='SKIPPED', geo_facts=? WHERE job_id=?", (json.dumps(
            {"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": "stored facts indicate US residence is required"}), a))
        self.env.sql("INSERT INTO skipped_items(skip_key,url,code,reason,job_id,phase,run_id,created_at) VALUES('k','u','SKIPPED_GEO_RESTRICTED','x',?,'qualification','R1','2026-01-01T00:00:00Z')", (a,))
        self.assertEqual(self.sweep()["requeued"], [a])
        self.assertEqual(self.status(a), ("NEW", ""))  # judged again from its text
        self.edit_profile(lambda p: p["work_preferences"].update(min_technical_fit=0.4))
        self.assertEqual(self.sweep()["requeued"], [b])

    def test_application_time_location_skip_is_reconsidered(self):
        jid = self.job(8, description="Build UIs. Hybrid, two days a week in the office.")
        self.assertEqual(self.qualify(jid)["decision"], "proceed")
        self.run_cli("skip", "record", json={"job_id": jid, "url": "https://emp8.example/jobs/1008", "code": "SKIPPED_GEO_RESTRICTED",
                                             "reason": "form asked about hybrid", "quote": "two days a week in the office", "phase": "application", "run_id": "R1"})
        out = self.sweep()
        self.assertIn(jid, out["requeued"])
        self.assertEqual(self.status(jid), ("QUALIFIED", ""))

    def test_non_reconsiderable_code_is_never_touched(self):
        jid = self.job(4)
        r = self.qualify(jid, technical_fit={"score": 0.1, "notes": "weak match"})
        self.assertEqual(r["code"], "SKIPPED_TECHNICAL_MISMATCH")
        self.edit_profile(lambda p: p["minimum_compensation"].update(amount=1))
        out = self.sweep()
        self.assertEqual(out["requeued"], [])
        self.assertEqual(out["unchanged"], [])
        self.assertEqual(out["no_facts"], [])
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

    def test_qualified_and_applied_jobs_are_not_in_scope(self):
        qualified = self.job(5)
        self.qualify(qualified)
        self.assertEqual(self.status(qualified), ("QUALIFIED", ""))
        out = self.sweep()
        self.assertNotIn(qualified, out["requeued"])
        self.assertNotIn(qualified, [u["job_id"] for u in out["unchanged"]])

    def test_job_with_no_stored_facts_is_reported_but_not_touched(self):
        jid = self.job(6, description="")
        self.run_cli("opp", "set", "--job-id", jid, "--status", "SKIPPED", "--application-status", "SKIPPED", "--run-id", "R1")
        self.run_cli("skip", "record", json={"code": "SKIPPED_GEO_RESTRICTED", "phase": "qualification", "url": "https://emp6.example/jobs/1006",
                                              "employer": "Emp6", "title": "Frontend Engineer 6", "source_id": "globalboard", "country": "NG",
                                              "job_id": jid, "run_id": "R1", "owner": OWNER, "lock_key": ""})
        out = self.sweep()
        self.assertEqual(out["requeued"], [])
        self.assertEqual(out["no_facts"], [jid])
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))

    def test_low_stored_technical_fit_stays_skipped_when_geo_now_passes(self):
        self.edit_profile(lambda p: p.setdefault("work_preferences", {}).update(apply_if_geo_unverified=False))
        jid = self.job(7)
        r = self.qualify(jid, geo={"work_mode": "remote", "accepted_countries": ["US"]})
        self.assertEqual(r["code"], "SKIPPED_GEO_UNVERIFIED")
        self.env.sql("UPDATE opportunities SET technical_fit=? WHERE job_id=?", ("0.3", jid))
        self.edit_profile(lambda p: p["location"].update(country="United States", country_iso2="US"))
        out = self.sweep()
        self.assertEqual(out["requeued"], [])
        self.assertEqual(out["unchanged"], [{"job_id": jid, "code": "SKIPPED_GEO_UNVERIFIED", "still_failing": "SKIPPED_TECHNICAL_MISMATCH"}])
        self.assertEqual(self.status(jid), ("SKIPPED", "SKIPPED"))
        self.env.sql("UPDATE opportunities SET technical_fit=? WHERE job_id=?", ("0.8", jid))
        self.assertEqual(self.sweep()["requeued"], [jid])
