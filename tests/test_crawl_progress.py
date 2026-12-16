"""Cross-run crawl progress: per-query resume, seen-URL cache, cross-run source parking, registry extras."""
import datetime
import json
import os

from tests.helpers import BaseCase

OWNER = "R1:pipeline"


def past(days):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(path):
    with open(path) as fh:
        return json.load(fh)


def _save(path, data):
    with open(path, "w") as fh:
        json.dump(data, fh)


class ProgressBase(BaseCase):
    def nxt(self, run_id="R1"):
        return self.run_cli("run", "next", "--mode", "run", "--run-id", run_id)

    def upd(self, *a, **kw):
        return self.run_cli("source", "update", "--id", "globalboard", "--run-id", "R1", *a, **kw)


class SourceProgressTests(ProgressBase):
    def test_resume_per_query_across_runs(self):
        self.env.sql("UPDATE sources SET status='skipped' WHERE id<>?", ("globalboard",))  # the only one on offer
        u = self.nxt()
        self.assertEqual(u["queries"], [{"query": "frontend", "last_page": 0}])
        self.assertEqual(u["resume"], {"query": "frontend", "last_page": 0})
        r = self.upd("--status", "in_progress", "--query", "frontend", "--last-page", "4")
        self.assertEqual((r["query"], r["query_last_page"], r["query_exhausted"]), ("frontend", 4, False))
        self.env.sql("DELETE FROM locks")
        u2 = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(u2["resume"], {"query": "frontend", "last_page": 4})
        u3 = self.nxt("R2")  # a new run resumes the same page
        self.assertEqual((u3["source"]["id"], u3["resume"]), ("globalboard", {"query": "frontend", "last_page": 4}))

    def test_default_terms_used_when_source_has_none(self):
        self.env.sql("UPDATE sources SET status='skipped' WHERE id<>?", ("workafro",))  # the only one on offer
        self.run_cli("source", "update", "--id", "workafro", "--status", "in_progress", "--query", "software engineer", "--last-page", "2")
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(u["source"]["id"], "workafro")
        d = {q["query"]: q["last_page"] for q in u["queries"]}
        self.assertEqual(d["software engineer"], 2)
        self.assertIn("DevOps", d)  # a role of the profile; its registry synonym "devops engineer" is the same search and made once
        self.assertNotIn("devops engineer", d)

    def test_exhausted_query_skipped_then_reserved_after_window(self):
        self.upd("--status", "in_progress", "--query", "frontend", "--last-page", "9", "--exhausted")
        self.env.sql("DELETE FROM locks")
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertNotEqual(u["source"]["id"], "globalboard")  # its only query is exhausted: done for now
        self.env.sql("UPDATE sources SET status='skipped' WHERE id<>?", ("globalboard",))  # the only one on offer
        self.env.sql("UPDATE source_progress SET exhausted_at=?", (past(8),))
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual((u["source"]["id"], u["resume"]), ("globalboard", {"query": "frontend", "last_page": 0}))

    def test_exhausted_one_of_many_queries(self):
        self.env.sql("UPDATE sources SET status='skipped' WHERE id<>?", ("globalboard",))  # the only one on offer
        self.env.sql("UPDATE sources SET search_terms_json=? WHERE id='globalboard'", (json.dumps(["a", "b"]),))
        self.upd("--status", "in_progress", "--query", "a", "--exhausted")
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual([q["query"] for q in u["queries"]], ["b"])
        self.upd("--status", "in_progress", "--query", "a", "--last-page", "1")  # a page report clears exhaustion
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual([q["query"] for q in u["queries"]], ["a", "b"])

    def test_exhausted_requires_query(self):
        self.upd("--status", "in_progress", "--exhausted", expect=None)
        self.assertNotEqual(self.env.last_code, 0)


class SeenUrlTests(ProgressBase):
    def batch(self, urls, run_id="R1"):
        return self.run_cli("job", "check-batch", json={"urls": urls, "run_id": run_id, "source_id": "globalboard"})

    def test_unprocessed_seen_card_stays_eligible_in_later_run(self):
        u = "https://emp.example/jobs/12345?utm_source=x"
        r = self.batch([u])
        self.assertEqual((r["results"][0]["action"], r["proceed"]), ("proceed", 1))
        self.assertEqual(self.env.sql("SELECT outcome FROM seen_urls")[0]["outcome"], "seen")
        # a dispatch can stop before opening every card on the page: merely-seen cards must not be lost
        r2 = self.batch([u, "https://emp.example/jobs/99999"], run_id="R2")
        self.assertEqual([x["action"] for x in r2["results"]], ["proceed", "proceed"])

    def test_cached_skipped_outcome_skips_in_later_run(self):
        u = "https://emp.example/jobs/12345"
        self.batch([u])
        self.env.sql("UPDATE seen_urls SET outcome='skipped'")
        r2 = self.batch([u], run_id="R2")
        self.assertEqual(r2["results"][0]["action"], "skip")
        self.assertIn("seen in earlier run", r2["results"][0]["reason"])

    def test_seen_entry_expires(self):
        u = "https://emp.example/jobs/12345"
        self.batch([u])
        self.env.sql("UPDATE seen_urls SET outcome='skipped', last_seen=?", (past(30),))
        self.assertEqual(self.batch([u], run_id="R2")["results"][0]["action"], "proceed")

    def test_listing_urls_not_cached(self):
        r = self.batch(["https://emp.example/jobs", "https://emp.example/careers"])
        self.assertEqual([x["action"] for x in r["results"]], ["proceed", "proceed"])
        self.assertEqual(self.env.sql("SELECT count(*) n FROM seen_urls")[0]["n"], 0)

    def test_known_skipped_opp_skips_and_outcome_follows_upserts(self):
        u = "https://emp.example/jobs/777"
        self.batch([u])
        jid = self.run_cli("opp", "upsert", json={"employer": "Emp", "title": "Dev", "job_url": u, "source_id": "globalboard"})["job_id"]
        self.assertEqual(self.env.sql("SELECT outcome FROM seen_urls")[0]["outcome"], "seen")  # NEW
        self.run_cli("skip", "record", json={"code": "SKIPPED_BELOW_MIN_COMPENSATION", "phase": "qualification", "url": u, "employer": "Emp",
                                             "title": "Dev", "source_id": "globalboard", "country": "NG", "job_id": jid, "run_id": "R1",
                                             "owner": OWNER, "lock_key": "k"})
        self.assertEqual(self.env.sql("SELECT outcome FROM seen_urls")[0]["outcome"], "skipped")
        r = self.batch([u], run_id="R2")["results"][0]
        self.assertEqual(r["action"], "skip")

    def test_requires_run_id_and_list(self):
        self.run_cli("job", "check-batch", json={"urls": ["https://a.example/jobs/1"]}, expect=None)
        self.assertNotEqual(self.env.last_code, 0)


class ParkingTests(ProgressBase):
    def test_parked_skipped_until_parked_until_then_pending(self):
        from jobsearch_lib import db, ops
        conn = db.connect(self.env.db_path)
        until = ops.source_park(conn, "globalboard", "dry")
        conn.close()
        self.assertTrue(until)
        self.assertEqual(self.env.sql("SELECT status FROM sources WHERE id='globalboard'")[0]["status"], "parked")
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(u["source"]["id"], "workafro")
        self.env.sql("UPDATE sources SET extra_json=? WHERE id='globalboard'", (json.dumps({"parked_until": past(1), "parked_reason": "dry"}),))
        u = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(u["source"]["id"], "globalboard")
        row = self.env.sql("SELECT status, extra_json FROM sources WHERE id='globalboard'")[0]
        self.assertEqual((row["status"], json.loads(row["extra_json"])), ("pending", {}))

    def test_dry_park_in_run_sets_cross_run_park(self):
        u = self.nxt()
        self.upd("--status", "in_progress")
        r = self.run_cli("run", "verify", "--mode", "run", "--run-id", "R1",
                         json={"unit": u, "summary": {"source_id": "globalboard", "source_status": "in_progress", "last_page": 1, "listings_handled": 30,
                                                      "qualified": 0, "consecutive_without_qualified": 30, "jobs": []}})
        self.assertTrue(r["source"]["parked"])
        row = self.env.sql("SELECT status, extra_json FROM sources WHERE id='globalboard'")[0]
        self.assertEqual(row["status"], "parked")
        self.assertIn("parked_until", json.loads(row["extra_json"]))
        self.assertNotEqual(self.nxt("R2")["source"]["id"], "globalboard")  # still parked in the next run

    def test_registry_resync_preserves_parked_and_merges_extras(self):
        from jobsearch_lib import db, ops
        path = os.path.join(self.env.reg, "job-sources.json")
        data = _load(path)
        data["sources"][0].update({"metadata_reliability": "low", "pagination": {"param": "page"}})
        _save(path, data)
        conn = db.connect(self.env.db_path)
        ops.source_park(conn, "globalboard", "dry")
        conn.close()
        self.assertTrue(self.run_cli("init")["ok"])
        row = self.env.sql("SELECT status, extra_json FROM sources WHERE id='globalboard'")[0]
        extra = json.loads(row["extra_json"])
        self.assertEqual(row["status"], "parked")
        self.assertIn("parked_until", extra)
        self.assertEqual((extra["metadata_reliability"], extra["pagination"]), ("low", {"param": "page"}))
        data["sources"][0].pop("metadata_reliability")  # removed from the registry: gone, runtime key stays
        _save(path, data)
        self.run_cli("init")
        extra = json.loads(self.env.sql("SELECT extra_json FROM sources WHERE id='globalboard'")[0]["extra_json"])
        self.assertNotIn("metadata_reliability", extra)
        self.assertIn("parked_until", extra)
        self.env.sql("UPDATE sources SET status='pending' WHERE id='globalboard'")
        self.env.sql("UPDATE sources SET extra_json='{}' WHERE id='globalboard'")
        self.run_cli("init")
        src = self.run_cli("source", "get", "--id", "globalboard")["source"]
        self.assertEqual(src["extra"]["pagination"], {"param": "page"})
