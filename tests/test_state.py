import json
import os
import subprocess
import sys
import unittest
import zipfile
import xml.etree.ElementTree as ET

from tests.helpers import BaseCase, Env, REPO, T0

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}

EXPECTED_SHEETS = ["Opportunities", "Applications", "Direct Outreach", "Contacts", "Email Log", "Country Coverage", "Source Registry", "Follow-up Queue",
                   "Do Not Contact", "Execution Checkpoints", "Skipped Opportunities"]
SPEC_HEADERS = {
    "Opportunities": ["Unique Job ID", "Employer", "Job title", "Country", "Region", "Location", "Job URL", "Original employer URL", "Application URL", "Source platform",
                      "Salary", "Currency", "Gross monthly USD", "Salary qualification", "Remote/hybrid/onsite", "Home-country eligibility", "Visa sponsorship",
                      "Technical fit", "CV selected", "Duplicate status", "Application status", "Outreach status", "Last verified date", "Notes"],
    "Applications": ["Job ID", "Employer", "Role", "Application URL", "Submission date", "CV filename", "Submission result", "Confirmation evidence", "ATS reference",
                     "Failure or skip reason"],
    "Direct Outreach": ["Job ID", "Employer", "Hiring manager", "Contact position", "LinkedIn profile", "Professional email", "Email verification status", "Source post URL",
                        "Email subject", "Complete email body", "CV filename", "Gmail message reference", "Date sent", "Follow-up date", "Reply status"],
    "Skipped Opportunities": ["URL", "Employer", "Position", "Source website", "Country", "Reason skipped", "Date", "Whether another source was used"],
}


def send(env, n, sent_at=T0, **kw):
    d = {"job_id": "J-%d" % n, "employer": "Emp %d" % n, "email": "p%d@e%d.example" % (n, n), "subject": "Subj %d" % n, "body": env.body("Emp %d" % n),
         "cv_filename": "Jane_Doe_Resume.pdf", "gmail_message_ref": "gm-%d" % n, "sent_at": sent_at, "status": "SENT"}
    d.update(kw)
    return env.run("outreach", "record", json=d)


class CheckpointAndSourceTests(BaseCase):
    def test_checkpoint_roundtrip_and_sub_mode_resume(self):
        self.assertFalse(self.run_cli("checkpoint", "load", "--mode", "run")["found"])
        cp = {"mode": "job-board", "run_id": "R-1", "phase": "job_discovery", "source_id": "workafro", "country": "NG", "page": 4,
              "next_action": "open page 5", "pending": ["J-a", "J-b"], "custom": {"x": 1}}
        self.assertTrue(self.run_cli("checkpoint", "save", json=cp)["saved"])
        got = self.run_cli("checkpoint", "load", "--mode", "job-board")
        c = got["checkpoint"]
        self.assertEqual((c["phase"], c["source_id"], c["country"], c["page"], c["next_action"], c["pending"]),
                         ("job_discovery", "workafro", "NG", 4, "open page 5", ["J-a", "J-b"]))
        self.assertEqual(c["extra"], {"custom": {"x": 1}})
        # 'run' mode resume consults sub-mode checkpoints
        r = self.run_cli("checkpoint", "load", "--mode", "run")
        self.assertTrue(r["found"])
        self.assertEqual(r["resume_from"]["source_id"], "workafro")
        self.run_cli("checkpoint", "save", json={"mode": "emails", "phase": "outreach", "next_action": "send to J-9"})
        self.assertEqual(self.run_cli("checkpoint", "load", "--mode", "run")["resume_from"]["phase"], "outreach")
        self.assertEqual(self.run_cli("checkpoint", "load", "--mode", "emails")["checkpoint"]["next_action"], "send to J-9")
        pre = self.run_cli("preflight", "--mode", "run")
        self.assertEqual(pre["resume_checkpoint"]["resume_from"]["phase"], "outreach")
        self.run_cli("checkpoint", "save", json={"mode": "nope"}, expect=2)

    def test_source_next_honours_in_progress_and_last_page(self):
        first = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(first["source"]["id"], "globalboard")
        self.assertEqual(first["last_page"], 0)
        self.assertEqual(first["search_terms"], ["frontend"])
        self.assertEqual(self.run_cli("source", "next", "--kind", "job_board")["source"]["id"], "globalboard")  # not advanced until updated
        self.run_cli("source", "update", "--id", "globalboard", "--status", "done")
        second = self.run_cli("source", "next", "--kind", "job_board")["source"]
        self.assertEqual(second["id"], "workafro")
        self.assertEqual(self.run_cli("source", "next", "--kind", "job_board")["search_terms"], ["AI Engineer", "DevOps & Cloud Engineer", "DevOps", "Cloud Engineer",
                          "Senior Software Engineer", "devops engineer", "software engineer"])  # the profile's CV titles, then registry synonyms
        self.run_cli("source", "update", "--id", "ng-board", "--status", "in_progress", "--last-page", "7", "--note", "page 7 of 12")
        # registry order wins: pending workafro (seq 2) is served before in_progress ng-board (seq 3)
        before = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual((before["source"]["id"], before["resumed"]), ("workafro", False))
        self.run_cli("source", "update", "--id", "workafro", "--status", "done")
        nxt = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(nxt["source"]["id"], "ng-board")  # in_progress resumes when its turn comes
        self.assertEqual(nxt["last_page"], 7)
        self.assertTrue(nxt["resumed"])
        self.assertEqual(nxt["country_scope"], "NG")
        self.run_cli("source", "update", "--id", "ng-board", "--status", "blocked")
        self.assertFalse(self.run_cli("source", "next", "--kind", "job_board")["found"])  # done/skipped/blocked never offered again
        self.assertFalse(self.run_cli("source", "update", "--id", "unknown-id", "--status", "done")["updated"])
        self.assertEqual(self.run_cli("source", "list", "--kind", "job_board")["by_status"], {"done": 2, "blocked": 1})

    def test_source_next_registry_order_beats_in_progress(self):
        self.run_cli("source", "update", "--id", "ng-board", "--status", "in_progress", "--last-page", "5")
        a = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual((a["source"]["id"], a["resumed"], a["last_page"], a["remaining"]), ("globalboard", False, 0, 3))
        self.run_cli("source", "update", "--id", "globalboard", "--status", "done")
        b = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual((b["source"]["id"], b["resumed"]), ("workafro", False))
        self.run_cli("source", "update", "--id", "workafro", "--status", "done")
        c = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual((c["source"]["id"], c["resumed"], c["last_page"], c["remaining"]), ("ng-board", True, 5, 1))

    def test_source_next_blocked_after_active(self):
        self.run_cli("source", "update", "--id", "globalboard", "--status", "blocked")
        self.run_cli("source", "update", "--id", "ng-board", "--status", "in_progress")
        got = self.run_cli("source", "next", "--kind", "job_board", "--include-blocked")["source"]["id"]
        self.assertEqual(got, "workafro")  # pending/in_progress first even though blocked has lower seq
        self.run_cli("source", "update", "--id", "workafro", "--status", "done")
        self.run_cli("source", "update", "--id", "ng-board", "--status", "done")
        self.assertEqual(self.run_cli("source", "next", "--kind", "job_board", "--include-blocked")["source"]["id"], "globalboard")

    def test_reinit_keeps_progress_and_refreshes_registry(self):
        self.run_cli("source", "update", "--id", "workafro", "--status", "in_progress", "--last-page", "3")
        r = self.run_cli("init")
        self.assertEqual(r["totals"]["sources"], 5 + 1 + 1 + 1 + 1)  # 5 job + li-posts + li-people + google + hunter
        for sid in ("globalboard", "ng-board"):  # a source that never had a turn goes before one that had
            self.run_cli("source", "update", "--id", sid, "--status", "done")
        s = self.run_cli("source", "next", "--kind", "job_board")["source"]
        self.assertEqual((s["id"], s["last_page"]), ("workafro", 3))
        self.assertEqual(self.run_cli("source", "next", "--kind", "outreach_linkedin")["source"]["id"], "li-posts-1")
        self.assertEqual(self.run_cli("source", "next", "--kind", "email_tool")["source"]["id"], "hunter")
        self.assertEqual(self.run_cli("source", "next", "--kind", "outreach_google")["source"]["id"], "google-1")

    def test_missing_registry_file_is_a_clear_error(self):
        os.unlink(os.path.join(self.env.reg, "countries.json"))
        r = self.run_cli("init", expect=1)
        self.assertFalse(r["ok"])
        self.assertIn("countries.json", r["error"])
        self.assertNotIn("Traceback", json.dumps(r))
        pre = self.run_cli("preflight", "--mode", "run")
        self.assertFalse(pre["ok"])
        self.assertTrue(pre["registry"]["errors"])


class CoverageTests(BaseCase):
    def test_status_transitions(self):
        def st(iso="NG"):
            return self.run_cli("coverage", "status", "--country", iso)["countries"][0]["status"]
        self.assertEqual(st(), "not_started")
        r = self.run_cli("coverage", "record", "--country", "NG", "--source-id", "globalboard", "--query", "frontend remote nigeria", "--results", "12", "--qualifying", "2")
        self.assertEqual(r["scope"], "global_remote")
        self.assertEqual(st(), "in_progress")  # only a global-remote search so far
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "globalboard", "--query", "another global query", "--results", "3")
        self.assertEqual(st(), "in_progress")
        r = self.run_cli("coverage", "record", "--country", "NG", "--source-id", "google-1", "--query", "site:.ng frontend jobs", "--results", "5")
        self.assertEqual(r["scope"], "google")
        self.assertEqual(st(), "searched")
        c = self.run_cli("coverage", "status", "--country", "NG")["countries"][0]
        self.assertEqual((c["searches"], c["qualifying"], c["global_remote_searches"], c["country_specific_searches"]), (3, 2, 2, 1))
        # country-specific first then global also reaches searched
        self.run_cli("coverage", "record", "--country", "KE", "--source-id", "workafro", "--query", "kenya jobs", "--results", "1")
        self.assertEqual(st("KE"), "in_progress")
        self.run_cli("coverage", "record", "--country", "KE", "--source-id", "ats-one", "--query", "remote kenya", "--results", "0")
        self.assertEqual(st("KE"), "searched")
        self.assertEqual(self.run_cli("coverage", "status", "--region", "africa")["summary"], {"searched": 2})
        self.assertEqual(self.run_cli("coverage", "status")["summary"]["not_started"], 3)
        # manual override and reset
        self.run_cli("coverage", "mark", "--country", "DE", "--status", "skipped")
        self.assertEqual(st("DE"), "skipped")
        self.run_cli("coverage", "mark", "--country", "DE", "--status", "auto")
        self.assertEqual(st("DE"), "not_started")
        self.assertEqual(self.run_cli("coverage", "mark", "--country", "ZZ", "--status", "skipped")["updated"], False)


class QuotaAndFollowupTests(BaseCase):
    def test_quota_uses_lagos_day_boundary(self):
        self.assertTrue(send(self.env, 1, "2026-03-10T22:30:00Z")["recorded"])   # 23:30 on 10 Mar in Lagos
        self.assertTrue(send(self.env, 2, "2026-03-10T23:30:00Z")["recorded"])   # 00:30 on 11 Mar in Lagos
        q10 = self.run_cli("email", "quota", "--now", "2026-03-10T22:45:00Z")
        q11 = self.run_cli("email", "quota", "--now", "2026-03-10T23:15:00Z")
        self.assertEqual((q10["date_lagos"], q10["sent_today"], q10["remaining"], q10["limit"]), ("2026-03-10", 1, 9, 10))
        self.assertEqual((q11["date_lagos"], q11["sent_today"], q11["remaining"]), ("2026-03-11", 1, 9))
        # 10 more sends on the 11th (Lagos) -> 11th total that day is blocked, the 10th of Mar is unaffected
        for n in range(3, 12):
            self.assertTrue(send(self.env, n, "2026-03-11T08:00:00Z")["recorded"], n)
        self.assertEqual(self.run_cli("email", "quota", "--now", "2026-03-11T09:00:00Z")["remaining"], 0)
        over = send(self.env, 12, "2026-03-11T09:00:00Z")  # really sent: recorded, flagged QUOTA_EXCEEDED
        self.assertEqual((over["recorded"], over["violations"]), (True, ["QUOTA_EXCEEDED"]))
        self.assertEqual(self.run_cli("email", "quota", "--now", "2026-03-11T09:00:00Z")["sent_today"], 11)
        self.assertTrue(send(self.env, 13, "2026-03-11T23:30:00Z")["recorded"])  # next Lagos day

    def test_followup_scheduled_once_at_plus_7_days(self):
        r = send(self.env, 1)
        self.assertEqual(r["followup_due_at"], "2026-03-17T10:00:00Z")
        send(self.env, 1)  # idempotent retry
        rows = self.env.sql("SELECT * FROM followups")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["due_at"], rows[0]["status"]), ("2026-03-17T10:00:00Z", "SCHEDULED"))
        self.assertEqual(self.run_cli("followup", "due", "--now", "2026-03-17T09:59:59Z")["count"], 0)
        due = self.run_cli("followup", "due", "--now", "2026-03-17T10:00:00Z")
        self.assertEqual(due["count"], 1)
        oid = due["due"][0]["outreach_id"]
        early = self.run_cli("followup", "record", json={"outreach_id": oid, "gmail_message_ref": "fu-1", "sent_at": "2026-03-16T10:00:00Z"})
        self.assertEqual(early["code"], "FOLLOWUP_NOT_DUE")
        self.assertEqual(self.run_cli("followup", "record", json={"outreach_id": oid, "gmail_message_ref": ""})["code"], "EVIDENCE_REQUIRED")
        ok = self.run_cli("followup", "record", json={"outreach_id": oid, "gmail_message_ref": "fu-1", "sent_at": "2026-03-17T11:00:00Z", "subject": "Following up", "body": "b"})
        self.assertTrue(ok["recorded"], ok)
        again = self.run_cli("followup", "record", json={"outreach_id": oid, "gmail_message_ref": "fu-2", "sent_at": "2026-03-18T11:00:00Z"})
        self.assertEqual((again["recorded"], again["violations"]), (True, ["DUPLICATE_FOLLOWUP"]))  # a real second send is logged, flagged
        self.assertEqual(self.env.sql("SELECT gmail_message_ref FROM followups")[0]["gmail_message_ref"], "fu-1")
        self.assertIn("DUPLICATE_FOLLOWUP", [i["code"] for i in self.run_cli("audit")["issues"]])
        self.assertEqual(self.run_cli("followup", "due", "--now", "2026-04-30T00:00:00Z")["count"], 0)
        self.assertEqual(self.run_cli("email", "quota", "--now", "2026-03-17T12:00:00Z")["sent_today"], 1)  # follow-up counts toward the daily quota

    def test_no_followup_when_reply_recorded_or_dnc(self):
        a = send(self.env, 1)["outreach_id"]
        b = send(self.env, 2)["outreach_id"]
        c = send(self.env, 3)["outreach_id"]
        r = self.run_cli("reply", "update", json={"outreach_id": a, "reply_status": "interested", "replied_at": "2026-03-12T09:00:00Z", "note": "wants a call"})
        self.assertTrue(r["updated"])
        self.run_cli("dnc", "add", json={"email": "p2@e2.example", "reason": "asked to stop"})
        late = "2026-03-20T10:00:00Z"
        due = self.run_cli("followup", "due", "--now", late)
        self.assertEqual([d["outreach_id"] for d in due["due"]], [c])
        self.assertEqual(self.env.sql("SELECT status FROM followups WHERE outreach_id=?", (a,))[0]["status"], "CANCELLED")
        # sends that happened anyway are recorded truthfully with violations (BUILD-SPEC 8H)
        self.assertEqual(self.run_cli("followup", "record", json={"outreach_id": a, "gmail_message_ref": "x1", "sent_at": late})["violations"], ["FOLLOWUP_AFTER_REPLY"])
        self.assertEqual(self.run_cli("followup", "record", json={"outreach_id": b, "gmail_message_ref": "x2", "sent_at": late})["violations"], ["DNC_CONTACTED"])
        codes = [i["code"] for i in self.run_cli("audit")["issues"]]
        self.assertIn("FOLLOWUP_AFTER_REPLY", codes)
        self.assertIn("DNC_CONTACTED", codes)
        self.assertEqual(self.run_cli("opp", "get", "--job-id", "J-1")["found"], False)  # outreach job not in opportunities: no crash


class CvSelectTests(BaseCase):
    def sel(self, title, desc="", skills=None):
        return self.run_cli("cv", "select", json={"title": title, "description": desc, "required_skills": skills or []})

    def test_devops_role_picks_devops(self):
        r = self.sel("DevOps Engineer", "Run workloads on AWS ECS Fargate with ECR, IAM, VPC, ALB. Docker, CI/CD, Terraform.", ["AWS", "ECS", "Docker"])
        self.assertEqual((r["cv_key"], r["filename"], r["decision"]), ("devops", "Jane_Doe_DevOps.pdf", "proceed"), r)
        self.assertTrue(r["path"].endswith("Jane_Doe_DevOps.pdf") and r["reasons"])

    def test_angular_role_picks_generalist(self):
        r = self.sel("Senior Angular Developer", "Build Angular apps with RxJS, TypeScript, Signals, design systems, accessibility and Cypress tests.", ["Angular", "TypeScript"])
        self.assertEqual((r["cv_key"], r["filename"]), ("generalist", "Jane_Doe_Resume.pdf"), r)

    def test_ai_trainer_role_picks_ai(self):
        r = self.sel("AI Trainer / LLM evaluator", "Evaluate LLM outputs, write rubrics, train AI models and review agent responses.", ["evaluation"])
        self.assertEqual((r["cv_key"], r["filename"]), ("ai", "Jane_Doe_AI.pdf"), r)

    def test_ai_application_engineering_with_backend_prefers_generalist_and_explains(self):
        r = self.sel("AI Engineer", "Build LLM agents with RAG and tool calling. Node.js, Express, PostgreSQL, MongoDB, TypeScript, React front end, SSE streaming.",
                     ["Node.js", "Express", "TypeScript", "PostgreSQL"])
        self.assertEqual(r["cv_key"], "generalist", r)
        self.assertTrue(any("stronger keyword evidence" in x for x in r["reasons"]), r["reasons"])
        self.assertGreater(r["scores"]["generalist"], r["scores"]["ai"])

    def test_devops_not_chosen_when_description_is_mostly_frontend(self):
        r = self.sel("Platform Engineer (frontend)", "Own our React and Angular design system, TypeScript, Next.js, Tailwind, WCAG accessibility, Playwright.", ["React", "Angular"])
        self.assertEqual(r["cv_key"], "generalist", r)

    def test_tie_goes_to_generalist(self):
        r = self.sel("Something unrelated", "no signals here")
        self.assertEqual(r["cv_key"], "generalist")

    def test_missing_cv_file_returns_skip_decision(self):
        os.unlink(os.path.join(self.env.ws, "cvs", "Jane_Doe_DevOps.pdf"))
        r = self.sel("DevOps Engineer", "AWS ECS Fargate Docker")
        self.assertEqual((r["decision"], r["code"], r["cv_key"]), ("skip", "SKIPPED_CV_UNAVAILABLE", "devops"), r)
        # other CVs unaffected
        self.assertEqual(self.sel("Angular developer", "Angular RxJS")["decision"], "proceed")


class ExportAuditReportTests(BaseCase):
    def test_xlsx_export_structure(self):
        jid = self.run_cli("opp", "upsert", json={"employer": "Acme", "title": "Eng", "job_url": "https://acme.example/j/1", "salary": "5000 USD & more <b>", "notes": "a\x01b"})["job_id"]
        self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "ok", "cv_filename": "Jane_Doe_Resume.pdf"})
        send(self.env, 1, job_id=jid)
        self.run_cli("skip", "record", json={"url": "https://x.example/1", "employer": "X", "title": "Y", "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application_execution", "source_id": "workafro"})
        out = os.path.join(self.env.root, "out", "tracker.xlsx")
        r = self.run_cli("export", "xlsx", "--out", out)
        self.assertEqual(list(r["sheets"]), EXPECTED_SHEETS)
        self.assertTrue(zipfile.is_zipfile(out))
        self.assertFalse([f for f in os.listdir(os.path.dirname(out)) if f.endswith(".tmp")])
        with zipfile.ZipFile(out) as z:
            self.assertIsNone(z.testzip())
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            names = [s.get("name") for s in wb.find("m:sheets", NS)]
            self.assertEqual(names, EXPECTED_SHEETS)
            self.assertEqual(len(names), 11)
            for i, name in enumerate(names, start=1):
                root = ET.fromstring(z.read("xl/worksheets/sheet%d.xml" % i))  # well-formed XML
                self.assertIsNotNone(root.find(".//m:pane[@state='frozen']", NS), name)
                first = root.find(".//m:row", NS)
                header = ["".join(t.text or "" for t in c.iter("{%s}t" % NS["m"])) for c in first]
                if name in SPEC_HEADERS:
                    self.assertEqual(header, SPEC_HEADERS[name], name)
                self.assertTrue(all(c.get("s") == "1" for c in first))  # bold header style
            opp = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
            texts = [t.text for t in opp.iter("{%s}t" % NS["m"])]
            self.assertIn(jid, texts)
            self.assertIn("5000 USD & more <b>", texts)
            self.assertIn("ab", texts)  # control char stripped
            sk = ET.fromstring(z.read("xl/worksheets/sheet11.xml"))
            self.assertTrue(any(t.text and t.text.startswith("SKIPPED_LOGIN_REQUIRED") for t in sk.iter("{%s}t" % NS["m"])))
            self.assertIn("WorkAfro", [t.text for t in sk.iter("{%s}t" % NS["m"])])
        other = os.path.join(self.env.root, "notes.xlsx")
        with open(other, "w") as fh:
            fh.write("my notes")
        for bad in (other, os.path.join(self.env.root, "notes.txt")):  # never overwrites a file that is not a spreadsheet
            self.assertIn("error", self.run_cli("export", "xlsx", "--out", bad, expect=2))
        with open(other) as fh:
            self.assertEqual(fh.read(), "my notes")
        default = self.run_cli("export", "xlsx")
        self.assertEqual(default["path"], os.path.join(os.path.realpath(self.env.ws), "job-search-tracker.xlsx"))

    def test_audit_detects_injected_problems(self):
        self.assertTrue(self.run_cli("audit")["ok"])
        self.env.sql("""INSERT INTO outreach(job_id, employer, email, status, sent_at, sent_day, created_at) VALUES('J-bad','Bad','bad@bad.example','SENT','2026-03-10T10:00:00Z','2026-03-10','2026-03-10T10:00:00Z')""")
        a = self.run_cli("audit")
        self.assertFalse(a["ok"])
        self.assertIn("SENT_WITHOUT_GMAIL_REF", [i["code"] for i in a["issues"]])
        self.env.sql("""INSERT INTO applications(job_id, result, confirmation_evidence, created_at) VALUES('J-bad','SUBMITTED','','2026-03-10T10:00:00Z')""")
        self.env.sql("""INSERT INTO opportunities(job_id, status, created_at, updated_at) VALUES('J-stuck','APPLYING','2026-03-10T10:00:00Z','2026-03-10T10:00:00Z')""")
        codes = [i["code"] for i in self.run_cli("audit")["issues"]]
        for c in ("SUBMITTED_WITHOUT_EVIDENCE", "STUCK_APPLYING"):
            self.assertIn(c, codes)

    def test_audit_detects_quota_overrun_and_duplicate_submitted_and_checkpointless_source(self):
        for n in range(11):
            self.env.sql("INSERT INTO outreach(job_id,email,status,gmail_message_ref,sent_at,sent_day,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("J-%d" % n, "x%d@x.example" % n, "SENT", "g%d" % n, T0, "2026-03-10", T0))
        self.env.sql("DROP INDEX uq_app_submitted")
        for _ in range(2):
            self.env.sql("INSERT INTO applications(job_id,result,confirmation_evidence,created_at) VALUES('J-dup','SUBMITTED','e',?)", (T0,))
        self.run_cli("source", "update", "--id", "workafro", "--status", "in_progress")
        a = self.run_cli("audit")
        codes = [i["code"] for i in a["issues"]]
        for c in ("QUOTA_EXCEEDED", "DUPLICATE_SUBMITTED", "SOURCE_IN_PROGRESS_WITHOUT_CHECKPOINT"):
            self.assertIn(c, codes)
        self.run_cli("checkpoint", "save", json={"mode": "run", "source_id": "workafro"})
        self.assertNotIn("SOURCE_IN_PROGRESS_WITHOUT_CHECKPOINT", [i["code"] for i in self.run_cli("audit")["issues"]])

    def test_audit_tolerates_sent_rows_without_sent_day(self):
        # regression: a NULL sent_day next to a dated one crashed the per-day quota sort
        for n, day in enumerate([None] + ["2026-03-10"] * 11):
            self.env.sql("INSERT INTO outreach(job_id,email,status,gmail_message_ref,sent_at,sent_day,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("J-%d" % n, "x%d@x.example" % n, "SENT", "g%d" % n, T0 if day else None, day, T0))
        issues = self.run_cli("audit")["issues"]
        self.assertEqual([i["date_local"] for i in issues if i["code"] == "QUOTA_EXCEEDED"], ["2026-03-10"])
        undated = [(i["outreach_id"], i["severity"]) for i in issues if i["code"] == "SENT_WITHOUT_DATE"]
        self.assertEqual(undated, [(1, "warning")])

    def test_report_counts_only_recorded_evidence(self):
        run_id = self.run_cli("preflight", "--mode", "run")["run_id"]
        rep = self.run_cli("report", "--mode", "run", "--run-id", run_id)
        for k in ("websites_visited", "websites_skipped", "countries_checked", "new_vacancies", "qualified_vacancies", "applications_submitted", "contacts_identified",
                  "emails_verified", "emails_sent", "responses", "followups_sent", "followups_due", "duplicates_prevented"):
            self.assertEqual(rep[k], 0, k)
        self.assertEqual(rep["skips_by_reason"], {})
        self.assertEqual(rep["remaining_sources"], 9)  # seeded sources are not "visited"
        self.assertEqual(rep["remaining_countries"], 5)
        self.run_cli("source", "update", "--id", "workafro", "--status", "in_progress", "--last-page", "2", "--run-id", run_id)
        self.run_cli("source", "update", "--id", "workafro", "--status", "done", "--run-id", run_id)  # same source twice counts once
        self.run_cli("source", "update", "--id", "ng-board", "--status", "skipped", "--run-id", run_id)
        self.run_cli("source", "update", "--id", "ats-one", "--status", "done")  # no run id: not this run's evidence
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "workafro", "--query", "q", "--results", "4", "--run-id", run_id)
        jid = self.run_cli("opp", "upsert", json={"employer": "A", "title": "T", "job_url": "https://a.example/t", "status": "QUALIFIED", "run_id": run_id})["job_id"]
        self.run_cli("opp", "upsert", json={"employer": "A", "title": "T", "job_url": "https://a.example/t?utm_x=1", "run_id": run_id})  # duplicate
        self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "e", "run_id": run_id})
        self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "e", "run_id": run_id})  # rejected, not counted
        self.run_cli("contact", "upsert", json={"email": "hm@a.example", "employer": "A", "name": "H M", "position": "CTO", "verification_status": "verified", "run_id": run_id})
        send(self.env, 1, run_id=run_id, sent_at=self.run_cli("email", "quota")["date_lagos"] + "T08:00:00Z")
        rep = self.run_cli("report", "--mode", "run", "--run-id", run_id)
        self.assertEqual(rep["websites_visited"], 1)
        self.assertEqual(rep["websites_skipped"], 1)
        self.assertEqual(rep["countries_checked"], 1)
        self.assertEqual((rep["new_vacancies"], rep["qualified_vacancies"], rep["applications_submitted"]), (1, 1, 1))
        self.assertEqual((rep["contacts_identified"], rep["emails_verified"], rep["emails_sent"]), (2, 1, 1))  # hm@ + the sent recipient
        self.assertEqual(rep["duplicates_prevented"], 2)
        self.assertEqual(rep["remaining_sources"], 6)
        other = self.run_cli("report", "--mode", "run", "--run-id", "R-does-not-exist")
        self.assertEqual((other["websites_visited"], other["applications_submitted"], other["emails_sent"]), (0, 0, 0))
        em = self.run_cli("report", "--mode", "emails", "--run-id", run_id)
        self.assertEqual(em["emails_sent"], 1)
        self.assertIn("remaining_outreach_opportunities", em)
        jb = self.run_cli("report", "--mode", "job-board", "--run-id", run_id)
        self.assertEqual((jb["job_boards_visited"], jb["applications_completed"], jb["qualified_jobs"]), (1, 1, 1))
        self.assertEqual((jb["vacancies_found"], jb["search_results_seen"]), (1, 4))  # row count vs coverage sum
        self.assertEqual((rep["new_vacancies"], rep["search_results_seen"]), (1, 4))

    def test_emails_report_counters_match_labels(self):
        run_id = self.run_cli("preflight", "--mode", "emails")["run_id"]
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "li-posts-1", "--query", "q", "--results", "7", "--run-id", run_id)
        sig = self.run_cli("opp", "upsert", json={"employer": "S", "title": "T", "job_url": "https://s.example/t", "origin": "signal", "run_id": run_id})["job_id"]
        self.run_cli("opp", "upsert", json={"employer": "S", "title": "T", "job_url": "https://s.example/t?utm_x=1", "origin": "signal", "run_id": run_id})  # merge, same row
        self.run_cli("opp", "upsert", json={"employer": "B", "title": "T", "job_url": "https://b.example/t", "run_id": run_id})  # board origin: not a hiring post
        self.run_cli("contact", "upsert", json={"email": "a@s.example", "job_id": sig, "name": "A", "run_id": run_id, "verification_status": "verified"})
        self.run_cli("contact", "upsert", json={"email": "b@s.example", "job_id": sig, "run_id": run_id, "verification_status": "guessed"})
        self.run_cli("contact", "upsert", json={"email": "c@s.example", "run_id": run_id, "verification_status": "valid"})  # no job_id
        em = self.run_cli("report", "--mode", "emails", "--run-id", run_id)
        self.assertEqual((em["hiring_posts_inspected"], em["search_results_seen"]), (1, 7))
        self.assertEqual((em["hiring_managers_identified"], em["emails_verified"]), (2, 2))


class OutreachCandidateTests(BaseCase):
    def test_candidates_are_qualified_or_applied_pending_and_not_dnc(self):
        def up(n, status, **kw):
            return self.run_cli("opp", "upsert", json=dict({"employer": "Emp%d" % n, "title": "T%d" % n, "job_url": "https://e%d.example/j" % n, "status": status}, **kw))["job_id"]
        q = up(1, "QUALIFIED")
        a = up(2, "APPLIED")
        up(3, "NEW")
        up(4, "SKIPPED")
        d = up(5, "QUALIFIED")
        s = up(6, "QUALIFIED")
        self.run_cli("opp", "set", "--job-id", s, "--outreach-status", "SENT")
        self.run_cli("dnc", "add", json={"employer": "Emp5"})
        got = [c["job_id"] for c in self.run_cli("opp", "outreach-candidates")["candidates"]]
        self.assertEqual(got, [q, a])
        self.assertNotIn(d, got)
        self.run_cli("opp", "set", "--job-id", q, "--status", "NEW", expect=0)
        self.run_cli("opp", "set", "--job-id", q, "--status", "BOGUS", expect=2)


class SubprocessTests(unittest.TestCase):
    def test_real_process_exit_codes_and_single_json_line(self):
        env = Env()
        self.addCleanup(env.cleanup)
        real_db = os.path.join(REPO, ".job-search-state", "jobsearch.db")
        before = os.stat(real_db).st_mtime_ns if os.path.exists(real_db) else None
        py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
        script = os.path.join(REPO, "scripts", "jobsearch.py")
        base = [py, script, "--workspace", env.ws, "--registry-dir", env.reg]

        def call(args, stdin=None):
            p = subprocess.run(base + args, input=stdin, capture_output=True, text=True, timeout=60)
            self.assertEqual(len(p.stdout.strip().splitlines()), 1, p.stdout)
            return p.returncode, json.loads(p.stdout)
        code, out = call(["init"])
        self.assertEqual((code, out["ok"]), (0, True))
        code, out = call(["opp", "upsert", "--json", "-"], stdin=json.dumps({"employer": "A", "title": "B", "job_url": "https://a.example/b"}))
        self.assertEqual((code, out["created"]), (0, True))
        code, out = call(["skip", "record", "--json", '{"code":"NOPE"}'])
        self.assertEqual(code, 2)
        code, out = call(["opp", "upsert", "--json", "not json"])
        self.assertEqual(code, 2)
        code, out = call(["bogus"])
        self.assertEqual(code, 2)
        code, out = call(["route", "--mode", "nonsense"])
        self.assertEqual(code, 2)
        code, out = call(["fx", "convert", "--amount", "100", "--currency", "EUR", "--period", "month", "--offline"])
        self.assertEqual((code, out["verified"], out["monthly_usd"]), (0, False, None))  # no cache + offline => unverifiable
        code, out = call(["fx", "convert", "--amount", "900", "--currency", "EUR", "--period", "month", "--offline", "--rate", "EUR=0.9"])
        self.assertEqual((out["monthly_usd"], out["rate_source"]), (1000.0, "injected"))
        self.assertTrue(os.path.exists(os.path.join(env.ws, ".job-search-state", "jobsearch.db")))
        # real workspace untouched
        after = os.stat(real_db).st_mtime_ns if os.path.exists(real_db) else None
        self.assertEqual(before, after)


class FxCacheTests(BaseCase):
    def test_cache_fresh_stale_and_expired(self):
        import time
        state = os.path.join(self.env.ws, ".job-search-state")
        cache = os.path.join(state, "fx-cache.json")

        def write(age_days):
            with open(cache, "w") as fh:
                json.dump({"fetched_at": time.time() - age_days * 86400, "rates": {"USD": 1.0, "EUR": 0.5}, "source": "test", "date": "2026-03-10"}, fh)
        conv = lambda: self.run_cli("fx", "convert", "--amount", "1000", "--currency", "EUR", "--period", "month", rates=False)  # noqa: E731
        write(0.1)
        r = conv()
        self.assertEqual((r["monthly_usd"], r["verified"], r["stale"], r["rate_source"]), (2000.0, True, False, "test"))
        write(3)
        r = conv()
        self.assertEqual((r["monthly_usd"], r["verified"], r["stale"]), (2000.0, True, True))
        write(8)
        r = conv()
        self.assertEqual((r["monthly_usd"], r["verified"]), (None, False))
        h = self.run_cli("fx", "convert", "--amount", "10", "--currency", "USD", "--period", "hour", rates=False)
        self.assertEqual(h["monthly_usd"], 1733.3)
        for period, amt, want in (("day", 100, 2167.0), ("week", 1000, 4333.33), ("year", 60000, 5000.0)):
            self.assertEqual(self.run_cli("fx", "convert", "--amount", amt, "--currency", "USD", "--period", period)["monthly_usd"], want, period)

class ReviewStateFixTests(BaseCase):
    def test_corrupt_fx_cache_is_treated_as_absent(self):
        import time
        cache = os.path.join(self.env.ws, ".job-search-state", "fx-cache.json")
        for bad in ({"fetched_at": "yesterday", "rates": {"EUR": 0.5}}, {"fetched_at": time.time(), "rates": {"EUR": "x"}},
                    {"fetched_at": time.time(), "rates": {"EUR": None}}, {"fetched_at": [1], "rates": {"EUR": 0.5}}, [1, 2]):
            with open(cache, "w") as fh:
                json.dump(bad, fh)
            r = self.run_cli("fx", "convert", "--amount", "1000", "--currency", "EUR", "--period", "month", rates=False)
            self.assertEqual((r["monthly_usd"], r["verified"]), (None, False), bad)  # --offline: no rate, but no crash either

    def test_sources_removed_from_registry_are_no_longer_served(self):
        path = os.path.join(self.env.reg, "job-sources.json")
        with open(path) as fh:
            reg = json.load(fh)
        reg["sources"] = [s for s in reg["sources"] if s["id"] not in ("acme-careers", "workafro", "ng-board")]
        with open(path, "w") as fh:
            json.dump(reg, fh)
        self.run_cli("source", "update", "--id", "ng-board", "--status", "in_progress")  # started: retired too (row and history kept)
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "workafro", "--query", "q", "--results", "1")  # has history
        pre = self.run_cli("preflight", "--mode", "job-board")  # the normal path of an existing workspace re-seeds
        self.assertEqual(pre["registry"]["counts"]["sources_removed"], 1)  # deleted rows; retired ones are marked, not counted here
        st = {r["id"]: r["status"] for r in self.env.sql("SELECT id, status FROM sources")}
        self.assertNotIn("acme-careers", st)  # never started, no history: deleted
        self.assertEqual(st["workafro"], "skipped")  # referenced elsewhere: retired, row kept
        self.assertEqual(st["ng-board"], "skipped")  # removed while in progress: no longer served
        ids = [self.run_cli("source", "next", "--kind", "employer")["found"]]
        self.assertEqual(ids, [False])
        self.run_cli("source", "update", "--id", "globalboard", "--status", "done")
        self.assertFalse(self.run_cli("source", "next", "--kind", "job_board")["found"])

    def test_people_search_has_its_own_kind(self):
        self.assertEqual(self.run_cli("source", "get", "--id", "li-people")["source"]["kind"], "outreach_people")
        self.assertEqual(self.run_cli("source", "next", "--kind", "outreach_linkedin")["source"]["id"], "li-posts-1")
        self.run_cli("source", "update", "--id", "li-posts-1", "--status", "done")
        self.assertFalse(self.run_cli("source", "next", "--kind", "outreach_linkedin")["found"])
        # a DB written by the older version (people search filed under outreach_linkedin) is corrected on the next seed
        self.env.sql("UPDATE sources SET kind='outreach_linkedin' WHERE id='li-people'")
        self.run_cli("init")
        self.assertEqual(self.run_cli("source", "get", "--id", "li-people")["source"]["kind"], "outreach_people")



class RegistryPruneSafetyTests(BaseCase):
    """Review round 3, items 3/11."""
    def write(self, name, obj):
        with open(os.path.join(self.env.reg, name), "w") as fh:
            json.dump(obj, fh)

    def read(self, name):
        with open(os.path.join(self.env.reg, name)) as fh:
            return json.load(fh)

    def statuses(self):
        return {r["id"]: (r["status"], r["note"]) for r in self.env.sql("SELECT id, status, note FROM sources")}

    def test_malformed_or_empty_registry_never_prunes(self):
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "workafro", "--query", "q", "--results", "3")
        before = self.statuses()
        js, os_ = self.read("job-sources.json"), self.read("outreach-sources.json")
        for bad in ({"version": 1}, {"version": 1, "sources": []}, {"version": 1, "sources": {"a": 1}}, [1, 2]):
            self.write("job-sources.json", bad)
            r = self.run_cli("preflight", "--mode", "job-board", expect=None)
            self.assertTrue(any("job-sources.json" in e for e in r["registry"]["errors"]), (bad, r["registry"]))
            self.assertNotIn("sources_removed", r["registry"]["counts"])
            self.assertEqual(self.statuses(), before, bad)
        self.write("job-sources.json", js)
        for bad in ({"version": 1}, {"version": 1, "linkedin_post_searches": [], "google_searches": [], "email_tools": []},
                    {"version": 1, "google_searches": {"id": "x"}}):
            self.write("outreach-sources.json", bad)
            r = self.run_cli("preflight", "--mode", "job-board", expect=None)
            self.assertTrue(any("outreach-sources.json" in e for e in r["registry"]["errors"]), (bad, r["registry"]))
            self.assertEqual(self.statuses(), before, bad)
        self.write("outreach-sources.json", os_)
        self.run_cli("preflight", "--mode", "job-board", expect=None)
        self.assertEqual(self.statuses(), before)

    def test_source_retired_by_pruning_is_revived_when_it_returns(self):
        self.run_cli("coverage", "record", "--country", "NG", "--source-id", "workafro", "--query", "q", "--results", "3")
        self.run_cli("source", "update", "--id", "globalboard", "--status", "done")
        self.run_cli("source", "update", "--id", "ng-board", "--status", "in_progress", "--last-page", "3")
        js = self.read("job-sources.json")
        self.write("job-sources.json", dict(js, sources=[s for s in js["sources"] if s["id"] not in ("workafro", "globalboard", "ng-board")]))
        self.run_cli("preflight", "--mode", "job-board", expect=None)
        st = self.statuses()
        self.assertEqual(st["workafro"], ("skipped", "removed from registry"))
        self.assertEqual(st["ng-board"], ("skipped", "removed from registry"))  # in_progress is no longer served once removed
        self.assertEqual(st["globalboard"][0], "done")
        self.run_cli("source", "update", "--id", "ats-one", "--status", "skipped", "--note", "site gone")
        self.write("job-sources.json", js)
        self.run_cli("preflight", "--mode", "job-board", expect=None)
        st = self.statuses()
        self.assertEqual(st["workafro"], ("pending", None))
        self.assertEqual(st["ng-board"], ("pending", None))
        self.assertEqual(self.env.sql("SELECT last_page FROM sources WHERE id='ng-board'")[0][0], 3)  # progress kept
        self.assertEqual(st["globalboard"][0], "done")  # never reset
        self.assertEqual(st["ats-one"], ("skipped", "site gone"))  # skipped for another reason: untouched
        self.assertEqual(self.run_cli("source", "next", "--kind", "job_board")["source"]["id"], "workafro")

    def test_people_search_source_counts_as_visited_in_run_report(self):
        rid = self.run_cli("preflight", "--mode", "run")["run_id"]
        before = self.run_cli("report", "--mode", "run", "--run-id", rid)["websites_visited"]
        self.run_cli("source", "update", "--id", "li-people", "--status", "done", "--run-id", rid)
        self.assertEqual(self.run_cli("report", "--mode", "run", "--run-id", rid)["websites_visited"], before + 1)


if __name__ == "__main__":
    unittest.main()
