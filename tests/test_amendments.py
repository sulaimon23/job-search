"""BUILD-SPEC section 8 (v1.1 amendments) A-L, plus the review defects behind them."""
import copy
import json
import os
import sqlite3
import zipfile
import xml.etree.ElementTree as ET

from tests.helpers import BaseCase, Env, HERE, T0

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
OK_EVAL = {
    "urls": ["https://careers.example.com/jobs/1"], "access": {}, "geo": {"work_mode": "remote", "accepted_countries": ["NG"]},
    "compensation": {"min_amount": 5000, "currency": "USD", "period": "month", "guaranteed": True},
    "form": {"fields": [{"label": "Email", "required": True}]}, "technical_fit": {"score": 0.8},
}
GH_BOARD = "https://boards.greenhouse.io/acme/jobs/4012345"
GH_EMPLOYER = "https://acme.example/careers/frontend?gh_jid=4012345"


class RulesStrictTypingTests(BaseCase):
    """8E + review item 2/4/7."""

    def ev(self, expect=0, **over):
        p = copy.deepcopy(OK_EVAL)
        for k, v in over.items():
            p[k] = v
        return self.run_cli("rules", "evaluate", json=p, expect=expect)

    def assertCode(self, r, code):
        self.assertEqual((r["decision"], r["code"]), ("skip", code), r)

    def test_baseline_proceeds(self):
        self.assertEqual(self.ev()["decision"], "proceed")

    def test_urls_as_string_is_wrapped_not_iterated(self):
        self.assertCode(self.ev(urls="https://acme.wd5.myworkdayjobs.com/en-US/ext/job/1"), "SKIPPED_EXCLUDED_PLATFORM")
        self.assertEqual(self.ev(urls="https://careers.example.com/jobs/1")["decision"], "proceed")

    def test_platform_check_needs_a_url(self):
        for urls in ([], "", [""], None):
            self.assertCode(self.ev(urls=urls), "SKIPPED_SITE_INACCESSIBLE")
        p = copy.deepcopy(OK_EVAL)
        del p["urls"]
        self.assertCode(self.run_cli("rules", "evaluate", json=p), "SKIPPED_SITE_INACCESSIBLE")
        self.ev(urls=[123], expect=2)
        self.ev(urls={"u": "x"}, expect=2)

    def test_checks_subset_for_application_execution(self):
        p = {"checks": ["platform", "access", "form"], "urls": ["https://careers.example.com/jobs/1"], "access": {},
             "form": {"fields": [{"label": "Email", "required": True}]}}
        r = self.run_cli("rules", "evaluate", json=p)
        self.assertEqual(r["decision"], "proceed", r)
        self.assertEqual(r["checks_run"], ["platform", "access", "form"])
        for name in ("geography", "compensation", "technical"):
            self.assertEqual(r["checks"][name]["status"], "not_checked")
        self.assertEqual(r["answers"], {"Email": "jane@example.com"})
        self.assertCode(self.run_cli("rules", "evaluate", json=dict(p, urls="https://proxify.io/x")), "SKIPPED_EXCLUDED_PLATFORM")
        self.run_cli("rules", "evaluate", json=dict(p, checks=["platform", "bogus"]), expect=2)
        self.run_cli("rules", "evaluate", json=dict(p, checks=[]), expect=2)
        q = dict(p)
        del q["form"]
        self.run_cli("rules", "evaluate", json=q, expect=2)  # form explicitly requested but not supplied

    def test_restrictive_access_flags_fail_closed(self):
        for val in (True, "false", "no", 0, None, "true", 1):
            self.assertCode(self.ev(access={"captcha": val}), "SKIPPED_CAPTCHA_OR_VERIFICATION")
            self.assertCode(self.ev(access={"login_required": val}), "SKIPPED_LOGIN_REQUIRED")
            self.assertCode(self.ev(access={"closed": val}), "SKIPPED_VACANCY_CLOSED")
            self.assertCode(self.ev(access={"account_creation_required": val}), "SKIPPED_ACCOUNT_CREATION_REQUIRED")
            self.assertCode(self.ev(access={"inaccessible": val}), "SKIPPED_SITE_INACCESSIBLE")
        self.assertEqual(self.ev(access={"captcha": False, "login_required": False, "closed": False})["decision"], "proceed")

    def test_permissive_flags_need_exact_true(self):
        for val in ("true", "yes", 1, None):
            self.assertCode(self.ev(access={"login_required": True, "already_logged_in": val}), "SKIPPED_LOGIN_REQUIRED")
            self.assertCode(self.ev(geo={"work_mode": "remote", "explicit_worldwide": val}), "SKIPPED_GEO_UNVERIFIED")
            self.assertCode(self.ev(geo={"work_mode": "remote", "accepted_regions": ["emea"], "region_includes_nigeria_explicitly": val}),
                            "SKIPPED_GEO_UNVERIFIED")
            self.assertCode(self.ev(geo={"work_mode": "hybrid", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": ["DE"], "relocation_support": val}), "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.ev(geo={"work_mode": "remote", "explicit_worldwide": True})["decision"], "proceed")

    def test_work_authorization_flag(self):
        for val in (True, "false", "no", 0, None):
            # DE: the candidate is authorised in NG only (facts.work_authorization.countries), so a requirement about NG would be met
            self.assertCode(self.ev(geo={"accepted_countries": ["DE"], "role_country": "DE", "requires_existing_work_authorization": val}), "SKIPPED_WORK_AUTH_REQUIRED")
        self.assertEqual(self.ev(geo={"accepted_countries": ["NG"], "requires_existing_work_authorization": False})["decision"], "proceed")

    def test_country_lists_accept_iso3_names_and_bare_strings(self):
        for excl in ("Nigeria", "NGA", ["nigeria"], "NG", ["Federal Republic of Nigeria"], "Africa"):
            self.assertCode(self.ev(geo={"explicit_worldwide": True, "excluded_countries": excl}), "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.ev(geo={"explicit_worldwide": True, "excluded_countries": ["USA", "Germany"]})["decision"], "proceed")
        for acc in ("Nigeria", "NGA", ["ng"], "NG"):
            self.assertEqual(self.ev(geo={"work_mode": "remote", "accepted_countries": acc})["decision"], "proceed", acc)
        self.assertCode(self.ev(geo={"work_mode": "remote", "accepted_countries": "Niger"}), "SKIPPED_GEO_UNVERIFIED")
        for req in ("United States", "USA", ["us"], "Germany"):
            self.assertCode(self.ev(geo={"work_mode": "remote", "explicit_worldwide": True, "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": req}), "SKIPPED_GEO_RESTRICTED")
        self.assertEqual(self.ev(geo={"work_mode": "remote", "residence_requirement_quote": "Applicants must be located in this country", "requires_residence_in": "Nigeria", "accepted_countries": "NGA"})["decision"], "proceed")

    def test_timezone_non_numeric_is_unverified_not_a_crash(self):
        for bad in ("PST", "inf", float("nan"), float("inf"), "", [1], True, 99):
            r = self.ev(geo={"explicit_worldwide": True, "timezone_utc_min": bad, "timezone_utc_max": 3})
            self.assertCode(r, "SKIPPED_GEO_UNVERIFIED")
        self.assertEqual(self.ev(geo={"explicit_worldwide": True, "timezone_utc_min": "-1", "timezone_utc_max": "UTC+3"})["decision"], "proceed")
        self.assertCode(self.ev(geo={"explicit_worldwide": True, "timezone_utc_min": "-8", "timezone_utc_max": -5}), "SKIPPED_GEO_RESTRICTED")
        self.assertCode(self.ev(geo={"explicit_worldwide": True, "timezone_utc_min": 3, "timezone_utc_max": -3}), "SKIPPED_GEO_UNVERIFIED")

    def test_compensation_requires_exact_guarantee_and_finite_amounts(self):
        base = {"min_amount": 5000, "currency": "USD", "period": "month"}
        self.assertCode(self.ev(compensation=base), "SKIPPED_COMPENSATION_UNVERIFIED")  # missing guaranteed is NOT guaranteed
        for g in ("true", 1, None, "yes"):
            self.assertCode(self.ev(compensation=dict(base, guaranteed=g)), "SKIPPED_COMPENSATION_UNVERIFIED")
        for amt in ("5000", float("nan"), float("inf"), "inf", -5000, 0, True):
            self.assertCode(self.ev(compensation=dict(base, guaranteed=True, min_amount=amt)), "SKIPPED_COMPENSATION_UNVERIFIED")
        self.assertCode(self.ev(compensation=dict(base, guaranteed=True, requires_accepting_amount="abc")), "SKIPPED_COMPENSATION_UNVERIFIED")
        self.ev(compensation=dict(base, guaranteed=True, max_amount=4000), expect=2)  # min > max is a usage error
        for cur in ("$", "US$", "dollars", "", None, 840):
            self.assertCode(self.ev(compensation=dict(base, guaranteed=True, currency=cur)), "SKIPPED_COMPENSATION_UNVERIFIED")
        self.assertEqual(self.ev(compensation=dict(base, guaranteed=True, currency="usd"))["decision"], "proceed")

    def test_hourly_uses_hours_per_week(self):
        hourly = {"min_amount": 30, "currency": "USD", "period": "hour", "guaranteed": True}
        r = self.ev(compensation=hourly)  # default 40h: 30 x 173.33 = 5199.9
        self.assertEqual(r["decision"], "proceed", r)
        r = self.ev(compensation=dict(hourly, hours_per_week=20))  # 30 x 20 x 52/12 = 2600
        self.assertCode(r, "SKIPPED_BELOW_MIN_COMPENSATION")
        self.assertAlmostEqual(r["checks"]["compensation"]["info"]["monthly_usd"], 2600.0, places=2)
        self.assertCode(self.ev(compensation=dict(hourly, hours_per_week="20")), "SKIPPED_COMPENSATION_UNVERIFIED")
        self.assertCode(self.ev(compensation=dict(hourly, hours_per_week=200)), "SKIPPED_COMPENSATION_UNVERIFIED")

    def test_technical_score_must_be_a_number(self):
        for sc in ("0.9", 1.5, float("nan"), True):
            self.assertCode(self.ev(technical_fit={"score": sc}), "SKIPPED_TECHNICAL_MISMATCH")

    def test_fx_convert_rejects_non_finite_amount(self):
        r = self.run_cli("fx", "convert", "--amount", "inf", "--currency", "USD", "--period", "month")
        self.assertEqual((r["monthly_usd"], r["verified"]), (None, False))


class OpportunityFieldTests(BaseCase):
    """8A, 8C, 8D."""

    def test_upsert_keeps_every_supplied_field_and_reports_ignored_keys(self):
        long_desc = "x" * 25000
        r = self.run_cli("opp", "upsert", json={
            "employer": "Acme", "title": "Frontend Engineer", "apply_url": "https://acme.example/apply/1", "canonical_url": "https://acme.example/jobs/1",
            "location_text": "Remote (Africa)", "description": long_desc, "posted_at": "2026-03-01", "source_url": "https://board.example/search?q=fe",
            "source_post_url": "https://linkedin.com/posts/abc", "post_author": {"name": "Jo Hiring", "title": "CTO", "linkedin": "https://linkedin.com/in/jo"},
            "origin": "signal", "salary_text": "$5k-$7k/month", "geo_facts": {"accepted_countries": ["NG"]}, "comp_facts": '{"min_amount": 5000}',
            "status": "DISCOVERED", "favourite_colour": "blue"})
        self.assertTrue(r["created"])
        self.assertEqual(r["ignored_keys"], ["favourite_colour"])
        self.assertEqual(r["truncated"], ["description"])
        o = self.run_cli("opp", "get", "--job-id", r["job_id"])["opportunity"]
        self.assertEqual((o["application_url"], o["job_url"], o["location"]), ("https://acme.example/apply/1", "https://acme.example/jobs/1", "Remote (Africa)"))
        self.assertEqual(len(o["description"]), 20000)
        self.assertEqual((o["posted_at"], o["source_url"], o["source_post_url"]), ("2026-03-01", "https://board.example/search?q=fe", "https://linkedin.com/posts/abc"))
        self.assertEqual((o["post_author_name"], o["post_author_title"], o["post_author_linkedin"]), ("Jo Hiring", "CTO", "https://linkedin.com/in/jo"))
        self.assertEqual((o["origin"], o["salary_text"], o["status"]), ("signal", "$5k-$7k/month", "NEW"))
        self.assertEqual(o["geo_facts"], {"accepted_countries": ["NG"]})
        self.assertEqual(o["comp_facts"], {"min_amount": 5000})
        self.assertEqual(self.run_cli("opp", "list", "--status", "DISCOVERED")["count"], 1)
        self.run_cli("opp", "upsert", json={"employer": "B", "title": "T", "origin": "rumour"}, expect=2)
        self.run_cli("opp", "upsert", json={"employer": "B", "title": "T", "geo_facts": "{not json"}, expect=2)
        self.run_cli("opp", "upsert", json={"employer": "B", "title": "T", "gross_monthly_usd": "inf"}, expect=2)

    def test_opp_set_new_flags_and_get_arrays(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Eng", "job_url": "https://acme.example/j/9"})["job_id"]
        r = self.run_cli("opp", "set", "--job-id", jid, "--geo-facts", '{"explicit_worldwide": true}', "--comp-facts", '{"guaranteed": true}',
                         "--nigeria-eligibility", "explicit_worldwide", "--technical-fit", "0.8", "--gross-monthly-usd", "5200",
                         "--salary-qualification", "meets_floor", "--visa-sponsorship", "no", "--work-mode", "remote", "--status", "QUALIFIED", "--run-id", "R-x")
        self.assertTrue(r["updated"], r)
        self.run_cli("contact", "upsert", json={"email": "jo@acme.example", "employer": "Acme", "title": "CTO", "job_id": jid, "email_source": "team page"})
        g = self.run_cli("opp", "get", "--job-id", jid)
        o = g["opportunity"]
        self.assertEqual(o["geo_facts"], {"explicit_worldwide": True})
        self.assertEqual((o["gross_monthly_usd"], o["work_mode"], o["visa_sponsorship"], o["qualified_run_id"]), (5200.0, "remote", "no", "R-x"))
        self.assertEqual(g["contacts"][0]["position"], "CTO")
        self.assertEqual(g["contacts"][0]["email_source"], "team page")
        self.assertIn("applications", g)
        self.assertIn("outreach", g)
        self.run_cli("opp", "set", "--job-id", jid, "--geo-facts", "not json", expect=2)
        self.run_cli("opp", "set", "--job-id", jid, "--gross-monthly-usd", "inf", expect=2)
        self.run_cli("opp", "set", "--job-id", jid, "--gross-monthly-usd", "abc", expect=2)

    def test_application_status_enum_kept(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Eng", "job_url": "https://acme.example/j/1"})["job_id"]
        self.run_cli("opp", "set", "--job-id", jid, "--application-status", "APPLYING", expect=2)
        self.run_cli("opp", "list", "--application-status", "APPLYING", expect=2)
        self.assertTrue(self.run_cli("opp", "set", "--job-id", jid, "--status", "APPLYING")["updated"])

    def test_outreach_candidates_include_signal_new_rows_board_first(self):
        sig = self.run_cli("opp", "upsert", json={"employer": "SigCo", "title": "FE", "source_post_url": "https://linkedin.com/posts/1", "origin": "signal"})["job_id"]
        board_new = self.run_cli("opp", "upsert", json={"employer": "BoardCo", "title": "FE", "job_url": "https://b.example/1"})["job_id"]
        q = self.run_cli("opp", "upsert", json={"employer": "QualCo", "title": "FE", "job_url": "https://q.example/1", "status": "QUALIFIED"})["job_id"]
        sig_done = self.run_cli("opp", "upsert", json={"employer": "SigDone", "title": "FE", "origin": "signal", "outreach_status": "SENT"})["job_id"]
        got = [c["job_id"] for c in self.run_cli("opp", "outreach-candidates")["candidates"]]
        self.assertEqual(got, [q, sig])
        self.assertNotIn(board_new, got)
        self.assertNotIn(sig_done, got)
        self.run_cli("dnc", "add", json={"employer": "SigCo"})
        self.assertEqual([c["job_id"] for c in self.run_cli("opp", "outreach-candidates")["candidates"]], [q])
        self.assertEqual(self.run_cli("opp", "list", "--origin", "signal")["count"], 2)


class MergeAndIdentityTests(BaseCase):
    """8B + review item 5/6."""

    def test_merge_only_fills_empty_columns_and_appends_notes(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Frontend Engineer", "job_url": "https://acme.example/jobs/1",
                                                 "country": "NG", "salary": "5000 USD", "notes": "first"})
        b = self.run_cli("opp", "upsert", json={"employer": "Acme Inc", "title": "Frontend Engineer", "job_url": "https://board.example/x/77",
                                                 "application_url": "https://acme.example/apply/1", "country": "US", "salary": "1000 USD",
                                                 "location": "Remote", "notes": "second", "gross_monthly_usd": 1000})
        self.assertEqual(b["job_id"], a["job_id"])
        self.assertEqual(sorted(b["filled"]), ["application_url", "gross_monthly_usd", "location", "notes"])
        o = self.run_cli("opp", "get", "--job-id", a["job_id"])["opportunity"]
        self.assertEqual((o["country"], o["salary"], o["job_url"]), ("NG", "5000 USD", "https://acme.example/jobs/1"))
        self.assertEqual((o["location"], o["application_url"]), ("Remote", "https://acme.example/apply/1"))
        self.assertEqual(o["notes"], "first\n---\nsecond")
        self.run_cli("opp", "upsert", json={"job_url": "https://acme.example/jobs/1", "notes": "second"})  # same note is not appended twice
        self.assertEqual(self.run_cli("opp", "get", "--job-id", a["job_id"])["opportunity"]["notes"], "first\n---\nsecond")

    def test_different_requisition_ids_are_never_merged_on_employer_title(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Software Engineer", "ats_req_id": "R-1", "job_url": "https://acme.example/r1"})
        b = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Software Engineer", "ats_req_id": "R-2", "job_url": "https://acme.example/r2"})
        self.assertNotEqual(a["job_id"], b["job_id"])
        self.assertTrue(b["created"])
        c = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Software Engineer", "job_url": GH_BOARD})
        d = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Software Engineer", "job_url": "https://boards.greenhouse.io/acme/jobs/999999"})
        self.assertNotEqual(c["job_id"], d["job_id"])  # disjoint ATS identities

    def test_location_suffixes_are_stripped_from_titles(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Senior Frontend Engineer", "job_url": "https://acme.example/1"})
        for t in ("Senior Frontend Engineer (Remote)", "Senior Frontend Engineer - Remote", "Senior Frontend Engineer – EMEA",
                  "Senior Frontend Engineer | Remote, US", "Senior Frontend Engineer (Remote - United Kingdom)"):
            self.assertEqual(self.run_cli("opp", "upsert", json={"employer": "Acme", "title": t})["job_id"], a["job_id"], t)
        other = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Senior Frontend Engineer (Angular)"})
        self.assertNotEqual(other["job_id"], a["job_id"])

    def test_ats_identity_unifies_board_and_employer_urls(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "FE", "job_url": GH_BOARD})
        b = self.run_cli("opp", "upsert", json={"employer": "ACME Corp", "title": "Frontend Developer", "job_url": GH_EMPLOYER})
        self.assertEqual(b["job_id"], a["job_id"])
        self.assertIn("ats:gh:4012345", b["duplicate_keys"])
        lv = "https://jobs.lever.co/acme/1B2C3D4E-1111-2222-3333-444455556666"
        l1 = self.run_cli("opp", "upsert", json={"job_url": lv})
        l2 = self.run_cli("opp", "upsert", json={"job_url": "https://jobs.lever.co/ACME/1b2c3d4e-1111-2222-3333-444455556666/apply"})
        self.assertEqual(l1["job_id"], l2["job_id"])
        li1 = self.run_cli("opp", "upsert", json={"job_url": "https://www.linkedin.com/jobs/search/?currentJobId=3912345678&geoId=105365761&keywords=frontend"})
        li2 = self.run_cli("opp", "upsert", json={"job_url": "https://www.linkedin.com/jobs/collections/recommended/?currentJobId=3912345678&origin=JYMBII"})
        li3 = self.run_cli("opp", "upsert", json={"job_url": "https://www.linkedin.com/jobs/view/3912345678/"})
        self.assertEqual(len({li1["job_id"], li2["job_id"], li3["job_id"]}), 1)
        ind1 = self.run_cli("opp", "upsert", json={"job_url": "https://ng.indeed.com/viewjob?jk=ab12cd34ef567890&from=serp"})
        ind2 = self.run_cli("opp", "upsert", json={"job_url": "https://www.indeed.com/rc/clk?jk=AB12CD34EF567890&fccid=1"})
        self.assertEqual(ind1["job_id"], ind2["job_id"])
        w1 = self.run_cli("opp", "upsert", json={"job_url": "https://apply.workable.com/acme/j/AB12CD34EF/"})
        w2 = self.run_cli("opp", "upsert", json={"job_url": "https://apply.workable.com/acme/j/ab12cd34ef/apply"})
        self.assertEqual(w1["job_id"], w2["job_id"])
        a1 = self.run_cli("opp", "upsert", json={"job_url": "https://jobs.ashbyhq.com/acme/9b2c3d4e-1111-2222-3333-444455556666"})
        a2 = self.run_cli("opp", "upsert", json={"job_url": "https://jobs.ashbyhq.com/acme/9B2C3D4E-1111-2222-3333-444455556666/application"})
        self.assertEqual(a1["job_id"], a2["job_id"])

    def test_second_submitted_for_same_vacancy_on_another_row_is_rejected(self):
        a = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "FE", "job_url": GH_BOARD})["job_id"]
        self.assertTrue(self.run_cli("app", "record", json={"job_id": a, "result": "SUBMITTED", "confirmation_evidence": "thanks"})["recorded"])
        # a row written by the old version for the same vacancy (no ATS key of its own)
        self.env.sql("INSERT INTO opportunities(job_id,employer,employer_norm,title,title_norm,job_url,status,created_at,updated_at) "
                     "VALUES('J-legacy','Acme Corp','acme','Frontend Developer','frontend developer',?, 'QUALIFIED',?,?)", (GH_EMPLOYER, T0, T0))
        r = self.run_cli("app", "record", json={"job_id": "J-legacy", "result": "SUBMITTED", "confirmation_evidence": "thanks again"})
        self.assertEqual((r["recorded"], r["code"], r["existing_job_id"]), (False, "SKIPPED_DUPLICATE_APPLICATION", a), r)
        d = self.run_cli("dedupe", "application", json={"canonical_url": GH_EMPLOYER})
        self.assertTrue(d["duplicate"])
        self.assertEqual(d["matches"][0]["reason"], "same_ats_identity")
        d = self.run_cli("dedupe", "application", json={"employer": "Acme", "title": "FE (Remote)"})
        self.assertTrue(d["duplicate"])


class TransientSkipTests(BaseCase):
    """8G."""

    def setUp(self):
        super().setUp()
        self.jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "FE", "job_url": "https://acme.example/1", "status": "QUALIFIED"})["job_id"]

    def skip(self, code, phase, expect=0, **kw):
        d = {"job_id": self.jid, "code": code, "phase": phase, "reason": "test", "run_id": "R-1"}
        d.update(kw)
        return self.run_cli("skip", "record", json=d, expect=expect)

    def opp(self):
        return self.run_cli("opp", "get", "--job-id", self.jid)["opportunity"]

    def test_phase_is_required_and_validated(self):
        d = {"job_id": self.jid, "code": "SKIPPED_LOGIN_REQUIRED"}
        self.run_cli("skip", "record", json=d, expect=2)
        self.run_cli("skip", "record", json=dict(d, phase="lunch"), expect=2)
        r = self.skip("SKIPPED_LOGIN_REQUIRED", "application_execution")  # legacy name accepted, stored normalised
        self.assertEqual(r["phase"], "application")
        self.assertEqual(self.env.sql("SELECT phase FROM skipped_items")[0]["phase"], "application")

    def test_transient_outreach_skip_keeps_candidate_retryable(self):
        for code in ("SKIPPED_EMAIL_QUOTA_REACHED", "SKIPPED_GMAIL_UNAVAILABLE", "SKIPPED_ATTACHMENT_FAILED", "SKIPPED_BROWSER_UNAVAILABLE", "SKIPPED_CV_UNAVAILABLE"):
            r = self.skip(code, "outreach")
            self.assertTrue(r["transient"] and r["retryable"], r)
            o = self.opp()
            self.assertEqual((o["status"], o["outreach_status"]), ("QUALIFIED", "PENDING"), code)
            self.assertIn(self.jid, [c["job_id"] for c in self.run_cli("opp", "outreach-candidates")["candidates"]])
        self.assertEqual({r["transient"] for r in self.env.sql("SELECT transient FROM skipped_items")}, {1})
        self.skip("SKIPPED_NO_VERIFIED_EMAIL", "outreach")  # permanent
        self.assertEqual(self.opp()["outreach_status"], "SKIPPED")
        self.skip("SKIPPED_GMAIL_UNAVAILABLE", "outreach", run_id="R-2")  # a transient skip never resurrects a permanent one
        self.assertEqual(self.opp()["outreach_status"], "SKIPPED")

    def test_transient_application_skip_keeps_job_applicable(self):
        self.run_cli("opp", "set", "--job-id", self.jid, "--status", "APPLYING")
        self.skip("SKIPPED_BROWSER_UNAVAILABLE", "application")
        o = self.opp()
        self.assertEqual((o["status"], o["application_status"]), ("QUALIFIED", ""))
        self.skip("SKIPPED_LOGIN_REQUIRED", "application")
        o = self.opp()
        self.assertEqual((o["status"], o["application_status"]), ("SKIPPED", "SKIPPED"))

    def test_form_extraction_unverified_is_transient(self):
        # regression: a dropdown that failed to hydrate even after a bounded retry must stay retryable,
        # never treated the same as a genuine unanswerable-field rejection
        self.run_cli("opp", "set", "--job-id", self.jid, "--status", "APPLYING")
        r = self.skip("SKIPPED_FORM_EXTRACTION_UNVERIFIED", "application")
        self.assertTrue(r["transient"] and r["retryable"], r)
        o = self.opp()
        self.assertEqual((o["status"], o["application_status"]), ("QUALIFIED", ""))

    def test_transient_skip_does_not_create_dead_stub(self):
        r = self.run_cli("skip", "record", json={"url": "https://new.example/9", "employer": "New", "title": "X", "code": "SKIPPED_BROWSER_UNAVAILABLE",
                                                  "phase": "application"})
        self.assertIsNone(r["job_id"])
        self.assertEqual(self.run_cli("opp", "list")["count"], 1)


class TruthfulSendTests(BaseCase):
    """8H + review items 3/11."""

    def send(self, n, **kw):
        d = {"job_id": "J-%d" % n, "employer": "Emp %d" % n, "email": "p%d@e%d.example" % (n, n), "subject": "s", "body": self.env.body("Emp %d" % n),
             "gmail_message_ref": "gm-%d" % n, "sent_at": T0, "status": "SENT"}
        d.update(kw)
        return self.run_cli("outreach", "record", json=d)

    def test_duplicate_sent_is_recorded_with_violation_and_blocks_future_resends(self):
        self.send(1)
        r = self.send(2, email="p1@e1.example")
        self.assertTrue(r["recorded"])
        self.assertEqual(r["violations"], ["DUPLICATE_OUTREACH"])
        self.assertEqual(len(self.env.sql("SELECT * FROM outreach WHERE status='SENT'")), 2)
        self.assertTrue(self.run_cli("dedupe", "outreach", json={"job_id": "J-2", "email": "p1@e1.example"})["duplicate"])
        a = self.run_cli("audit")
        self.assertIn("DUPLICATE_OUTREACH", [i["code"] for i in a["issues"]])
        # only the original send gets a follow-up slot; a duplicate send never gets its own (review item 2)
        self.assertEqual(len(self.env.sql("SELECT * FROM followups")), 1)
        self.assertIsNone(r["followup_due_at"])

    def test_failed_then_sent_with_same_ref_upgrades_row(self):
        f = self.send(1, status="FAILED", reason="compose crashed after send?")
        self.assertEqual(f["status"], "FAILED")
        s = self.send(1)
        self.assertTrue(s["recorded"] and s.get("upgraded_from_failed"), s)
        self.assertEqual(s["outreach_id"], f["outreach_id"])
        rows = self.env.sql("SELECT status, sent_day FROM outreach")
        self.assertEqual([(r["status"], r["sent_day"]) for r in rows], [("SENT", "2026-03-10")])
        self.assertEqual(len(self.env.sql("SELECT * FROM followups")), 1)
        self.assertTrue(self.send(1)["idempotent"])

    def test_missing_recipient_still_recorded(self):
        r = self.send(1, email="")
        self.assertTrue(r["recorded"])
        self.assertEqual(r["violations"], ["MISSING_RECIPIENT"])
        self.assertIn("MISSING_RECIPIENT", [i["code"] for i in self.run_cli("audit")["issues"]])
        self.assertEqual(self.send(9, gmail_message_ref="", gmail_confirmation="")["code"], "EVIDENCE_REQUIRED")

    def test_override_reason_field_is_required_and_stored(self):
        self.send(1, employer="Initech", body=self.env.body("Initech"))
        r = self.send(2, employer="Initech", body=self.env.body("Initech"), email="other@initech.example", reason="documented")  # `reason` is not an override
        self.assertEqual(r["violations"], ["DUPLICATE_OUTREACH"])
        r = self.send(3, employer="Initech", body=self.env.body("Initech"), email="third@initech.example", override_reason="different team; CTO asked to contact")
        self.assertEqual(r["violations"], [])
        self.assertEqual(self.env.sql("SELECT override_reason FROM outreach WHERE gmail_message_ref='gm-3'")[0]["override_reason"],
                         "different team; CTO asked to contact")
        self.assertTrue(self.env.sql("SELECT * FROM events WHERE type='employer_window_override'"))

    def test_followup_rules(self):
        oid = self.send(1)["outreach_id"]
        fu = {"outreach_id": oid, "gmail_message_ref": "fu-1", "sent_at": "2026-03-17T10:00:00Z"}
        self.run_cli("followup", "record", json=dict(fu, allow_early=True), expect=2)
        self.assertEqual(self.run_cli("followup", "record", json=dict(fu, gmail_message_ref="gm-1"))["code"], "FOLLOWUP_REF_REUSED")
        self.env.sql("UPDATE followups SET due_at='2026-03-11T00:00:00Z'")  # a tampered due date does not help
        self.assertEqual(self.run_cli("followup", "record", json=dict(fu, sent_at="2026-03-13T10:00:00Z"))["code"], "FOLLOWUP_NOT_DUE")
        self.assertEqual(self.run_cli("followup", "record", json=dict(fu, sent_at="2099-01-01T00:00:00Z"))["code"], "INVALID_SENT_AT")
        self.run_cli("followup", "record", json=dict(fu, sent_at="not a date"), expect=2)
        ok = self.run_cli("followup", "record", json=fu)
        self.assertEqual((ok["recorded"], ok["violations"]), (True, []))
        self.assertTrue(self.run_cli("followup", "record", json=fu)["idempotent"])

    def test_followup_quota_breach_is_recorded(self):
        oid = self.send(1)["outreach_id"]
        for n in range(2, 12):
            self.send(n, sent_at="2026-03-17T08:00:00Z")
        r = self.run_cli("followup", "record", json={"outreach_id": oid, "gmail_message_ref": "fu-1", "sent_at": "2026-03-17T11:00:00Z"})
        self.assertEqual((r["recorded"], r["violations"]), (True, ["QUOTA_EXCEEDED"]))


class LockTests(BaseCase):
    """8I + review item 7/8."""

    def test_owner_required(self):
        self.run_cli("lock", "claim", "--key", "job:J-1", expect=2)
        self.run_cli("lock", "release", "--key", "job:J-1", expect=2)

    def test_release_of_someone_elses_live_lock_is_refused(self):
        self.assertTrue(self.run_cli("lock", "claim", "--key", "job:J-1", "--owner", "R-1:application-execution")["claimed"])
        # a second process of the same owner refreshes (no pid-based default owner any more)
        self.assertTrue(self.run_cli("lock", "claim", "--key", "job:J-1", "--owner", "R-1:application-execution")["refreshed"])
        r = self.run_cli("lock", "release", "--key", "job:J-1", "--owner", "R-2:outreach")
        self.assertEqual((r["released"], r["code"], r["held_by"]), (False, "LOCK_HELD_BY_OTHER", "R-1:application-execution"))
        self.assertEqual(len(self.env.sql("SELECT * FROM locks")), 1)
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z'")
        self.assertTrue(self.run_cli("lock", "release", "--key", "job:J-1", "--owner", "R-2:outreach")["released"])  # stale: anyone

    def test_all_job_lock_key_forms_are_released_by_skip_and_seen_by_audit(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "B", "job_url": "https://a.example/1"})["job_id"]
        for k in (jid, "job:" + jid, "app:" + jid, "outreach:" + jid):
            self.run_cli("lock", "claim", "--key", k, "--owner", "R:x")
        r = self.run_cli("skip", "record", json={"job_id": jid, "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application", "owner": "R:x"})
        self.assertEqual(r["locks_released"], 4)
        self.run_cli("opp", "set", "--job-id", jid, "--status", "APPLYING")
        self.run_cli("lock", "claim", "--key", "app:" + jid, "--owner", "R:x")
        self.assertNotIn("STUCK_APPLYING", [i["code"] for i in self.run_cli("audit")["issues"]])
        self.run_cli("lock", "release", "--key", "app:" + jid, "--owner", "R:x")
        self.assertIn("STUCK_APPLYING", [i["code"] for i in self.run_cli("audit")["issues"]])

    def test_skip_with_owner_only_releases_own_locks(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "B", "job_url": "https://a.example/1"})["job_id"]
        self.run_cli("lock", "claim", "--key", "job:" + jid, "--owner", "R:other")
        r = self.run_cli("skip", "record", json={"job_id": jid, "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application", "owner": "R:me"})
        self.assertEqual(r["locks_released"], 0)

    def test_skip_without_owner_never_releases_a_live_lock(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "B", "job_url": "https://a.example/1"})["job_id"]
        self.run_cli("lock", "claim", "--key", "job:" + jid, "--owner", "R:other")
        r = self.run_cli("skip", "record", json={"job_id": jid, "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application"})
        self.assertEqual(r["locks_released"], 0)
        self.assertEqual(len(self.env.sql("SELECT * FROM locks")), 1)
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z'")  # expired locks are still cleaned up
        r = self.run_cli("skip", "record", json={"job_id": jid, "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application", "reason": "again"})
        self.assertEqual(r["locks_released"], 1)


class TimeTests(BaseCase):
    """8J + review item 10."""

    def test_naive_timestamps_are_lagos_local(self):
        r = self.run_cli("outreach", "record", json={"job_id": "J-1", "employer": "E", "email": "a@e.example", "gmail_message_ref": "g1",
                                                     "sent_at": "2026-03-10T23:30:00", "status": "SENT"})
        row = self.env.sql("SELECT sent_at, sent_day FROM outreach")[0]
        self.assertEqual((row["sent_at"], row["sent_day"]), ("2026-03-10T22:30:00Z", "2026-03-10"))
        self.assertEqual(r["followup_due_at"], "2026-03-17T22:30:00Z")
        q = self.run_cli("email", "quota", "--now", "2026-03-11T00:30:00")  # 00:30 Lagos is a new day
        self.assertEqual((q["date_lagos"], q["sent_today"]), ("2026-03-11", 0))
        self.run_cli("email", "quota", "--now", "yesterday-ish", expect=2)


class SourceContactReportTests(BaseCase):
    """8K."""

    def test_source_get_and_list_urls(self):
        self.run_cli("source", "update", "--id", "workafro", "--status", "done")
        g = self.run_cli("source", "get", "--id", "workafro")
        self.assertTrue(g["found"])
        s = g["source"]
        self.assertEqual((s["urls"], s["status"], s["region"], s["last_page"]), (["https://workafro.example/"], "done", "africa", 0))
        for k in ("actions", "search_terms", "country", "notes"):
            self.assertIn(k, s)
        self.assertFalse(self.run_cli("source", "get", "--id", "nope")["found"])
        lst = self.run_cli("source", "list", "--kind", "job_board")["sources"]
        self.assertEqual(lst[0]["urls"], ["https://globalboard.example/"])

    def test_contact_title_alias_email_source_and_list(self):
        self.run_cli("contact", "upsert", json={"email": "Jo@Acme.example", "employer": "Acme Ltd", "name": "Jo", "title": "CTO", "email_source": "hunter.io",
                                                "job_id": "J-1"})
        self.run_cli("contact", "upsert", json={"email": "x@other.example", "employer": "Other", "job_id": "J-2"})
        by_job = self.run_cli("contact", "list", "--job-id", "J-1")
        self.assertEqual(by_job["count"], 1)
        c = by_job["contacts"][0]
        self.assertEqual((c["position"], c["email_source"], c["email"], c["dnc"]), ("CTO", "hunter.io", "jo@acme.example", False))
        self.assertEqual(self.run_cli("contact", "list", "--employer", "ACME")["count"], 1)
        self.assertEqual(self.run_cli("contact", "list")["count"], 2)

    def test_contact_merges_into_linkedin_only_row_of_same_job(self):
        a = self.run_cli("contact", "upsert", json={"linkedin_url": "https://www.linkedin.com/in/Jo-Doe/?x=1", "name": "Jo Doe", "employer": "Acme", "job_id": "J-1"})
        self.assertTrue(a["created"])
        b = self.run_cli("contact", "upsert", json={"linkedin_url": "https://www.linkedin.com/in/jo-doe", "email": "jo@acme.example", "job_id": "J-1",
                                                     "position": "CTO", "verification_status": "verified"})
        self.assertEqual((b["contact_id"], b["created"], b.get("merged")), (a["contact_id"], False, True))
        lst = self.run_cli("contact", "list", "--job-id", "J-1")
        self.assertEqual(lst["count"], 1)
        c = lst["contacts"][0]
        self.assertEqual((c["email"], c["position"], c["name"], c["employer"]), ("jo@acme.example", "CTO", "Jo Doe", "Acme"))
        # the same email again updates the same row (no third row)
        d = self.run_cli("contact", "upsert", json={"email": "jo@acme.example", "linkedin_url": "https://www.linkedin.com/in/jo-doe", "job_id": "J-1", "notes": "n"})
        self.assertEqual((d["contact_id"], d["created"]), (a["contact_id"], False))
        self.assertEqual(self.run_cli("contact", "list", "--job-id", "J-1")["count"], 1)

    def test_contact_never_overwrites_a_different_email_and_needs_same_job(self):
        a = self.run_cli("contact", "upsert", json={"linkedin_url": "https://linkedin.com/in/pat", "email": "pat@acme.example", "job_id": "J-1"})
        b = self.run_cli("contact", "upsert", json={"linkedin_url": "https://linkedin.com/in/pat", "email": "other@acme.example", "job_id": "J-1"})
        self.assertTrue(b["created"])
        self.assertNotEqual(a["contact_id"], b["contact_id"])
        self.assertEqual(self.run_cli("contact", "list", "--job-id", "J-1")["count"], 2)
        e = self.run_cli("contact", "upsert", json={"linkedin_url": "https://linkedin.com/in/sam"})
        f = self.run_cli("contact", "upsert", json={"linkedin_url": "https://linkedin.com/in/sam", "email": "sam@x.example", "job_id": "J-9"})
        g = self.run_cli("contact", "upsert", json={"linkedin_url": "https://linkedin.com/in/lee", "job_id": "J-2"})
        h = self.run_cli("contact", "upsert", json={"linkedin_url": "https://linkedin.com/in/lee", "email": "lee@x.example", "job_id": "J-3"})
        self.assertEqual(len({e["contact_id"], g["contact_id"], h["contact_id"]}), 3)
        self.assertFalse(h.get("merged"))
        self.assertTrue(f["created"])  # e has no job_id, so no merge
        self.assertNotEqual(e["contact_id"], f["contact_id"])

    def test_report_verified_statuses_and_real_responses_only(self):
        run_id = self.run_cli("preflight", "--mode", "emails")["run_id"]
        for i, st in enumerate(("verified", "published_official", "guessed", "Deliverable")):
            self.run_cli("contact", "upsert", json={"email": "c%d@x.example" % i, "verification_status": st, "run_id": run_id})
        ids = []
        for n in range(4):
            ids.append(self.run_cli("outreach", "record", json={"job_id": "J-%d" % n, "employer": "E%d" % n, "email": "r%d@e%d.example" % (n, n),
                                                                "gmail_message_ref": "g%d" % n, "status": "SENT", "run_id": run_id})["outreach_id"])
        for oid, rs in zip(ids, ("BOUNCED", "auto_reply", "interested", "not interested")):
            self.run_cli("reply", "update", json={"outreach_id": oid, "reply_status": rs})
        rep = self.run_cli("report", "--mode", "emails", "--run-id", run_id)
        self.assertEqual(rep["emails_verified"], 3)
        self.assertEqual(rep["responses"], 2)


class XlsxTests(BaseCase):
    """8L + review item 9."""

    def test_invalid_xml_characters_and_non_finite_numbers(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Bad￾Chars￿", "title": "T\ud800x", "job_url": "https://a.example/1",
                                                   "notes": "ok\x0bnote"})["job_id"]
        self.env.sql("UPDATE opportunities SET gross_monthly_usd=9e999 WHERE job_id=?", (jid,))
        out = os.path.join(self.env.root, "t.xlsx")
        self.run_cli("export", "xlsx", "--out", out)
        with zipfile.ZipFile(out) as z:
            root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        texts = [t.text for t in root.iter("{%s}t" % NS["m"])]
        self.assertIn("BadChars", texts)
        self.assertIn("T\ufffdx", texts)  # a lone surrogate from JSON input is replaced on the way in
        self.assertIn("oknote", texts)
        self.assertNotIn("inf", "".join(v.text or "" for v in root.iter("{%s}v" % NS["m"])).lower())


class MigrationTests(BaseCase):
    """Schema upgrade of a DB written by v1.0: idempotent ALTER TABLE ADD COLUMN, no data loss, identity keys back-filled."""

    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.cleanup)
        os.makedirs(os.path.dirname(self.env.db_path))
        with open(os.path.join(HERE, "legacy_v1_schema.sql")) as fh:
            ddl = fh.read()
        conn = sqlite3.connect(self.env.db_path)
        conn.executescript(ddl)
        conn.execute("INSERT INTO opportunities(job_id,employer,employer_norm,title,title_norm,job_url,country,salary,status,application_status,created_at,updated_at) "
                     "VALUES('J-old','Acme','acme','Frontend Engineer (Remote)','frontend engineer remote',?,'NG','5000 USD','APPLIED','SUBMITTED',?,?)",
                     (GH_BOARD, T0, T0))
        conn.execute("INSERT INTO opp_keys(key,job_id) VALUES(?, 'J-old')", ("url:" + GH_BOARD,))
        conn.execute("INSERT INTO applications(job_id,result,confirmation_evidence,created_at) VALUES('J-old','SUBMITTED','thanks',?)", (T0,))
        conn.execute("INSERT INTO outreach(job_id,employer,email,status,gmail_message_ref,sent_at,sent_day,created_at) "
                     "VALUES('J-old','Acme','a@acme.example','SENT','g-old',?,'2026-03-10',?)", (T0, T0))
        conn.execute("INSERT INTO contacts(contact_id,contact_key,email,created_at,updated_at) VALUES('C-1','a@acme.example','a@acme.example',?,?)", (T0, T0))
        conn.execute("INSERT INTO skipped_items(skip_key,code,phase,created_at) VALUES('k1','SKIPPED_LOGIN_REQUIRED','application_execution',?)", (T0,))
        conn.commit()
        conn.close()

    def test_upgrade_adds_columns_keeps_data_and_backfills_keys(self):
        r = self.run_cli("init")
        self.assertTrue(r["ok"], r)
        cols = {row["name"] for row in self.env.sql("PRAGMA table_info(opportunities)")}
        for c in ("description", "posted_at", "source_url", "source_post_url", "post_author_name", "post_author_title", "post_author_linkedin",
                  "origin", "salary_text", "geo_facts", "comp_facts"):
            self.assertIn(c, cols)
        self.assertIn("violations", {row["name"] for row in self.env.sql("PRAGMA table_info(outreach)")})
        self.assertIn("transient", {row["name"] for row in self.env.sql("PRAGMA table_info(skipped_items)")})
        self.assertIn("email_source", {row["name"] for row in self.env.sql("PRAGMA table_info(contacts)")})
        self.assertEqual(self.env.sql("SELECT value FROM meta WHERE key='schema_version'")[0]["value"], "6")
        o = self.run_cli("opp", "get", "--job-id", "J-old")["opportunity"]
        self.assertEqual((o["country"], o["salary"], o["status"], o["origin"]), ("NG", "5000 USD", "APPLIED", "board"))
        self.assertEqual(self.env.sql("SELECT violations FROM outreach")[0]["violations"], "[]")
        # back-filled identity: the employer URL form of the same Greenhouse job is recognised as already applied
        self.assertTrue(self.run_cli("dedupe", "application", json={"canonical_url": GH_EMPLOYER})["duplicate"])
        self.assertEqual(self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Frontend Engineer"})["job_id"], "J-old")
        # idempotent: a second open changes nothing
        self.assertTrue(self.run_cli("init")["ok"])
        self.assertEqual(len(self.env.sql("SELECT * FROM opportunities")), 1)
        self.assertTrue(self.run_cli("audit")["ok"], self.run_cli("audit"))
        self.run_cli("export", "xlsx", "--out", os.path.join(self.env.root, "m.xlsx"))


class ExitCodeTests(BaseCase):
    """Review item 5: bad input is a usage error (2), never an internal error (1)."""
    def test_unreadable_json_file(self):
        r = self.run_cli("opp", "upsert", "--json-file", os.path.join(self.env.root, "missing.json"), expect=2)
        self.assertTrue(r["usage"])
        bad = os.path.join(self.env.root, "bad.json")
        with open(bad, "wb") as fh:
            fh.write(b"\xff\xfe not utf-8")
        self.assertTrue(self.run_cli("opp", "upsert", "--json-file", bad, expect=2)["usage"])

    def test_lock_ttl_is_bounded(self):
        for ttl in ("99999999999999", "0", "-5"):
            r = self.run_cli("lock", "claim", "--key", "k", "--owner", "R:x", "--ttl", ttl, expect=2)
            self.assertTrue(r["usage"], ttl)
        self.assertTrue(self.run_cli("lock", "claim", "--key", "k", "--owner", "R:x", "--ttl", "3600")["claimed"])

    def test_wrongly_typed_json_values(self):
        self.assertTrue(self.run_cli("dnc", "add", json={"email": 123}, expect=2)["usage"])
        self.assertTrue(self.run_cli("dnc", "add", json={"domain": ["a.example"]}, expect=2)["usage"])
        self.assertTrue(self.run_cli("dnc", "check", json={"email": ["x"]}, expect=2)["usage"])
        self.assertTrue(self.run_cli("contact", "upsert", json={"email": ["x"]}, expect=2)["usage"])
        self.assertTrue(self.run_cli("contact", "upsert", json={"email": "a@b.example", "name": {"x": 1}}, expect=2)["usage"])
        self.assertTrue(self.run_cli("skip", "record", json={"employer": ["a"], "code": "SKIPPED_LOGIN_REQUIRED", "phase": "discovery"}, expect=2)["usage"])
        self.assertTrue(self.run_cli("rules", "evaluate", json={"mode": ["x"]}, expect=2)["usage"])
        self.assertTrue(self.run_cli("outreach", "record", json={"mode": 5}, expect=2)["usage"])
        # valid input still works
        self.assertTrue(self.run_cli("dnc", "add", json={"email": "a@b.example"})["added"])


class ReplyStatusTests(BaseCase):
    """Review item 13: only real replies set REPLIED; bounces cancel the follow-up, auto-replies keep it."""
    def sent(self, n):
        self.run_cli("opp", "upsert", json={"employer": "E%d" % n, "title": "T", "job_url": "https://e%d.example/j" % n, "status": "QUALIFIED"})
        jid = self.env.sql("SELECT job_id FROM opportunities WHERE employer='E%d'" % n)[0]["job_id"]
        r = self.run_cli("outreach", "record", json={"job_id": jid, "employer": "E%d" % n, "email": "p%d@e.example" % n, "gmail_message_ref": "g%d" % n,
                                                     "sent_at": T0, "status": "SENT"})
        return r["outreach_id"], jid

    def status(self, jid):
        return self.env.sql("SELECT outreach_status FROM opportunities WHERE job_id=?", (jid,))[0]["outreach_status"]

    def fu(self, oid):
        return self.env.sql("SELECT status FROM followups WHERE outreach_id=?", (oid,))[0]["status"]

    def test_real_reply(self):
        oid, jid = self.sent(1)
        r = self.run_cli("reply", "update", json={"outreach_id": oid, "reply_status": "interested"})
        self.assertEqual((self.status(jid), self.fu(oid), r["followup_cancelled"]), ("REPLIED", "CANCELLED", True))

    def test_bounce_cancels_followup_but_is_not_replied(self):
        oid, jid = self.sent(2)
        r = self.run_cli("reply", "update", json={"outreach_id": oid, "reply_status": "BOUNCED"})
        self.assertEqual((self.status(jid), self.fu(oid), r["followup_cancelled"]), ("SENT", "CANCELLED", True))

    def test_auto_reply_keeps_followup_scheduled_and_due(self):
        oid, jid = self.sent(3)
        r = self.run_cli("reply", "update", json={"outreach_id": oid, "reply_status": "auto_reply"})
        self.assertEqual((self.status(jid), self.fu(oid), r["followup_cancelled"]), ("SENT", "SCHEDULED", False))
        self.assertEqual([d["outreach_id"] for d in self.run_cli("followup", "due", "--now", "2026-04-01T00:00:00Z")["due"]], [oid])


class DuplicateFollowupTests(BaseCase):
    """Review round 3, item 2: a duplicate send never yields a second follow-up to the same person for the same job."""
    def setUp(self):
        super().setUp()
        self.jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "SRE", "job_url": "https://acme.example/jobs/77"})["job_id"]

    def send(self, sent_at, **kw):
        return self.run_cli("outreach", "record", json=dict({"job_id": self.jid, "email": "cto@acme.example", "gmail_confirmation": "Message sent",
                                                            "sent_at": sent_at, "run_id": "R"}, **kw))

    def due(self, now="2026-04-30T10:00:00Z"):
        return [d["outreach_id"] for d in self.run_cli("followup", "due", "--now", now)["due"]]

    def test_duplicate_send_gets_no_followup(self):
        a = self.send("2026-03-10T10:00:00Z")
        b = self.send("2026-03-10T10:00:05Z")
        self.assertEqual(b["violations"], ["DUPLICATE_OUTREACH"])
        self.assertIsNone(b["followup_due_at"])
        self.assertEqual(self.due(), [a["outreach_id"]])
        r = self.run_cli("followup", "record", json={"outreach_id": a["outreach_id"], "gmail_confirmation": "fu sent", "sent_at": "2026-04-30T10:00:00Z"})
        self.assertEqual(r["violations"], [])
        self.assertEqual(self.due("2026-04-30T11:00:00Z"), [])

    def test_legacy_scheduled_followups_on_duplicate_rows_are_blocked(self):
        a = self.send("2026-03-10T10:00:00Z")
        b = self.send("2026-03-10T10:00:05Z")
        self.env.sql("INSERT INTO followups(outreach_id,due_at,status,run_id,created_at) VALUES(?,?, 'SCHEDULED','R',?)",
                     (b["outreach_id"], "2026-03-17T10:00:05Z", T0))  # written by an older version
        self.assertEqual(self.due(), [a["outreach_id"]])
        # a row without the violation (e.g. recorded with an override) is still blocked once a follow-up to the same email+job went out
        self.env.sql("UPDATE outreach SET violations='[]' WHERE outreach_id=?", (b["outreach_id"],))
        self.assertEqual(sorted(self.due()), sorted([a["outreach_id"], b["outreach_id"]]))
        self.run_cli("followup", "record", json={"outreach_id": a["outreach_id"], "gmail_confirmation": "fu sent", "sent_at": "2026-04-30T10:00:00Z"})
        self.assertEqual(self.due("2026-04-30T11:00:00Z"), [])
        r = self.run_cli("followup", "record", json={"outreach_id": b["outreach_id"], "gmail_confirmation": "fu 2", "sent_at": "2026-04-30T12:00:00Z"})
        self.assertEqual(r["violations"], ["DUPLICATE_FOLLOWUP"])


class SkipRecordBooleanTests(BaseCase):
    """Review round 3, item 10."""
    def test_alternative_source_used_accepts_booleans(self):
        for i, v in enumerate((False, True, "yes", None)):
            r = self.run_cli("skip", "record", json={"url": "https://x.example/j/%d" % i, "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application",
                                                     "alternative_source_used": v, "run_id": "R"})
            self.assertTrue(r["recorded"], v)
        rows = self.env.sql("SELECT url, alternative_source_used FROM skipped_items ORDER BY url")
        self.assertEqual([r["alternative_source_used"] for r in rows], ["False", "True", "yes", ""])
        r = self.run_cli("skip", "record", json={"url": "https://x.example/j/9", "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application",
                                                 "alternative_source_used": 1, "run_id": "R"}, expect=2)
        self.assertIn("alternative_source_used", r["error"])
