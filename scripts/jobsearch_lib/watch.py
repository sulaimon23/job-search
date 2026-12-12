"""Dispatch watchdog: unit tokens, a CLI activity heartbeat, the agent's hand-back signal and `run watch`.

A subagent runs in the background and the orchestrator hears from it only when it returns. An agent that stalls (a
browser call that never comes back, a dead network, a model request that hangs) therefore used to stall the whole run
silently, and a healthy one looked exactly the same from outside. Everything here is deterministic and lives in the
database, so nothing depends on an agent noticing its own problem:

- every CLI command records a heartbeat (``touch``): agents call the CLI every few seconds while they work;
- every dispatch has a unit token (``start_unit``; `run next` issues one, `run dispatch` for the other agents);
- the agent's last command is `run handback --unit <token>`;
- `run watch --unit <token>` blocks for a bounded time and returns one of: ``returned`` (handed back), ``progress`` (new
  skips/applications/parks/emails; only with ``--progress``), ``running`` (still alive, nothing new) or ``stalled`` (no CLI call
  for ``stall_after`` seconds). ``jobs_settled`` says every job of a backlog unit already has its outcome; the agent is
  still watched until it hands back, so one that hangs while finishing is caught like any other.

State is kept in the ``meta`` table (no schema change): ``last_activity``, ``activity:<run_id>``, ``unit:<id>``, ``stalls:<run_id>``."""
import time
import uuid

from . import db
from .paths import UsageError

STALL_AFTER = 360    # seconds without any CLI call. Measured on 3,900 real gaps between agent CLI calls: p99.5 = 342 s.
WATCH_TIMEOUT = 100  # one `run watch` call; stays under the default 120 s Bash timeout
WATCH_MAX = 560      # a foreground Bash command may run for 600 s
MIN_INTERVAL = 45    # new events are batched: `progress` is not returned earlier than this into a watch call
POLL = 2.0
MAX_STALLS = 2       # consecutive stalled units in a run: stop dispatching (browser, network or API is not responding)
QUIET_COMMANDS = (("run", "watch"),)  # never count as agent activity
SETTLED = ("APPLIED", "UNCONFIRMED", "NEEDS_INPUT", "SKIPPED", "CLOSED", "BLOCKED_MANUAL_VERIFICATION")


def _get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return db.jload(row["value"], default) if row else default


def _set(conn, key, obj):
    with db.tx(conn):
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, db.jdump(obj)))


def touch(conn, group, action=None, run_id=None):
    """Heartbeat: called by the CLI after every command except QUIET_COMMANDS. It belongs to the run the command names, so that
    another session's work never hides a stalled agent."""
    if (group, action) in QUIET_COMMANDS:
        return
    beat = {"at": db.now_iso(), "command": " ".join(x for x in (group, action) if x)}
    if run_id:
        beat["run_id"] = run_id
        _set(conn, "activity:" + run_id, beat)
    _set(conn, "last_activity", beat)


def _last_beat(conn, run_id):
    """The latest command of this run, or the latest one that names no run (it may be this run's)."""
    beats = [_get(conn, "activity:" + run_id, {}) or {}, _get(conn, "last_activity", {}) or {}]
    if beats[1].get("run_id") not in (None, run_id):
        beats.pop()
    beats = sorted((b for b in beats if b.get("at")), key=lambda b: db.parse_dt(b["at"]))
    return beats[-1] if beats else {}


def _max_ids(conn):
    one = lambda sql: conn.execute(sql).fetchone()[0] or 0  # noqa: E731
    return {"skip": one("SELECT max(id) FROM skipped_items"), "app": one("SELECT max(id) FROM applications"),
            "event": one("SELECT max(id) FROM events"), "outreach": one("SELECT max(outreach_id) FROM outreach")}


def start_unit(conn, run_id, agent, ref=None, job_ids=None):
    """Register one dispatch and return its unit object (``unit_id`` goes into the dispatch prompt)."""
    run_id = str(run_id or "").strip()
    if not run_id:
        raise UsageError("--run-id is required")
    unit_id = "U-" + uuid.uuid4().hex[:10]
    ids = _max_ids(conn)
    unit = {"unit_id": unit_id, "run_id": run_id, "agent": str(agent or "agent"), "ref": ref, "job_ids": list(job_ids or []),
            "started_at": db.now_iso(), "handback_at": None, "start": ids, "cursor": dict(ids)}
    _set(conn, "unit:" + unit_id, unit)
    return unit


def _unit(conn, unit_id):
    unit = _get(conn, "unit:" + str(unit_id or "").strip())
    if not isinstance(unit, dict):
        raise UsageError("unknown unit %r: use the unit_id returned by `run next` or `run dispatch`" % unit_id)
    return unit


def idle_seconds(conn, unit):
    """Seconds since the unit started or the last CLI command, whichever is later."""
    started = db.parse_dt(unit["started_at"])
    act = _last_beat(conn, unit["run_id"])
    last = max(started, db.parse_dt(act["at"])) if act.get("at") else started
    return (db.utcnow() - last).total_seconds()


def attach(conn, unit_id, **fields):
    """Store extra facts with a unit (its dispatch payload, its verification)."""
    unit = _unit(conn, unit_id)
    unit.update(fields)
    _set(conn, "unit:" + unit["unit_id"], unit)


def handback(conn, unit_id, summary=None):
    """The agent's last command: tells `run watch` the unit is finished (idempotent) and stores its summary for `run step`."""
    unit = _unit(conn, unit_id)
    if summary is not None:
        unit["summary"] = summary
        _set(conn, "unit:" + unit["unit_id"], unit)
    if not unit.get("handback_at"):
        unit["handback_at"] = db.now_iso()
        _set(conn, "unit:" + unit["unit_id"], unit)
    _set(conn, "stalls:" + unit["run_id"], 0)
    return {"ok": True, "unit_id": unit["unit_id"], "handback_at": unit["handback_at"],
            "next": "your result is saved: return one line, run no further command"}


def _short(text, n=110):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _name(employer, title):
    return " - ".join(x for x in (_short(employer, 40), _short(title, 60)) if x) or "(unnamed listing)"


def _events_since(conn, run_id, ids):
    """(events, new max ids) recorded for this run after the given ids."""
    out, top = [], dict(ids)
    for r in conn.execute("SELECT s.id, s.code, s.reason, s.phase, s.transient, COALESCE(NULLIF(s.employer,''), o.employer) employer, "
                          "COALESCE(NULLIF(s.title,''), o.title) title FROM skipped_items s LEFT JOIN opportunities o ON o.job_id=s.job_id "
                          "WHERE s.id>? AND s.run_id=? ORDER BY s.id", (ids.get("skip", 0), run_id)):
        top["skip"] = r["id"]
        out.append({"type": "skip", "job": _name(r["employer"], r["title"]), "code": r["code"], "reason": _short(r["reason"]),
                    "retry_later": bool(r["transient"])})
    for r in conn.execute("SELECT a.id, a.result, o.employer, o.title FROM applications a LEFT JOIN opportunities o ON o.job_id=a.job_id "
                          "WHERE a.id>? AND a.run_id=? ORDER BY a.id", (ids.get("app", 0), run_id)):
        top["app"] = r["id"]
        out.append({"type": "application", "job": _name(r["employer"], r["title"]), "result": r["result"]})
    for r in conn.execute("SELECT e.id, e.detail, o.employer, o.title FROM events e LEFT JOIN opportunities o ON o.job_id=e.ref "
                          "WHERE e.id>? AND e.run_id=? AND e.type='input_parked' ORDER BY e.id", (ids.get("event", 0), run_id)):
        top["event"] = r["id"]
        out.append({"type": "parked", "job": _name(r["employer"], r["title"]), "questions": _short(r["detail"], 90)})
    for r in conn.execute("SELECT outreach_id, status, employer FROM outreach WHERE outreach_id>? AND run_id=? ORDER BY outreach_id",
                          (ids.get("outreach", 0), run_id)):
        top["outreach"] = r["outreach_id"]
        out.append({"type": "email", "job": _short(r["employer"], 40) or "(employer)", "result": r["status"]})
    return out, top


def _tally(events):
    t = {"applied": 0, "unconfirmed": 0, "parked": 0, "skipped": 0, "emails": 0}
    for e in events:
        if e["type"] == "application":
            t["applied" if e["result"] == "SUBMITTED" else "unconfirmed" if e["result"] == "UNCONFIRMED" else "skipped"] += 1
        elif e["type"] == "parked":
            t["parked"] += 1
        elif e["type"] == "skip":
            t["skipped"] += 1
        elif e["type"] == "email" and e["result"] in ("SENT", "DRAFTED"):
            t["emails"] += 1
    return t


def run_totals(conn, run_id):
    """What the run has achieved so far (deterministic, from the database)."""
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0] or 0  # noqa: E731
    return {"applied": one("SELECT count(*) FROM applications WHERE run_id=? AND result='SUBMITTED'", run_id),
            "unconfirmed": one("SELECT count(*) FROM applications WHERE run_id=? AND result='UNCONFIRMED'", run_id),
            "parked": one("SELECT count(*) FROM events WHERE run_id=? AND type='input_parked'", run_id),
            "skipped": one("SELECT count(DISTINCT COALESCE(job_id, url)) FROM skipped_items WHERE run_id=? AND transient=0 "
                           "AND phase IN ('discovery','qualification','application')", run_id),
            "emails": one("SELECT count(*) FROM outreach WHERE run_id=? AND status IN ('SENT','DRAFTED')", run_id)}


def _fmt_tally(t):
    parts = ["%d applied" % t["applied"], "%d skipped" % t["skipped"], "%d waiting on your answers" % t["parked"]]
    if t.get("unconfirmed"):
        parts.append("%d unconfirmed" % t["unconfirmed"])
    if t.get("emails"):
        parts.append("%d emails" % t["emails"])
    return ", ".join(parts)


def _dur(seconds):
    seconds = int(max(0, seconds))
    return "%dm%02ds" % divmod(seconds, 60) if seconds >= 60 else "%ds" % seconds


def _event_line(e):
    if e["type"] == "skip":
        return "skipped %s: %s%s" % (e["job"], e["code"].replace("SKIPPED_", "").lower().replace("_", " "),
                                     " (%s)" % e["reason"] if e["reason"] else "")
    if e["type"] == "application":
        return "%s %s" % ({"SUBMITTED": "APPLIED to", "UNCONFIRMED": "submitted (unconfirmed) to"}.get(e["result"], e["result"].lower()), e["job"])
    if e["type"] == "parked":
        return "parked %s: needs your answer (%s)" % (e["job"], e["questions"])
    return "email %s for %s" % (e["result"].lower(), e["job"])


def _jobs_settled(conn, job_ids):
    if not job_ids:
        return False
    for jid in job_ids:
        r = conn.execute("SELECT status FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        if r is not None and r["status"] not in SETTLED:
            return False
    return True


def watch(conn, unit_id, timeout=WATCH_TIMEOUT, stall_after=STALL_AFTER, min_interval=MIN_INTERVAL, sleep=time.sleep, progress=False):
    """Block until the unit hands back, stalls, or ``timeout`` seconds pass (0 = one look). With ``progress`` it also returns
    on every batch of new outcomes; without it those are only in the run log, so that one unit costs one call, not five."""
    timeout = max(0, min(int(timeout), WATCH_MAX))
    stall_after = max(60, int(stall_after))
    unit = _unit(conn, unit_id)
    run_id = unit["run_id"]
    t0 = time.monotonic()
    while True:
        unit = _unit(conn, unit_id)
        now = db.utcnow()
        started = db.parse_dt(unit["started_at"])
        act = _last_beat(conn, run_id)
        last = max(started, db.parse_dt(act["at"])) if act.get("at") else started
        idle = (now - last).total_seconds()
        events, top = _events_since(conn, run_id, unit["cursor"])
        waited = time.monotonic() - t0
        if unit.get("handback_at"):
            state = "returned"
        elif idle >= stall_after:
            state = "stalled"
        elif progress and events and waited >= min(min_interval, timeout):
            state = "progress"
        elif waited >= timeout:
            state = "running"
        else:
            sleep(POLL)
            continue
        break
    unit["cursor"] = top
    _set(conn, "unit:" + unit["unit_id"], unit)
    unit_events, _ = _events_since(conn, run_id, unit["start"])
    elapsed = (now - started).total_seconds()
    out = {"unit_id": unit["unit_id"], "agent": unit["agent"], "state": state, "elapsed_s": int(elapsed), "idle_s": int(idle),
           "last_command": act.get("command") if act.get("at") and db.parse_dt(act["at"]) >= started else None,
           "events": [_event_line(e) for e in events], "unit_totals": _tally(unit_events), "run_totals": run_totals(conn, run_id),
           "jobs_settled": _jobs_settled(conn, unit.get("job_ids"))}
    head = "%s %s in, last activity %s ago%s" % (unit["agent"], _dur(elapsed), _dur(idle),
                                                 " (%s)" % out["last_command"] if out["last_command"] else "")
    out["line"] = "%s | this unit: %s | run so far: %s%s" % (head, _fmt_tally(out["unit_totals"]), _fmt_tally(out["run_totals"]),
                                                             " | all jobs of this unit are settled, agent finishing" if out["jobs_settled"] else "")
    if state == "stalled":
        stalls = int(_get(conn, "stalls:" + run_id, 0) or 0)
        if not unit.get("stall_counted"):  # watching the same stalled unit twice counts once
            stalls += 1
            unit["stall_counted"] = True
            _set(conn, "unit:" + unit["unit_id"], unit)
            _set(conn, "stalls:" + run_id, stalls)
        out["consecutive_stalls"] = stalls
        out["abort_phase"] = stalls >= MAX_STALLS
        out["action"] = ("The agent has run no CLI command for %s: it is stalled, not slow. Stop it (TaskStop with the task id of that "
                         "dispatch), then run `run step` with this unit as usual." % _dur(idle))
        if out["abort_phase"]:
            out["action"] += (" This is stalled unit number %d in a row: the browser extension, the network or the model API is not "
                              "responding. Dispatch nothing else; go to End of run and finish `partial`." % stalls)
    elif state == "returned":
        if unit.get("payload"):
            out["action"] = "The agent has handed back and its result is saved. Do not stop it. Run `run step` with this unit now."
        else:  # an agent `run next` does not serve (outreach, signals, audit): its result is read here
            out["summary"] = unit.get("summary")
            out["action"] = "The agent has handed back. Do not stop it. Its result is in `summary`: verify it against the database and continue."
    else:
        out["action"] = "The agent is working. Run `run watch` again. Never stop an agent in this state."
    return out


def close_run(conn, run_id):
    """Drop the watchdog state of a finished run."""
    n = 0
    with db.tx(conn):
        for r in conn.execute("SELECT key, value FROM meta WHERE key LIKE 'unit:%'").fetchall():
            u = db.jload(r["value"], {})
            if isinstance(u, dict) and u.get("run_id") == run_id:
                conn.execute("DELETE FROM meta WHERE key=?", (r["key"],))
                n += 1
        conn.execute("DELETE FROM meta WHERE key IN (?,?)", ("stalls:" + run_id, "activity:" + run_id))
    return n
