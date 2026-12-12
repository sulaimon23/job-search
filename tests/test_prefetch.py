"""HTTP/JSON-LD prefilter (`job prefetch`) and the fetch helpers. Offline: fetch.get is replaced by fixtures."""
import datetime
import json
import os
import re
import unittest
from unittest import mock

from tests.helpers import BaseCase, HERE
from jobsearch_lib import fetch  # noqa: E402
from jobsearch_lib.canon import canonical_url  # noqa: E402

BASE = "https://speedrun-talent-network.com"
LISTING = BASE + "/jobs/engineering-remote"
FIX = os.path.join(HERE, "fixtures")
CARD = {"partner": BASE + "/jobs/partner-18-talent-speedrun-speedrun-1d148b23",
        "runware": BASE + "/jobs/staff-software-engineer-serverless-runware-6253fe16",
        "jeeves1": BASE + "/jobs/application-security-engineer-jeeves-f8ac1b50",
        "jeeves2": BASE + "/jobs/application-security-engineer-jeeves-650736f8",
        "jeeves3": BASE + "/jobs/application-security-engineer-jeeves-11eba329",
        "jeeves4": BASE + "/jobs/application-security-engineer-jeeves-18f1b7a2",
        "quora": BASE + "/jobs/senior-machine-learning-engineer-ads-quora-remote-quora-0cf73c29"}
WORKABLE = "https://apply.workable.com/runware/j/3A932CE62B/"
ASHBY = "https://jobs.ashbyhq.com/jeeves/8f1b2c3d-1111-4222-8333-944455556666/application"


def _read(name):
    with open(os.path.join(FIX, name)) as fh:
        return fh.read()


def today(days_ago=0):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%d")


def detail(apply_url=WORKABLE, employer="Runware", **posting):
    """The real detail page with JobPosting fields overridden (a None value deletes the field) and the apply link replaced."""
    page = _read("speedrun_detail.html")
    m = next(x for x in fetch._LD_RX.finditer(page) if '"JobPosting"' in x.group(1))
    data = json.loads(m.group(1))
    data["hiringOrganization"] = dict(data["hiringOrganization"], name=employer)
    for k, v in posting.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    page = page[:m.start(1)] + json.dumps(data) + page[m.end(1):]
    return page.replace(WORKABLE, apply_url)


def req(*names):
    return [{"@type": "Country", "name": n} for n in names]


class PrefetchBase(BaseCase):
    def setUp(self):
        super().setUp()
        self.pages = {}
        self.calls = []
        p = mock.patch.object(fetch, "get", self._get)
        p.start()
        self.addCleanup(p.stop)
        d = mock.patch.object(fetch, "DELAY_S", 0)
        d.start()
        self.addCleanup(d.stop)
        self.pages[LISTING] = _read("speedrun_listing.html")
        for name in CARD:  # default: a plain worldwide remote engineering role, one distinct vacancy per card
            self.set_card(name)

    def _get(self, url, *a, **k):
        self.calls.append(url)
        page = self.pages.get(url)
        if page is None:
            raise fetch.FetchError("HTTP 404 for %s" % url, 404)
        return page

    def prefetch(self, **kw):
        j = {"source_id": "globalboard", "url": LISTING, "run_id": "R1"}
        j.update(kw)
        return self.run_cli("job", "prefetch", json=j, expect=None)

    def set_card(self, name, **posting):
        apply_url = posting.pop("apply_url", "https://jobs.lever.co/%s/00000000-0000-4000-8000-%012d" % (name, list(CARD).index(name)))
        employer = posting.pop("employer", "Co " + name)
        base = {"title": "Software Engineer " + name, "datePosted": today(1), "applicantLocationRequirements": req("Worldwide")}
        base.update(posting)
        self.pages[CARD[name]] = detail(apply_url, employer, **base)

    def reject_for(self, res, name):
        return [r for r in res["rejected"] if r["url"] == CARD[name]]


class FetchHelperTests(unittest.TestCase):
    def test_parse_jobposting_from_page_with_graph_and_separate_block(self):
        p = fetch.parse_jsonld_jobposting(_read("speedrun_detail.html"))  # first block is an @graph of Organization+WebSite
        self.assertEqual(p["title"], "Staff Software Engineer - Serverless")
        self.assertEqual(p["hiringOrganization"]["name"], "Runware")

    def test_parse_jobposting_inside_graph_and_list(self):
        g = '<script type="application/ld+json">{"@context":"x","@graph":[{"@type":"WebSite"},{"@type":"JobPosting","title":"A"}]}</script>'
        self.assertEqual(fetch.parse_jsonld_jobposting(g)["title"], "A")
        ls = '<script type="application/ld+json">[{"@type":"Thing"},{"@type":["JobPosting"],"title":"B"}]</script>'
        self.assertEqual(fetch.parse_jsonld_jobposting(ls)["title"], "B")

    def test_parse_tolerates_malformed_blocks(self):
        html = ('<script type="application/ld+json">{ not json</script>'
                '<script type="application/ld+json">{"@type":"JobPosting","title":"C",}</script>')
        self.assertEqual(fetch.parse_jsonld_jobposting(html)["title"], "C")
        self.assertIsNone(fetch.parse_jsonld_jobposting("<html>no data</html>"))
        self.assertIsNone(fetch.parse_jsonld_jobposting(None))

    def test_card_links(self):
        links = fetch.extract_card_links(_read("speedrun_listing.html"), LISTING, fetch.DEFAULT_CARD_PATTERN)
        self.assertEqual(links, list(CARD.values()))  # ?ref= stripped; /jobs/frontend-engineer style category links ignored
        self.assertNotIn(BASE + "/jobs/frontend-engineer", links)

    def test_apply_url(self):
        page = _read("speedrun_detail.html")
        self.assertEqual(fetch.extract_apply_url(page), WORKABLE)
        ash = '<a href="/x">x</a><a class="b" href="https://jobs.ashbyhq.com/co/abc/application?utm=1&amp;a=b">Apply</a>'
        self.assertEqual(fetch.extract_apply_url(ash), "https://jobs.ashbyhq.com/co/abc/application?utm=1&a=b")
        posting = {"url": "https://careers.example.com/job/1"}
        self.assertEqual(fetch.extract_apply_url("<p>none</p>", posting, BASE + "/jobs/x-12345678"), "https://careers.example.com/job/1")
        self.assertIsNone(fetch.extract_apply_url("<p>none</p>", {"url": BASE + "/jobs/x-12345678"}, BASE + "/jobs/x-12345678"))

    def test_apply_url_prefers_vacancy_specific_ats_link(self):
        html = ('<a href="https://jobs.lever.co/acme">Acme jobs</a><a href="https://apply.workable.com/acme/">all</a>'
                '<a href="https://jobs.lever.co/acme/00000000-0000-4000-8000-000000000001">Apply</a>')
        self.assertEqual(fetch.extract_apply_url(html), "https://jobs.lever.co/acme/00000000-0000-4000-8000-000000000001")
        self.assertIsNone(fetch.extract_apply_url('<a href="https://jobs.lever.co/acme">Acme jobs</a>'))  # company root only: no apply url
        posting = {"url": "https://careers.example.com/job/1"}
        self.assertEqual(fetch.extract_apply_url('<a href="https://jobs.lever.co/acme">x</a>', posting, BASE + "/jobs/x-12345678"),
                         "https://careers.example.com/job/1")

    def test_next_page(self):
        self.assertEqual(fetch.next_page_url(_read("speedrun_listing.html"), LISTING), LISTING + "?page=1")
        html = '<a href="/jobs/engineering-remote?page=1">a</a><a href="/jobs/engineering-remote?page=3">c</a>'
        self.assertEqual(fetch.next_page_url(html, LISTING + "?page=1"), LISTING + "?page=3")
        self.assertIsNone(fetch.next_page_url(html, LISTING + "?page=3"))


class PrefetchTests(PrefetchBase):
    def test_us_only_posting_is_candidate_not_geo_rejected(self):
        # A country in applicantLocationRequirements is not the post saying applicants must be there: the agent reads the
        # post itself when applying, so prefetch never rejects on it.
        self.set_card("jeeves1", applicantLocationRequirements=req("United States"), title="Software Engineer", apply_url=ASHBY)
        res = self.prefetch(max=3)
        self.assertEqual(self.reject_for(res, "jeeves1"), [], res)
        self.assertIn(CARD["jeeves1"], [c["url"] for c in res["candidates"]])
        self.assertEqual(self.env.sql("SELECT COUNT(*) n FROM skipped_items WHERE code='SKIPPED_GEO_RESTRICTED'")[0]["n"], 0)

    def test_rejection_is_recorded_and_not_refetched(self):
        wd = "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/Remote/Engineer_R123"
        self.set_card("jeeves1", title="Software Engineer", apply_url=wd)
        res = self.prefetch(max=3)
        r = self.reject_for(res, "jeeves1")
        self.assertEqual([x["code"] for x in r], ["SKIPPED_EXCLUDED_PLATFORM"], res)
        sk = self.env.sql("SELECT * FROM skipped_items WHERE code='SKIPPED_EXCLUDED_PLATFORM'")
        self.assertEqual(len(sk), 1)
        self.assertEqual(sk[0]["url"], CARD["jeeves1"])
        opp = self.env.sql("SELECT * FROM opportunities WHERE job_id=?", (r[0]["job_id"],))[0]
        self.assertEqual((opp["status"], opp["job_url"]), ("SKIPPED", CARD["jeeves1"]))
        seen = self.env.sql("SELECT outcome FROM seen_urls WHERE canonical_url=?", (canonical_url(CARD["jeeves1"]),))
        self.assertEqual(seen[0]["outcome"], "skipped")
        # the next crawl skips it without a request
        self.calls.clear()
        res2 = self.prefetch(max=3)
        self.assertNotIn(CARD["jeeves1"], self.calls)
        self.assertGreaterEqual(res2["skipped_known"], 1)

    def test_worldwide_posting_is_candidate_with_apply_url(self):
        self.set_card("partner", apply_url=WORKABLE, employer="Runware", title="Staff Software Engineer - Serverless")
        res = self.prefetch(max=1)
        self.assertEqual(res["cards"], 7)
        self.assertEqual(res["next_page_url"], LISTING + "?page=1")
        self.assertEqual(res["unprocessed"], 6)
        self.assertEqual(res["rejected"], [], res)
        c = res["candidates"][0]
        self.assertEqual((c["url"], c["apply_url"], c["employer"]), (CARD["partner"], WORKABLE, "Runware"))
        self.assertTrue(c["job_id"])
        self.assertEqual(c["status"], "NEW")  # pay not stated and the floor is strict: not qualifiable on JSON-LD alone
        opp = self.env.sql("SELECT * FROM opportunities WHERE job_id=?", (c["job_id"],))[0]
        self.assertEqual((opp["job_url"], opp["application_url"], opp["source_id"]), (CARD["partner"], WORKABLE, "globalboard"))

    def test_candidate_with_stated_pay_is_qualified(self):
        for n in CARD:
            self.set_card(n, title="Staff Engineer", baseSalary={"@type": "MonetaryAmount", "currency": "USD", "value": {
                "@type": "QuantitativeValue", "minValue": 120000, "maxValue": 160000, "unitText": "YEAR"}})
        res = self.prefetch()
        self.assertEqual(res["rejected"], [], res)
        self.assertEqual({c["status"] for c in res["candidates"]}, {"QUALIFIED"})
        row = self.env.sql("SELECT status, cv_selected, comp_facts FROM opportunities")[0]
        self.assertEqual(row["status"], "QUALIFIED")
        self.assertTrue(row["cv_selected"])
        # QUALIFIED jobs go straight to start-apply
        jid = res["candidates"][0]["job_id"]
        st = self.run_cli("job", "start-apply", "--mode", "job-board", json={"job_id": jid, "run_id": "R1", "owner": "R1:pipeline"}, expect=None)
        self.assertNotIn("error", st, st)

    def test_low_pay_rejected_below_floor(self):
        self.set_card("runware", title="Software Engineer", baseSalary={"currency": "USD", "value": {"minValue": 6, "maxValue": 12, "unitText": "HOUR"}})
        res = self.prefetch(max=7)
        self.assertEqual([r["code"] for r in self.reject_for(res, "runware")], ["SKIPPED_BELOW_MIN_COMPENSATION"])

    def test_ambiguous_regions_stay_candidates(self):
        self.set_card("runware", applicantLocationRequirements=req("Europe"))
        self.set_card("quora", applicantLocationRequirements=None, jobLocationType=None)
        self.set_card("jeeves1", applicantLocationRequirements=req("United States", "Nigeria"))
        res = self.prefetch(max=7)
        self.assertEqual(self.reject_for(res, "runware") + self.reject_for(res, "quora") + self.reject_for(res, "jeeves1"), [])
        urls = {c["url"] for c in res["candidates"]}
        self.assertTrue({CARD["runware"], CARD["quora"], CARD["jeeves1"]} <= urls)

    def test_known_url_skipped_by_batch_check(self):
        self.run_cli("opp", "upsert", json={"job_url": CARD["runware"], "employer": "Runware", "title": "Software Engineer", "status": "APPLIED",
                                            "application_status": "SUBMITTED", "run_id": "R0"})
        res = self.prefetch(max=7)
        self.assertEqual(res["skipped_known"], 1)
        self.assertNotIn(CARD["runware"], self.calls)
        self.assertNotIn(CARD["runware"], [c["url"] for c in res["candidates"]])

    def test_known_via_apply_url_links_and_skips(self):
        self.run_cli("opp", "upsert", json={"job_url": ASHBY, "employer": "Jeeves", "title": "Software Engineer", "status": "APPLIED",
                                            "application_status": "SUBMITTED", "run_id": "R0"})
        self.set_card("jeeves1", apply_url=ASHBY, employer="Jeeves", title="Software Engineer")
        res = self.prefetch(max=7)
        self.assertNotIn(CARD["jeeves1"], [c["url"] for c in res["candidates"]])
        self.assertEqual(self.reject_for(res, "jeeves1"), [])
        self.assertEqual(self.env.sql("SELECT COUNT(*) n FROM opportunities")[0]["n"], 7)  # merged, no second row for the same job
        chk = self.run_cli("job", "check", json={"urls": [CARD["jeeves1"]]})
        self.assertEqual((chk["known"], chk["action"]), (True, "skip"))

    def test_excluded_platform_apply_url_rejected(self):
        self.set_card("quora", apply_url="https://acme.wd5.myworkdayjobs.com/en-US/careers/job/Remote/Engineer_R123")
        res = self.prefetch(max=7)
        self.assertEqual([r["code"] for r in self.reject_for(res, "quora")], ["SKIPPED_EXCLUDED_PLATFORM"])

    def test_old_date_posted_is_not_a_closing_reason(self):
        self.set_card("runware", datePosted=today(400))
        self.set_card("jeeves1", validThrough=today(3))
        res = self.prefetch(max=7)
        self.assertEqual(self.reject_for(res, "runware"), [])
        self.assertIn(CARD["runware"], [c["url"] for c in res["candidates"]])
        r = self.reject_for(res, "jeeves1")
        self.assertEqual([x["code"] for x in r], ["SKIPPED_VACANCY_CLOSED"])
        self.assertIn("validThrough", r[0]["reason"])

    def test_skip_row_on_ats_url_keeps_card_skipped_without_new_opportunity(self):
        self.run_cli("skip", "record", json={"code": "SKIPPED_GEO_RESTRICTED", "phase": "qualification", "url": ASHBY, "employer": "Jeeves",
                                             "title": "Software Engineer", "source_id": "x", "country": "", "run_id": "R0", "reason": "US only"})
        n0 = self.env.sql("SELECT COUNT(*) n FROM opportunities WHERE status='NEW'")[0]["n"]
        self.set_card("jeeves1", apply_url=ASHBY, employer="Jeeves", title="Software Engineer")
        res = self.prefetch(max=7)
        self.assertNotIn(CARD["jeeves1"], [c["url"] for c in res["candidates"]])
        self.assertGreaterEqual(res["skipped_known"], 1)
        chk = self.run_cli("job", "check", json={"urls": [CARD["jeeves1"]]})
        self.assertEqual(chk["action"], "skip", chk)
        res2 = self.prefetch(max=7, run_id="R2")  # the next batch skips it from the batch check, without opening the page
        self.assertNotIn(CARD["jeeves1"], [c["url"] for c in res2["candidates"]])
        self.assertEqual(self.env.sql("SELECT COUNT(*) n FROM opportunities WHERE job_url=? AND status='NEW'", (CARD["jeeves1"],))[0]["n"], 0)
        self.assertGreaterEqual(n0, 0)

    def test_malformed_card_becomes_candidate_with_error_and_crawl_continues(self):
        self.set_card("runware", baseSalary={"@type": "MonetaryAmount", "currency": "USD",
                                             "value": {"@type": "QuantitativeValue", "minValue": 9000, "maxValue": 100, "unitText": "MONTH"}})
        res = self.prefetch(max=7)
        bad = [c for c in res["candidates"] if c["url"] == CARD["runware"]]
        self.assertEqual(len(bad), 1)
        self.assertTrue(bad[0].get("error"), bad)
        self.assertTrue(any(CARD["runware"] in e for e in res["errors"]))
        self.assertGreaterEqual(len(res["candidates"]), 2)  # the other cards were processed
        self.assertEqual(self.env.last_code, 0)

    def test_off_discipline_title_rejected(self):
        self.set_card("partner", title="Partner, Talent")
        res = self.prefetch(max=7)
        self.assertEqual([r["code"] for r in self.reject_for(res, "partner")], ["SKIPPED_TECHNICAL_MISMATCH"])

    def test_specialty_title_no_cv_covers_is_rejected_without_a_browser(self):
        # "Engineer" alone used to keep any title: a security or ML research role then cost a browser dispatch to be skipped
        self.set_card("partner", title="Staff Application Security Engineer")
        self.set_card("runware", title="Senior Machine Learning Scientist")
        res = self.prefetch(max=7)
        for name in ("partner", "runware"):
            r = self.reject_for(res, name)
            self.assertEqual([x["code"] for x in r], ["SKIPPED_TECHNICAL_MISMATCH"], name)
            self.assertIn("matches no CV category", r[0]["reason"])

    def test_titles_a_cv_covers_or_generic_titles_are_kept(self):
        # the fixture profile has a devops CV: a DevOps/SRE title is the user's field; a generic title is left to the description
        self.set_card("partner", title="Senior DevOps Engineer")
        self.set_card("runware", title="Software Engineer, Payments")
        self.set_card("quora", title="Engineering Manager")
        res = self.prefetch(max=7)
        for name in ("partner", "runware", "quora"):
            self.assertEqual(self.reject_for(res, name), [], name)

    def test_description_is_stored_as_text_for_browserless_qualification(self):
        self.set_card("runware", title="Software Engineer", description="<p>Build <b>React</b> apps.</p><ul><li>TypeScript &amp; Node</li></ul>")
        res = self.prefetch(max=7)
        c = [x for x in res["candidates"] if x["url"] == CARD["runware"]][0]
        self.assertTrue(c["description_stored"])
        opp = self.run_cli("opp", "get", "--job-id", c["job_id"])["opportunity"]
        self.assertEqual(opp["description"], "Build React apps.\nTypeScript & Node")
        self.assertIn("no browser needed", opp["notes"])

    def test_dead_card_rejected_and_unreadable_card_kept(self):
        del self.pages[CARD["runware"]]  # 404
        self.pages[CARD["quora"]] = "<html><body>no data</body></html>"
        res = self.prefetch(max=7)
        self.assertEqual([r["code"] for r in self.reject_for(res, "runware")], ["SKIPPED_VACANCY_CLOSED"])
        q = [c for c in res["candidates"] if c["url"] == CARD["quora"]]
        self.assertEqual(len(q), 1)
        self.assertIn("browser", q[0]["note"])

    def test_listing_failure_is_reported(self):
        del self.pages[LISTING]
        res = self.prefetch()
        self.assertIn("listing fetch failed", res["error"])
        self.assertEqual(self.env.last_code, 1)

    def test_speedrun_and_ats_urls_share_one_job(self):
        self.set_card("runware", apply_url=WORKABLE, employer="Runware", title="Staff Software Engineer - Serverless")
        res = self.prefetch(max=7)
        c = [x for x in res["candidates"] if x["url"] == CARD["runware"]][0]
        keys = [r["key"] for r in self.env.sql("SELECT key FROM opp_keys WHERE job_id=?", (c["job_id"],))]
        self.assertIn("ats:srn:6253fe16", keys)
        self.assertIn("ats:workable:3a932ce62b", keys)
        by_speedrun = self.run_cli("job", "check", json={"urls": [CARD["runware"]]})
        by_ats = self.run_cli("job", "check", json={"urls": [WORKABLE]})
        self.assertEqual(by_speedrun["job_id"], c["job_id"])
        self.assertEqual(by_ats["job_id"], c["job_id"])
        # the same vacancy under another speedrun slug (same 8-hex id) is the same job
        again = self.run_cli("job", "check", json={"urls": [BASE + "/jobs/other-slug-6253fe16?ref=x"]})
        self.assertEqual(again["job_id"], c["job_id"])

    def test_usage_errors(self):
        for bad in ({"source_id": "", "url": LISTING, "run_id": "R"}, {"source_id": "s", "url": "ftp://x", "run_id": "R"},
                    {"source_id": "s", "url": LISTING, "run_id": "R", "max": 0}):
            r = self.run_cli("job", "prefetch", json=bad, expect=2)
            self.assertTrue(r.get("usage"))
