"""Every site gets its turn: the order of sources over runs that end or are killed, revisits of finished and blocked sites, sites that
stall, countries, undecided jobs, and one slow server that must not hold up a run."""
import http.server
import json
import threading
import time
from pathlib import Path
from unittest import mock

from tests.test_crawl_progress import past
from tests.test_jobflow import OWNER, NextBase

from jobsearch_lib import fetch  # noqa: E402

ALL = ["globalboard", "workafro", "ng-board", "acme-careers", "ats-one"]


class TurnTests(NextBase):
    def turn(self, run="R1", killed=False, page=1):
        for table, col in (("dispatches", "dispatched_at"), ("source_events", "at")):  # turns take minutes; times are kept to the second
            self.env.sql("UPDATE %s SET %s=strftime('%%Y-%%m-%%dT%%H:%%M:%%SZ', %s, '-2 minutes')" % (table, col, col))
        u = self.next(run)
        if u["action"] != "source":
            return u["action"]
        sid = u["source"]["id"]
        if not killed:
            q = (u["queries"] or [{}])[0].get("query")
            self.run_cli("source", "update", "--id", sid, "--status", "in_progress", "--query", q, "--last-page", page, "--run-id", run)
            self.verify(u, {"source_id": sid, "listings_handled": 1}, run)
        return sid

    def test_no_site_has_a_second_turn_before_every_site_had_one(self):
        self.assertEqual(sorted(self.turn() for _ in ALL), sorted(ALL))
        self.assertEqual(sorted(self.turn(page=2) for _ in ALL), sorted(ALL))

    def test_killed_runs_do_not_start_on_the_same_site(self):
        self.assertEqual(sorted(self.turn("R%d" % i, killed=True) for i in range(len(ALL))), sorted(ALL))

    def test_a_site_continues_at_its_page(self):
        first = self.turn(page=3)
        for _ in ALL[1:]:
            self.turn()
        u = self.next()
        self.assertEqual((u["source"]["id"], u["resumed"], u["resume"]["last_page"]), (first, True, 3))

    def test_judging_stored_jobs_does_not_keep_sites_waiting(self):
        for n in range(1, 101):  # five triage units
            self.job(n, employer="Emp%d" % n)
        got = [self.next()["action"] for _ in range(5)]
        self.assertEqual(got, ["triage"] * 4 + ["source"])


class RevisitTests(NextBase):
    def setUp(self):
        super().setUp()
        self.keep_only("globalboard")

    def offered(self):
        return self.run_cli("source", "next", "--kind", "job_board")["source"]

    def test_a_finished_site_comes_back_from_page_one_for_new_jobs_only(self):
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--query", "frontend", "--last-page", "6", "--run-id", "R1")
        self.close_sources("globalboard")
        self.env.sql("UPDATE sources SET updated_at=? WHERE id='globalboard'", (past(6),))
        self.assertIsNone(self.offered())
        self.env.sql("UPDATE sources SET updated_at=? WHERE id='globalboard'", (past(8),))
        s = self.offered()
        self.assertEqual((s["id"], s["extra"]["refresh"], s["last_page"]), ("globalboard", True, 0))
        self.run_cli("init")
        self.assertTrue(self.offered()["extra"]["refresh"])  # survives the registry sync of the next run
        self.close_sources("globalboard")
        self.assertNotIn("refresh", json.loads(self.env.sql("SELECT extra_json FROM sources WHERE id='globalboard'")[0][0]))

    def test_a_blocked_site_is_tried_again_at_growing_intervals_and_keeps_its_place(self):
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--query", "frontend", "--last-page", "4", "--run-id", "R0")
        for n, (early, due) in enumerate(((0.5, 1.5), (2, 4), (6, 8), (13, 15), (29, 31), (29, 31))):
            self.run_cli("source", "update", "--id", "globalboard", "--status", "blocked", "--run-id", "B%d" % n)
            self.env.sql("UPDATE sources SET updated_at=? WHERE id='globalboard'", (past(early),))
            self.assertIsNone(self.offered(), n)
            self.env.sql("UPDATE sources SET updated_at=? WHERE id='globalboard'", (past(due),))
            self.assertEqual(self.run_cli("source", "next", "--kind", "job_board")["resume"]["last_page"], 4, n)

    def test_a_skipped_site_stays_skipped(self):
        self.env.sql("UPDATE sources SET status='skipped', updated_at=? WHERE id='globalboard'", (past(400),))
        self.assertIsNone(self.offered())

    def test_the_place_survives_other_words_for_the_same_search(self):
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--query", "Frontend Engineer", "--last-page", "5", "--run-id", "R1")
        self.assertEqual(self.run_cli("source", "next", "--kind", "job_board")["resume"], {"query": "frontend", "last_page": 5})

    def test_a_site_that_shows_the_same_list_for_every_search_is_finished(self):
        self.env.sql("UPDATE sources SET search_terms_json=? WHERE id='globalboard'", (json.dumps(["react", "angular", "vue", "python", "java"]),))
        u = self.next()
        for q in ("react", "angular", "vue"):
            self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--query", q, "--last-page", "1", "--run-id", "R1")
        self.verify(u, {"source_id": "globalboard", "listings_handled": 90})
        self.assertEqual(self.env.sql("SELECT status FROM sources WHERE id='globalboard'")[0][0], "done")

    def test_a_site_with_new_jobs_is_not_finished(self):
        self.env.sql("UPDATE sources SET search_terms_json=? WHERE id='globalboard'", (json.dumps(["react", "angular", "vue", "python", "java"]),))
        u = self.next()
        self.job(1)
        for q in ("react", "angular", "vue"):
            self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--query", q, "--last-page", "1", "--run-id", "R1")
        self.verify(u, {"source_id": "globalboard", "listings_handled": 90, "qualified": 1, "consecutive_without_qualified": 0})  # as `run step` counts it
        self.assertEqual(self.env.sql("SELECT status FROM sources WHERE id='globalboard'")[0][0], "in_progress")


class RetireTests(NextBase):
    def test_undecided_jobs_and_feeds_do_not_retire_a_site(self):
        for n in range(1, 41):
            self.job(n, run_id="R%d" % (n % 2))
        prune = lambda: [s["id"] for s in self.run_cli("maintenance", "prune", "--dry-run")["sources_retired"]]  # noqa: E731
        self.assertEqual(prune(), [])
        self.env.sql("UPDATE opportunities SET status='SKIPPED'")
        self.assertEqual(prune(), ["globalboard"])
        self.env.sql("UPDATE sources SET extra_json='{\"feed\":{\"type\":\"remotive\"}}' WHERE id='globalboard'")
        self.assertEqual(prune(), [])


class StallTests(NextBase):
    def step(self, *a):
        return self.run_cli("run", "step", "--mode", "run", "--run-id", "R1", "--tab-id", "7", *a)

    def stall(self, uid):
        u = json.loads(self.env.sql("SELECT value FROM meta WHERE key=?", ("unit:" + uid,))[0][0])
        for k, v in (("unit:" + uid, dict(u, started_at="2020-01-01T00:00:00Z")), ("last_activity", {"at": "2020-01-01T00:00:00Z", "command": "x"}),
                     ("activity:R1", {"at": "2020-01-01T00:00:00Z", "command": "x"})):
            self.env.sql("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, json.dumps(v)))
        self.assertEqual(self.run_cli("run", "watch", "--unit", uid, "--timeout", "0")["state"], "stalled")

    def test_a_site_on_which_the_agent_hung_is_left_for_another_day(self):
        n = self.step()["next"]
        sid = self.env.sql("SELECT ref FROM dispatches WHERE kind='source'")[0][0]
        self.stall(n["unit_id"])
        after = self.step("--unit", n["unit_id"])["next"]
        self.assertEqual(after["action"], "source")
        self.assertEqual(self.env.sql("SELECT status FROM sources WHERE id=?", (sid,))[0][0], "blocked")
        self.assertNotEqual(self.env.sql("SELECT ref FROM dispatches WHERE kind='source' ORDER BY id DESC")[0][0], sid)

    def test_an_application_under_any_lock_name_becomes_unconfirmed(self):
        jid = self.job(1)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (jid,))
        uid = self.step()["next"]["unit_id"]
        self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": "R1", "owner": "job-apply"})
        self.step("--unit", uid, "--agent-ended")
        self.assertEqual(self.opp(jid)["opportunity"]["status"], "UNCONFIRMED")
        self.assertFalse(self.lock_live("job:" + jid))
        self.assertFalse(self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": "R2", "owner": OWNER})["proceed"])


class CountryTests(NextBase):
    def setUp(self):
        super().setUp()
        self.close_all_sources()
        self.env.sql("UPDATE sources SET updated_at=?", (past(0),))

    def test_a_searched_country_is_not_searched_again_in_the_next_run(self):
        a = self.next()
        self.assertEqual(a["action"], "country")
        self.run_cli("coverage", "record", "--country", a["country"], "--source-id", "globalboard", "--scope", "country", "--query", "frontend", "--results", "3",
                     "--qualifying", "0", "--run-id", "R1")
        self.assertNotEqual(self.next("R2")["country"], a["country"])
        self.env.sql("UPDATE coverage SET at=?", (past(31),))
        self.env.sql("DELETE FROM dispatches")
        self.assertEqual(self.next("R3")["country"], a["country"])

    def test_a_country_nobody_reported_on_is_tried_twice(self):
        got = []
        for i in range(12):
            u = self.next("K%d" % i)
            if u["action"] != "country":
                break
            got.append(u["country"])
        self.assertTrue(got)
        self.assertEqual({got.count(c) for c in got}, {2})

    def test_with_priority_regions_every_other_search_is_one_of_their_countries(self):
        profile = Path(self.env.ws, "job-search-config", "candidate-profile.json")
        data = json.loads(profile.read_text())
        data["locality"] = {"scope": "worldwide", "priority_regions": ["europe", "americas"], "last_countries": ["NG"], "excluded_countries": ["IN"]}
        profile.write_text(json.dumps(data))
        self.env.sql("UPDATE sources SET status='pending', updated_at=?", (past(0),))
        got = [self.next() for _ in range(5)]
        self.assertEqual([u["action"] for u in got], ["source", "country", "source", "country", "source"])
        self.assertEqual([u["country"] for u in got if u["action"] == "country"], ["DE", "US"])

    def test_every_search_is_a_main_country_until_none_is_due(self):
        profile = Path(self.env.ws, "job-search-config", "candidate-profile.json")
        data = json.loads(profile.read_text())
        data["locality"] = {"scope": "worldwide", "priority_regions": ["europe", "americas"], "main_countries": ["US", "DE"]}
        profile.write_text(json.dumps(data))
        self.env.sql("UPDATE sources SET status='pending', updated_at=?", (past(0),))
        got = [self.next() for _ in range(3)]
        self.assertEqual([u["action"] for u in got], ["country", "country", "source"])
        self.assertEqual([u["country"] for u in got[:2]], ["US", "DE"])

    def test_a_feed_is_never_the_tool_for_a_country(self):
        self.env.sql("UPDATE sources SET extra_json='{\"feed\":{\"type\":\"remotive\"}}' WHERE id='globalboard'")
        self.assertNotEqual((self.next().get("source") or {}).get("id"), "globalboard")


class _Drip(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        try:
            for _ in range(60):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass

    def log_message(self, *a):
        pass


class FetchTests(NextBase):
    def test_a_server_that_drips_is_cut_off(self):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Drip)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        t = time.monotonic()
        with mock.patch.object(fetch, "DEADLINE_S", 0.3), self.assertRaises(fetch.FetchError):
            fetch.get("http://127.0.0.1:%d/" % srv.server_address[1])
        self.assertLess(time.monotonic() - t, 2)

    def test_the_pause_is_per_host(self):
        with mock.patch.dict(fetch._last, {"a.example": time.monotonic()}, clear=True), mock.patch.object(fetch.time, "sleep") as sleep:
            fetch.pause("https://b.example/x")
            sleep.assert_not_called()
            fetch.pause("https://a.example/x")
            self.assertEqual(sleep.call_count, 1)

    def test_only_public_addresses_are_read(self):
        for url in ("https://acme.com/jobs/1", "http://8.8.8.8/x"):
            self.assertTrue(fetch.public_url(url), url)
        for url in ("http://localhost/x", "http://127.0.0.1/x", "http://192.168.1.1/", "http://[::1]/", "http://printer.local/", "file:///etc/passwd", "ftp://a.com/", "", None):
            self.assertFalse(fetch.public_url(url), url)
