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
        jid = self.job(6)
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
