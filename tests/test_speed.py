"""Screening over HTTP, batch triage, the live form command, attempt caps and `run step` (Dec 12 audit: repeats, slow and stuck agents)."""
import json
import os
from unittest import mock

from tests.helpers import T0  # noqa: F401  (also puts scripts/ on sys.path)
from tests.test_jobflow import FlowBase

from jobsearch_lib import ats, fetch, watch  # noqa: E402

RUN, OWNER = "R1", "R1:job-apply"
UID = "73a37f4c-02d9-40e4-a116-70507ed413b%d"
ASHBY = "https://jobs.ashbyhq.com/acme/" + UID
TEXT = "<p>We build billing tools with React and TypeScript.</p><p>Remote, anywhere in the world.</p>"


def entry(title, kind="String", required=True, values=None, **kw):
    f = dict({"title": title, "type": kind, "isDeactivated": False}, **kw)
    if values:
        f["selectableValues"] = [{"label": v, "value": v} for v in values]
    return {"isRequired": required, "field": f}


BASIC = [entry("Name"), entry("Email", "Email"), entry("Resume", "File")]


def ashby(*fields, **kw):
    jp = {"id": "x", "title": "Senior Frontend Engineer", "locationName": "Remote", "workplaceType": "Remote", "descriptionHtml": TEXT,
          "applicationForm": {"sections": [{"title": "", "fieldEntries": BASIC + list(fields)}]}}
    jp.update(kw)
    return json.dumps({"data": {"jobPosting": jp}})


class ParserTests(FlowBase):
    def test_locate_only_accepts_a_single_vacancy(self):
        self.assertEqual(ats.locate("https://job-boards.greenhouse.io/acme/jobs/4083940007?gh_src=x")[:3], ("greenhouse", "acme", "4083940007"))
        self.assertEqual(ats.locate("https://boards.greenhouse.io/embed/job_app?for=acme&token=4083940007")[:3], ("greenhouse", "acme", "4083940007"))
        self.assertEqual(ats.locate("https://jobs.lever.co/acme/%s/apply" % (UID % 1))[:2], ("lever", "acme"))
        self.assertEqual(ats.locate(ASHBY % 1 + "/application")[:2], ("ashby", "acme"))
        for u in ("https://jobs.ashbyhq.com/acme", "https://jobs.lever.co/acme", "https://boards.greenhouse.io/acme", "https://evil.example/jobs.lever.co/acme", "", None):
            self.assertIsNone(ats.locate(u), u)

    def test_greenhouse(self):
        q = lambda label, req, typ, values=(): {"label": label, "required": req, "fields": [{"type": typ, "name": "q", "values": [{"label": v} for v in values]}]}  # noqa: E731
        d = {"title": "Engineer", "location": {"name": "Remote US"}, "content": "&lt;p&gt;Use &amp;amp; love React&lt;/p&gt;", "education": "education_optional",
             "questions": [{"label": "Resume/CV", "required": True, "fields": [{"type": "input_file"}, {"type": "textarea"}]},
                           q("Are you in the US?", True, "multi_value_single_select", ["Yes", "No"]), q("Why us?", True, "textarea")],
             "location_questions": [q("Longitude", True, "input_hidden"), q("Location", True, "input_text")]}
        r = ats.parse_greenhouse(d)
        self.assertIn("Location: Remote US\n\nUse & love React", r["description"])
        self.assertEqual([(f["label"], f["kind"], f["options"]) for f in r["form"]["fields"]],
                         [("Resume/CV", "file", []), ("Are you in the US?", "select", ["Yes", "No"]), ("Why us?", "textarea", []), ("Location", "text", [])])
        self.assertFalse(r["form"]["partial"])
        self.assertTrue(ats.parse_greenhouse(dict(d, education="education_required"))["form"]["partial"])
        with self.assertRaises(ats.AtsError):
            ats.parse_greenhouse({"error": "x"})

    def test_lever_form(self):
        page = ('<form id="application-form"><ul><li class="application-question awli"><div class="application-label">LinkedIn profile</div><button type="button">x</button></li>'
                '<li class="application-question resume"><label><div class="application-label">Resume/CV </div><input name="resume" type="file"></label></li>'
                '<li class="application-question"><label><div class="application-label">Full name<span class="required">✱</span></div><input type="text" name="name" required></label></li>'
                '<li class="application-question custom-question"><div><div class="application-label full-width"><div class="text">Fluent?<span class="required">✱</span></div></div>'
                '<ul data-qa="multiple-choice"><li><label><input type="radio" value="Yes &amp; native"/></label></li><li><label><input type="radio" value="No"/></label></li></ul></div></li>'
                '<li class="application-question custom-question"><div class="application-label"><div class="text">Country</div></div><select><option value="">Select...</option>'
                '<option value="NG">Nigeria</option></select></li></ul></form>')
        self.assertEqual([(f["label"], f["kind"], f["required"], f["options"]) for f in ats.parse_lever_form(page)["fields"]],
                         [("Resume/CV", "file", False, []), ("Full name", "text", True, []), ("Fluent?", "radio", True, ["Yes & native", "No"]), ("Country", "select", False, ["Nigeria"])])
        with self.assertRaises(ats.AtsError):
            ats.parse_lever_form("<html>blocked</html>")

    def test_ashby(self):
        r = ats.parse_ashby(json.loads(ashby(entry("Location", "Location"), entry("In Europe?", "Boolean"), entry("Old", isDeactivated=True), entry("Odd", "HoloScan"))))
        self.assertEqual([(f["label"], f["kind"]) for f in r["form"]["fields"][3:]], [("Location", "select"), ("In Europe?", "radio"), ("Odd", "text")])
        self.assertTrue(r["form"]["partial"])  # a required field of an unknown type: never decided without the browser


class ScreenBase(FlowBase):
    def setUp(self):
        super().setUp()
        self.pages, self.calls = {}, []
        for target, value in ((fetch, ("get", self._get)), (fetch, ("DELAY_S", 0))):
            p = mock.patch.object(target, *value)
            p.start()
            self.addCleanup(p.stop)
        self.env.sql("UPDATE sources SET status='skipped'")

    def _get(self, url, *a, **k):
        key = url + (k["json_body"]["variables"]["jobPostingId"] if k.get("json_body") else "")
        self.calls.append(key)
        for part, page in self.pages.items():
            if part in key:
                if isinstance(page, Exception):
                    raise page
                return page
        raise fetch.FetchError("HTTP 500", 500)

    def ashby_job(self, n, page=None, status="NEW", **kw):
        if page:
            self.pages[UID % n] = page
        return self.job(n, application_url=ASHBY % n, title="Senior Frontend Engineer", description="", status=status, **kw)

    def nxt(self):
        return self.run_cli("run", "next", "--mode", "run", "--run-id", RUN, offline=False)

    def step(self, *a):
        return self.run_cli("run", "step", "--mode", "run", "--run-id", RUN, "--tab-id", "7", *a, offline=False)

    def status(self, jid):
        return self.opp(jid)["opportunity"]["status"]

    def edit_profile(self, fn):
        path = os.path.join(self.env.ws, "job-search-config", "candidate-profile.json")
        with open(path) as fh:
            prof = json.load(fh)
        fn(prof)
        with open(path, "w") as fh:
            json.dump(prof, fh)

    def verdicts(self, unit, *jobs):
        return self.run_cli("job", "qualify-batch", "--mode", "run", json={"run_id": RUN, "unit_id": unit, "jobs": list(jobs)})


WORLD = {"work_mode": "remote", "explicit_worldwide": True}
PAY = {"min_amount": 9000, "currency": "USD", "period": "month", "guaranteed": True}


class ScreenTests(ScreenBase):
    def test_closed_needs_the_page_to_agree(self):
        a, b = self.ashby_job(1), self.ashby_job(2)
        null = json.dumps({"data": {"jobPosting": None}})
        self.pages = {"graphql?op=ApiJobPosting": null, UID % 1: '<script>window.__appData = {"posting":null}</script>', UID % 2: '<script>{"posting":{"id":1}}</script>'}
        # dict order matters: the query answer is looked up first
        self.nxt()
        self.assertEqual(self.status(a), "SKIPPED")
        self.assertEqual(self.env.sql("SELECT code FROM skipped_items")[0]["code"], "SKIPPED_VACANCY_CLOSED")
        self.assertEqual(self.status(b), "NEW")  # an API that answers nothing closes nothing on its own

    def test_triage_then_the_form_decides_without_a_browser(self):
        ok = self.ashby_job(1, ashby())
        office = self.ashby_job(2, ashby(entry("Are you willing to work from our office in Berlin?", "Boolean"), locationName="Berlin, Germany"), country="")
        ask = self.ashby_job(3, ashby(entry("What is your favourite colour?")))
        odd = self.ashby_job(4, ashby(entry("Odd one", "HoloScan")))
        u = self.nxt()
        self.assertEqual((u["action"], set(u["job_ids"])), ("triage", {ok, ask, odd}))
        self.assertEqual(self.status(office), "SKIPPED")  # an office question ends it before anyone reads the post
        self.assertEqual(u["screened"]["skipped"], 1)
        p = self.run_cli("job", "triage-batch", "--unit", u["unit_id"])
        self.assertEqual(len(p["jobs"]), 3)
        self.assertIn("React and TypeScript", p["jobs"][0]["text"])
        self.assertIn("skill_years", p["candidate"])
        r = self.verdicts(u["unit_id"], *[{"job_id": j, "fit": 0.9, "geo": WORLD, "compensation": PAY} for j in (ok, ask, odd)])
        self.assertEqual({x["job_id"]: x["result"] for x in r["results"]}, {ok: "ready", ask: "waiting_for_user", odd: "ready"})
        self.assertEqual([self.status(j) for j in (ok, office, ask, odd)], ["QUALIFIED", "SKIPPED", "NEEDS_INPUT", "QUALIFIED"])
        self.assertIn("hand", r["next"])

    def test_the_form_is_not_judged_before_the_fit(self):
        jid = self.ashby_job(1, ashby(entry("What is your favourite colour?")))
        u = self.nxt()
        self.assertEqual(self.status(jid), "NEW")  # not parked: you are never asked about a job that does not fit
        r = self.verdicts(u["unit_id"], {"job_id": jid, "fit": 0.1, "geo": WORLD, "compensation": PAY})
        self.assertEqual((r["results"][0]["result"], r["results"][0]["code"]), ("skipped", "SKIPPED_TECHNICAL_MISMATCH"))

    def test_one_bad_verdict_does_not_lose_the_others(self):
        a, b = self.ashby_job(1, ashby()), self.ashby_job(2, ashby())
        u = self.nxt()
        r = self.verdicts(u["unit_id"], {"job_id": a, "fit": "high"}, {"job_id": "J-none", "fit": 0.9}, {"job_id": b, "fit": 0.9, "geo": WORLD, "compensation": PAY})
        self.assertEqual([x["result"] for x in r["results"]], ["error", "error", "ready"])
        self.assertEqual([j["job_id"] for j in r["jobs"]], [a])  # still to decide

    def test_a_page_of_digests_fits_one_command_result(self):
        long = "<p>Intro</p>" + "<p>%s</p>" % ("React experience required. " * 30) * 20 + "<p>Applicants must reside in Canada.</p>"
        for n in range(1, 10):
            self.ashby_job(n, ashby(descriptionHtml=long))
        u = self.nxt()
        p = self.run_cli("job", "triage-batch", "--unit", u["unit_id"])
        self.assertLess(len(json.dumps(p)), 30000)
        self.assertEqual(len(p["jobs"]) + p["left_after_this_page"], 9)
        self.assertIn("must reside in Canada", p["jobs"][0]["text"])  # the restriction at the very end is kept


class ApplyTests(ScreenBase):
    def started(self, *fields, **kw):
        jid = self.ashby_job(1, ashby(*fields, **kw))
        u = self.nxt()
        self.verdicts(u["unit_id"], {"job_id": jid, "fit": 0.9, "geo": WORLD, "compensation": PAY})
        self.unit = self.nxt()
        self.assertEqual((self.unit["action"], self.unit["job_ids"]), ("job", [jid]))
        return jid, self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER})

    def form(self, jid, fields, **kw):
        return self.run_cli("job", "form", "--mode", "run", json=dict({"job_id": jid, "run_id": RUN, "owner": OWNER, "url": ASHBY % 1, "form": {"fields": fields}}, **kw))

    LIVE = [{"label": "Name", "kind": "text", "required": True}, {"label": "Email", "kind": "text", "required": True}, {"label": "Resume", "kind": "file", "required": True}]

    def test_start_apply_returns_the_prepared_answers(self):
        jid, r = self.started(entry("Nickname", required=False))
        self.assertTrue(r["proceed"])
        fill = {f["label"]: f["value"] for f in r["prepared"]["fill"]}
        self.assertEqual(fill["Email"], "jane@example.com")
        self.assertEqual(fill["Resume"], r["cv"]["path"])
        self.assertTrue(os.path.exists(fill["Resume"]))
        self.assertEqual(r["prepared"]["leave_blank"], ["Nickname"])
        self.assertLess(len(json.dumps(r)), 8000)

    def test_live_form_gives_a_fill_sheet_and_the_record_lists_every_answer(self):
        self.edit_profile(lambda p: p.update(answers_policy={"generate_narratives": True}))
        jid, _ = self.started()
        essay = {"label": "Describe a system you built", "kind": "textarea", "required": True}
        r = self.form(jid, self.LIVE + [essay])
        self.assertEqual((r["decision"], [w["label"] for w in r["write"]]), ("fill", ["Describe a system you built"]))
        self.run_cli("job", "finish", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER, "outcome": "app", "app": {
            "result": "SUBMITTED", "confirmation_evidence": "Thank you", "answers": [{"label": essay["label"], "value": "I built X", "source": "generated"}]}})
        saved = json.loads(self.env.sql("SELECT answers_json FROM applications")[0]["answers_json"])
        self.assertEqual({a["label"] for a in saved}, {"Name", "Email", "Resume", essay["label"]})
        self.assertEqual(self.status(jid), "APPLIED")

    def test_a_question_the_cv_does_not_cover_parks_the_job_until_it_is_answered(self):
        self.edit_profile(lambda p: p.update(answers_policy={"generate_narratives": True}))
        jid, _ = self.started()
        q = "Describe your experience with COBOL mainframes"
        r = self.form(jid, self.LIVE + [{"label": q, "kind": "textarea", "required": True}], uncovered=[q])
        self.assertEqual((r["decision"], r["result"], r["lock_released"]), ("stop", "parked", True))
        self.assertEqual(self.status(jid), "NEEDS_INPUT")
        self.run_cli("input", "resolve")
        self.assertEqual(self.status(jid), "NEEDS_INPUT")  # never requeued to be generated again
        self.edit_profile(lambda p: p["known_answers"].append({"key": "cobol", "patterns": ["describe your experience with cobol mainframes"], "value": "None yet."}))
        self.run_cli("input", "resolve")
        self.assertEqual(self.status(jid), "QUALIFIED")

    def test_live_form_can_still_stop_the_application(self):
        jid, _ = self.started()
        self.env.sql("UPDATE opportunities SET country='DE' WHERE job_id=?", (jid,))
        r = self.form(jid, self.LIVE + [{"label": "Are you willing to relocate to Berlin?", "kind": "radio", "options": ["Yes", "No"], "required": True}])
        self.assertEqual((r["result"], r["code"]), ("skipped", "SKIPPED_GEO_RESTRICTED"))
        self.assertEqual(self.status(jid), "SKIPPED")
        self.assertEqual(self.form(jid, self.LIVE)["result"], "not_yours")

    GH = "https://boards.greenhouse.io/acme/jobs/4083940007"

    def test_a_vacancy_applied_to_under_another_link_is_caught_before_typing(self):
        done = self.job(50, application_url=self.GH, employer="Acme Inc", title="Engineer")
        self.env.sql("INSERT INTO applications(job_id,application_url,result,created_at) VALUES(?,?,'SUBMITTED','2026-01-01T00:00:00Z')", (done, self.GH))
        jid, _ = self.started()
        r = self.form(jid, self.LIVE, url=self.GH + "?gh_src=board")
        self.assertEqual((r["decision"], r["code"], self.status(jid)), ("stop", "SKIPPED_DUPLICATE_APPLICATION", "SKIPPED"))

    def test_the_form_address_is_required_and_checked(self):
        jid, _ = self.started()
        r = self.run_cli("job", "form", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER, "form": {"fields": self.LIVE}}, expect=2)
        self.assertIn("url", r["error"])
        self.run_cli("dnc", "add", json={"employer": "Eleven Labs", "reason": "x"})
        r = self.form(jid, self.LIVE, url="https://jobs.ashbyhq.com/elevenlabs/" + UID % 3)
        self.assertEqual((r["decision"], r["code"]), ("stop", "SKIPPED_DO_NOT_CONTACT"))

    def test_two_records_of_one_vacancy_are_never_open_together(self):
        a = self.job(51, application_url=self.GH, employer="Acme", title="A")
        b = self.job(52, application_url="https://board.example/jobs/52", employer="Acme Labs", title="B")
        self.env.sql("UPDATE opportunities SET status='QUALIFIED'")
        self.env.sql("UPDATE opportunities SET application_url=? WHERE job_id=?", (self.GH, b))
        start = lambda j, run: self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": j, "run_id": run, "owner": run + ":job-apply"})  # noqa: E731
        self.assertTrue(start(a, "R1")["proceed"])
        r = start(b, "R2")
        self.assertFalse(r["proceed"])
        self.assertIn(a, r["reason"])
        self.assertEqual(self.status(b), "QUALIFIED")

    def test_only_the_lock_holder_may_use_the_form(self):
        jid, _ = self.started()
        self.assertEqual(self.form(jid, self.LIVE, owner="other")["result"], "not_yours")
        self.assertEqual(self.status(jid), "APPLYING")

    def test_an_agent_cannot_reject_a_stored_job_for_its_location_without_the_words(self):
        jid, _ = self.started()
        fin = {"job_id": jid, "run_id": RUN, "owner": OWNER, "outcome": "skip"}
        r = self.run_cli("job", "finish", "--mode", "run", json=dict(fin, skip={"code": "SKIPPED_GEO_RESTRICTED", "reason": "looks US only", "quote": "US only"}))
        self.assertEqual((r["recorded"], r["code"]), (False, "PLACE_NOT_PROVEN"))
        self.assertEqual(self.status(jid), "APPLYING")
        r = self.run_cli("skip", "record", json={"job_id": jid, "run_id": RUN, "code": "SKIPPED_WORK_AUTH_REQUIRED", "phase": "qualification"})
        self.assertFalse(r["recorded"])

    def test_an_agent_can_never_skip_for_an_unverified_location(self):
        jid, _ = self.started()
        code = "SKIPPED_GEO_UNVERIFIED"
        card = {"url": "https://board.example/jobs/900", "employer": "New Co", "title": "Engineer", "run_id": RUN, "code": code, "reason": "Toronto, Nigeria not named"}
        flag = lambda v: self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=v))  # noqa: E731
        flag(True)
        r = self.run_cli("job", "finish", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER, "outcome": "skip", "skip": {"code": code, "quote": "x"}})
        self.assertEqual((r["recorded"], r["code"]), (False, "UNVERIFIED_IS_NOT_A_SKIP"))
        self.assertEqual(self.status(jid), "APPLYING")
        for phase in ("discovery", "signal", "qualification"):
            r = self.run_cli("skip", "record", json=dict(card, phase=phase))
            self.assertEqual((r["recorded"], r["code"]), (False, "UNVERIFIED_IS_NOT_A_SKIP"), phase)
        self.assertEqual(self.env.sql("SELECT count(*) FROM skipped_items WHERE code=?", (code,))[0][0], 0)
        flag(False)
        self.assertTrue(self.run_cli("skip", "record", json=dict(card, phase="discovery"))["recorded"])


class RepeatTests(ScreenBase):
    def ready(self, n, **kw):
        jid = self.job(n, **kw)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (jid,))
        return jid

    def run_next(self, run):
        return self.run_cli("run", "next", "--mode", "run", "--run-id", run)

    def fail(self, jid, run, code="SKIPPED_FORM_EXTRACTION_UNVERIFIED", reason="did not load"):
        self.run_cli("skip", "record", json={"job_id": jid, "run_id": run, "code": code, "phase": "application", "reason": reason})

    def test_third_browser_attempt_is_never_made(self):
        jid = self.ready(1)
        for run in ("R1", "R2"):
            self.assertEqual(self.run_next(run)["job_ids"], [jid])  # the agent ended without an outcome both times
        u = self.run_next("R3")
        self.assertNotEqual(u["action"], "job")
        self.assertEqual(u["apply_manually"]["job_ids"], [jid])
        rep = self.run_cli("report", "--mode", "run", "--run-id", "R3")
        self.assertIn("SKIPPED_RETRY_LIMIT", json.dumps(rep["manual_handoff"]))

    def test_answering_a_parked_question_allows_one_more(self):
        jid = self.ready(1)
        self.run_next("R1")
        self.run_next("R2")
        self.env.sql("INSERT INTO events(run_id,type,ref,detail,at) VALUES('','input_resolved',?,'x','2026-01-01T00:00:00Z')", (jid + "@t",))
        self.assertEqual(self.run_next("R3")["job_ids"], [jid])
        self.assertNotEqual(self.run_next("R4")["action"], "job")

    def test_a_dead_browser_is_not_the_jobs_fault(self):
        jid = self.ready(1)
        for run in ("R1", "R2", "R3"):
            self.assertEqual(self.run_next(run)["job_ids"], [jid])
            self.fail(jid, run, "SKIPPED_BROWSER_UNAVAILABLE", "Chrome extension not connected")

    def test_a_site_that_never_takes_our_upload_is_not_opened_again(self):
        a, b, c = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n, employer="Acme") for n in (1, 2, 3))
        other = self.ready(4)
        for jid in (a, b):
            self.fail(jid, "R0", "SKIPPED_ATTACHMENT_FAILED", "dropzone without a file input")
        u = self.run_next("R1")
        self.assertIn(c, u["apply_manually"]["job_ids"])
        self.assertEqual(u["job_ids"], [other])

    def test_a_site_that_worked_once_is_never_blocked(self):
        a, b, c, d = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n) for n in (1, 2, 3, 4))
        self.env.sql("INSERT INTO applications(job_id,application_url,result,created_at) VALUES(?,'https://careers.acme.example/apply/4','SUBMITTED','2026-01-01T00:00:00Z')", (d,))
        for jid in (a, b):
            self.fail(jid, "R0", "SKIPPED_ATTACHMENT_FAILED")
        self.assertNotIn("apply_manually", self.run_next("R1"))

    def test_a_job_board_host_is_not_a_site(self):
        self.env.sql("UPDATE sources SET urls_json=? WHERE id='globalboard'", ('["https://www.board.example/jobs"]',))
        a, b, c = (self.ready(n, application_url="https://board.example/jobs/%d" % n) for n in (1, 2, 3))
        for jid in (a, b):
            self.fail(jid, "R0", "SKIPPED_ATTACHMENT_FAILED")
        self.assertNotIn("apply_manually", self.run_next("R1"))


class LoginWallTests(ScreenBase):
    """A site that ended one application at a login or at account creation gets no second agent: its other jobs that are ready
    to be applied to go to "Apply manually" (run R-20261222T082323-54ae: four TikTok jobs in a row, each a browser agent that
    could only report SKIPPED_LOGIN_REQUIRED)."""
    BOARD = "https://globalboard.example/jobs/%s"  # the fixture job board: its posts only link on to the employer
    ready, run_next = RepeatTests.ready, RepeatTests.run_next

    def wall(self, jid, code="SKIPPED_LOGIN_REQUIRED", reason="sign-in page, no form"):
        """What `job finish` records when the agent ends at the wall, in an earlier run."""
        self.run_cli("skip", "record", json={"job_id": jid, "run_id": "R0", "code": code, "phase": "application", "reason": reason})

    def on_board(self, n, employer, **kw):
        return self.ready(n, employer=employer, job_url=self.BOARD % ("%s-%d" % (employer.lower(), n)), application_url="", **kw)

    def codes(self, jid):
        return [r["code"] for r in self.env.sql("SELECT code FROM skipped_items WHERE job_id=? ORDER BY id", (jid,))]

    def test_a_host_that_asked_for_a_login_is_not_opened_for_its_other_jobs(self):
        for k, code in ((10, "SKIPPED_LOGIN_REQUIRED"), (20, "SKIPPED_ACCOUNT_CREATION_REQUIRED")):
            with self.subTest(code=code):
                a, b, c = (self.ready(n, application_url="https://careers%d.acme.example/apply/%d" % (k, n)) for n in (k + 1, k + 2, k + 3))  # three employers, one portal
                other = self.ready(k + 4)
                self.wall(a, code)
                u = self.run_next("R1")
                self.assertEqual(sorted(u["apply_manually"]["job_ids"]), sorted([b, c]))
                self.assertEqual(u["job_ids"], [other])
                self.assertEqual(self.codes(b), ["SKIPPED_RETRY_LIMIT"])  # not the login code: only a wall an agent saw counts as one
                self.assertEqual(self.env.sql("SELECT count(*) FROM dispatches WHERE kind IN ('job','browser') AND ref IN (?,?)", (b, c))[0][0], 0)
                handed = {r["job_id"]: r for r in self.run_cli("report", "--mode", "run", "--run-id", "R1")["manual_handoff"]}
                self.assertTrue({b, c} <= set(handed))
                self.assertIn("cannot be applied to without signing in", handed[b]["reason"])
                self.run_cli("skip", "record", json={"job_id": other, "run_id": "R1", "code": "SKIPPED_VACANCY_CLOSED", "phase": "application"})

    def test_a_board_post_without_an_application_link_is_matched_by_employer_on_that_board(self):
        # what the database held for the TikTok jobs: found on a board, no application link, the skip filed under the board's address
        first, second, third = (self.on_board(n, "TikTok") for n in (1, 2, 3))
        other_employer = self.on_board(4, "Shopify")  # the board passes every employer on to a different form
        elsewhere = self.ready(5, employer="TikTok", job_url="https://jobs.tiktok.example/5", application_url="")
        direct = self.ready(6, employer="TikTok", job_url=self.BOARD % "tiktok-6", application_url="https://job-boards.greenhouse.io/tiktok/jobs/6")
        self.wall(first, reason="Apply link leads to lifeattiktok.com sign-in page")
        u = self.run_next("R1")
        self.assertEqual(sorted(u["apply_manually"]["job_ids"]), sorted([second, third]))
        self.assertIn("tiktok on globalboard.example", self.env.sql("SELECT reason FROM skipped_items WHERE job_id=?", (second,))[0]["reason"])
        for jid in (other_employer, elsewhere, direct):
            self.assertEqual(self.status(jid), "QUALIFIED", jid)

    def test_a_host_many_employers_share_is_a_wall_for_one_employer_only(self):
        ashby = "https://jobs.ashbyhq.com/%s/" + UID
        first, second = (self.ready(n, employer="Acme", application_url=ashby % ("acme", n)) for n in (1, 2))
        other = self.ready(3, employer="Other", application_url=ashby % ("other", 3))
        self.wall(first)
        self.assertEqual(self.run_next("R1")["apply_manually"]["job_ids"], [second])
        self.assertEqual(self.status(other), "QUALIFIED")

    def test_a_site_that_took_an_application_is_no_login_wall(self):
        a, b, c = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n) for n in (1, 2, 3))
        self.env.sql("INSERT INTO applications(job_id,application_url,result,created_at) VALUES(?,'https://careers.acme.example/apply/3','SUBMITTED','2026-01-01T00:00:00Z')", (c,))
        self.wall(a)
        self.assertNotIn("apply_manually", self.run_next("R1"))

    def test_an_application_whose_form_was_on_the_site_counts_too(self):
        a, b = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n) for n in (1, 2))
        via_board = self.on_board(3, "Acme")  # queued under the board's address; its form turned out to be on the same portal
        self.env.sql("INSERT INTO applications(job_id,application_url,result,created_at) VALUES(?,'https://careers.acme.example/apply/3','SUBMITTED','2026-01-01T00:00:00Z')", (via_board,))
        self.env.sql("UPDATE opportunities SET status='APPLIED', application_status='SUBMITTED' WHERE job_id=?", (via_board,))
        self.wall(a)
        self.assertNotIn("apply_manually", self.run_next("R1"))

    def test_an_application_made_by_hand_ends_the_wall(self):
        first, second, third = (self.on_board(n, "TikTok") for n in (1, 2, 3))
        self.wall(first)
        self.assertEqual(sorted(self.run_next("R1")["apply_manually"]["job_ids"]), sorted([second, third]))
        self.env.sql("INSERT INTO applications(job_id,application_url,result,created_at) VALUES(?,'https://lifeattiktok.example/apply/2','SUBMITTED','2026-03-11T00:00:00Z')", (second,))
        fourth = self.on_board(4, "TikTok")  # the user signed in and applied to one by hand: the next one is worth a browser again
        u = self.run_next("R2")
        self.assertNotIn("apply_manually", u)
        self.assertEqual(u["job_ids"], [fourth])

    def test_a_job_board_host_is_not_a_login_wall_for_everyone_on_it(self):
        a, b = (self.ready(n, application_url=self.BOARD % n) for n in (1, 2))  # two employers whose link still points at the board
        self.wall(a)
        self.assertNotIn("apply_manually", self.run_next("R1"))

    def test_only_a_wall_met_while_applying_in_the_last_60_days_counts(self):
        a, b, c = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n) for n in (1, 2, 3))
        self.run_cli("skip", "record", json={"job_id": a, "run_id": "R0", "code": "SKIPPED_LOGIN_REQUIRED", "phase": "outreach"})  # LinkedIn, not the form
        self.wall(c)
        self.env.sql("UPDATE skipped_items SET created_at='2020-01-01T00:00:00Z' WHERE job_id=?", (c,))
        self.assertNotIn("apply_manually", self.run_next("R1"))

    def test_a_job_nobody_judged_yet_is_judged_first(self):
        a, b = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n) for n in (1, 2))
        new = self.job(3, application_url="https://careers.acme.example/apply/3")
        self.wall(a)
        u = self.run_next("R1")
        self.assertEqual(u["apply_manually"]["job_ids"], [b])
        self.assertEqual((u["action"], u["job_ids"], self.status(new)), ("triage", [new], "NEW"))
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (new,))  # found fit: now it is handed over, unopened
        self.assertEqual(self.run_next("R1")["apply_manually"]["job_ids"], [new])

    def test_a_job_kept_for_last_is_not_opened_either(self):
        self.edit_profile(lambda p: p.update(locality={"scope": "worldwide", "last_countries": ["NG"]}))
        a, b = (self.ready(n, application_url="https://careers.acme.example/apply/%d" % n, country="NG", location="Lagos, Nigeria") for n in (1, 2))
        self.wall(a)
        u = self.run_next("R1")
        self.assertNotEqual(u["action"], "job")
        self.assertEqual(u["apply_manually"]["job_ids"], [b])


class StepTests(ScreenBase):
    def log(self):
        with open(os.path.join(self.env.ws, ".job-search-state", "run-log.md"), encoding="utf-8") as fh:
            return fh.read()

    def test_a_run_in_three_commands_per_unit(self):
        jid = self.ashby_job(1, ashby())
        r = self.step()
        self.assertEqual((r["next"]["action"], r["next"]["agent"]), ("triage", "job-triage"))
        self.assertNotIn("tabId", r["next"]["prompt"])
        uid = r["next"]["unit_id"]
        self.verdicts(uid, {"job_id": jid, "fit": 0.9, "geo": WORLD, "compensation": PAY})
        self.run_cli("run", "handback", "--unit", uid)
        self.assertEqual(self.run_cli("run", "watch", "--unit", uid, "--timeout", "0")["state"], "returned")
        r = self.step("--unit", uid)
        self.assertEqual(r["finished"]["outcome"], "triage: 1 ready to apply")
        self.assertEqual((r["next"]["agent"], r["next"]["what"]), ("job-apply", "Emp1 - Senior Frontend Engineer"))
        self.assertIn('"job_id": "%s"' % jid, r["next"]["prompt"])
        self.assertIn('"tabId": "7"', r["next"]["prompt"])
        self.assertLess(len(json.dumps(r)), 2500)
        uid = r["next"]["unit_id"]
        self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER})
        self.run_cli("job", "finish", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER, "outcome": "app",
                                                             "app": {"result": "SUBMITTED", "confirmation_evidence": "Thank you"}})
        self.run_cli("run", "handback", "--unit", uid, "--json", '{"notes": "took one page"}')
        r = self.step("--unit", uid)
        self.assertIn("APPLIED: Emp1", r["finished"]["outcome"])
        self.assertNotIn(r["next"]["action"], ("job", "triage"))
        self.assertIn("1 applied", r["totals"])
        text = self.log()
        self.assertEqual(text.count("## Run R1"), 1)
        self.assertIn("APPLIED: Emp1", text)
        self.assertIn("took one page", text)
        self.assertTrue(self.step("--unit", uid)["finished"]["already_verified"])

    def test_a_login_wall_costs_one_agent_not_one_per_job(self):
        jobs = []
        for n in (1, 2, 3, 4):  # TikTok on a board, as stored: no application link; then one job of another employer
            jobs.append(self.job(n, employer="TikTok", job_url="https://globalboard.example/jobs/tiktok-%d" % n, application_url=""))
        jobs.append(self.job(5, employer="Shopify", job_url="https://globalboard.example/jobs/shopify-5", application_url=""))
        for n, jid in enumerate(jobs):
            self.env.sql("UPDATE opportunities SET status='QUALIFIED', created_at=? WHERE job_id=?", ("2026-03-0%dT00:00:00Z" % (n + 1), jid))
        r = self.step()["next"]
        self.assertEqual((r["agent"], r["what"]), ("job-apply", "TikTok - Frontend Engineer 1"))
        self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jobs[0], "run_id": RUN, "owner": OWNER})
        self.run_cli("job", "finish", "--mode", "run", json={"job_id": jobs[0], "run_id": RUN, "owner": OWNER, "outcome": "skip", "skip": {
            "code": "SKIPPED_LOGIN_REQUIRED", "reason": "Apply link leads to lifeattiktok.com sign-in page", "phase": "application"}})
        self.run_cli("run", "handback", "--unit", r["unit_id"])
        r = self.step("--unit", r["unit_id"])
        self.assertIn("login required", r["finished"]["outcome"])
        self.assertEqual((r["next"]["agent"], r["next"]["what"]), ("job-apply", "Shopify - Frontend Engineer 5"))  # no agent for TikTok 2, 3, 4
        self.assertIn('3 stored jobs moved to "Apply manually"', " ".join(r["next"]["notes"]))
        self.assertEqual([self.status(j) for j in jobs], ["SKIPPED"] * 4 + ["QUALIFIED"])
        self.assertEqual([x["ref"] for x in self.env.sql("SELECT ref FROM dispatches WHERE run_id=? AND kind='job' ORDER BY id", (RUN,))], [jobs[0], jobs[4]])
        rep = self.run_cli("report", "--mode", "run", "--run-id", RUN)
        self.assertEqual([(x["job_id"], x["code"]) for x in rep["manual_handoff"]],
                         [(jobs[0], "SKIPPED_LOGIN_REQUIRED")] + [(j, "SKIPPED_RETRY_LIMIT") for j in jobs[1:4]])
        self.assertIn('3 stored jobs moved to "Apply manually"', self.log())

    def test_a_working_agent_is_not_cut_off(self):
        self.ashby_job(1, ashby())
        uid = self.step()["next"]["unit_id"]
        r = self.step("--unit", uid)
        self.assertTrue(r["finished"]["still_working"])
        self.assertNotIn("next", r)
        self.assertIn("next", self.step("--unit", uid, "--agent-ended"))

    def test_an_application_left_open_is_never_sent_again(self):
        jid = self.job(1)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (jid,))
        uid = self.step()["next"]["unit_id"]
        self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER})
        r = self.step("--unit", uid, "--agent-ended")
        self.assertIn("UNCONFIRMED", r["finished"]["outcome"])
        self.assertEqual(self.status(jid), "UNCONFIRMED")
        self.assertNotEqual(self.step()["next"].get("what"), r["next"].get("what") or "x")
        self.assertFalse(self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": "R2", "owner": OWNER})["proceed"])

    def test_another_sessions_application_is_left_alone(self):
        jid = self.job(1)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (jid,))
        uid = self.step()["next"]["unit_id"]
        self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": "R2", "owner": "R2:job-apply"})
        self.step("--unit", uid, "--agent-ended")
        self.assertEqual(self.status(jid), "APPLYING")

    def test_closed_tabs_use_up_no_attempts(self):
        jid = self.job(1)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (jid,))
        for _ in range(3):
            r = self.step()["next"]
            self.assertEqual(r["action"], "job")
            self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER})
            self.run_cli("job", "finish", "--mode", "run", json={"job_id": jid, "run_id": RUN, "owner": OWNER, "outcome": "skip",
                                                                 "skip": {"code": "SKIPPED_BROWSER_UNAVAILABLE", "reason": "tab closed", "phase": "application"}})
            self.run_cli("run", "handback", "--unit", r["unit_id"], "--json", '{"tab_lost": true}')
            self.step("--unit", r["unit_id"])
        self.assertEqual(self.run_cli("run", "next", "--mode", "run", "--run-id", "R2")["job_ids"], [jid])

    def test_two_stalled_agents_stop_the_run(self):
        for n in (1, 2, 3):
            jid = self.job(n)
            self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id=?", (jid,))
        uid = None
        for expected in ("job", "stop"):
            r = self.step(*(("--unit", uid) if uid else ()))
            uid = r["next"]["unit_id"]
            u = self.meta("unit:" + uid)
            self.set_meta("unit:" + uid, dict(u, started_at="2020-01-01T00:00:00Z"))
            for key in ("last_activity", "activity:" + RUN):
                self.set_meta(key, {"at": "2020-01-01T00:00:00Z", "command": "job form"})
            self.assertEqual(self.run_cli("run", "watch", "--unit", uid, "--timeout", "0")["state"], "stalled")
        r = self.step("--unit", uid)
        self.assertEqual(r["next"]["action"], "stop")
        self.assertIn("stalled", r["next"]["why"])

    def meta(self, key):
        return json.loads(self.env.sql("SELECT value FROM meta WHERE key=?", (key,))[0]["value"])

    def set_meta(self, key, obj):
        self.env.sql("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, json.dumps(obj)))

    def test_the_stall_limit_is_six_minutes(self):
        self.assertEqual(watch.STALL_AFTER, 360)


class ReadUnitTests(ScreenBase):
    """Jobs whose page only a browser can read: several are read and judged per dispatch, none is applied to there."""
    def page_job(self, n):
        jid = self.job(n)
        self.env.sql("UPDATE opportunities SET description='', application_url='', job_url=? WHERE job_id=?", ("https://emp%d.example/jobs/%d" % (n, n), jid))
        return jid

    def test_read_judge_then_apply_one_by_one(self):
        for n in range(1, 9):
            self.page_job(n)
        r = self.step()["next"]
        self.assertEqual((r["action"], r["agent"], r["what"]), ("read", "job-pipeline", "6 pages"))
        payload = json.loads(r["prompt"].split(". ", 1)[1])
        self.assertEqual((payload["tabId"], len(payload["jobs"])), ("7", 6))
        ids = [j["job_id"] for j in payload["jobs"]]
        text = "We use React and TypeScript. You must be located in the United States."
        out = self.verdicts(r["unit_id"],
                            {"job_id": ids[0], "fit": 0.9, "geo": WORLD, "compensation": PAY, "text": "React work, anywhere.", "apply_url": "https://emp1.example/apply/1"},
                            {"job_id": ids[1], "skip": "SKIPPED_VACANCY_CLOSED", "why": "page says filled"},
                            {"job_id": ids[2], "skip": "SKIPPED_GEO_RESTRICTED"},
                            {"job_id": ids[3], "fit": 0.9, "compensation": PAY, "text": text, "apply_url": "https://acme.wd1.myworkdayjobs.com/x/job/1"},
                            {"job_id": ids[4], "fit": 0.9, "compensation": PAY, "text": text,
                             "geo": {"work_mode": "remote", "requires_residence_in": ["US"], "residence_requirement_quote": "You must be located in the United States."}})
        got = {x["job_id"]: (x["result"], x.get("code")) for x in out["results"]}
        self.assertEqual(got, {ids[0]: ("ready", None), ids[1]: ("skipped", "SKIPPED_VACANCY_CLOSED"), ids[2]: ("error", None),
                               ids[3]: ("skipped", "SKIPPED_EXCLUDED_PLATFORM"), ids[4]: ("skipped", "SKIPPED_GEO_RESTRICTED")})
        self.assertNotIn("jobs", out)
        o = self.opp(ids[0])["opportunity"]
        self.assertEqual((o["application_url"], o["description"]), ("https://emp1.example/apply/1", "React work, anywhere."))
        self.run_cli("run", "handback", "--unit", r["unit_id"])
        n = self.step("--unit", r["unit_id"])
        self.assertIn("1 ready to apply", n["finished"]["outcome"])
        self.assertEqual((n["next"]["action"], n["next"]["agent"]), ("job", "job-apply"))

    def test_a_page_that_cannot_be_read_is_opened_in_two_runs_only(self):
        jid = self.page_job(1)
        self.assertEqual([self.run_cli("run", "next", "--mode", "run", "--run-id", r)["action"] for r in ("R1", "R2")], ["read", "read"])
        self.assertEqual(self.run_cli("run", "next", "--mode", "run", "--run-id", "R3")["apply_manually"]["job_ids"], [jid])

    def test_a_closed_tab_does_not_cost_the_jobs_their_turn(self):
        self.page_job(1)
        for n in range(4):
            r = self.step()["next"]
            self.assertEqual(r["action"], "read", n)
            self.run_cli("run", "handback", "--unit", r["unit_id"], "--json", '{"tab_lost": true}')
            f = self.run_cli("run", "step", "--mode", "run", "--run-id", "R1", "--unit", r["unit_id"], "--tab-id", "8")
            self.assertTrue(f["finished"]["tab_lost"])
            self.assertEqual(f["next"]["action"], "new_tab")  # never a prompt with the dead tab's id
        self.assertNotEqual(self.step()["next"]["action"], "read")  # three recoveries per run


class ExcludedEmployerTests(ScreenBase):
    def test_other_spellings_and_links_are_recognised(self):
        self.run_cli("dnc", "add", json={"employer": "ElevenLabs", "reason": "user excluded"})
        r = self.run_cli("job", "add-batch", json={"run_id": RUN, "source_id": "globalboard", "jobs": [
            {"url": "https://jobs.ashbyhq.com/elevenlabs/" + UID % 1, "title": "Frontend Engineer"},
            {"url": "https://careers.elevenlabs.io/jobs/5", "title": "Frontend Engineer"},
            {"url": "https://board.example/jobs/6", "title": "Frontend Engineer", "employer": "Eleven Labs"},
            {"url": "https://board.example/jobs/7", "title": "Frontend Engineer", "employer": "Eleven"}]})
        self.assertEqual((r["stored"], r["rejected"]), (1, {"SKIPPED_DO_NOT_CONTACT": 3}))

    def test_an_excluded_employer_is_never_applied_to(self):
        self.run_cli("dnc", "add", json={"employer": "Acme", "reason": "user excluded"})
        a, b, c = self.job(1, employer="Acme"), self.job(2, employer="ACME Inc."), self.job(3, employer="Other")
        self.env.sql("UPDATE opportunities SET status='QUALIFIED' WHERE job_id IN (?,?,?)", (a, b, c))
        r = self.run_cli("job", "start-apply", "--mode", "run", json={"job_id": a, "run_id": RUN, "owner": OWNER})
        self.assertEqual((r["proceed"], r["code"], self.status(a)), (False, "SKIPPED_DO_NOT_CONTACT", "SKIPPED"))
        self.assertEqual(self.step()["next"]["what"].split(" - ")[0], "Other")
        self.assertEqual(self.status(b), "SKIPPED")
        r = self.run_cli("job", "add-batch", json={"run_id": RUN, "source_id": "globalboard", "jobs": [
            {"url": "https://acme.example/jobs/9", "title": "Frontend Engineer", "employer": "Acme"}]})
        self.assertEqual(r["rejected"], {"SKIPPED_DO_NOT_CONTACT": 1})

    def test_requalify_never_brings_it_back(self):
        jid = self.job(1, employer="Acme")
        self.env.sql("UPDATE opportunities SET status='SKIPPED', technical_fit='0.9', geo_facts='{\"work_mode\":\"remote\"}', comp_facts='{\"min_amount\":9000,\"currency\":\"USD\",\"period\":\"month\",\"guaranteed\":true}' WHERE job_id=?", (jid,))
        self.env.sql("INSERT INTO skipped_items(skip_key,url,code,reason,job_id,phase,run_id,created_at) VALUES('k','u','SKIPPED_GEO_UNVERIFIED','x',?,'qualification','R0','2026-01-01T00:00:00Z')", (jid,))
        self.edit_profile(lambda p: p["work_preferences"].update(apply_if_geo_unverified=True))
        self.assertEqual(self.run_cli("requalify", "--dry-run")["requeued"], [jid])
        self.run_cli("dnc", "add", json={"employer": "Acme", "reason": "user excluded"})
        self.assertEqual(self.run_cli("requalify")["requeued"], [])


class AddBatchTests(ScreenBase):
    def test_hopeless_cards_are_rejected_without_being_stored(self):
        r = self.run_cli("job", "add-batch", json={"run_id": RUN, "source_id": "globalboard", "jobs": [
            {"url": "https://acme.wd1.myworkdayjobs.com/x/job/1", "title": "Frontend Engineer", "employer": "A"}]})
        self.assertEqual((r["stored"], r["rejected"]), (0, {"SKIPPED_EXCLUDED_PLATFORM": 1}))

    def test_a_search_is_counted_from_the_database(self):
        self.env.sql("UPDATE sources SET status='pending' WHERE id='globalboard'")
        r = self.step()["next"]
        self.assertEqual(r["action"], "source")
        sid = json.loads(r["prompt"].split(". ", 1)[1])["unit"]["source"]["id"]
        self.run_cli("job", "add-batch", json={"run_id": RUN, "source_id": sid, "jobs": [
            {"url": "https://e1.example/jobs/1", "title": "Frontend Engineer", "employer": "E1"}]})
        self.run_cli("run", "handback", "--unit", r["unit_id"], "--json", '{"listings_handled": 12, "qualified": 9}')
        self.assertEqual(self.step("--unit", r["unit_id"])["finished"]["outcome"], "%s: 12 listings seen, 1 new jobs stored" % sid)

    def test_discovery_stores_new_cards_once(self):
        jobs = [{"url": "https://emp%d.example/jobs/%d" % (n, n), "title": "Frontend Engineer", "employer": "Emp%d" % n} for n in (1, 2)]
        p = {"run_id": RUN, "source_id": "globalboard", "jobs": jobs + [{"url": "", "title": "x"}]}
        r = self.run_cli("job", "add-batch", json=p)
        self.assertEqual((r["stored"], r["already_known"], len(r["errors"])), (2, 0, 1))
        r = self.run_cli("job", "add-batch", json=p)
        self.assertEqual((r["stored"], r["already_known"]), (0, 2))


if __name__ == "__main__":
    import unittest
    unittest.main()
