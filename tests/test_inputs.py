"""Parked (NEEDS_INPUT) jobs, input requests, UNCONFIRMED applications, schema v4."""
import json
import os
import sqlite3

from tests.helpers import BaseCase, Env, T0

HERE = os.path.dirname(os.path.abspath(__file__))
FORM = {"fields": [{"label": "First name", "required": True, "kind": "text"},
                   {"label": "Favourite colour", "required": True, "kind": "select", "options": ["Blue", "Red"]}]}
FORM2 = {"fields": [{"label": "Favourite colour", "required": True, "kind": "select", "options": ["Blue", "Red"]},
                    {"label": "Pet name", "required": True, "kind": "text"}]}


class InputBase(BaseCase):
    def job(self, n, **kw):
        d = {"employer": "Emp%d" % n, "title": "Engineer %d" % n, "job_url": "https://emp%d.example/jobs/%d" % (n, 1000 + n),
             "status": "QUALIFIED", "country": "NG"}
        d.update(kw)
        return self.run_cli("opp", "upsert", json=d)["job_id"]

    def evaluate(self, form):
        return self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": form})

    def park(self, jid, form=FORM, **kw):
        return self.run_cli("input", "park", json=dict({"job_id": jid, "run_id": "R1", "form": form, "evaluation": self.evaluate(form)}, **kw))

    def add_known(self, pattern, value):
        path = os.path.join(self.env.ws, "job-search-config", "candidate-profile.json")
        with open(path) as fh:
            prof = json.load(fh)
        prof["known_answers"].append({"key": "t_" + pattern[:5], "patterns": [pattern], "value": value, "source": "user"})
        with open(path, "w") as fh:
            json.dump(prof, fh)

    def status(self, jid):
        o = self.run_cli("opp", "get", "--job-id", jid)["opportunity"]
        return o["status"], o["application_status"]


class SchemaTests(BaseCase):
    def test_fresh_is_v4(self):
        self.assertEqual(self.env.sql("SELECT value FROM meta WHERE key='schema_version'")[0]["value"], "4")
        tables = {r["name"] for r in self.env.sql("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"input_requests", "form_snapshots"} <= tables)
        self.assertIn("answers_json", {r["name"] for r in self.env.sql("PRAGMA table_info(applications)")})

    def test_v3_upgrade_preserves_rows(self):
        env = Env()
        self.addCleanup(env.cleanup)
        os.makedirs(os.path.dirname(env.db_path))
        with open(os.path.join(HERE, "legacy_v1_schema.sql")) as fh:
            ddl = fh.read()
        conn = sqlite3.connect(env.db_path)
        conn.executescript(ddl)
        conn.execute("INSERT INTO opportunities(job_id,employer,employer_norm,title,title_norm,status,application_status,created_at,updated_at) "
                     "VALUES('J-old','Acme','acme','Dev','dev','APPLIED','SUBMITTED',?,?)", (T0, T0))
        conn.execute("INSERT INTO applications(job_id,result,confirmation_evidence,created_at) VALUES('J-old','SUBMITTED','thanks',?)", (T0,))
        conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version','3')")
        conn.commit()
        conn.close()
        self.assertTrue(env.run("init")["ok"])
        self.assertEqual(env.sql("SELECT value FROM meta WHERE key='schema_version'")[0]["value"], "4")
        row = env.sql("SELECT result, answers_json FROM applications")[0]
        self.assertEqual((row["result"], row["answers_json"]), ("SUBMITTED", "[]"))
        self.assertEqual(env.run("opp", "get", "--job-id", "J-old")["opportunity"]["status"], "APPLIED")
        self.assertEqual(env.sql("SELECT count(*) c FROM input_requests")[0]["c"], 0)


class ParkTests(InputBase):
    def test_park_happy_path(self):
        jid = self.job(1)
        ev = self.evaluate(FORM)
        self.assertEqual(ev["code"], "SKIPPED_UNKNOWN_MANDATORY_FIELD", ev)
        r = self.park(jid)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["open_requests"], 1)
        self.assertEqual(len(r["question_keys"]), 1)
        self.assertEqual(self.status(jid), ("NEEDS_INPUT", "NEEDS_INPUT"))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM form_snapshots")[0]["c"], 1)
        self.assertEqual(self.env.sql("SELECT count(*) c FROM events WHERE type='input_parked'")[0]["c"], 1)
        row = self.env.sql("SELECT * FROM input_requests")[0]
        self.assertEqual((row["status"], row["label"], row["kind"]), ("OPEN", "Favourite colour", "select"))
        self.assertEqual(json.loads(row["options_json"]), ["Blue", "Red"])

    def test_accepts_bare_detail(self):
        jid = self.job(1)
        ev = self.evaluate(FORM)
        detail = {"unknown_fields": ev["unknown_fields"], "answers": ev["answers"]}
        r = self.run_cli("input", "park", json={"job_id": jid, "run_id": "R1", "form": FORM, "evaluation": detail})
        self.assertTrue(r["ok"], r)

    def test_refuses_empty_and_unknown_job(self):
        jid = self.job(1)
        ok_form = {"fields": [{"label": "First name", "required": True}]}
        r = self.run_cli("input", "park", json={"job_id": jid, "run_id": "R1", "form": ok_form, "evaluation": self.evaluate(ok_form)}, expect=2)
        self.assertIn("unknown_fields", r["error"])
        r = self.run_cli("input", "park", json={"job_id": "nope", "run_id": "R1", "form": FORM, "evaluation": self.evaluate(FORM)}, expect=2)
        self.assertIn("not in opportunities", r["error"])
        self.assertEqual(self.status(jid), ("QUALIFIED", ""))

    def test_refuses_non_resolvable(self):
        jid = self.job(1)
        ev = {"unknown_fields": [{"label": "Complete the assessment", "category": "external_task", "legal": False}]}
        self.run_cli("input", "park", json={"job_id": jid, "run_id": "R1", "form": FORM, "evaluation": ev}, expect=2)
        ev = {"unknown_fields": [{"label": "X", "category": "unmapped", "legal": False, "resolvable": False}]}
        self.run_cli("input", "park", json={"job_id": jid, "run_id": "R1", "form": FORM, "evaluation": ev}, expect=2)
        self.assertEqual(self.status(jid), ("QUALIFIED", ""))

    def test_refuses_applied_job(self):
        jid = self.job(1)
        self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "thanks"})
        self.run_cli("input", "park", json={"job_id": jid, "run_id": "R1", "form": FORM, "evaluation": self.evaluate(FORM)}, expect=2)
        self.assertEqual(self.status(jid), ("APPLIED", "SUBMITTED"))

    def test_repark_idempotent_and_reopens(self):
        jid = self.job(1)
        self.park(jid)
        self.park(jid)
        self.assertEqual(self.env.sql("SELECT count(*) c FROM input_requests")[0]["c"], 1)
        self.env.sql("UPDATE input_requests SET status='RESOLVED', resolved_at='x'")
        r = self.park(jid)
        self.assertEqual(r["open_requests"], 1)
        self.assertEqual(self.env.sql("SELECT status, resolved_at FROM input_requests")[0]["status"], "OPEN")

    def test_park_releases_locks(self):
        jid = self.job(1)
        self.run_cli("lock", "claim", "--key", "job:" + jid, "--owner", "R1:a")
        r = self.park(jid, owner="R1:a")
        self.assertEqual(r["locks_released"], 1)
        self.assertEqual(self.env.sql("SELECT count(*) c FROM locks")[0]["c"], 0)


class ListResolveDismissTests(InputBase):
    def setUp(self):
        super().setUp()
        self.j1, self.j2 = self.job(1), self.job(2)
        self.park(self.j1, FORM)
        self.park(self.j2, FORM2)

    def test_list_groups_by_key(self):
        r = self.run_cli("input", "list")
        self.assertEqual(r["total_jobs_waiting"], 2)
        top = r["questions"][0]
        self.assertEqual((top["count"], top["category"]), (2, "unmapped"))
        self.assertEqual({j["job_id"] for j in top["jobs"]}, {self.j1, self.j2})
        self.assertEqual(top["jobs"][0]["options"], ["Blue", "Red"])
        self.assertEqual(len(r["questions"]), 2)
        self.assertEqual(r["questions"][1]["count"], 1)

    def test_resolve_requeues_and_keeps_waiting(self):
        self.add_known("favourite colour", "Blue")
        r = self.run_cli("input", "resolve", "--dry-run")
        self.assertTrue(r["dry_run"])
        self.assertEqual(r["requeued"], [self.j1])
        self.assertEqual([w["job_id"] for w in r["still_waiting"]], [self.j2])
        self.assertEqual(self.status(self.j1), ("NEEDS_INPUT", "NEEDS_INPUT"))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM input_requests WHERE status='OPEN'")[0]["c"], 3)
        r = self.run_cli("input", "resolve")
        self.assertEqual((r["requeued"], r["dry_run"]), ([self.j1], False))
        self.assertEqual(self.status(self.j1), ("QUALIFIED", ""))
        self.assertEqual(self.status(self.j2), ("NEEDS_INPUT", "NEEDS_INPUT"))
        # j2's colour request was resolved, its pet-name request is the only one still open
        open_rows = self.env.sql("SELECT job_id, label FROM input_requests WHERE status='OPEN'")
        self.assertEqual([(x["job_id"], x["label"]) for x in open_rows], [(self.j2, "Pet name")])
        self.assertEqual(self.env.sql("SELECT count(*) c FROM events WHERE type='input_resolved'")[0]["c"], 1)

    def test_resolve_without_snapshot(self):
        j3 = self.job(3)
        self.run_cli("opp", "set", "--job-id", j3, "--status", "NEEDS_INPUT")
        r = self.run_cli("input", "resolve", "--dry-run")
        self.assertEqual(r["no_snapshot"], [j3])

    def test_dismiss_skips_with_code(self):
        r = self.run_cli("input", "list")
        key = [q for q in r["questions"] if q["count"] == 1][0]["question_key"]  # Pet name (j2 only)
        d = self.run_cli("input", "dismiss", "--key", key, "--reason", "not answering")
        self.assertEqual(d["job_ids"], [self.j2])
        self.assertEqual(self.status(self.j2), ("SKIPPED", "SKIPPED"))
        self.assertEqual(self.status(self.j1), ("NEEDS_INPUT", "NEEDS_INPUT"))
        sk = self.env.sql("SELECT code, reason, phase FROM skipped_items WHERE job_id=?", (self.j2,))[0]
        self.assertEqual((sk["code"], sk["phase"]), ("SKIPPED_UNKNOWN_MANDATORY_FIELD", "application"))
        self.assertIn("dismissed", sk["reason"])
        self.assertEqual(self.env.sql("SELECT count(*) c FROM input_requests WHERE job_id=? AND status='OPEN'", (self.j2,))[0]["c"], 0)

    def test_dismiss_legal_code(self):
        j3 = self.job(3)
        form = {"fields": [{"label": "Have you ever been convicted of a crime?", "required": True, "kind": "text"}]}
        self.park(j3, form)
        key = self.env.sql("SELECT question_key FROM input_requests WHERE job_id=?", (j3,))[0]["question_key"]
        self.run_cli("input", "dismiss", "--key", key)
        self.assertEqual(self.env.sql("SELECT code FROM skipped_items WHERE job_id=?", (j3,))[0]["code"], "SKIPPED_UNKNOWN_LEGAL_DECLARATION")


class UnconfirmedTests(InputBase):
    def unconfirmed(self, jid, **kw):
        return self.run_cli("app", "record", json=dict({"job_id": jid, "result": "UNCONFIRMED", "reason": "clicked submit, page hung"}, **kw))

    def test_record_unconfirmed(self):
        jid = self.job(1)
        self.run_cli("app", "record", json={"job_id": jid, "result": "UNCONFIRMED"}, expect=2)  # reason required
        r = self.unconfirmed(jid, answers=[{"label": "Colour", "value": "Blue", "source": "user"}])
        self.assertTrue(r["recorded"], r)
        self.assertEqual(self.status(jid), ("UNCONFIRMED", "UNCONFIRMED"))
        self.assertEqual(json.loads(self.env.sql("SELECT answers_json FROM applications")[0]["answers_json"])[0]["value"], "Blue")
        self.assertTrue(self.unconfirmed(jid).get("already_unconfirmed"))
        self.assertEqual(self.env.sql("SELECT count(*) c FROM applications")[0]["c"], 1)

    def test_unconfirmed_not_over_submitted(self):
        jid = self.job(1)
        self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "ok"})
        r = self.unconfirmed(jid)
        self.assertFalse(r["recorded"])
        self.assertEqual(self.status(jid), ("APPLIED", "SUBMITTED"))

    def test_blocks_new_attempt_same_job_and_shared_identity(self):
        j1 = self.job(1, job_url="https://boards.greenhouse.io/acme/jobs/777", application_url="https://apply.example/acme/777")
        self.unconfirmed(j1)
        d = self.run_cli("dedupe", "application", json={"job_id": j1})
        self.assertTrue(d["duplicate"])
        self.assertEqual(d["code"], "SKIPPED_DUPLICATE_APPLICATION")
        d = self.run_cli("dedupe", "application", json={"canonical_url": "https://boards.greenhouse.io/acme/jobs/777"})
        self.assertTrue(d["duplicate"], d)
        # a different job_id for the same vacancy cannot be recorded as SUBMITTED
        j2 = self.job(2)
        self.env.sql("UPDATE opportunities SET job_url='https://boards.greenhouse.io/acme/jobs/777' WHERE job_id=?", (j2,))  # legacy duplicate row
        r = self.run_cli("app", "record", json={"job_id": j2, "result": "SUBMITTED", "confirmation_evidence": "thanks"})
        self.assertFalse(r["recorded"])
        self.assertEqual(r["code"], "SKIPPED_DUPLICATE_APPLICATION")
        self.assertEqual(self.env.sql("SELECT count(*) c FROM events WHERE type='duplicate_prevented'")[0]["c"], 1)

    def test_submitted_needs_evidence_then_supersedes(self):
        jid = self.job(1)
        self.unconfirmed(jid)
        r = self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED"})
        self.assertEqual(r["code"], "EVIDENCE_REQUIRED")
        r = self.run_cli("app", "record", json={"job_id": jid, "result": "SUBMITTED", "confirmation_evidence": "email received"})
        self.assertTrue(r["recorded"], r)
        self.assertEqual(self.status(jid), ("APPLIED", "SUBMITTED"))
        self.assertEqual(self.run_cli("report", "--mode", "job-board", "--run-id", "R1")["unconfirmed"], [])
        self.assertTrue(self.run_cli("audit")["ok"])

    def test_failed_needs_verified_not_submitted(self):
        jid = self.job(1)
        self.unconfirmed(jid)
        r = self.run_cli("app", "record", json={"job_id": jid, "result": "FAILED", "reason": "x"}, expect=2)
        self.assertIn("verified_not_submitted", r["error"])
        self.assertEqual(self.status(jid), ("UNCONFIRMED", "UNCONFIRMED"))
        r = self.run_cli("app", "record", json={"job_id": jid, "result": "FAILED", "verified_not_submitted": "checked inbox and portal: no application"})
        self.assertTrue(r["recorded"])
        self.assertEqual(self.status(jid)[0], "QUALIFIED")
        # no longer blocks
        self.assertFalse(self.run_cli("dedupe", "application", json={"job_id": jid})["duplicate"])

    def test_skipped_blocked_while_unconfirmed(self):
        jid = self.job(1)
        self.unconfirmed(jid)
        self.assertFalse(self.run_cli("app", "record", json={"job_id": jid, "result": "SKIPPED"})["recorded"])
        self.run_cli("skip", "record", json={"job_id": jid, "code": "SKIPPED_LOGIN_REQUIRED", "phase": "application", "run_id": "R1"})
        self.assertEqual(self.status(jid), ("UNCONFIRMED", "UNCONFIRMED"))

    def test_opp_set_qualified_needs_force(self):
        jid = self.job(1)
        self.unconfirmed(jid)
        r = self.run_cli("opp", "set", "--job-id", jid, "--status", "QUALIFIED", expect=2)
        self.assertIn("UNCONFIRMED", r["error"])
        self.run_cli("opp", "set", "--job-id", jid, "--status", "NEEDS_INPUT", expect=2)  # would let input resolve requeue it
        self.assertEqual(self.status(jid)[0], "UNCONFIRMED")
        self.run_cli("opp", "set", "--job-id", jid, "--status", "QUALIFIED", "--force")
        self.assertEqual(self.status(jid)[0], "QUALIFIED")


class ReportAuditTests(InputBase):
    def test_report_sections(self):
        j1, j2 = self.job(1), self.job(2)
        self.park(j1)
        self.run_cli("app", "record", json={"job_id": j2, "result": "UNCONFIRMED", "reason": "hung"})
        j3 = self.job(3)
        self.run_cli("skip", "record", json={"job_id": j3, "code": "SKIPPED_CAPTCHA_OR_VERIFICATION", "phase": "application", "run_id": "R1",
                                             "url": "https://emp3.example/jobs/1003", "employer": "Emp3", "title": "Engineer 3", "reason": "captcha"})
        j4 = self.job(4)
        self.run_cli("skip", "record", json={"job_id": j4, "code": "SKIPPED_UNKNOWN_MANDATORY_FIELD", "phase": "application", "run_id": "R1",
                                             "employer": "Emp4", "title": "Engineer 4", "reason": "needs an external task: coding test"})
        j5 = self.job(5)
        self.run_cli("skip", "record", json={"job_id": j5, "code": "SKIPPED_VACANCY_CLOSED", "phase": "application", "run_id": "R1", "reason": "closed"})
        r = self.run_cli("report", "--mode", "job-board", "--run-id", "R1")
        self.assertEqual(r["needs_input"]["total_jobs_waiting"], 1)
        self.assertEqual({x["job_id"] for x in r["manual_handoff"]}, {j3, j4})
        self.assertEqual([x["job_id"] for x in r["unconfirmed"]], [j2])
        self.assertEqual(r["unconfirmed"][0]["reason"], "hung")
        for mode in ("run", "emails"):
            self.assertIn("unconfirmed", self.run_cli("report", "--mode", mode, "--run-id", "R1"))

    def test_audit_flags(self):
        j1, j2 = self.job(1), self.job(2)
        self.run_cli("opp", "set", "--job-id", j1, "--status", "NEEDS_INPUT")
        self.run_cli("app", "record", json={"job_id": j2, "result": "UNCONFIRMED", "reason": "hung"})
        codes = {i["code"] for i in self.run_cli("audit")["issues"]}
        self.assertIn("NEEDS_INPUT_WITHOUT_REQUEST", codes)
        self.assertNotIn("STALE_UNCONFIRMED", codes)
        self.env.sql("UPDATE applications SET created_at='2020-01-01T00:00:00Z'")
        issues = [i for i in self.run_cli("audit")["issues"] if i["code"] == "STALE_UNCONFIRMED"]
        self.assertEqual([i["job_id"] for i in issues], [j2])


class ReviewRegressionTests(InputBase):
    """Adversarial-review findings: requeue of an UNCONFIRMED job, stale keys after re-park, report of active UNCONFIRMED."""

    def unconf(self, jid):
        return self.run_cli("app", "record", json={"job_id": jid, "result": "UNCONFIRMED", "reason": "no confirmation page"})

    def test_resolve_never_requeues_job_with_active_unconfirmed(self):
        jid = self.job(1)
        self.park(jid)
        self.add_known("favourite colour", "Blue")
        self.assertEqual(self.run_cli("input", "resolve")["requeued"], [jid])
        self.unconf(jid)
        self.run_cli("opp", "set", "--job-id", jid, "--status", "NEEDS_INPUT", expect=2)  # guarded now
        # forced back to NEEDS_INPUT (manual override): resolve must restore UNCONFIRMED, not requeue
        self.run_cli("opp", "set", "--job-id", jid, "--status", "NEEDS_INPUT", "--force")
        r = self.run_cli("input", "resolve")
        self.assertEqual(r["requeued"], [])
        self.assertEqual(r["blocked_by_application"][0]["job_id"], jid)
        self.assertEqual(self.status(jid)[0], "UNCONFIRMED")

    def test_resolve_skips_parked_duplicate_of_submitted_vacancy(self):
        url = "https://boards.greenhouse.io/acme/jobs/999"
        j1 = self.job(1, job_url=url)
        j2 = self.job(2)
        self.park(j2)
        self.run_cli("app", "record", json={"job_id": j1, "result": "SUBMITTED", "confirmation_evidence": "thanks"})
        self.env.sql("UPDATE opportunities SET job_url=? WHERE job_id=?", (url, j2))  # legacy duplicate row for the same vacancy
        self.add_known("favourite colour", "Blue")
        r = self.run_cli("input", "resolve")
        self.assertEqual(r["requeued"], [])
        self.assertEqual(self.status(j2), ("SKIPPED", "SKIPPED"))

    def test_park_refuses_job_with_unconfirmed_application_even_if_status_overwritten(self):
        jid = self.job(1)
        self.unconf(jid)
        self.env.sql("UPDATE opportunities SET status='QUALIFIED', application_status='' WHERE job_id=?", (jid,))
        self.run_cli("input", "park", json={"job_id": jid, "run_id": "R1", "form": FORM, "evaluation": self.evaluate(FORM)}, expect=2)

    def test_repark_closes_keys_no_longer_asked(self):
        jid = self.job(1)
        self.park(jid, form=FORM)
        self.park(jid, form={"fields": [{"label": "Pet name", "required": True, "kind": "text"}]})
        keys = [q["question_key"] for q in self.run_cli("input", "list")["questions"]]
        self.assertEqual(len(keys), 1)
        self.assertIn("pet name", keys[0])
        old = self.env.sql("SELECT question_key FROM input_requests WHERE job_id=? AND status='RESOLVED'", (jid,))
        self.assertEqual(len(old), 1)
        self.run_cli("input", "dismiss", "--key", old[0]["question_key"])
        self.assertEqual(self.status(jid)[0], "NEEDS_INPUT")  # dismissing a stale key must not skip the job

    def test_applying_on_unconfirmed_blocked_and_reported(self):
        jid = self.job(1)
        self.unconf(jid)
        self.run_cli("opp", "set", "--job-id", jid, "--status", "APPLYING", expect=2)
        self.run_cli("opp", "set", "--job-id", jid, "--status", "SKIPPED", "--application-status", "SKIPPED")
        rep = self.run_cli("report", "--mode", "run", "--run-id", "R1")
        self.assertIn(jid, [u["job_id"] for u in rep["unconfirmed"]])
