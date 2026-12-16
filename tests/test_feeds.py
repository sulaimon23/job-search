"""Job sites read as data inside `run next` (feeds.py): every reader on a trimmed sample, what is stored and in which order, and that a
failing feed, a hanging employer's board or a dead connection costs nothing but itself."""
import json
from unittest import mock

from tests.helpers import BaseCase, REPO  # also puts scripts/ on sys.path

from jobsearch_lib import ats, feeds, fetch, jobflow, ops, registry, roles  # noqa: E402
from jobsearch_lib.ctx import Ctx  # noqa: E402

RUN = "R1"
ENV = {"software": True, "queries": ["frontend"], "conf": {}, "name": "Acme", "conn": None, "late": lambda: False}
WORKABLE = {"id": "5da3kQ2vXr7mN8pZ", "url": "https://jobs.workable.com/view/5da3kQ2vXr7mN8pZ/frontend-engineer", "title": "Frontend Engineer", "state": "published",
            "description": "<p>Build UIs</p>", "requirementsSection": "<ul><li>React</li></ul>", "locations": ["TELECOMMUTE", "Lisbon, Portugal"],
            "workplace": "remote", "company": {"title": "Acme"}, "created": "2026-12-01"}
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><title>Acme: Senior Frontend Engineer &amp; Lead</title><region><![CDATA[Anywhere in the World]]></region><description><![CDATA[<p>Build <b>UIs</b></p>]]></description>
<link>https://weworkremotely.com/remote-jobs/acme-fe?utm=1</link><guid>https://weworkremotely.com/remote-jobs/acme-fe</guid><pubDate>Mon, 01 Dec 2026</pubDate></item>
</channel></rss>"""
SAMPLES = {  # type -> (conf, step, answer, (url, title, employer, location contained))
    "remoteok": ({}, "all", [{"legal": "notice"}, {"url": "https://remoteok.com/remote-jobs/1", "position": "Frontend Engineer", "company": "Acme", "location": "Worldwide",
                                                   "description": "<p>UIs</p>", "salary_min": 0, "salary_max": 0}], ("https://remoteok.com/remote-jobs/1", "Worldwide")),
    "remotive": ({}, "all", {"jobs": [{"url": "https://remotive.com/remote-jobs/1", "title": "Frontend Engineer", "company_name": "Acme",
                                       "candidate_required_location": "Europe", "description": "x"}]}, ("https://remotive.com/remote-jobs/1", "Europe")),
    "jobicy": ({}, "dev", {"jobs": [{"url": "https://jobicy.com/jobs/1", "jobTitle": "Frontend Engineer", "companyName": "Acme", "jobGeo": "UK",
                                     "jobDescription": "x"}]}, ("https://jobicy.com/jobs/1", "UK")),
    "himalayas": ({}, "frontend", {"jobs": [{"applicationLink": "https://himalayas.app/companies/acme/jobs/fe", "title": "Frontend Engineer", "companyName": "Acme",
                                             "locationRestrictions": [], "description": "x"}]}, ("https://himalayas.app/companies/acme/jobs/fe", "Worldwide")),
    "workingnomads": ({}, "all", [{"url": "https://www.workingnomads.com/job/go/1/", "title": "Frontend Engineer", "company_name": "Acme", "location": "Europe",
                                   "description": "x"}], ("https://www.workingnomads.com/job/go/1/", "Europe")),
    "landingjobs": ({}, "page 1", [{"url": "https://landing.jobs/at/acme/frontend-engineer", "title": "Frontend Engineer", "remote": True, "role_description": "x",
                                    "locations": [{"city": "Lisbon", "country_code": "PT"}]}], ("https://landing.jobs/at/acme/frontend-engineer", "Lisbon, PT")),
    "arbeitnow": ({}, "page 1", {"data": [{"url": "https://www.arbeitnow.com/jobs/1", "title": "Frontend Engineer", "company_name": "Acme", "location": "Berlin", "remote": True},
                                          {"url": "https://www.arbeitnow.com/jobs/2", "title": "Koch", "company_name": "B", "location": "Bonn", "remote": False}]},
                  ("https://www.arbeitnow.com/jobs/1", "Berlin")),
    "workable": ({}, "frontend", {"jobs": [WORKABLE, {"title": None}]}, (WORKABLE["url"], "Lisbon")),
    "employer": ({"ats": "greenhouse", "org": "acme"}, "all", {"jobs": [{"id": 12345, "title": "Frontend Engineer", "company_name": "Acme", "location": {"name": "Remote"}}]},
                 ("https://job-boards.greenhouse.io/acme/jobs/12345", "Remote")),
}


class ReaderTests(BaseCase):
    def read(self, typ, answer, conf=None, step="all"):
        text = answer if isinstance(answer, str) else json.dumps(answer)
        with mock.patch.object(fetch, "get", lambda url, **k: text), mock.patch.object(fetch, "DELAY_S", 0):
            return feeds.READERS[typ][1](dict(ENV, conf=conf or {}), step)

    def test_every_reader_gives_a_complete_card(self):
        for typ, (conf, step, answer, (url, place)) in SAMPLES.items():
            with self.subTest(typ):
                cards = self.read(typ, answer, conf, step)
                self.assertEqual([(c["url"], c["title"], c["employer"]) for c in cards], [(url, "Frontend Engineer", "Acme")])
                self.assertIn(place, cards[0]["location"])

    def test_rss(self):
        c, = self.read("weworkremotely", RSS, step="remote-front-end-programming-jobs")
        self.assertEqual((c["url"], c["title"], c["employer"], c["location"], c["description"]),
                         ("https://weworkremotely.com/remote-jobs/acme-fe", "Senior Frontend Engineer & Lead", "Acme", "Anywhere in the World", "Build UIs"))

    def test_lever_and_ashby_boards(self):
        lever = [{"id": "x", "text": "Frontend Engineer", "hostedUrl": "https://jobs.lever.co/acme/7c9e6679-7425-40de-944b-e07fc1f90ae7", "categories": {"location": "Remote"},
                  "descriptionPlain": "Build UIs"}]
        c, = self.read("employer", lever, {"ats": "lever", "org": "acme"})
        self.assertEqual((c["title"], c["employer"], c["location"]), ("Frontend Engineer", "Acme", "Remote"))
        ashby = {"jobs": [{"title": "Frontend Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/7c9e6679-7425-40de-944b-e07fc1f90ae7", "location": "Remote", "isListed": True,
                           "secondaryLocations": [{"location": "Berlin"}], "descriptionHtml": "<p>UIs</p>"}, {"title": "Hidden", "isListed": False}]}
        c, = self.read("employer", ashby, {"ats": "ashby", "org": "acme"})
        self.assertEqual((c["title"], c["location"], c["description"]), ("Frontend Engineer", "Remote; Berlin", "UIs"))

    def test_an_empty_list_is_an_answer_and_anything_else_an_error(self):
        for typ, (conf, step, answer, _want) in SAMPLES.items():
            empty = [] if isinstance(answer, list) else {k: [] for k in answer}
            with self.subTest(typ):
                self.assertEqual(self.read(typ, empty, conf, step), [])
                for bad in ({"message": "gone"}, "<html>Just a moment...</html>", {k: "x" for k in answer} if isinstance(answer, dict) else "null"):
                    with self.assertRaises(feeds.FeedError):
                        self.read(typ, bad, conf, step)
        with self.assertRaises(feeds.FeedError):
            self.read("weworkremotely", "<html>Just a moment...</html>")

    def test_the_registry_names_only_known_readers(self):
        with open(REPO + "/registry/job-sources.json", encoding="utf-8") as fh:
            conf = {s["id"]: s["feed"] for s in json.load(fh)["sources"] if s.get("feed")}
        self.assertGreaterEqual(len(conf), 15)
        for sid, f in conf.items():
            self.assertIn(f["type"], feeds.READERS, sid)
            if f["type"] in ("employer", "known_boards"):
                self.assertIn(f["ats"], ("greenhouse", "lever", "ashby"), sid)
            if f["type"] == "employer":
                self.assertTrue(f["org"], sid)


class SweepBase(BaseCase):
    """Two feeds, "one" (remotive) and "two" (jobicy), next to the fixture's browser sources. ``pages``: part of the address -> answer."""

    def setUp(self):
        super().setUp()
        self.pages, self.calls, self.now = {}, [], [0.0]
        for name, value in (("get", self._get), ("DELAY_S", 0)):
            p = mock.patch.object(fetch, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.ctx = Ctx(self.env.ws, self.env.reg)
        self.addCleanup(self.ctx.close)
        self.conn = self.ctx.conn
        self.feed("one", {"type": "remotive"})
        self.feed("two", {"type": "jobicy"})

    def feed(self, sid, conf):
        registry._upsert_source(self.conn, 1, sid, sid.title(), "job_board", "global", None, [], [], [], "", {"feed": conf})
        self.conn.commit()

    def _get(self, url, **k):
        self.calls.append(url)
        for part, answer in self.pages.items():
            if part in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, str) else json.dumps(answer)
        return json.dumps({"jobs": []})

    def jobs(self, *titles, **kw):
        return {"jobs": [dict({"url": "https://remotive.com/remote-jobs/%d" % (i + kw.get("at", 1)), "title": t, "company_name": kw.get("employer") or "Emp%d" % i,
                               "candidate_required_location": kw.get("place", "Worldwide"), "description": kw.get("text", "Text of %s" % t)}) for i, t in enumerate(titles)]}

    def sweep(self, run=RUN):
        return {r["id"]: r for r in feeds.sweep(self.ctx, run, None, clock=lambda: self.now[0])}

    def status(self, sid):
        return self.conn.execute("SELECT status FROM sources WHERE id=?", (sid,)).fetchone()[0]

    def stored(self):
        return [r["title"] for r in self.conn.execute("SELECT title FROM opportunities ORDER BY rowid")]


class SweepTests(SweepBase):
    def test_jobs_are_stored_and_the_feed_is_done_until_tomorrow(self):
        self.pages["remotive"] = self.jobs("Frontend Engineer", "Registered Nurse", "Marketing Cloud Assistant")
        r = self.sweep()
        self.assertEqual((r["one"]["stored"], r["one"]["finished"], self.status("one"), self.status("two")), (1, True, "done", "done"))
        self.assertEqual(self.stored(), ["Frontend Engineer"])  # another profession is counted, never stored
        self.assertEqual(self.sweep(), {})
        self.conn.execute("UPDATE sources SET updated_at='2026-01-01T00:00:00Z'")
        self.assertEqual(self.sweep("R2")["one"]["stored"], 0)  # read again, nothing new

    def test_a_failing_feed_is_blocked_and_the_other_is_read(self):
        for bad in ("<html>Just a moment</html>", {"jobs": "x"}, fetch.FetchError("HTTP 403", 403), RuntimeError("odd")):
            with self.subTest(str(bad)):
                self.conn.execute("UPDATE sources SET status='pending'")
                self.conn.execute("DELETE FROM source_progress")
                self.conn.execute("DELETE FROM dispatches")
                self.pages["remotive"] = bad
                r = self.sweep()
                self.assertTrue(r["one"]["error"])
                self.assertEqual((self.status("one"), self.status("two")), ("blocked", "done"))
                self.assertIn("one", feeds.line(list(r.values())))
                self.assertFalse(self.conn.execute("SELECT 1 FROM locks WHERE key LIKE 'source:%'").fetchone())

    def test_no_connection_is_no_feeds_fault(self):
        self.pages[""] = fetch.FetchError("URLError: no route to host")
        r = self.sweep()
        self.assertTrue(all(x["offline"] for x in r.values()))
        self.assertEqual((self.status("one"), self.status("two")), ("pending", "pending"))
        self.assertEqual(feeds.line(list(r.values())), "no network connection")

    def test_one_silent_feed_is_blocked_when_another_answers(self):
        self.pages["remotive"] = fetch.FetchError("timed out")
        self.sweep()
        self.assertEqual((self.status("one"), self.status("two")), ("blocked", "done"))

    def test_intake_is_limited_by_what_still_waits(self):
        self.pages["remotive"] = self.jobs(*["Frontend Engineer %d" % i for i in range(60)])
        self.assertEqual(self.sweep()["one"]["stored"], feeds.TURN_JOBS)
        self.assertEqual(self.sweep()["one"]["stored"], feeds.MIN_TURN_JOBS)
        self.assertNotIn("one", self.sweep())  # TURNS_PER_RUN
        self.conn.execute("UPDATE opportunities SET status='SKIPPED'")
        self.assertEqual(self.sweep("R2")["one"]["stored"], feeds.TURN_JOBS)  # continues where it was, nothing twice
        self.assertEqual(len(self.stored()), len(set(self.stored())))

    def test_the_candidates_own_place_comes_first(self):
        here, there, remote = (self.jobs("Frontend Engineer %s" % p, place=p, at=i, employer="E" + p)["jobs"][0] for i, p in enumerate(("Lagos, Nigeria", "Costa Mesa", "Remote")))
        self.pages["remotive"] = {"jobs": [there, remote, here]}
        self.sweep()
        self.assertEqual(self.stored(), ["Frontend Engineer Lagos, Nigeria", "Frontend Engineer Remote", "Frontend Engineer Costa Mesa"])  # an order, never a rejection

    def test_one_post_for_many_cities_is_one_job(self):
        def post(i, place, text="Same text"):
            return dict(self.jobs("Frontend Engineer", employer="Acme", place=place, text=text)["jobs"][0], url="https://jobs.workable.com/view/5da3kQ2vXr7mN8p%d/fe" % i)
        self.pages["remotive"] = {"jobs": [post(1, "Peru"), post(2, "Brazil"), post(3, "Chile", "Another team")]}
        self.sweep()
        self.assertEqual(len(self.stored()), 2)
        self.conn.execute("UPDATE sources SET updated_at='2026-01-01T00:00:00Z'")
        self.conn.execute("UPDATE opportunities SET status='SKIPPED'")
        self.pages["remotive"] = {"jobs": [post(4, "Mexico"), post(5, "Nigeria")]}
        self.sweep("R2")
        self.assertEqual([r["location"] for r in self.conn.execute("SELECT location FROM opportunities ORDER BY rowid")][2:], ["Nigeria"])  # never lost for the candidate's country

    def test_a_vacancy_applied_to_in_one_place_is_not_offered_for_another(self):
        for status in ("APPLIED", "UNCONFIRMED", "APPLYING", "QUALIFIED", "NEEDS_INPUT", "NEW"):
            with self.subTest(status):
                for table in ("opportunities", "opp_keys", "source_progress", "dispatches"):
                    self.conn.execute("DELETE FROM " + table)
                self.conn.execute("UPDATE sources SET status='pending'")
                jobs = [dict(self.jobs("Frontend Engineer", employer="Acme", place=p, text="Same text")["jobs"][0], url="https://jobs.workable.com/view/5da3kQ2vXr7mN8p%d/fe" % i)
                        for i, p in enumerate(("Peru", "Nigeria", "Worldwide"))]
                self.pages["remotive"] = {"jobs": jobs[:1]}
                self.sweep()
                self.conn.execute("UPDATE opportunities SET status=?", (status,))
                self.conn.execute("UPDATE sources SET updated_at='2026-01-01T00:00:00Z'")
                self.pages["remotive"] = {"jobs": jobs[1:]}
                self.sweep("R2")
                self.assertEqual(len(self.stored()), 1)

    def test_the_form_address_from_a_feed_identifies_the_job(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Frontend Engineer", "job_url": "https://board.example/jobs/1", "source_id": "globalboard"})["job_id"]
        gh = "https://job-boards.greenhouse.io/acme/jobs/4000001"
        self.pages["remotive"] = {"jobs": [dict(self.jobs("Frontend Engineer", employer="Acme")["jobs"][0], url=gh)]}
        self.assertEqual(self.sweep()["one"]["filled"], 1)
        self.assertEqual(ops.job_check(self.conn, {"urls": [gh], "employer": "Acme Inc Ltd", "title": "Another wording"})["job_id"], jid)

    def test_a_known_job_gets_its_missing_text(self):
        self.run_cli("opp", "upsert", json={"employer": "Emp0", "title": "Frontend Engineer", "job_url": "https://remotive.com/remote-jobs/1", "source_id": "globalboard"})
        self.pages["remotive"] = self.jobs("Frontend Engineer")
        r = self.sweep()
        self.assertEqual((r["one"]["stored"], r["one"]["filled"]), (0, 1))
        self.assertEqual(self.conn.execute("SELECT description FROM opportunities").fetchone()[0], "Text of Frontend Engineer")

    def test_a_decided_job_is_left_alone(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Emp0", "title": "Frontend Engineer", "job_url": "https://remotive.com/remote-jobs/1", "source_id": "globalboard"})["job_id"]
        self.conn.execute("UPDATE opportunities SET status='APPLIED' WHERE job_id=?", (jid,))
        self.pages["remotive"] = self.jobs("Frontend Engineer")
        self.assertEqual((self.sweep()["one"]["stored"], self.stored()), (0, ["Frontend Engineer"]))
        self.assertFalse(self.conn.execute("SELECT description FROM opportunities").fetchone()[0])

    def test_the_time_limit_stops_the_sweep_and_the_rest_comes_next(self):
        answer = self._get

        def slow(url, **k):
            self.now[0] += 50
            return answer(url, **k)
        with mock.patch.object(fetch, "get", slow):
            self.assertEqual(list(self.sweep()), ["one"])
            self.assertEqual(list(self.sweep()), ["two"])

    def test_a_feed_is_never_given_to_an_agent(self):
        self.conn.execute("UPDATE sources SET status='skipped' WHERE id NOT IN ('one','two')")
        self.assertIsNone(ops.source_next(self.conn, jobflow.SOURCE_KINDS)["source"])
        u = jobflow.next_unit(self.ctx, "run", RUN)
        self.assertNotEqual(u["action"], "source")

    def test_a_source_that_becomes_a_feed_starts_again(self):
        self.conn.execute("UPDATE sources SET status='skipped', note='Cloudflare' WHERE id='globalboard'")
        self.feed("globalboard", {"type": "remotive"})
        self.assertEqual(self.status("globalboard"), "pending")
        self.conn.execute("UPDATE sources SET status='skipped' WHERE id='globalboard'")
        self.feed("globalboard", {"type": "remotive"})
        self.assertEqual(self.status("globalboard"), "skipped")  # only once: a later decision stands

    def test_offline_reads_nothing(self):
        self.run_cli("run", "next", "--mode", "run", "--run-id", RUN)
        self.assertEqual(self.calls, [])


class KnownBoardTests(SweepBase):
    ORGS = ("aaa", "bbb", "ccc")

    def setUp(self):
        super().setUp()
        self.conn.execute("DELETE FROM sources WHERE id IN ('one','two')")
        self.feed("gh", {"type": "known_boards", "ats": "greenhouse"})
        for i, org in enumerate(self.ORGS):
            self.run_cli("opp", "upsert", json={"employer": org.upper(), "title": "Frontend Engineer", "job_url": "https://boards.greenhouse.io/%s/jobs/%d" % (org, 4000000 + i),
                                                "source_id": "globalboard", "status": "SKIPPED"})
            self.pages["/%s/" % org] = self.board(org, 1)

    def board(self, org, n):
        return {"jobs": [{"id": 5000000 + 1000 * self.ORGS.index(org) + i, "title": "Frontend Engineer %d" % i, "company_name": org.upper(), "location": {"name": "Remote"}} for i in range(n)]}

    def per_org(self):
        return {r[0]: r[1] for r in self.conn.execute("SELECT employer, count(*) FROM opportunities WHERE source_id='gh' GROUP BY employer")}

    def test_the_largest_employer_does_not_keep_the_others_waiting(self):
        self.pages["/aaa/"] = self.board("aaa", 100)
        self.sweep()
        self.assertEqual(self.per_org(), {"AAA": feeds.BOARD_JOBS, "BBB": 1, "CCC": 1})
        self.assertEqual(self.status("gh"), "done")

    def test_a_hanging_or_missing_board_does_not_hide_the_others(self):
        for bad in (fetch.FetchError("timed out"), fetch.FetchError("HTTP 404", 404)):
            with self.subTest(str(bad)):
                self.conn.execute("DELETE FROM source_progress")
                self.conn.execute("DELETE FROM opportunities WHERE source_id='gh'")
                self.conn.execute("DELETE FROM opp_keys WHERE job_id NOT IN (SELECT job_id FROM opportunities)")
                self.conn.execute("DELETE FROM dispatches")
                self.conn.execute("UPDATE sources SET status='pending' WHERE id='gh'")
                self.pages["/aaa/"] = bad
                self.sweep()
                self.assertEqual((self.per_org(), self.status("gh")), ({"BBB": 1, "CCC": 1}, "done"))

    def test_a_board_that_never_answers_does_not_stop_later_refreshes(self):
        self.feed("two", {"type": "jobicy"})  # answers, so the connection is fine
        self.pages["/ccc/"] = fetch.FetchError("no complete answer within 30 s")
        for day in range(3):
            self.pages["/aaa/"] = self.board("aaa", day + 1)
            for _turn in range(2):
                self.sweep("D%d" % day)
            self.assertEqual((self.status("gh"), self.per_org()["AAA"]), ("done", day + 1))
            self.conn.execute("UPDATE sources SET updated_at='2026-01-01T00:00:00Z'")

    def test_only_silent_boards_left_are_given_up_when_another_feed_answers(self):
        self.feed("two", {"type": "jobicy"})
        for org in self.ORGS:
            self.pages["/%s/" % org] = fetch.FetchError("timed out")
        self.sweep()
        self.sweep()
        self.assertEqual(self.status("gh"), "in_progress")  # two a sweep, and only when another site answered in it

    def test_the_old_address_form_of_a_known_vacancy_is_recognised(self):
        self.pages["/aaa/"] = {"jobs": [{"id": 4000000, "title": "Frontend Engineer", "company_name": "AAA", "location": {"name": "Remote"}}]}
        self.sweep()
        self.assertNotIn("AAA", self.per_org())

    def test_employers_with_their_own_source_or_excluded_are_left_out(self):
        self.feed("bbb-jobs", {"type": "employer", "ats": "greenhouse", "org": "bbb"})
        self.run_cli("dnc", "add", json={"employer": "CCC", "reason": "user"})
        self.assertEqual(list(feeds.known_boards(self.conn, "greenhouse")), ["aaa"])


class WorkableTests(BaseCase):
    def test_locate_and_parse(self):
        self.assertEqual(ats.locate(WORKABLE["url"])[0], "workable")
        self.assertFalse(ats.has_form(WORKABLE["url"]))
        self.assertTrue(ats.has_form("https://boards.greenhouse.io/acme/jobs/4000000"))
        j = ats.parse_workable(WORKABLE)
        self.assertEqual((j["title"], j["employer"], j["location"], j["form"]), ("Frontend Engineer", "Acme", "Lisbon, Portugal", None))
        self.assertIn("React", j["description"])

    def test_a_closed_or_odd_record(self):
        with self.assertRaises(ats.Closed):
            ats.parse_workable(dict(WORKABLE, state="archived"))
        for odd in (None, [], {}, {"title": ""}):
            with self.assertRaises(ats.AtsError):
                ats.parse_workable(odd)


class SearchTermTests(BaseCase):
    def test_the_same_search_in_other_words_is_one_query(self):
        self.assertEqual(roles.search_queries(["Frontend Engineer", "frontend", "Senior Front-End Developer", "react"]), ["frontend", "react"])

    def test_every_profession_gets_searches_within_the_limit(self):
        terms = ["Frontend %s Engineer" % x for x in "ABCDEFGHIJKL"] + ["Backend Engineer", "AI Engineer", "DevOps Engineer"]
        got = roles.search_queries(terms)
        self.assertEqual(len(got), roles.MAX_QUERIES)
        for word in ("backend", "ai", "devops", "frontend"):
            self.assertTrue(any(word in q.lower() for q in got), word)

    def test_different_titles_are_kept_while_there_is_room(self):
        terms = ["Data Engineer", "Data Scientist", "Data Analyst", "Machine Learning Engineer", "Machine Learning Scientist", "Software Engineer", "Software Architect",
                 "Backend Engineer", "QA Engineer", "Analytics Engineer", "Senior Software Engineer Payments"]
        got = roles.search_queries(terms)
        self.assertEqual({roles.query_key(q) for q in got}, {roles.query_key(t) for t in terms[:-1]})  # only the one that "Software Engineer" finds anyway

    def test_title_matches(self):
        self.assertTrue(roles.title_matches("Senior Angular Developer (m/f/d)", ["Angular Engineer"]))
        self.assertFalse(roles.title_matches("Product Manager", ["Product Engineer"]))
