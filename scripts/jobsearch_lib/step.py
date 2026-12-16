"""`run step`: everything the orchestrator does between two dispatches, in one command.

It verifies the unit that just ended (against the database, with the summary the agent saved in `run handback`), writes the
outcomes to ``.job-search-state/run-log.md`` for the user to read at any time, picks the next unit and returns its ready-made
dispatch prompt. The answer stays short on purpose: the details are in the log, not in the orchestrator's context."""
import json
import os

from . import db, jobflow, ops, watch
from .paths import UsageError

LOG_NAME = "run-log.md"
AGENTS = {"job": "job-apply", "triage": "job-triage", "read": "job-pipeline", "source": "job-pipeline", "country": "job-pipeline"}


def _payload(unit):
    """What `run verify` needs to know about a unit later on."""
    out = {k: unit[k] for k in ("action", "job_ids", "last_page", "country") if k in unit}
    if isinstance(unit.get("source"), dict):
        out["source"] = {k: unit["source"].get(k) for k in ("id", "name", "status", "last_page")}
    return out


def _prompt(unit, mode, run_id, tab_id):
    base = {"run_id": run_id, "unit_id": unit["unit_id"], "mode": mode}
    if unit["action"] == "triage":
        return "Triage unit. %s" % json.dumps(base)
    base["tabId"] = tab_id
    if unit["action"] == "job":
        return "Apply to one job. %s" % json.dumps(dict(base, job_id=unit["job_ids"][0]))
    if unit["action"] == "read":
        return "Read and judge these stored jobs. %s" % json.dumps(dict(base, jobs=unit["jobs"]), ensure_ascii=False)
    keep = {k: unit[k] for k in ("source", "kind", "last_page", "search_terms", "queries", "resume", "country", "country_name", "national_portals")
            if unit.get(k) not in (None, [], {}, "")}
    if keep.get("queries"):  # the searches to make; the full list of titles they were reduced from would only invite more
        keep.pop("search_terms", None)
        keep["source"] = {k: v for k, v in keep["source"].items() if k != "search_terms"}
    return "Search one %s and store what you find. %s" % ("country" if unit["action"] == "country" else "source", json.dumps(dict(base, unit=keep), ensure_ascii=False))


def log(ctx, run_id, lines):
    """Append to the run log. A log that cannot be written never stops a run."""
    if not lines:
        return
    path = os.path.join(ctx.state_dir, LOG_NAME)
    try:
        last = None
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                last = next((x[7:].strip() for x in reversed(fh.read().splitlines()) if x.startswith("## Run ")), None)
        with open(path, "a", encoding="utf-8") as fh:
            if last != run_id:
                fh.write("\n## Run %s\n\n" % run_id)
            for x in lines:
                fh.write("- %s %s\n" % (db.now_iso()[11:16], " ".join(str(x).split())))
    except OSError:
        pass


def step(ctx, mode, run_id, unit_id=None, tab_id=None, agent_ended=False):
    jobflow._check_mode(mode)
    run_id = str(run_id or "").strip()
    if not run_id:
        raise UsageError("--run-id is required")
    out = {}
    if unit_id:
        out["finished"] = _finish_unit(ctx, mode, run_id, unit_id, agent_ended)
        if out["finished"].get("still_working"):
            return out
    if out.get("finished", {}).get("tab_lost") and not out["finished"].get("already_verified"):
        out["next"] = {"action": "new_tab", "why": "the browser tab was closed: create ONE new tab, then run `run step` again without --unit and with the new --tab-id"}
        return out
    if out.get("finished", {}).get("stop"):
        out["next"] = {"action": "stop", "why": out["finished"]["stop"]}
        return out
    unit = jobflow.next_unit(ctx, mode, run_id)
    notes = [unit[k]["line"] for k in ("feeds", "triaged", "apply_manually", "screened", "interleaved") if isinstance(unit.get(k), dict) and unit[k].get("line")]
    if unit.get("unconfirmed_stuck"):
        notes.append("%d application(s) left unfinished by an earlier run are now UNCONFIRMED (never resubmitted)" % len(unit["unconfirmed_stuck"]))
    log(ctx, run_id, notes)
    nxt = {"action": unit["action"]}
    if unit["action"] != "done":
        watch.attach(ctx.conn, unit["unit_id"], payload=_payload(unit))
        what = {"job": unit.get("name"), "triage": "%d stored jobs" % len(unit.get("job_ids") or []),
                "read": "%d pages" % len(unit.get("job_ids") or []), "source": (unit.get("source") or {}).get("id"),
                "country": unit.get("country")}[unit["action"]]
        nxt.update(agent=AGENTS[unit["action"]], unit_id=unit["unit_id"], what=what, prompt=_prompt(unit, mode, run_id, tab_id))
        log(ctx, run_id, ["started %s: %s" % (AGENTS[unit["action"]], what)])
    if notes:
        nxt["notes"] = notes
    out["next"] = nxt
    out["totals"] = watch._fmt_tally(watch.run_totals(ctx.conn, run_id))
    return out


def _found(conn, unit, summary):
    """What a search really produced, counted in the database: new jobs stored, and listings judged (stored, rejected, reported)."""
    sid = ((unit.get("payload") or {}).get("source") or {}).get("id") or ""
    stored = conn.execute("SELECT count(*) FROM opportunities WHERE source_id=? AND created_run_id=? AND created_at>=?", (sid, unit["run_id"], unit["started_at"])).fetchone()[0]
    skipped = conn.execute("SELECT count(*) FROM skipped_items WHERE source_id=? AND run_id=? AND id>?", (sid, unit["run_id"], unit["start"].get("skip", 0))).fetchone()[0]
    out = {"qualified": stored, "listings_handled": max(jobflow._count(summary.get("listings_handled")), stored + skipped), "submitted": 0}
    if stored:
        out["consecutive_without_qualified"] = 0
    return out


STILL_WORKING_S = 120
LOST_REASON = ("the agent ended while this application was open; whether it was submitted is unknown: check the employer portal or mailbox, then record "
               "SUBMITTED (with confirmation_evidence) or FAILED (with verified_not_submitted)")


def _close_open_applications(ctx, run_id, job_ids):
    """A job its agent left APPLYING may have been submitted: it becomes UNCONFIRMED and is never sent again."""
    done = []
    for jid in job_ids:
        if jobflow._stored_status(ctx.conn, jid)[0] != "APPLYING":
            continue
        held = ctx.conn.execute("SELECT owner FROM locks WHERE key=? AND expires_at>?", (jobflow._lock_key(jid), db.now_iso())).fetchone()
        # whose application it is, by the record `job start-apply` made: an agent may have given its lock any owner name
        last = ctx.conn.execute("SELECT run_id FROM dispatches WHERE kind='applying' AND ref=? ORDER BY id DESC LIMIT 1", (jid,)).fetchone()
        if held and not held["owner"].startswith(run_id + ":") and not (last and last["run_id"] == run_id):
            continue  # another session is applying to it at this moment
        r = ops.app_record(ctx.conn, {"job_id": jid, "result": "UNCONFIRMED", "run_id": run_id, "reason": LOST_REASON})
        if r.get("recorded"):
            jobflow._release_job_lock(ctx.conn, jid, held["owner"] if held else "%s:job-apply" % run_id)
            done.append(jid)
    return done


MAX_TAB_RECOVERIES = 3


def _serve_again(conn, run_id, job_ids):
    """The tab was closed, not the job's fault: its undecided jobs may be handed out again in this run (a few times at most)."""
    if conn.execute("SELECT count(*) FROM dispatches WHERE run_id=? AND kind='tab_lost'", (run_id,)).fetchone()[0] >= MAX_TAB_RECOVERIES:
        return
    jobflow._record(conn, run_id, "tab_lost", ["tab"])
    for jid in job_ids:
        status, astat = jobflow._stored_status(conn, jid)
        if status in ("NEW", "QUALIFIED") and not astat:
            with db.tx(conn):
                conn.execute("DELETE FROM dispatches WHERE run_id=? AND ref=? AND kind IN ('job','read')", (run_id, jid))
                conn.execute("UPDATE dispatches SET kind='lost' WHERE run_id=? AND ref=? AND kind IN ('browser','applying')", (run_id, jid))


def _finish_unit(ctx, mode, run_id, unit_id, agent_ended=False):
    conn = ctx.conn
    unit = watch._unit(conn, unit_id)
    if unit["run_id"] != run_id:
        raise UsageError("unit %s belongs to run %s" % (unit_id, unit["run_id"]))
    if unit.get("verified_at"):
        return dict(unit.get("verified") or {}, already_verified=True)
    if not unit.get("handback_at") and not agent_ended and not unit.get("stall_counted") and watch.idle_seconds(conn, unit) < STILL_WORKING_S:
        return {"unit_id": unit_id, "still_working": True, "next": "the agent has not handed back: run `run watch --unit %s`. If its task has already "
                "ended without a hand-back, repeat this command with --agent-ended" % unit_id}
    _close_open_applications(ctx, run_id, unit.get("job_ids") or [])
    summary = unit.get("summary") if isinstance(unit.get("summary"), dict) else {}
    sid = ((unit.get("payload") or {}).get("source") or {}).get("id")
    if unit.get("stall_counted") and not unit.get("handback_at") and (unit.get("payload") or {}).get("action") == "source" and sid:
        src = ops.source_get(conn, sid).get("source") or {}
        if src.get("status") in ("pending", "in_progress"):  # the next unit is another site; this one is tried again on a later day
            ops.source_update(conn, sid, "blocked", note="the agent stopped responding on this site", run_id=run_id)
    if (unit.get("payload") or {}).get("action") in ("source", "country"):
        summary = dict(summary, **_found(conn, unit, summary))
    v = jobflow.verify(ctx, mode, run_id, {"unit": unit.get("payload") or {"job_ids": unit.get("job_ids") or []}, "summary": summary})
    action = (unit.get("payload") or {}).get("action")
    if action in ("source", "country"):
        v["line"] = "%s: %d listings seen, %d new jobs stored" % ((unit.get("ref") or "source").split(":", 1)[-1], summary["listings_handled"], summary["qualified"])
    log(ctx, run_id, (v["outcomes"] if action not in ("source", "country") else []) + [v["line"]] * (action in ("source", "country"))
        + ["problem: %s %s" % (d["code"], d["detail"]) for d in v["discrepancies"]] + ([summary["notes"]] if isinstance(summary.get("notes"), str) and summary["notes"] else []))
    res = {"unit_id": unit_id, "handed_back": bool(unit.get("handback_at"))}
    if action == "job" and v["outcomes"]:
        res["outcome"] = watch._short(v["outcomes"][0], 220)
    elif action in ("triage", "read"):
        n = {}
        for i in v["jobs"]:
            k = {"QUALIFIED": "ready to apply", "NEEDS_INPUT": "waiting for your answer", "SKIPPED": "skipped", "NEW": "undecided"}.get(i["status"], str(i["status"]).lower())
            n[k] = n.get(k, 0) + 1
        res["outcome"] = action + ": " + ", ".join("%d %s" % (c, k) for k, c in sorted(n.items()))
    else:
        res["outcome"] = v["line"]
    if v["discrepancies"]:
        res["discrepancies"] = [{"job_id": d["job_id"], "code": d["code"], "detail": watch._short(d["detail"], 160)} for d in v["discrepancies"][:5]]
    if v["outreach_job_ids"]:
        res["outreach_job_ids"] = v["outreach_job_ids"]
    if summary.get("tab_lost"):
        res["tab_lost"] = True
        _serve_again(conn, run_id, unit.get("job_ids") or [])
    watch.attach(conn, unit_id, verified_at=db.now_iso(), verified=res)
    stalls = int(watch._get(conn, "stalls:" + run_id, 0) or 0)
    if stalls >= watch.MAX_STALLS:
        res["stop"] = "%d agents in a row stalled: the browser, the network or the model is not responding" % stalls
    return res
