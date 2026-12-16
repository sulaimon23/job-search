"""`maintenance prune`: drop empty runs, close abandoned runs, retire sources that never yielded a qualified job for this user.

Everything here is per-user (the user's own DB), never the shared registry: a board that is useless from one
home country can be productive from another. Before any write the DB is copied to .job-search-state/backups/.
"""
import datetime
import sqlite3

from . import db
from . import ops

# (table, column) pairs that tie a row to a run; a run with no hit in any of them did nothing.
RUN_REFS = (("opportunities", "created_run_id"), ("opportunities", "qualified_run_id"), ("applications", "run_id"),
            ("skipped_items", "run_id"), ("outreach", "run_id"), ("followups", "run_id"), ("contacts", "run_id"),
            ("coverage", "run_id"), ("events", "run_id"), ("checkpoints", "run_id"), ("source_events", "run_id"),
            ("input_requests", "run_id"), ("form_snapshots", "run_id"), ("dispatches", "run_id"), ("run_source_stats", "run_id"),
            ("sources", "last_run_id"))
# Any of these means the source produced at least one job worth applying to.
QUALIFIED_STATUSES = ("QUALIFIED", "APPLYING", "APPLIED", "NEEDS_INPUT", "UNCONFIRMED", "BLOCKED_MANUAL_VERIFICATION")
RETIRE_KINDS = ("job_board", "employer", "ats")
# Only sources still being served can be retired; blocked ones are already out of rotation and keep their status.
RETIRABLE_STATUSES = ("pending", "in_progress")
# Skips that say nothing about the source's yield: the listing was a duplicate of one found elsewhere.
NEUTRAL_CODES = ("SKIPPED_DUPLICATE_APPLICATION", "SKIPPED_DUPLICATE_OUTREACH")
MIN_RUNS = 2  # a single bad run is not enough evidence
RETIRED_NOTE = "retired by maintenance prune"


def _parse(ts):
    try:
        d = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _cols(conn, table):
    return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}


def _run_used(conn, run_id, refs):
    for table, col in refs:
        if conn.execute("SELECT 1 FROM %s WHERE %s=? LIMIT 1" % (table, col), (run_id,)).fetchone():
            return True
    return False


def _locked(conn, key, now):
    r = conn.execute("SELECT expires_at FROM locks WHERE key=?", (key,)).fetchone()
    exp = _parse(r[0]) if r else None
    return bool(exp and exp > now)


def source_yield(conn):
    """Lifetime per-source yield: listings handled (distinct jobs/urls seen as opportunities or non-transient,
    non-duplicate skips; a job still waiting to be judged says nothing yet), the number of distinct runs that handled them, and
    qualified jobs."""
    out = {}
    q_in = ",".join("?" * len(QUALIFIED_STATUSES))
    for s in conn.execute("SELECT id, kind, status, note, extra_json FROM sources WHERE kind IN (%s)" % ",".join("?" * len(RETIRE_KINDS)), RETIRE_KINDS):
        sid = s["id"]
        seen, runs = set(), set()
        neutral = ",".join("?" * len(NEUTRAL_CODES))
        # skip record also creates an opportunity row, so a job whose every skip is transient or a duplicate is not a listing
        ignored = {r[0] for r in conn.execute(
            "SELECT job_id FROM skipped_items WHERE source_id=? AND job_id IS NOT NULL GROUP BY job_id "
            "HAVING SUM(CASE WHEN COALESCE(transient,0)=0 AND code NOT IN (%s) THEN 1 ELSE 0 END)=0" % neutral, (sid,) + NEUTRAL_CODES)}
        for r in conn.execute("SELECT job_id, created_run_id FROM opportunities WHERE source_id=? AND status<>'NEW'", (sid,)):
            if r[0] in ignored:
                continue
            seen.add("J:" + r[0])
            if r[1]:
                runs.add(r[1])
        for r in conn.execute("SELECT job_id, url, skip_key, run_id FROM skipped_items WHERE source_id=? AND COALESCE(transient,0)=0 "
                              "AND code NOT IN (%s)" % neutral, (sid,) + NEUTRAL_CODES):
            seen.add("J:" + r[0] if r[0] else "U:" + (r[1] or r[2]))
            if r[3]:
                runs.add(r[3])
        qualified = conn.execute(
            "SELECT count(*) FROM opportunities WHERE source_id=? AND (status IN (%s) OR qualified_at IS NOT NULL "
            "OR job_id IN (SELECT job_id FROM applications WHERE result IN ('SUBMITTED','UNCONFIRMED')))" % q_in,
            (sid,) + QUALIFIED_STATUSES).fetchone()[0]
        out[sid] = {"id": sid, "kind": s["kind"], "status": s["status"], "listings": len(seen), "runs": len(runs), "qualified": qualified,
                    "feed": bool((db.jload(s["extra_json"], {}) or {}).get("feed"))}
    return out


def _backup(conn, workspace):
    from . import paths
    d = paths.state_dir(workspace) / "backups"
    d.mkdir(parents=True, exist_ok=True)
    target = d / ("jobsearch-%s.db" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%f"))
    dst = sqlite3.connect(str(target))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return str(target)


STUB_CHILD_TABLES = ("applications", "outreach", "contacts", "input_requests", "form_snapshots")


def stub_opportunities(conn):
    """Junk SKIPPED opportunities with no employer, no title, no dependent rows and a listing-page (or empty) URL."""
    tables = _tables(conn)
    child = [t for t in STUB_CHILD_TABLES if t in tables]
    out = []
    for r in conn.execute("SELECT job_id, canonical_url, job_url FROM opportunities WHERE status='SKIPPED' "
                          "AND COALESCE(TRIM(employer),'')='' AND COALESCE(TRIM(title),'')='' ORDER BY job_id"):
        u = r["canonical_url"] or r["job_url"] or ""
        if u and not ops.listing_url(u):
            continue
        if any(conn.execute("SELECT 1 FROM %s WHERE job_id=? LIMIT 1" % t, (r["job_id"],)).fetchone() for t in child):
            continue
        out.append(r["job_id"])
    return out


def prune(conn, workspace, dry_run=False, min_listings=30, stale_hours=24, now=None):
    if min_listings < 1:
        raise ValueError("--min-listings must be >= 1")
    if stale_hours < 1:
        raise ValueError("--stale-hours must be >= 1")
    now = _parse(now) if now else datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(hours=stale_hours)
    tables = _tables(conn)
    refs = [(t, c) for t, c in RUN_REFS if t in tables and c in _cols(conn, t)]

    empty, stale = [], []
    for r in conn.execute("SELECT run_id, mode, status, started_at FROM runs ORDER BY started_at"):
        started = _parse(r["started_at"])
        old = started is not None and started < cutoff  # recent runs may still be live: never touch them
        if not old:
            continue
        if not _run_used(conn, r["run_id"], refs):
            empty.append(r["run_id"])
        elif r["status"] == "running":
            stale.append(r["run_id"])

    retire = []
    for y in source_yield(conn).values():
        if y["feed"]:  # read in seconds without an agent, and a list of thousands is not judged by its first 30 jobs
            continue
        if y["status"] not in RETIRABLE_STATUSES or y["qualified"] > 0 or y["listings"] < min_listings or y["runs"] < MIN_RUNS:
            continue
        if _locked(conn, "source:%s" % y["id"], now):  # a live run is working it: leave it alone
            continue
        retire.append(y)

    stubs = stub_opportunities(conn)

    out = {"dry_run": dry_run, "min_listings": min_listings, "stale_hours": stale_hours,
           "empty_runs_deleted": empty, "stale_runs_closed": stale,
           "stub_opportunities_deleted": stubs,
           "sources_retired": [{"id": y["id"], "listings": y["listings"], "runs": y["runs"], "qualified": 0} for y in retire], "backup": None}
    if dry_run or not (empty or stale or retire or stubs):
        return out
    out["backup"] = _backup(conn, workspace)
    ts = db.now_iso()
    with db.tx(conn):
        for rid in empty:
            conn.execute("DELETE FROM runs WHERE run_id=?", (rid,))
        for rid in stale:
            conn.execute("UPDATE runs SET status='partial', finished_at=COALESCE(finished_at, ?) WHERE run_id=? AND status='running'", (ts, rid))
        for jid in stubs:
            conn.execute("UPDATE skipped_items SET job_id=NULL WHERE job_id=?", (jid,))
            conn.execute("DELETE FROM opp_keys WHERE job_id=?", (jid,))
            conn.execute("DELETE FROM opportunities WHERE job_id=?", (jid,))
        for y in retire:
            note = "%s: %d listings over %d runs, 0 qualified" % (RETIRED_NOTE, y["listings"], y["runs"])
            conn.execute("UPDATE sources SET status='skipped', note=?, updated_at=? WHERE id=?", (note, ts, y["id"]))
            conn.execute("INSERT INTO source_events(source_id, run_id, status, note, at) VALUES(?,?,?,?,?)", (y["id"], None, "skipped", note, ts))
    return out


def unretire(conn, source_id):
    """Undo a retirement: the source goes back to pending (its history is kept)."""
    r = conn.execute("SELECT status, note FROM sources WHERE id=?", (source_id,)).fetchone()
    if r is None:
        raise ValueError("unknown source %s" % source_id)
    if r["status"] != "skipped" or not str(r["note"] or "").startswith(RETIRED_NOTE):
        return {"id": source_id, "restored": False, "reason": "source is not retired by maintenance prune"}
    ts = db.now_iso()
    with db.tx(conn):
        conn.execute("UPDATE sources SET status='pending', note=NULL, updated_at=? WHERE id=?", (ts, source_id))
        conn.execute("INSERT INTO source_events(source_id, run_id, status, note, at) VALUES(?,?,?,?,?)", (source_id, None, "pending", "unretired", ts))
    return {"id": source_id, "restored": True}
