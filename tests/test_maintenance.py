"""maintenance prune / unretire: empty runs, abandoned runs, zero-yield sources; per-user DB only, backup first."""
import os

from tests.helpers import BaseCase

NOW = "2026-03-12T12:00:00Z"
OLD = "2026-03-10T08:00:00Z"
RECENT = "2026-03-12T11:00:00Z"


class PruneTests(BaseCase):
    def add_run(self, rid, started, status="running"):
        self.env.sql("INSERT INTO runs(run_id,mode,started_at,status) VALUES(?,?,?,?)", (rid, "run", started, status))

    def skips(self, sid, n, start=0, job=False, code="SKIPPED_GEO_RESTRICTED", runs=("R-act", "R-act2")):
        for i in range(start, start + n):
            jid = None
            if job:
                jid = self.run_cli("opp", "upsert", json={"employer": "E%d" % i, "title": "Engineer %d" % i, "source_id": sid,
                                                          "job_url": "https://e%d.example/jobs/%d" % (i, 900 + i)})["job_id"]
            self.run_cli("skip", "record", json={"url": "https://%s.example/l/%d" % (sid, i), "source_id": sid, "job_id": jid,
                                                 "code": code, "reason": "US only", "phase": "qualification", "run_id": runs[i % len(runs)]})

    def prune(self, *extra, **kw):
        return self.run_cli("maintenance", "prune", "--now", NOW, *extra, **kw)

    def status(self, sid):
        return self.env.sql("SELECT status, note FROM sources WHERE id=?", (sid,))[0]

    def test_empty_old_run_deleted_recent_and_used_kept(self):
        self.add_run("R-empty", OLD, "partial")
        self.add_run("R-recent-empty", RECENT)
        self.add_run("R-act", OLD)
        self.skips("globalboard", 1)
        r = self.prune()
        self.assertEqual(r["empty_runs_deleted"], ["R-empty"])
        self.assertEqual(r["stale_runs_closed"], ["R-act"])
        ids = {x["run_id"]: x["status"] for x in self.env.sql("SELECT run_id, status FROM runs")}
        self.assertNotIn("R-empty", ids)
        self.assertEqual(ids["R-recent-empty"], "running")
        self.assertEqual(ids["R-act"], "partial")
        self.assertTrue(os.path.exists(r["backup"]))

    def test_dry_run_changes_nothing(self):
        self.add_run("R-empty", OLD)
        self.add_run("R-act", OLD)
        self.skips("globalboard", 30)
        r = self.prune("--dry-run")
        self.assertEqual(r["empty_runs_deleted"], ["R-empty"])
        self.assertEqual([s["id"] for s in r["sources_retired"]], ["globalboard"])
        self.assertIsNone(r["backup"])
        self.assertEqual(len(self.env.sql("SELECT 1 FROM runs WHERE run_id='R-empty'")), 1)
        self.assertEqual(self.status("globalboard")["status"], "pending")

    def test_zero_yield_source_retired_and_not_served(self):
        self.add_run("R-act", OLD)
        self.skips("globalboard", 30)
        r = self.prune()
        self.assertEqual(r["sources_retired"], [{"id": "globalboard", "listings": 30, "runs": 2, "qualified": 0}])
        st = self.status("globalboard")
        self.assertEqual(st["status"], "skipped")
        self.assertTrue(st["note"].startswith("retired by maintenance prune"))
        nxt = self.run_cli("source", "next", "--kind", "job_board")
        self.assertNotEqual((nxt.get("source") or {}).get("id"), "globalboard")
        # re-seeding the registry does not bring it back (only registry-removal retirements are undone by seed)
        self.run_cli("init")
        self.assertEqual(self.status("globalboard")["status"], "skipped")
        self.assertTrue(self.run_cli("maintenance", "unretire", "--id", "globalboard")["restored"])
        self.assertEqual(self.status("globalboard")["status"], "pending")

    def test_below_threshold_or_any_qualified_kept(self):
        self.add_run("R-act", OLD)
        self.skips("globalboard", 29)
        self.skips("workafro", 30, start=100, job=True)
        jid = self.env.sql("SELECT job_id FROM opportunities WHERE source_id='workafro' LIMIT 1")[0][0]
        self.env.sql("UPDATE opportunities SET qualified_at=? WHERE job_id=?", (OLD, jid))
        r = self.prune()
        self.assertEqual(r["sources_retired"], [])
        self.assertEqual(self.prune("--min-listings", "29")["sources_retired"][0]["id"], "globalboard")

    def test_listings_count_distinct_jobs(self):
        self.add_run("R-act", OLD)
        self.skips("globalboard", 20, job=True)  # 20 jobs, each with one skip: 20 listings, not 40
        y = self.prune("--dry-run", "--min-listings", "21")
        self.assertEqual(y["sources_retired"], [])

    def test_live_locked_source_left_alone(self):
        self.add_run("R-act", OLD)
        self.skips("globalboard", 30)
        self.env.sql("INSERT INTO locks(key,owner,claimed_at,expires_at) VALUES('source:globalboard','R-live:pipeline',?,?)",
                     (NOW, "2099-01-01T00:00:00Z"))
        self.assertEqual(self.prune()["sources_retired"], [])

    def test_unretire_refuses_other_skips_and_unknown(self):
        self.run_cli("source", "update", "--id", "globalboard", "--status", "skipped", "--note", "login wall")
        self.assertFalse(self.run_cli("maintenance", "unretire", "--id", "globalboard")["restored"])
        self.run_cli("maintenance", "unretire", "--id", "nope", expect=2)

    def test_single_run_transient_duplicate_and_blocked_never_retire(self):
        self.add_run("R-act", OLD)
        self.skips("globalboard", 40, runs=("R-act",))  # one run only: not enough evidence
        self.skips("workafro", 40, code="SKIPPED_BROWSER_UNAVAILABLE")  # transient: says nothing about the source
        self.skips("ng-board", 40, code="SKIPPED_DUPLICATE_APPLICATION")
        self.skips("acme-careers", 40)
        self.run_cli("source", "update", "--id", "acme-careers", "--status", "blocked", "--note", "403")
        self.assertEqual(self.prune("--dry-run")["sources_retired"], [])
        self.assertEqual(self.status("acme-careers")["status"], "blocked")

    def test_bad_threshold_is_usage_error(self):
        self.run_cli("maintenance", "prune", "--min-listings", "0", expect=2)


class StubPruneTests(BaseCase):
    def stub(self, url, status="SKIPPED", **kw):
        jid = "J-stub%02d" % (len(self.env.sql("SELECT 1 FROM opportunities")) + 1)
        self.env.sql("INSERT INTO opportunities(job_id,canonical_url,job_url,employer,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                     (jid, url, url, kw.get("employer", ""), kw.get("title", ""), status, OLD, OLD))
        self.env.sql("INSERT INTO opp_keys(key,job_id) VALUES(?,?)", ("url:" + url, jid))
        self.env.sql("INSERT INTO skipped_items(skip_key,url,code,phase,job_id,created_at) VALUES(?,?,?,?,?,?)",
                     ("k" + jid, url, "SKIPPED_GEO_RESTRICTED", "discovery", jid, OLD))
        return jid

    def prune(self, *extra):
        return self.run_cli("maintenance", "prune", "--now", NOW, *extra)

    def test_stub_deletion_dry_run_then_real(self):
        listing = self.stub("builtin.com/jobs")
        empty = self.stub("")
        vacancy = self.stub("https://e.example/jobs/12345")
        named = self.stub("dice.com", employer="Acme", title="Dev")
        applied = self.stub("remoteyeah.com/remote-full-stack-engineer-jobs")
        self.env.sql("INSERT INTO applications(job_id,result,created_at) VALUES(?,?,?)", (applied, "SUBMITTED", OLD))
        new = self.stub("dice.com/jobs", status="NEW")
        r = self.prune("--dry-run")
        self.assertEqual(r["stub_opportunities_deleted"], sorted([listing, empty]))
        self.assertIsNone(r["backup"])
        self.assertEqual(len(self.env.sql("SELECT 1 FROM opportunities")), 6)
        r = self.prune()
        self.assertEqual(r["stub_opportunities_deleted"], sorted([listing, empty]))
        self.assertTrue(os.path.exists(r["backup"]))
        left = {x["job_id"] for x in self.env.sql("SELECT job_id FROM opportunities")}
        self.assertEqual(left, {vacancy, named, applied, new})
        self.assertEqual(self.env.sql("SELECT 1 FROM opp_keys WHERE job_id IN (?,?)", (listing, empty)), [])
        self.assertEqual(self.env.sql("SELECT 1 FROM skipped_items WHERE job_id IN (?,?)", (listing, empty)), [])
        self.assertEqual(len(self.env.sql("SELECT 1 FROM skipped_items WHERE job_id IS NULL")), 2)
        self.assertEqual(self.prune()["stub_opportunities_deleted"], [])
