"""Backlog handling in `run next` and `skip record`: descriptions fetched over HTTP before a dispatch, a fresh source after a
run of backlog units with no application, and the cap on repeated form-load failures."""
from unittest import mock

from tests.helpers import T0  # noqa: F401  (also puts scripts/ on sys.path)
from tests.test_jobflow import FlowBase
from tests.test_prefetch import BASE, detail, today

from jobsearch_lib import fetch, jobflow  # noqa: E402

RUN = "R1"


class BacklogBase(FlowBase):
    def nxt(self, **kw):
        return self.run_cli("run", "next", "--mode", "run", "--run-id", RUN, **kw)

    def status(self, jid):
        return self.opp(jid)["opportunity"]["status"]

    def skip(self, jid, code="SKIPPED_TECHNICAL_MISMATCH", phase="qualification", run_id=RUN):
        return self.run_cli("skip", "record", json={"job_id": jid, "run_id": run_id, "code": code, "phase": phase, "reason": "test"})


class BackfillTests(BacklogBase):
    def setUp(self):
        super().setUp()
        self.pages, self.calls = {}, []
        for target, value in ((fetch, ("get", self._get)), (fetch, ("DELAY_S", 0))):
            p = mock.patch.object(target, *value)
            p.start()
            self.addCleanup(p.stop)
        self.env.sql("UPDATE sources SET extra_json=? WHERE id='globalboard'", ('{"fetch": "http_jsonld"}',))

    def _get(self, url, *a, **k):
        self.calls.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is None:
            raise fetch.FetchError("HTTP 404 for %s" % url, 404)
        return page

    def stored(self, n, page="ok", **kw):
        """A NEW job as an HTTP crawl stored it before descriptions were kept; `page` is what its board URL serves now."""
        url = "%s/jobs/frontend-engineer-emp%d-%08x" % (BASE, n, n)
        if page == "ok":
            self.pages[url] = detail(employer="Emp%d" % n, title="Frontend Engineer %d" % n, datePosted=today(1),
                                     description="<p>Build <b>Angular</b> UIs &amp; APIs.</p><ul><li>TypeScript</li></ul>")
        elif page is not None:
            self.pages[url] = page
        return self.job(n, job_url=url, description="", **kw)

    def test_a_stored_job_gets_its_description_before_it_is_dispatched(self):
        jid = self.stored(1)
        u = self.nxt(offline=False)
        self.assertEqual((u["action"], u["job_ids"]), ("job", [jid]))
        self.assertEqual(u["backfilled"]["described"], 1)
        self.assertIn("without a browser", u["backfilled"]["line"])
        o = self.opp(jid)["opportunity"]
        self.assertEqual(o["status"], "NEW")
        self.assertIn("Build Angular UIs & APIs.", o["description"])
        self.assertNotIn("<", o["description"])
        self.assertEqual(len(self.calls), 1)

    def test_a_vacancy_the_board_no_longer_serves_is_closed_and_replaced(self):
        gone = self.stored(1, page=None)
        expired = self.stored(2, page=detail(employer="Emp2", title="Frontend Engineer 2", validThrough="2020-01-01", description="<p>x</p>"))
        live = [self.stored(3), self.stored(4)]
        u = self.nxt(offline=False)
        self.assertEqual(sorted(u["job_ids"]), sorted(live))  # the two dead ones never reach an agent; the live ones fill the unit
        self.assertEqual({c["job_id"] for c in u["backfilled"]["closed"]}, {gone, expired})
        self.assertEqual(u["backlog_remaining"], 0)
        for jid in (gone, expired):
            self.assertEqual(self.status(jid), "SKIPPED")
        rows = self.env.sql("SELECT code, phase, transient FROM skipped_items ORDER BY id")
        self.assertEqual([(r["code"], r["phase"], r["transient"]) for r in rows], [("SKIPPED_VACANCY_CLOSED", "qualification", 0)] * 2)

    def test_an_unreadable_page_leaves_the_job_for_the_agent(self):
        a = self.stored(1, page=fetch.FetchError("HTTP 503", 503))
        b = self.stored(2, page="<html>no structured data</html>")
        c = self.stored(3, page=RuntimeError("boom"))
        u = self.nxt(offline=False)
        self.assertEqual(u["job_ids"], [a, b, c])
        self.assertEqual((u["backfilled"]["described"], u["backfilled"]["unreadable"], u["backfilled"]["closed"]), (0, 3, []))
        for jid in (a, b, c):
            o = self.opp(jid)["opportunity"]
            self.assertEqual((o["status"], o["description"] or ""), ("NEW", ""))

    def test_a_page_about_another_vacancy_neither_describes_nor_closes_the_job(self):
        # review regression: a redirect or "similar jobs" page serves some other JobPosting
        a = self.stored(1, page=detail(employer="TotallyDifferentCo", title="Senior Backend Java Engineer", description="<p>OTHER JOB</p>"))
        b = self.stored(2, page=detail(employer="Emp2", title="Senior Backend Java Engineer", validThrough="2020-01-01", description="<p>OTHER</p>"))
        u = self.nxt(offline=False)
        self.assertEqual(sorted(u["job_ids"]), sorted([a, b]))
        self.assertEqual((u["backfilled"]["described"], u["backfilled"]["closed"], u["backfilled"]["unreadable"]), (0, [], 2))
        for jid in (a, b):
            o = self.opp(jid)["opportunity"]
            self.assertEqual((o["status"], o["description"] or ""), ("NEW", ""))

    def test_a_job_picked_up_elsewhere_during_the_fetch_is_left_alone(self):
        jid = self.stored(1, page=None)  # the board answers 404 ...
        real = self._get

        def racing_get(url, *a, **k):  # ... but another session started applying while the request was in flight
            self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (jid,))
            return real(url, *a, **k)
        with mock.patch.object(fetch, "get", racing_get):
            self.nxt(offline=False)
        self.assertEqual(self.status(jid), "APPLYING")
        self.assertEqual(self.env.sql("SELECT count(*) n FROM skipped_items")[0]["n"], 0)

    def test_a_note_someone_wrote_is_kept(self):
        mine, crawl = self.stored(1, notes="IMPORTANT: referred by a friend"), self.stored(2, notes="prefetch: JSON-LD facts only")
        self.nxt(offline=False)
        self.assertEqual(self.opp(mine)["opportunity"]["notes"], "IMPORTANT: referred by a friend")
        self.assertTrue(self.opp(mine)["opportunity"]["description"])
        self.assertIn("description fetched over HTTP", self.opp(crawl)["opportunity"]["notes"])

    def test_nothing_is_fetched_when_it_is_not_needed(self):
        described = self.job(1)                                       # already has a description
        other_board = self.stored(2, source_id="workafro")            # not an HTTP board: its pages need the browser
        qualified = self.stored(3)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (qualified,))
        u = self.nxt(offline=False)
        self.assertEqual(sorted(u["job_ids"]), sorted([described, other_board, qualified]))
        self.assertNotIn("backfilled", u)
        self.assertEqual(self.calls, [])

    def test_offline_never_touches_the_network(self):
        jid = self.stored(1)
        u = self.nxt()
        self.assertEqual(u["job_ids"], [jid])
        self.assertEqual(self.calls, [])

    def test_one_call_spends_a_bounded_number_of_requests(self):
        ids = [self.stored(n, page=None) for n in range(1, 10)]  # nine dead vacancies
        u = self.nxt(offline=False)
        self.assertEqual(len(self.calls), jobflow.BACKFILL_MAX_FETCHES)
        self.assertEqual(len(u["backfilled"]["closed"]), jobflow.BACKFILL_MAX_FETCHES)
        closed = {c["job_id"] for c in u["backfilled"]["closed"]}
        self.assertEqual(set(u["job_ids"]), set(ids) - closed)  # the rest go out unchecked, as before


class FreshSourceTests(BacklogBase):
    def dry_unit(self):
        u = self.nxt()
        self.assertEqual(u["action"], "job", u)
        for jid in u["job_ids"]:
            self.skip(jid)
        return u

    def test_a_fresh_source_gets_a_turn_after_three_backlog_units_without_an_application(self):
        for n in range(1, 16):
            self.job(n)
        for _ in range(jobflow.DRY_BACKLOG_UNITS):
            self.assertNotIn("interleaved", self.dry_unit())
        u = self.nxt()
        self.assertEqual(u["action"], "source")
        self.assertEqual((u["interleaved"]["dry_backlog_units"], u["interleaved"]["backlog_remaining"]), (3, 6))
        self.assertIn("no application", u["interleaved"]["line"])
        self.assertTrue(u["unit_id"].startswith("U-"))
        self.assertEqual(self.dry_unit()["backlog_remaining"], 3)  # then back to the stored jobs

    def test_an_application_or_a_parked_job_resets_the_count(self):
        for n in range(1, 22):
            self.job(n)
        self.dry_unit()
        self.dry_unit()
        u = self.nxt()
        for jid in u["job_ids"][1:]:
            self.skip(jid)
        self.env.sql("UPDATE opportunities SET status='APPLIED', application_status='SUBMITTED' WHERE job_id=?", (u["job_ids"][0],))
        self.assertEqual(self.dry_unit()["action"], "job")  # 2 dry + 1 productive: the backlog keeps its turn
        u = self.nxt()
        self.env.sql("UPDATE opportunities SET status='NEEDS_INPUT' WHERE job_id=?", (u["job_ids"][0],))
        self.assertEqual(self.nxt()["action"], "job")

    def test_the_backlog_keeps_going_when_no_source_is_available(self):
        for n in range(1, 16):
            self.job(n)
        self.env.sql("UPDATE sources SET status='skipped'")
        for _ in range(4):
            u = self.dry_unit()
            self.assertNotIn("interleaved", u)

    def test_a_transient_failure_counts_as_dry_and_other_runs_do_not_count(self):
        for n in range(1, 13):
            self.job(n)
        for _ in range(3):
            self.nxt()  # jobs left untouched (agent failed): nothing applied
        self.assertEqual(self.nxt()["action"], "source")
        other = self.run_cli("run", "next", "--mode", "run", "--run-id", "R2")
        self.assertEqual(other["action"], "job")  # the count belongs to the run


class RetryCapTests(BacklogBase):
    def applying(self, n=1):
        jid = self.job(n)
        self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (jid,))
        return jid

    def test_a_form_that_fails_to_load_in_two_runs_stops_being_retried(self):
        jid = self.applying()
        r = self.skip(jid, "SKIPPED_FORM_EXTRACTION_UNVERIFIED", "application", "R1")
        self.assertEqual((r["transient"], r["retry_exhausted"], self.status(jid)), (True, False, "QUALIFIED"))
        r = self.skip(jid, "SKIPPED_FORM_EXTRACTION_UNVERIFIED", "application", "R1")  # same run again: still one run
        self.assertTrue(r["transient"])
        self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (jid,))
        r = self.skip(jid, "SKIPPED_FORM_EXTRACTION_UNVERIFIED", "application", "R2")
        self.assertEqual((r["transient"], r["retryable"], r["retry_exhausted"], self.status(jid)), (False, False, True, "SKIPPED"))
        row = self.env.sql("SELECT reason, transient FROM skipped_items WHERE run_id='R2'")[0]
        self.assertEqual(row["transient"], 0)
        self.assertIn("failed the same way in 2 runs", row["reason"])
        self.assertEqual(self.run_cli("job", "check", json={"urls": [self.opp(jid)["opportunity"]["job_url"]]})["action"], "skip")
        rep = self.run_cli("report", "--mode", "run", "--run-id", "R2")
        self.assertEqual([h["job_id"] for h in rep["manual_handoff"]], [jid])
        self.assertEqual(self.run_cli("report", "--mode", "run", "--run-id", "R1")["manual_handoff"], [])

    def test_upload_failures_are_capped_too_but_environment_failures_never_are(self):
        jid = self.applying(1)
        self.skip(jid, "SKIPPED_ATTACHMENT_FAILED", "application", "R1")
        self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (jid,))
        self.assertTrue(self.skip(jid, "SKIPPED_ATTACHMENT_FAILED", "application", "R2")["retry_exhausted"])
        other = self.applying(2)
        for run in ("R1", "R2", "R3"):
            self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (other,))
            r = self.skip(other, "SKIPPED_BROWSER_UNAVAILABLE", "application", run)
            self.assertEqual((r["transient"], r["retry_exhausted"], self.status(other)), (True, False, "QUALIFIED"), run)

    def test_an_email_attachment_failure_does_not_count_towards_the_form_cap(self):
        # review regression: outreach-phase SKIPPED_ATTACHMENT_FAILED is Gmail's, not the application form's
        jid = self.applying()
        self.skip(jid, "SKIPPED_ATTACHMENT_FAILED", "outreach", "R1")
        self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (jid,))
        r = self.skip(jid, "SKIPPED_ATTACHMENT_FAILED", "application", "R2")
        self.assertEqual((r["transient"], r["retry_exhausted"], self.status(jid)), (True, False, "QUALIFIED"))
        r = self.skip(jid, "SKIPPED_ATTACHMENT_FAILED", "outreach", "R3")
        self.assertEqual((r["transient"], r["retry_exhausted"]), (True, False))  # and an outreach skip is never capped itself

    def test_a_different_failure_in_the_second_run_starts_its_own_count(self):
        jid = self.applying()
        self.skip(jid, "SKIPPED_ATTACHMENT_FAILED", "application", "R1")
        self.env.sql("UPDATE opportunities SET status='APPLYING' WHERE job_id=?", (jid,))
        r = self.skip(jid, "SKIPPED_FORM_EXTRACTION_UNVERIFIED", "application", "R2")
        self.assertEqual((r["transient"], r["retry_exhausted"]), (True, False))
