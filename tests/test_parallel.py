"""Parallel discovery: `source next --claim`, `source release`, run_settings.max_parallel_browser_agents."""
import json
import os
import subprocess
import sys
import unittest

from tests.helpers import BaseCase, Env, REPO, SCRIPTS


def _profile_path(env):
    return os.path.join(env.ws, "job-search-config", "candidate-profile.json")


def _set_run_settings(env, value, drop=False):
    path = _profile_path(env)
    with open(path) as fh:
        prof = json.load(fh)
    if drop:
        prof.pop("run_settings", None)
    else:
        prof["run_settings"] = value
    with open(path, "w") as fh:
        json.dump(prof, fh)


class SourceClaimTests(BaseCase):
    def claim(self, owner="R-1:a", kind="job_board", *extra, **kw):
        return self.run_cli("source", "next", "--kind", kind, "--claim", "--owner", owner, *extra, **kw)

    def test_sequential_claims_return_distinct_sources(self):
        ids = []
        for i in range(3):
            r = self.claim("R-1:agent%d" % i)
            self.assertTrue(r["found"] and r["claimed"], r)
            self.assertEqual(r["lock_key"], "source:" + r["source"]["id"])
            self.assertEqual(r["remaining"], 3)  # held sources still count as remaining
            self.assertEqual(r["in_flight"], i)
            ids.append(r["source"]["id"])
        self.assertEqual(ids, ["globalboard", "workafro", "ng-board"])  # registry order preserved
        lock = self.env.sql("SELECT owner FROM locks WHERE key='source:workafro'")[0]
        self.assertEqual(lock["owner"], "R-1:agent1")

    def test_same_owner_gets_next_unclaimed_source(self):
        self.assertEqual(self.claim("R-1:a")["source"]["id"], "globalboard")
        self.assertEqual(self.claim("R-1:a")["source"]["id"], "workafro")

    def test_held_source_is_skipped(self):
        self.run_cli("lock", "claim", "--key", "source:globalboard", "--owner", "R-1:other")
        r = self.claim("R-1:me")
        self.assertEqual(r["source"]["id"], "workafro")
        self.assertEqual(r["in_flight"], 1)

    def test_nothing_claimable_reports_in_flight(self):
        for i in range(3):
            self.claim("R-1:agent%d" % i)
        r = self.claim("R-1:late")
        self.assertEqual((r["found"], r["claimed"], r["in_flight"], r["remaining"], r["source"]), (False, False, 3, 3, None))
        # once all sources are done nothing is in flight and nothing remains
        for sid in ("globalboard", "workafro", "ng-board"):
            self.run_cli("source", "update", "--id", sid, "--status", "done")
        r = self.claim("R-1:late")
        self.assertEqual((r["found"], r["in_flight"], r["remaining"]), (False, 0, 0))

    def test_expired_lock_is_reclaimable(self):
        self.claim("R-1:crashed")
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z' WHERE key='source:globalboard'")
        audit = self.run_cli("audit")
        orphan = [i for i in audit["issues"] if i["code"] == "ORPHAN_LOCK"]
        self.assertEqual([(i["key"], i["severity"]) for i in orphan], [("source:globalboard", "warning")])
        r = self.claim("R-1:new")
        self.assertEqual(r["source"]["id"], "globalboard")
        self.assertEqual(r["in_flight"], 0)
        self.assertEqual(self.env.sql("SELECT owner FROM locks WHERE key='source:globalboard'")[0]["owner"], "R-1:new")

    def test_audit_does_not_flag_live_work_locks_and_keeps_job_locks_errors(self):
        self.claim("R-1:a")
        self.run_cli("lock", "claim", "--key", "country:NG", "--owner", "R-1:a")
        self.assertFalse([i for i in self.run_cli("audit")["issues"] if i["code"] == "ORPHAN_LOCK"])
        self.run_cli("lock", "claim", "--key", "job:J-1", "--owner", "R-1:a")
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z'")
        sev = {i["key"]: i["severity"] for i in self.run_cli("audit")["issues"] if i["code"] == "ORPHAN_LOCK"}
        self.assertEqual(sev, {"source:globalboard": "warning", "country:NG": "warning", "job:J-1": "error"})

    def test_release_only_by_owner(self):
        self.claim("R-1:a")
        r = self.run_cli("source", "release", "--id", "globalboard", "--owner", "R-1:b")
        self.assertEqual((r["released"], r["code"], r["held_by"]), (False, "LOCK_HELD_BY_OTHER", "R-1:a"))
        self.assertEqual(len(self.env.sql("SELECT 1 FROM locks WHERE key='source:globalboard'")), 1)
        r = self.run_cli("source", "release", "--id", "globalboard", "--owner", "R-1:a")
        self.assertTrue(r["released"], r)
        self.assertEqual(r["id"], "globalboard")
        self.assertFalse(self.run_cli("source", "release", "--id", "globalboard", "--owner", "R-1:a")["released"])
        self.assertEqual(self.claim("R-1:c")["source"]["id"], "globalboard")  # released source is claimable again

    def test_release_of_expired_lock_by_other_owner(self):
        self.claim("R-1:a")
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z'")
        self.assertTrue(self.run_cli("source", "release", "--id", "globalboard", "--owner", "R-1:b")["released"])

    def test_claim_usage_errors(self):
        self.run_cli("source", "next", "--kind", "job_board", "--claim", expect=2)
        self.run_cli("source", "next", "--kind", "job_board", "--claim", "--owner", " ", expect=2)
        for ttl in ("0", "-5", str(7 * 24 * 3600 + 1)):
            self.claim("R-1:a", "job_board", "--ttl", ttl, expect=2)
        self.run_cli("source", "next", "--kind", "job_board", "--owner", "R-1:a", expect=2)  # --owner needs --claim
        self.assertFalse(self.env.sql("SELECT 1 FROM locks"))

    def test_ttl_default_and_explicit(self):
        r = self.claim("R-1:a")
        self.assertAlmostEqual(self.env.sql("SELECT (julianday(expires_at)-julianday(claimed_at))*86400 d FROM locks")[0]["d"], 900, delta=1)
        self.assertEqual(r["expires_at"], self.env.sql("SELECT expires_at FROM locks")[0]["expires_at"])
        self.claim("R-1:b", "job_board", "--ttl", "60")
        self.assertAlmostEqual(self.env.sql("SELECT (julianday(expires_at)-julianday(claimed_at))*86400 d FROM locks WHERE owner='R-1:b'")[0]["d"], 60, delta=1)

    def _lock(self, key="source:globalboard"):
        rows = self.env.sql("SELECT owner, expires_at FROM locks WHERE key=?", (key,))
        return rows[0] if rows else None

    def test_source_update_heartbeat_extends_live_lock(self):
        self.claim("R-1:a")
        self.env.sql("UPDATE locks SET expires_at=strftime('%Y-%m-%dT%H:%M:%SZ','now','+60 seconds') WHERE key='source:globalboard'")
        before = self._lock()["expires_at"]
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--last-page", "2")
        lock = self._lock()
        self.assertGreater(lock["expires_at"], before)
        self.assertEqual(lock["owner"], "R-1:a")  # owner untouched
        left = self.env.sql("SELECT (julianday(expires_at)-julianday('now'))*86400 d FROM locks WHERE key='source:globalboard'")[0]["d"]
        self.assertAlmostEqual(left, 900, delta=5)
        self.assertIsNone(self._lock("source:workafro"))  # other sources untouched

    def test_source_update_heartbeat_never_shortens_longer_ttl(self):
        self.claim("R-1:a", "job_board", "--ttl", "3000")
        before = self._lock()["expires_at"]
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress")
        self.assertEqual(self._lock()["expires_at"], before)

    def test_source_update_heartbeat_ignores_missing_and_expired_locks(self):
        self.env.sql("UPDATE sources SET status='skipped' WHERE id<>?", ("globalboard",))  # the only one on offer
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress")
        self.assertFalse(self.env.sql("SELECT 1 FROM locks"))  # never creates a lock
        self.claim("R-1:crashed")
        self.env.sql("UPDATE locks SET expires_at='2000-01-01T00:00:00Z' WHERE key='source:globalboard'")
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress", "--last-page", "3")
        self.assertEqual(self._lock()["expires_at"], "2000-01-01T00:00:00Z")  # not revived
        r = self.claim("R-1:new")
        self.assertEqual((r["source"]["id"], r["in_flight"]), ("globalboard", 0))
        self.assertEqual(self._lock()["owner"], "R-1:new")

    def test_source_update_heartbeat_leaves_country_and_unrelated_locks(self):
        self.run_cli("lock", "claim", "--key", "country:NG", "--owner", "R-1:o", "--ttl", "60")
        self.run_cli("lock", "claim", "--key", "globalboard", "--owner", "R-1:o", "--ttl", "60")
        before = {r["key"]: r["expires_at"] for r in self.env.sql("SELECT key, expires_at FROM locks")}
        self.run_cli("source", "update", "--id", "globalboard", "--status", "in_progress")
        after = {r["key"]: r["expires_at"] for r in self.env.sql("SELECT key, expires_at FROM locks")}
        self.assertEqual(before, after)

    def test_include_blocked_and_payload_matches_plain_next(self):
        plain = self.run_cli("source", "next", "--kind", "job_board")
        claimed = self.claim("R-1:a")
        for k, v in plain.items():
            self.assertEqual(claimed[k], v, k)
        for sid in ("workafro", "ng-board"):
            self.run_cli("source", "update", "--id", sid, "--status", "blocked")
        self.run_cli("source", "update", "--id", "globalboard", "--status", "done")
        self.assertFalse(self.claim("R-1:b")["found"])
        r = self.claim("R-1:b", "job_board", "--include-blocked")
        self.assertEqual((r["source"]["id"], r["remaining"]), ("workafro", 0))
        self.assertEqual(self.claim("R-1:c", "job_board", "--include-blocked")["source"]["id"], "ng-board")

    def test_no_claim_path_unchanged_and_takes_no_lock(self):
        r = self.run_cli("source", "next", "--kind", "job_board")
        self.assertEqual(set(r), {"found", "source", "last_page", "resumed", "search_terms", "queries", "resume", "country_scope", "remaining"})
        self.claim("R-1:a")
        self.assertEqual(self.run_cli("source", "next", "--kind", "job_board"), r)  # ignores locks, same payload
        self.assertEqual(len(self.env.sql("SELECT 1 FROM locks")), 1)

    def test_country_lock_key_accepted(self):
        r = self.run_cli("lock", "claim", "--key", "country:NG", "--owner", "R-1:a")
        self.assertTrue(r["claimed"], r)
        self.assertFalse(self.run_cli("lock", "claim", "--key", "country:NG", "--owner", "R-1:b")["claimed"])
        self.assertTrue(self.run_cli("lock", "claim", "--key", "country:KE", "--owner", "R-1:b")["claimed"])
        self.assertEqual(self.run_cli("lock", "release", "--key", "country:NG", "--owner", "R-1:b")["code"], "LOCK_HELD_BY_OTHER")
        self.assertTrue(self.run_cli("lock", "release", "--key", "country:NG", "--owner", "R-1:a")["released"])


_WORKER = r"""
import io, json, sys
sys.path.insert(0, sys.argv[1])
from jobsearch_lib import cli
ws, reg, owner = sys.argv[2], sys.argv[3], sys.argv[4]
got, errors = [], []
while True:
    out = io.StringIO()
    code = cli.main(["--workspace", ws, "--registry-dir", reg, "--offline", "source", "next", "--kind", "job_board", "--claim", "--owner", owner], stdout=out)
    r = json.loads(out.getvalue())
    if code != 0 or "error" in r:
        errors.append(r)
        break
    if not r["found"]:
        break
    got.append(r["source"]["id"])
print(json.dumps({"got": got, "errors": errors}))
"""


class ConcurrentClaimTests(BaseCase):
    def test_two_processes_claim_each_source_exactly_once(self):
        n = 12
        now = "2026-01-01T00:00:00Z"
        self.env.sql("UPDATE sources SET status='done' WHERE kind='job_board'")
        for i in range(n):
            self.env.sql("INSERT INTO sources(id,seq,name,kind,region,status,updated_at) VALUES(?,?,?,?,?,?,?)",
                         ("par-%02d" % i, 1000 + i, "Par %d" % i, "job_board", "global", "pending", now))
        procs = [subprocess.Popen([sys.executable, "-c", _WORKER, SCRIPTS, self.env.ws, self.env.reg, "R-P:w%d" % k],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=REPO) for k in range(2)]
        results = []
        for p in procs:
            out, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err.decode())
            results.append(json.loads(out.decode().strip().splitlines()[-1]))
        for r in results:
            self.assertEqual(r["errors"], [], r)
        claimed = results[0]["got"] + results[1]["got"]
        self.assertEqual(sorted(claimed), ["par-%02d" % i for i in range(n)])  # every source exactly once
        self.assertEqual(len(self.env.sql("SELECT 1 FROM locks WHERE key LIKE 'source:par-%'")), n)


class ParallelSettingPreflightTests(BaseCase):
    def test_default_is_five(self):
        _set_run_settings(self.env, None, drop=True)
        r = self.run_cli("preflight", "--mode", "run")
        self.assertEqual(r["parallel_browser_agents"], 5)
        self.assertFalse([w for w in r["warnings"] if "run_settings" in w])

    def test_configured_value(self):
        _set_run_settings(self.env, {"max_parallel_browser_agents": 3})
        self.assertEqual(self.run_cli("preflight", "--mode", "run")["parallel_browser_agents"], 3)
        _set_run_settings(self.env, {})
        self.assertEqual(self.run_cli("preflight", "--mode", "run")["parallel_browser_agents"], 5)

    def test_invalid_value_falls_back_with_warning(self):
        for bad in (0, 11, True, "5", 2.5):
            _set_run_settings(self.env, {"max_parallel_browser_agents": bad})
            r = self.run_cli("preflight", "--mode", "run")
            self.assertEqual(r["parallel_browser_agents"], 5, bad)
            self.assertTrue(any("max_parallel_browser_agents" in w and "default 5" in w for w in r["warnings"]), (bad, r["warnings"]))
        _set_run_settings(self.env, "fast")
        r = self.run_cli("preflight", "--mode", "run")
        self.assertEqual(r["parallel_browser_agents"], 5)
        self.assertTrue(any(w.startswith("run_settings:") for w in r["warnings"]), r["warnings"])

    def test_example_profile_value(self):
        env = Env(with_cvs=False, with_config=False)
        self.addCleanup(env.cleanup)
        self.assertEqual(env.run("preflight", "--mode", "run")["parallel_browser_agents"], 5)


class EmailsAsDraftsPreflightTests(BaseCase):
    def test_absent_defaults_true(self):
        _set_run_settings(self.env, None, drop=True)
        r = self.run_cli("preflight", "--mode", "run")
        self.assertIs(r["emails_as_drafts"], True)
        self.assertFalse([w for w in r["warnings"] if "emails_as_drafts" in w])
        _set_run_settings(self.env, {"max_parallel_browser_agents": 3})
        self.assertIs(self.run_cli("preflight", "--mode", "run")["emails_as_drafts"], True)

    def test_configured_values_honoured(self):
        for v in (True, False):
            _set_run_settings(self.env, {"emails_as_drafts": v})
            r = self.run_cli("preflight", "--mode", "run")
            self.assertIs(r["emails_as_drafts"], v)
            self.assertEqual(r["parallel_browser_agents"], 5)

    def test_invalid_value_falls_back_with_warning(self):
        for bad in (0, 1, "false", None, 2):
            _set_run_settings(self.env, {"emails_as_drafts": bad})
            r = self.run_cli("preflight", "--mode", "run")
            self.assertIs(r["emails_as_drafts"], True, bad)
            self.assertTrue(any("emails_as_drafts" in w and "default true" in w for w in r["warnings"]), (bad, r["warnings"]))


if __name__ == "__main__":
    unittest.main()
