"""Dispatch watchdog (`run dispatch|handback|watch`, the CLI heartbeat), browserless backlog triage/ordering and the
human-readable `run verify` outcomes."""
import json

from tests.helpers import T0  # also puts scripts/ on sys.path
from tests.test_jobflow import FlowBase

from jobsearch_lib import cv as cvmod  # noqa: E402

RUN = "R1"


class WatchBase(FlowBase):
    def meta(self, key):
        rows = self.env.sql("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else None

    def set_meta(self, key, obj):
        self.env.sql("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(obj)))

    def dispatch(self, agent="outreach"):
        return self.run_cli("run", "dispatch", "--run-id", RUN, "--agent", agent)["unit_id"]

    def watch(self, unit, *extra, **kw):
        return self.run_cli("run", "watch", "--unit", unit, "--timeout", "0", *extra, **kw)

    def age(self, unit, seconds_ago="2020-01-01T00:00:00Z"):
        """Pretend the unit started, and the last CLI call happened, long ago."""
        u = self.meta("unit:" + unit)
        u["started_at"] = seconds_ago
        self.set_meta("unit:" + unit, u)
        for key in ("last_activity", "activity:" + RUN):
            self.set_meta(key, {"at": seconds_ago, "command": "job qualify"})


class HeartbeatTests(WatchBase):
    def test_every_command_is_a_heartbeat_except_watch(self):
        self.run_cli("opp", "list")
        self.assertEqual(self.meta("last_activity")["command"], "opp list")
        unit = self.dispatch()
        self.assertEqual(self.meta("last_activity")["command"], "run dispatch")
        self.set_meta("last_activity", {"at": T0, "command": "marker"})
        self.watch(unit, "--stall-after", "999999999")
        self.assertEqual(self.meta("last_activity")["command"], "marker")  # watching is not agent activity

    def test_a_failing_command_is_not_a_heartbeat(self):
        self.set_meta("last_activity", {"at": T0, "command": "marker"})
        self.run_cli("opp", "get", expect=2)  # usage error
        self.assertEqual(self.meta("last_activity")["command"], "marker")


class WatchTests(WatchBase):
    def test_another_sessions_work_does_not_hide_a_stalled_agent(self):
        unit = self.dispatch()
        self.age(unit)
        self.run_cli("run", "dispatch", "--run-id", "OTHER", "--agent", "outreach")
        self.assertEqual(self.watch(unit)["state"], "stalled")

    def test_unknown_unit_is_a_usage_error(self):
        r = self.run_cli("run", "watch", "--unit", "U-nope", "--timeout", "0", expect=2)
        self.assertIn("unknown unit", r["error"])
        self.run_cli("run", "handback", "--unit", "U-nope", expect=2)

    def test_running_agent_is_never_reported_as_stalled(self):
        unit = self.dispatch()
        r = self.watch(unit)
        self.assertEqual(r["state"], "running")
        self.assertLess(r["idle_s"], 60)
        self.assertIn("Never stop an agent", r["action"])
        self.assertIn("outreach", r["line"])
        self.assertNotIn("abort_phase", r)

    def test_handback_ends_the_watch(self):
        unit = self.dispatch()
        h = self.run_cli("run", "handback", "--unit", unit)
        self.assertTrue(h["ok"])
        r = self.watch(unit)
        self.assertEqual(r["state"], "returned")
        self.assertIn("Do not stop it", r["action"])
        self.assertEqual(self.run_cli("run", "handback", "--unit", unit)["handback_at"], h["handback_at"])  # idempotent

    def test_handback_wins_over_a_long_idle_time(self):
        unit = self.dispatch()
        self.run_cli("run", "handback", "--unit", unit)
        self.age(unit)
        self.assertEqual(self.watch(unit)["state"], "returned")

    def test_no_cli_call_for_the_stall_window_is_stalled(self):
        unit = self.dispatch()
        self.age(unit)
        r = self.watch(unit)
        self.assertEqual(r["state"], "stalled")
        self.assertEqual(r["consecutive_stalls"], 1)
        self.assertFalse(r["abort_phase"])
        self.assertIn("TaskStop", r["action"])
        self.assertEqual(self.watch(unit)["consecutive_stalls"], 1)  # the same unit is counted once

    def test_recent_cli_activity_keeps_an_old_unit_alive(self):
        unit = self.dispatch()
        u = self.meta("unit:" + unit)
        u["started_at"] = "2020-01-01T00:00:00Z"
        self.set_meta("unit:" + unit, u)
        self.run_cli("opp", "list")  # the agent just did something
        r = self.watch(unit)
        self.assertEqual(r["state"], "running")
        self.assertEqual(r["last_command"], "opp list")

    def test_second_stalled_unit_in_a_row_aborts_the_phase_and_a_handback_resets_it(self):
        a = self.dispatch()
        self.age(a)
        self.assertFalse(self.watch(a)["abort_phase"])
        b = self.dispatch()
        self.age(b)
        r = self.watch(b)
        self.assertTrue(r["abort_phase"])
        self.assertIn("finish `partial`", r["action"])
        c = self.dispatch()
        self.run_cli("run", "handback", "--unit", c)
        d = self.dispatch()
        self.age(d)
        self.assertEqual(self.watch(d)["consecutive_stalls"], 1)

    def test_progress_reports_each_event_once_with_reasons(self):
        unit = self.dispatch("job-pipeline")
        jid = self.job(1, description="US residents only.")
        self.run_cli("skip", "record", json={"job_id": jid, "run_id": RUN, "code": "SKIPPED_GEO_RESTRICTED", "phase": "qualification",
                                             "reason": "residence in US required", "quote": "US residents only"})
        ok = self.job(2)
        self.qualify(ok)
        self.start(ok)
        self.fin(ok, "app", app=self.submitted(ok))
        self.assertEqual(self.run_cli("run", "watch", "--unit", self.dispatch(), "--timeout", "0")["state"], "running")  # quiet by default
        r = self.watch(unit, "--progress")
        self.assertEqual(r["state"], "progress")
        self.assertEqual(len(r["events"]), 2)
        self.assertIn("geo restricted (residence in US required)", r["events"][0])
        self.assertIn("Emp1 - Frontend Engineer 1", r["events"][0])
        self.assertTrue(r["events"][1].startswith("APPLIED to Emp2"))
        self.assertEqual((r["unit_totals"]["applied"], r["unit_totals"]["skipped"]), (1, 1))
        self.assertEqual(r["run_totals"]["applied"], 1)
        self.assertIn("1 applied, 1 skipped", r["line"])
        again = self.watch(unit)
        self.assertEqual((again["state"], again["events"]), ("running", []))  # nothing is reported twice
        self.assertEqual(again["unit_totals"]["applied"], 1)  # totals still cover the whole unit

    def test_events_of_other_runs_and_before_the_unit_are_not_reported(self):
        early = self.job(1)
        self.run_cli("skip", "record", json={"job_id": early, "run_id": RUN, "code": "SKIPPED_VACANCY_CLOSED", "phase": "qualification"})
        unit = self.dispatch("job-pipeline")
        other = self.job(2)
        self.run_cli("skip", "record", json={"job_id": other, "run_id": "R-other", "code": "SKIPPED_VACANCY_CLOSED", "phase": "qualification"})
        r = self.watch(unit)
        self.assertEqual((r["state"], r["events"]), ("running", []))

    def test_parked_job_is_reported_as_waiting_on_the_user(self):
        unit = self.dispatch("job-pipeline")
        jid = self.job(1)
        self.qualify(jid)
        self.start(jid)
        form = {"fields": [{"label": "Favourite colour", "required": True, "kind": "text"}]}
        ev = self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": form}, expect=None)
        self.fin(jid, "park", park={"form": form, "evaluation": ev})
        r = self.watch(unit)
        self.assertEqual(r["unit_totals"]["parked"], 1)
        self.assertIn("needs your answer", r["events"][0])
        self.assertIn("1 waiting on your answers", r["line"])

    def test_watch_blocks_until_the_timeout_then_returns_running(self):
        from jobsearch_lib import watch as watchmod
        unit = self.dispatch()
        import sqlite3
        conn = sqlite3.connect(self.env.db_path)
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None
        naps = []
        try:
            r = watchmod.watch(conn, unit, timeout=1, sleep=lambda s: naps.append(s) or __import__("time").sleep(0.3))
        finally:
            conn.close()
        self.assertEqual(r["state"], "running")
        self.assertGreaterEqual(len(naps), 2)

    def test_run_finish_drops_the_watchdog_state(self):
        unit = self.dispatch()
        self.run_cli("run", "finish", "--run-id", RUN, "--status", "partial")
        self.assertIsNone(self.meta("unit:" + unit))


class RunNextUnitTests(WatchBase):
    def nxt(self):
        return self.run_cli("run", "next", "--mode", "run", "--run-id", RUN)

    def test_run_next_issues_a_unit_and_settled_jobs_are_reported_but_still_watched(self):
        a, b = self.job(1), self.job(2)
        u = self.nxt()
        self.assertEqual(u["action"], "triage")
        self.assertTrue(u["unit_id"].startswith("U-"))
        r = self.watch(u["unit_id"])
        self.assertEqual((r["state"], r["jobs_settled"]), ("running", False))
        for jid in (a, b):
            self.run_cli("skip", "record", json={"job_id": jid, "run_id": RUN, "code": "SKIPPED_VACANCY_CLOSED", "phase": "qualification"})
        r = self.watch(u["unit_id"])
        # every job has its outcome, but the agent has not handed back: it is still watched, so a hang while it finishes is caught
        self.assertEqual((r["state"], r["jobs_settled"]), ("running", True))
        self.assertIn("agent finishing", r["line"])
        self.assertIn("Never stop an agent in this state", r["action"])
        self.run_cli("run", "handback", "--unit", u["unit_id"])
        self.assertEqual(self.watch(u["unit_id"])["state"], "returned")

    def test_source_unit_gets_a_unit_id_too(self):
        u = self.nxt()
        self.assertEqual(u["action"], "source")
        self.assertTrue(u["unit_id"].startswith("U-"))

    def test_off_discipline_backlog_jobs_are_skipped_without_a_dispatch(self):
        sec = self.job(1, title="Staff Security Engineer")
        ml = self.job(2, title="Machine Learning Scientist")
        fe = self.job(3, title="Senior Frontend Engineer")
        generic = self.job(4, title="Software Engineer, Payments")
        scored = self.job(5, title="Security Engineer", technical_fit="0.8")  # an agent already judged it a fit: never overruled
        u = self.nxt()
        self.assertEqual(u["triaged"]["skipped"], 2)
        self.assertIn("without a browser", u["triaged"]["line"])
        self.assertEqual(set(u["job_ids"]), {fe, generic, scored})
        for jid in (sec, ml):
            o = self.opp(jid)["opportunity"]
            self.assertEqual(o["status"], "SKIPPED")
        sk = self.env.sql("SELECT code, phase, reason FROM skipped_items WHERE job_id=?", (sec,))[0]
        self.assertEqual((sk["code"], sk["phase"]), ("SKIPPED_TECHNICAL_MISMATCH", "qualification"))
        self.assertIn("names a security role", sk["reason"])
        self.assertIn("requalify", sk["reason"])
        self.assertNotIn("triaged", self.nxt())  # nothing left to triage

    def test_requalify_brings_title_skips_back_once_a_cv_covers_the_title(self):
        import os
        sec = self.job(1, title="Staff Security Engineer")
        self.nxt()
        self.assertEqual(self.opp(sec)["opportunity"]["status"], "SKIPPED")
        self.assertEqual(self.run_cli("requalify")["requeued_by_title"], [])  # nothing changed in the config
        path = os.path.join(self.env.ws, "job-search-config", "cv-selection.json")
        with open(path) as fh:
            sel = json.load(fh)
        first = sorted(sel["cvs"])[0]
        sel["cvs"][first].setdefault("category_titles", []).append(r"\bsecurity\b")
        with open(path, "w") as fh:
            json.dump(sel, fh)
        self.assertEqual(self.run_cli("requalify", "--dry-run")["requeued_by_title"], [sec])
        self.assertEqual(self.opp(sec)["opportunity"]["status"], "SKIPPED")  # dry run
        self.assertEqual(self.run_cli("requalify")["requeued_by_title"], [sec])
        self.assertEqual(self.opp(sec)["opportunity"]["status"], "NEW")

    def test_backlog_serves_the_closest_titles_first(self):
        vague = self.job(1, title="Engineer")
        mid = self.job(2, title="Software Engineer")
        best = self.job(3, title="Senior Frontend Engineer (React)")
        q = self.job(4, title="Engineer II")
        self.qualify(q)
        self.assertEqual(self.nxt()["job_ids"], [q])  # QUALIFIED and unapplied always first
        ids = self.nxt()["job_ids"]
        sel = cvmod.load_selection(self.env.ws)
        score = lambda t: max(cvmod.score_cvs(t, "", None, selection=sel)[0].values())  # noqa: E731
        self.assertGreater(score("Senior Frontend Engineer (React)"), score("Engineer"))
        self.assertLess(ids.index(best), ids.index(vague) if vague in ids else 99)
        self.assertEqual(ids[0], best)


class VerifyOutcomeTests(WatchBase):
    def test_verify_explains_each_job_and_the_run_so_far(self):
        ok = self.job(1)
        self.qualify(ok)
        self.start(ok)
        self.fin(ok, "app", app=self.submitted(ok))
        geo = self.job(2, description="Applicants must be located in the United States.")
        self.qualify(geo, geo={"work_mode": "remote", "requires_residence_in": ["US"],
                               "residence_requirement_quote": "Applicants must be located in the United States"})
        retry = self.job(3)
        self.qualify(retry)
        self.start(retry)
        self.fin(retry, "skip", skip={"code": "SKIPPED_ATTACHMENT_FAILED", "reason": "upload widget rejected the file"})
        unit = {"action": "job", "job_ids": [ok, geo, retry]}
        r = self.run_cli("run", "verify", "--mode", "run", "--run-id", RUN, json={"unit": unit, "summary": {}})
        out = "\n".join(r["outcomes"])
        self.assertIn("APPLIED: Emp1 - Frontend Engineer 1", out)
        self.assertIn("SKIPPED: Emp2 - Frontend Engineer 2 (geo restricted: residence in US required", out)
        self.assertIn("RETRY LATER: Emp3 - Frontend Engineer 3 (attachment failed: upload widget rejected the file)", out)
        self.assertEqual(r["run_totals"]["applied"], 1)
        self.assertEqual(r["run_totals"]["skipped"], 1)  # the transient skip is not a rejection
        self.assertTrue(r["progress"].startswith("run so far: 1 applied, 1 skipped"))
        self.assertEqual(r["line"], "listings 0, qualified 0, applied 0")  # unchanged contract
