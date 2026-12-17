"""Business operations: sources, coverage, opportunities, applications, outreach, follow-ups, DNC, skips, locks, checkpoints."""
import datetime
import json
import math
import os
import re
from urllib.parse import parse_qsl, unquote, urlsplit

from . import db
from . import rules
from . import outreach as outreachmod
from . import roles as roles_mod
from . import locality as localitymod
from .canon import (canonical_url, canonical_linkedin, norm_employer, norm_title, job_id_for, norm_email, email_domain, sha1_hex, ats_keys)
from .countries import norm_country
from .paths import UsageError
from .rules import SKIP_CODES

QUOTA_LIMIT = 10
FOLLOWUP_DAYS = 7
EMPLOYER_WINDOW_DAYS = 30
OPP_STATUS = ["NEW", "QUALIFIED", "APPLYING", "APPLIED", "SKIPPED", "FAILED", "CLOSED", "NEEDS_INPUT", "UNCONFIRMED", "BLOCKED_MANUAL_VERIFICATION"]
APP_STATUS = ["", "PENDING", "SUBMITTED", "FAILED", "SKIPPED", "NEEDS_INPUT", "UNCONFIRMED", "BLOCKED_MANUAL_VERIFICATION"]
# A CAPTCHA/verification wall hit only after the form was already filled in: the answers were good, just never
# submitted. Recorded distinctly from a permanent SKIPPED (opp/application_status BLOCKED_MANUAL_VERIFICATION) so
# it keeps surfacing in `report`'s manual_handoff across runs, instead of a one-run mention followed by silent,
# irreversible loss. Never auto-resubmitted: it is outside QUALIFIABLE_STATUSES, so `job qualify`/`start-apply`
# never touch it again; only a human (`app record`, after finishing it by hand) or an explicit `skip record` moves it on.
MANUAL_VERIFICATION_CODE = "SKIPPED_CAPTCHA_OR_VERIFICATION"
OUT_STATUS = ["", "PENDING", "SENT", "DRAFTED", "SKIPPED", "FAILED", "REPLIED"]
SOURCE_STATUS = ["pending", "in_progress", "done", "skipped", "blocked", "parked"]
QUERY_EXHAUSTED_DAYS = 7  # a query that ran out of pages is not re-served for this long
SOURCE_PARK_DAYS = 7  # a source parked as dry / no-progress is not served again for this long (across runs)
SOURCE_REFRESH_DAYS = 7  # a finished source is searched again for new vacancies after this long (registry ``refresh_days`` overrides it)
FEED_REFRESH_DAYS = 0.8  # a source read as a feed costs seconds: every day, also when today's run starts a little earlier
BLOCKED_RETRY_DAYS = (1, 3, 7, 14, 30)  # a blocked source is tried again: after its 1st, 2nd, ... blocked run
BLOCKED_MEMORY_DAYS = 90  # older blocks no longer count
SEEN_URL_DAYS = 14  # a cached applied/skipped outcome is trusted for this long
COVERAGE_MARKS = ["not_started", "in_progress", "searched", "skipped", "blocked", "auto"]
FORBIDDEN = {
    "job-board": {"send_email", "followup_email"},
    "emails": {"formal_application"},
    "run": set(),
}
VERIFIED_STATUSES = ("verified", "valid", "deliverable", "published_official")
PSEUDO_COUNTRIES = ("GLOBAL",)  # coverage rows for global/remote searches; never a country in coverage_status
DUP_CODES = ("SKIPPED_DUPLICATE_APPLICATION", "SKIPPED_DUPLICATE_OUTREACH")


def mode_forbids(mode, action):
    return bool(mode) and action in FORBIDDEN.get(mode, set())


def forbidden_result(mode, action):
    return {"recorded": False, "decision": "skip", "code": "SKIPPED_MODE_FORBIDDEN", "mode": mode, "action": action,
            "reason": "action %r is forbidden in mode %r" % (action, mode)}


def _s(v):
    return "" if v is None else str(v).strip()


def require_text(p, *keys):
    """Usage error (exit 2) when a JSON input field is present but not a string (null/absent is fine)."""
    for k in keys:
        v = p.get(k)
        if v is not None and not isinstance(v, str):
            raise UsageError("%s must be a string, got %s" % (k, type(v).__name__))


def _event(conn, run_id, typ, ref, detail=""):
    conn.execute("INSERT OR IGNORE INTO events(run_id,type,ref,detail,at) VALUES(?,?,?,?,?)",
                 (run_id or "", typ, ref, detail, db.now_iso()))


# ------------------------------------------------------------------ runs
def open_run(conn, mode):
    run_id = "R-%s-%s" % (datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S"), os.urandom(2).hex())
    with db.tx(conn):
        conn.execute("INSERT INTO runs(run_id,mode,started_at,status) VALUES(?,?,?,'running')", (run_id, mode, db.now_iso()))
    return run_id


def finish_run(conn, run_id, status="completed"):
    with db.tx(conn):
        cur = conn.execute("UPDATE runs SET finished_at=?, status=? WHERE run_id=?", (db.now_iso(), status, run_id))
    return {"run_id": run_id, "status": status, "updated": cur.rowcount > 0}


# ------------------------------------------------------------------ sources
def _src(row):
    d = db.rd(row)
    d["urls"] = db.jload(d.pop("urls_json"), [])
    d["search_terms"] = db.jload(d.pop("search_terms_json"), [])
    d["actions"] = db.jload(d.pop("actions_json"), [])
    d["extra"] = db.jload(d.pop("extra_json"), {})
    return d


def _row_extra(row):
    if isinstance(row, dict):
        return row.get("extra") if isinstance(row.get("extra"), dict) else (db.jload(row.get("extra_json"), {}) or {})
    try:
        return db.jload(row["extra_json"], {}) or {}
    except (IndexError, KeyError):  # a row selected without extra_json
        return {}


def _in_locality(row, locality):
    """Locality only hides a source from `source next`; its status in the DB is never changed. A source tagged for software
    professions (registry ``professions``) is also hidden from a candidate who has no software role, and a source tagged with
    ``countries`` (a board for one part of a region, e.g. Latin America) is offered only when one of them is in the locality."""
    if locality is None:
        return True
    extra = _row_extra(row)
    if locality.get("software") is False and "software" in (extra.get("professions") or ()):
        return False
    if str(row["country"] or "").upper() in locality.get("excluded", ()) or not localitymod.language_allowed(locality, extra.get("language")):
        return False
    if not locality["worldwide"] and isinstance(extra.get("countries"), list) and extra["countries"]:
        return any(localitymod.country_allowed(locality, c) for c in extra["countries"])
    return localitymod.source_allowed(locality, row["region"], row["country"])


def hidden_sources(conn, locality):
    """Ids of sources still to serve that the candidate's locality or profession hides: counted once in `run next`'s final answer."""
    if locality is None:
        return []
    return [r["id"] for r in conn.execute("SELECT * FROM sources WHERE status IN ('pending','in_progress') AND kind IN ('job_board','employer','ats') ORDER BY seq, id")
            if not _in_locality(r, locality)]


def _is_url(t):
    return str(t).strip().lower().startswith(("http://", "https://"))


def source_terms(own, default_terms):
    """Terms to search a source with. A source's own terms win, except that the candidate's explicit ``target_roles`` (or any
    roles of a non-software candidate) replace the registry's software-flavoured ones; URL terms are the source's pages, never replaced."""
    own = list(own or [])
    if own and getattr(default_terms, "from_profile", False) and not any(_is_url(t) for t in own) \
            and (getattr(default_terms, "explicit", False) or not getattr(default_terms, "software", True)):
        return list(default_terms)
    return own or list(default_terms or [])


def _unpark_due(conn):
    """Parked sources whose ``extra.parked_until`` has passed go back to pending (the runtime keys are dropped)."""
    now = db.now_iso()
    due = []
    for r in conn.execute("SELECT id, extra_json FROM sources WHERE status='parked'"):
        extra = db.jload(r["extra_json"], {}) or {}
        if _s(extra.get("parked_until")) <= now:
            due.append((r["id"], extra))
    if due:
        with db.tx(conn):
            for sid, extra in due:
                extra.pop("parked_until", None)
                extra.pop("parked_reason", None)
                conn.execute("UPDATE sources SET status='pending', extra_json=?, updated_at=? WHERE id=? AND status='parked'", (db.jdump(extra), now, sid))


def _blocked_runs(conn, sid):
    """How many runs found this source blocked since it was last finished, within BLOCKED_MEMORY_DAYS (at least 1)."""
    since = db.iso(db.utcnow() - datetime.timedelta(days=BLOCKED_MEMORY_DAYS))
    last_ok = conn.execute("SELECT COALESCE(max(id),0) FROM source_events WHERE source_id=? AND status='done'", (sid,)).fetchone()[0]
    return max(1, conn.execute("SELECT count(DISTINCT CASE WHEN COALESCE(run_id,'')='' THEN 'event:'||id ELSE run_id END) FROM source_events "
                               "WHERE source_id=? AND status='blocked' AND id>? AND at>=?", (sid, last_ok, since)).fetchone()[0])


def _revive_due(conn):
    """Nothing but ``skipped`` (login, CAPTCHA, retired) is final. A ``done`` source gets new vacancies: after its refresh time it is
    searched again from the first page (``extra.refresh``: stop where nothing is new). A ``blocked`` one is tried again after
    BLOCKED_RETRY_DAYS, from where it stopped: many blocks are a bad day of the site, the browser or the agent."""
    _unpark_due(conn)
    now = db.utcnow()

    def older(row, days):
        try:
            return db.parse_dt(row["updated_at"]) <= now - datetime.timedelta(days=days)
        except (TypeError, ValueError):
            return False  # never updated: nothing says when it ended
    due = []
    for r in conn.execute("SELECT id, status, extra_json, updated_at FROM sources WHERE status IN ('done','blocked')").fetchall():
        extra = db.jload(r["extra_json"], {}) or {}
        if r["status"] == "done":
            days = extra.get("refresh_days")
            days = days if isinstance(days, (int, float)) and not isinstance(days, bool) and days > 0 else FEED_REFRESH_DAYS if extra.get("feed") else SOURCE_REFRESH_DAYS
            if older(r, days):
                due.append((r, dict(extra, refresh=True)))
        elif older(r, BLOCKED_RETRY_DAYS[min(_blocked_runs(conn, r["id"]), len(BLOCKED_RETRY_DAYS)) - 1]):
            due.append((r, extra))
    if due:
        with db.tx(conn):
            for r, extra in due:  # unchanged since it was read: another session may have revived, and even finished, it by now
                sid = r["id"]
                cur = conn.execute("UPDATE sources SET status='pending', extra_json=?, updated_at=? WHERE id=? AND status=? AND updated_at=?",
                                   (db.jdump(extra), db.iso(now), sid, r["status"], r["updated_at"]))
                if cur.rowcount and r["status"] == "done":
                    conn.execute("UPDATE sources SET last_page=0 WHERE id=?", (sid,))
                    conn.execute("DELETE FROM source_progress WHERE source_id=?", (sid,))


def source_park(conn, sid, reason=None, days=SOURCE_PARK_DAYS):
    """Cross-run park: status 'parked' and ``extra.parked_until`` (now+days), merged into extra_json. Never touches a done/skipped/blocked source."""
    now = db.utcnow()
    with db.tx(conn):
        row = conn.execute("SELECT status, extra_json FROM sources WHERE id=?", (sid,)).fetchone()
        if not row or row["status"] in ("done", "skipped", "blocked"):
            return None
        extra = db.jload(row["extra_json"], {}) or {}
        extra["parked_until"] = db.iso(now + datetime.timedelta(days=days))
        if reason:
            extra["parked_reason"] = reason
        conn.execute("UPDATE sources SET status='parked', extra_json=?, updated_at=? WHERE id=?", (db.jdump(extra), db.iso(now), sid))
    return extra["parked_until"]


def source_queries(conn, row, default_terms):
    """The source's search terms with their resume page, minus queries that ran out of pages within QUERY_EXHAUSTED_DAYS.
    Returns (queries, all_exhausted); ``all_exhausted`` is only True when the source has terms and every one is exhausted."""
    terms = roles_mod.search_queries(source_terms(db.jload(row["search_terms_json"], []), default_terms))
    prog = {roles_mod.query_key(r["query"]): r for r in conn.execute("SELECT * FROM source_progress WHERE source_id=? ORDER BY updated_at, last_page", (row["id"],))}
    cutoff = db.iso(db.utcnow() - datetime.timedelta(days=QUERY_EXHAUSTED_DAYS))
    out = []
    for t in terms:
        p = prog.get(roles_mod.query_key(t))
        if p is None:
            out.append({"query": t, "last_page": 0})
        elif p["exhausted_at"] and p["exhausted_at"] > cutoff:
            continue
        else:
            out.append({"query": t, "last_page": 0 if p["exhausted_at"] else p["last_page"]})  # a stale exhaustion restarts the query
    return out, bool(terms) and not out


def _last_served(conn):
    """{source id: when it last had a turn}, over all runs. The dispatch is recorded before the agent starts, so a site on which a
    run was killed has had its turn too and does not come first again after the restart."""
    out = {r["ref"]: r["at"] for r in conn.execute("SELECT ref, max(dispatched_at) at FROM dispatches WHERE kind IN ('source','feed') GROUP BY ref")}
    for r in conn.execute("SELECT source_id, max(at) at FROM source_events GROUP BY source_id"):
        out[r["source_id"]] = max(out.get(r["source_id"], ""), r["at"])
    return out


def _eligible_sources(conn, kind, include_blocked, locality, default_terms=None):
    """(rows in serving order, remaining) where remaining counts the in_progress/pending rows (blocked ones are extra). ``kind``: one
    kind or several, served as one queue: sources that never had a turn first, then the one whose turn is longest ago, then the
    registry order. Finished, blocked and parked sources return when due (_revive_due); a source whose every query is
    exhausted is not re-served. Sources read as a feed (feeds.py) need no agent and are never offered here."""
    _revive_due(conn)
    kinds = (kind,) if isinstance(kind, str) else tuple(kind)
    marks = ",".join("?" * len(kinds))
    served = _last_served(conn)

    def rows_of(statuses):
        rows = [r for r in conn.execute("SELECT * FROM sources WHERE kind IN (%s) AND status IN (%s) ORDER BY seq, id" % (marks, statuses), kinds)
                if _in_locality(r, locality) and not _row_extra(r).get("feed")]
        return sorted(rows, key=lambda r: (localitymod.source_tier(locality, r["region"], r["country"]), served.get(r["id"], "")))  # stable
    rows = [r for r in rows_of("'in_progress','pending'") if not source_queries(conn, r, default_terms)[1]]
    remaining = len(rows)
    if include_blocked:
        rows += rows_of("'blocked'")
    return rows, remaining


def _next_payload(conn, row, default_terms, remaining):
    s = _src(row)
    terms = source_terms(s["search_terms"], default_terms)
    s["search_terms"] = terms  # the registry's own terms would contradict the candidate's roles in the same payload
    queries = source_queries(conn, row, default_terms)[0]
    return {"found": True, "source": s, "last_page": s["last_page"], "resumed": s["status"] == "in_progress", "search_terms": terms,
            "queries": queries, "resume": queries[0] if queries else None,
            "country_scope": s["country"] or s["region"], "remaining": remaining}


def source_next(conn, kind, default_terms=None, include_blocked=False, locality=None):
    """The first source of the queue (see _eligible_sources); an in_progress source keeps its last_page and is resumed
    (`resumed`) when its turn comes. Blocked sources (opt-in) come after all of those."""
    rows, remaining = _eligible_sources(conn, kind, include_blocked, locality, default_terms)
    if not rows:
        return {"found": False, "kind": kind, "source": None, "remaining": 0}
    return _next_payload(conn, rows[0], default_terms, remaining)


SOURCE_LOCK_TTL = 900  # short so a dead agent's claim frees quickly; live agents heartbeat via source_update


def source_lock_key(sid):
    return "source:%s" % sid


def source_claim_next(conn, kind, owner, ttl=SOURCE_LOCK_TTL, default_terms=None, include_blocked=False, locality=None, exclude=()):
    """Parallel-safe `source next`: in one write transaction, serve the first eligible source (same order and filtering as
    source_next) whose lock ``source:<id>`` is not live, and claim that lock for ``owner``. Live locks of any owner are
    skipped (the same owner gets its NEXT source; re-claim its own with `lock claim`). Expired locks are reclaimable.
    ``exclude``: source ids never served by this call (e.g. sources parked earlier in the same run)."""
    owner = _s(owner)
    if not owner:
        raise UsageError("source next --claim requires --owner (use <run_id>:<agent>)")
    if not 0 < int(ttl) <= MAX_LOCK_TTL:
        raise UsageError("--ttl must be between 1 and %d seconds" % MAX_LOCK_TTL)
    now = db.utcnow()
    nowi = db.iso(now)
    exp = db.iso(now + datetime.timedelta(seconds=int(ttl)))
    with db.tx(conn):
        conn.execute("DELETE FROM locks WHERE expires_at<=?", (nowi,))
        rows, remaining = _eligible_sources(conn, kind, include_blocked, locality, default_terms)
        held = {r["key"] for r in conn.execute("SELECT key FROM locks WHERE key LIKE 'source:%' AND expires_at>?", (nowi,))}
        in_flight = sum(1 for r in rows if source_lock_key(r["id"]) in held)
        excluded = set(exclude or ())
        pick = next((r for r in rows if source_lock_key(r["id"]) not in held and r["id"] not in excluded), None)
        if pick is None:
            return {"found": False, "kind": kind, "source": None, "remaining": remaining, "claimed": False, "in_flight": in_flight}
        key = source_lock_key(pick["id"])
        conn.execute("INSERT INTO locks(key,owner,claimed_at,expires_at) VALUES(?,?,?,?)", (key, owner, nowi, exp))
    out = _next_payload(conn, pick, default_terms, remaining)
    out.update({"claimed": True, "lock_key": key, "owner": owner, "expires_at": exp, "in_flight": in_flight})
    return out


def source_release(conn, sid, owner):
    """Release ``source:<id>`` when held by ``owner`` (or expired); never someone else's live lock."""
    if not _s(sid):
        raise UsageError("source release requires --id")
    out = lock_release(conn, source_lock_key(_s(sid)), owner)
    out["id"] = _s(sid)
    return out


def source_update(conn, sid, status, last_page=None, note=None, run_id=None, query=None, exhausted=False):
    if status not in SOURCE_STATUS:
        raise UsageError("invalid source status %r" % status)
    query = _s(query)
    if exhausted and not query:
        raise UsageError("--exhausted requires --query")
    nowdt = db.utcnow()
    now = db.iso(nowdt)
    with db.tx(conn):
        row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        if not row:
            return {"updated": False, "error": "unknown source id %r" % sid}
        # Heartbeat: extend a LIVE source:<id> lock (any owner) to at least now+SOURCE_LOCK_TTL. Never creates a lock,
        # never revives an expired one, never shortens a longer explicit --ttl.
        conn.execute("UPDATE locks SET expires_at=MAX(expires_at, ?) WHERE key=? AND expires_at>?",
                     (db.iso(nowdt + datetime.timedelta(seconds=SOURCE_LOCK_TTL)), source_lock_key(sid), now))
        lp = row["last_page"] if last_page is None else int(last_page)
        conn.execute("UPDATE sources SET status=?, last_page=?, note=COALESCE(?,note), last_run_id=COALESCE(?,last_run_id), updated_at=? WHERE id=?",
                     (status, lp, note, run_id, now, sid))
        conn.execute("INSERT INTO source_events(source_id,run_id,status,last_page,note,at) VALUES(?,?,?,?,?,?)",
                     (sid, run_id or "", status, lp, note, now))
        extra = db.jload(row["extra_json"], {}) or {}
        if status == "done" and extra.pop("refresh", None):
            conn.execute("UPDATE sources SET extra_json=? WHERE id=?", (db.jdump(extra), sid))
        if query:  # per-query resume page; a plain page report clears an earlier exhaustion
            old = conn.execute("SELECT last_page FROM source_progress WHERE source_id=? AND query=?", (sid, query)).fetchone()
            qp = int(last_page) if last_page is not None else (old["last_page"] if old else 0)
            conn.execute("INSERT INTO source_progress(source_id,query,last_page,exhausted_at,updated_at) VALUES(?,?,?,?,?) "
                         "ON CONFLICT(source_id,query) DO UPDATE SET last_page=excluded.last_page, exhausted_at=excluded.exhausted_at, updated_at=excluded.updated_at",
                         (sid, query, qp, now if exhausted else None, now))
    out = {"updated": True, "id": sid, "status": status, "last_page": lp}
    if query:
        out.update(query=query, query_last_page=qp, query_exhausted=bool(exhausted))
    return out


def source_get(conn, sid):
    row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
    if not row:
        return {"found": False, "id": sid}
    d = _src(row)
    d["events"] = db.rds(conn.execute("SELECT run_id, status, last_page, note, at FROM source_events WHERE source_id=? ORDER BY id DESC LIMIT 20", (sid,)))
    return {"found": True, "source": d}


def source_list(conn, kind=None, status=None):
    q, a = "SELECT * FROM sources WHERE 1=1", []
    if kind:
        q += " AND kind=?"
        a.append(kind)
    if status:
        q += " AND status=?"
        a.append(status)
    rows = [_src(r) for r in conn.execute(q + " ORDER BY seq, id", a).fetchall()]
    by = {}
    for r in rows:
        by[r["status"]] = by.get(r["status"], 0) + 1
    return {"count": len(rows), "by_status": by,
            "sources": [{k: r[k] for k in ("id", "name", "kind", "region", "country", "status", "last_page", "updated_at", "urls")} for r in rows]}


# ------------------------------------------------------------------ coverage
def _scope_for(conn, source_id, explicit):
    if explicit:
        return explicit
    row = conn.execute("SELECT kind, region, id, name FROM sources WHERE id=?", (source_id or "",)).fetchone()
    if row:
        if row["kind"] == "outreach_google" or "google" in (row["id"] or "").lower():
            return "google"
        if (row["region"] or "").lower() == "global":
            return "global_remote"
    return "country"


def coverage_record(conn, country, source_id, query, results, qualifying=0, run_id=None, scope=None):
    iso = _s(country).upper()
    if not iso:
        raise UsageError("country required")
    with db.tx(conn):
        sc = _scope_for(conn, source_id, scope)
        conn.execute("INSERT INTO coverage(country,source_id,query,results,qualifying,scope,run_id,at) VALUES(?,?,?,?,?,?,?,?)",
                     (iso, source_id, query, int(results or 0), int(qualifying or 0), sc, run_id or "", db.now_iso()))
    return {"recorded": True, "country": iso, "scope": sc, "status": _country_status(conn, iso)["status"]}


def _country_status(conn, iso):
    row = conn.execute("SELECT status_override FROM countries WHERE iso2=?", (iso,)).fetchone()
    agg = conn.execute(
        """SELECT count(*) n, COALESCE(sum(qualifying),0) q,
                  COALESCE(sum(CASE WHEN scope='global_remote' THEN 1 ELSE 0 END),0) g,
                  COALESCE(sum(CASE WHEN scope IN ('country','google') THEN 1 ELSE 0 END),0) c,
                  max(at) last_at FROM coverage WHERE country=?""", (iso,)).fetchone()
    if agg["g"] >= 1 and agg["c"] >= 1:
        derived = "searched"
    elif agg["n"] >= 1:
        derived = "in_progress"
    else:
        derived = "not_started"
    ov = row["status_override"] if row else None
    return {"iso2": iso, "status": ov or derived, "derived_status": derived, "override": ov, "searches": agg["n"],
            "global_remote_searches": agg["g"], "country_specific_searches": agg["c"], "qualifying": agg["q"], "last_searched": agg["last_at"]}


def coverage_status(conn, region=None, country=None, locality=None):
    rows = conn.execute("SELECT iso2, name, region, subregion FROM countries ORDER BY iso2").fetchall()
    known = {r["iso2"] for r in rows}  # all registry countries, so out-of-locality ones are not re-added below
    if locality is not None and not region and not country:  # an explicit --region/--country is never filtered
        rows = [r for r in rows if localitymod.country_allowed(locality, r["iso2"])]
    items = []
    for r in rows:
        if region and (r["region"] or "").lower() != region.lower():
            continue
        if country and r["iso2"] != country.upper():
            continue
        d = _country_status(conn, r["iso2"])
        d.update({"name": r["name"], "region": r["region"], "subregion": r["subregion"]})
        items.append(d)
    if not region:
        for r in conn.execute("SELECT DISTINCT country FROM coverage").fetchall():
            if r["country"] not in known and r["country"] not in PSEUDO_COUNTRIES and (not country or r["country"] == country.upper()):
                d = _country_status(conn, r["country"])
                d.update({"name": None, "region": None, "subregion": None})
                items.append(d)
    summary = {}
    for d in items:
        summary[d["status"]] = summary.get(d["status"], 0) + 1
    return {"count": len(items), "summary": summary, "countries": items}


def coverage_mark(conn, country, status):
    if status not in COVERAGE_MARKS:
        raise UsageError("invalid coverage status %r" % status)
    iso = country.upper()
    with db.tx(conn):
        row = conn.execute("SELECT iso2 FROM countries WHERE iso2=?", (iso,)).fetchone()
        if not row:
            return {"updated": False, "error": "unknown country %s" % iso}
        conn.execute("UPDATE countries SET status_override=?, updated_at=? WHERE iso2=?",
                     (None if status == "auto" else status, db.now_iso(), iso))
    return {"updated": True, "country": iso, "status": _country_status(conn, iso)["status"]}


# ------------------------------------------------------------------ opportunities
OPP_TEXT_FIELDS = ["employer", "title", "ats_req_id", "country", "region", "location", "job_url", "original_employer_url",
                   "application_url", "source_id", "source_platform", "salary", "currency", "salary_qualification", "work_mode",
                   "home_eligibility", "visa_sponsorship", "technical_fit", "cv_selected", "last_verified", "notes",
                   "description", "posted_at", "source_url", "source_post_url", "post_author_name", "post_author_title", "post_author_linkedin",
                   "origin", "salary_text", "geo_facts", "comp_facts"]
OPP_JSON_FIELDS = ("geo_facts", "comp_facts")
OPP_ALIASES = {"apply_url": "application_url", "canonical_url": "job_url", "location_text": "location", "nigeria_eligibility": "home_eligibility"}
OPP_META_KEYS = {"run_id", "status", "application_status", "outreach_status", "gross_monthly_usd", "post_author", "mode"}
OPP_SETTABLE = {"status", "application_status", "outreach_status", "cv_selected", "notes", "home_eligibility", "nigeria_eligibility", "technical_fit",
                "last_verified", "duplicate_status", "salary_qualification", "gross_monthly_usd", "salary", "currency", "work_mode",
                "visa_sponsorship", "country", "region", "location", "source_platform", "application_url", "original_employer_url",
                "geo_facts", "comp_facts", "description", "posted_at", "source_url", "source_post_url", "post_author_name", "post_author_title",
                "post_author_linkedin", "origin", "salary_text"}
ORIGINS = ("board", "signal")
DESCRIPTION_MAX = 20000
STATUS_ALIASES = {"DISCOVERED": "NEW"}


def norm_opp_status(v):
    s = _s(v).upper()
    return STATUS_ALIASES.get(s, s)


def _json_text(field, v):
    """geo_facts / comp_facts: accept an object/array or a JSON string; store compact JSON."""
    if v is None or v == "":
        return ""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            raise UsageError("%s must be valid JSON" % field)
    return db.jdump(v)


def _finite_or_none(field, v):
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise UsageError("%s must be a number" % field)
    if isinstance(v, bool) or not math.isfinite(f):
        raise UsageError("%s must be a finite number" % field)
    return f


def _reject_linkedin_url(out, field, rejected, expect):
    """Drop ``out[field]`` and note it in ``rejected`` when it is not a linkedin.com URL shaped like ``expect``
    ('post' or 'profile'). A non-LinkedIn aggregator URL or the wrong LinkedIn shape (e.g. a /in/ profile link
    used in place of a post URL) is rejected the same way; a LinkedIn job-view URL used as ``job_url`` is a
    separate, legitimate case (an ATS identity, see ``canon.ats_keys``) and is never touched here."""
    v = out.get(field)
    if v and not rules.check_linkedin_url(v, expect):
        rejected.append({"field": field, "url": v, "reason": "not a linkedin.com/%s URL" % expect})
        out[field] = ""


def _normalise_opp_input(p):
    """Apply aliases, flatten post_author, coerce types. Returns (clean dict, ignored_keys, truncated, rejected_linkedin_urls)."""
    p = dict(p or {})
    ignored = []
    out = {}
    for k in list(p):
        if k in OPP_ALIASES:
            target = OPP_ALIASES[k]
            if not _s(p.get(target)):
                p[target] = p[k]
        elif k not in OPP_TEXT_FIELDS and k not in OPP_META_KEYS:
            ignored.append(k)
    pa = p.get("post_author")
    if isinstance(pa, dict):
        for src, dst in (("name", "post_author_name"), ("title", "post_author_title"), ("position", "post_author_title"),
                         ("linkedin", "post_author_linkedin"), ("linkedin_url", "post_author_linkedin")):
            if _s(pa.get(src)) and not _s(p.get(dst)):
                p[dst] = pa[src]
    elif pa not in (None, ""):
        ignored.append("post_author")
    truncated = []
    for f in OPP_TEXT_FIELDS:
        v = p.get(f)
        if f in OPP_JSON_FIELDS:
            out[f] = _json_text(f, v)
        elif f == "technical_fit" and v is not None and not isinstance(v, str):
            out[f] = str(v)
        else:
            out[f] = _s(v)
    if len(out["description"]) > DESCRIPTION_MAX:
        out["description"] = out["description"][:DESCRIPTION_MAX]
        truncated.append("description")
    if out["origin"]:
        out["origin"] = out["origin"].lower()
        if out["origin"] not in ORIGINS:
            raise UsageError("origin must be board|signal")
    out["gross_monthly_usd"] = _finite_or_none("gross_monthly_usd", p.get("gross_monthly_usd"))
    out["run_id"] = _s(p.get("run_id"))
    out["status"] = norm_opp_status(p.get("status"))
    out["application_status"] = _s(p.get("application_status")).upper()
    out["outreach_status"] = _s(p.get("outreach_status")).upper()
    rejected = []
    if out.get("source_platform", "").lower() == "linkedin":
        _reject_linkedin_url(out, "source_post_url", rejected, expect="post")
    _reject_linkedin_url(out, "post_author_linkedin", rejected, expect="profile")
    return out, ignored, truncated, rejected


def _ats_identity(p):
    keys = []
    for f in ("job_url", "application_url", "original_employer_url"):
        for k in ats_keys(p.get(f)):
            if k not in keys:
                keys.append(k)
    return keys


_JOB_ID_PARAMS = {"id", "jid", "job", "jobid", "job_id", "gh_jid", "req", "reqid", "requisition", "requisitionid", "posting", "postingid", "vacancy", "vacancyid", "jk"}
_GENERIC_PARAM_VALUES = {"all", "any", "none", "null", "list", "search", "open", "jobs", "careers", "apply", "new", "true", "false"}
_UUID_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _id_like_token(tok):
    """A run of >= 5 digits, or a hex token of >= 8 chars that contains a digit (never a 4-digit year or a version such as v2)."""
    return bool(re.fullmatch(r"\d{5,}", tok) or (len(tok) >= 8 and re.fullmatch(r"[0-9a-f]+", tok, re.I) and re.search(r"\d", tok)))


def vacancy_specific_url(url):
    """True when a URL visibly names one vacancy: ATS identity, an id-like last path segment, or an id-like job parameter.

    Shared careers/apply pages (``/careers``, ``/careers/2024``, ``/apply/v2``, ``?job=all``, a Workday listing) are not.
    """
    c = canonical_url(url)
    if not c:
        return False
    if ats_keys(url):
        return True
    sp = urlsplit(c)
    last = unquote(sp.path.rstrip("/").rsplit("/", 1)[-1])
    if _UUID_RX.search(last) or any(_id_like_token(t) for t in re.split(r"[^0-9A-Za-z]+", last) if t):
        return True
    for k, v in parse_qsl(sp.query, keep_blank_values=True):
        v = v.strip()
        if k.lower() in _JOB_ID_PARAMS and re.search(r"\d", v) and v.lower() not in _GENERIC_PARAM_VALUES:
            return True
    return False


_LISTING_LAST = {"jobs", "job", "careers", "career", "positions", "openings", "vacancies", "listings", "roles", "search", "work", "hiring"}
_LISTING_ANY = {"category", "categories", "search", "browse", "tag", "tags", "filter", "filters"}


def listing_url(url):
    """True for a board category/search/listing/careers page: not vacancy-specific, no digit, and either an empty path, a last
    path segment naming a collection (``remote-dev-jobs``, ``careers``) or a category/search/browse path segment.

    URLs with short numeric ids (``/jobs/42``, ``?id=1``) and plain slugs (``/careers/senior-engineer``) are kept as identities.
    """
    c = canonical_url(url)
    if not c or vacancy_specific_url(c):
        return False
    sp = urlsplit(c)
    if re.search(r"\d", sp.path + sp.query):
        return False
    segs = [unquote(x).lower() for x in sp.path.split("/") if x]
    if not segs:
        return True
    if any(t in _LISTING_ANY for sg in segs for t in re.split(r"[^a-z]+", sg)):
        return True
    return any(t in _LISTING_LAST for t in re.split(r"[^a-z]+", segs[-1]))


def _apply_key_bounds(c):
    """opp_keys range holding every ``apply:<c> <job_id>`` row (one row per opportunity that used this application URL)."""
    base = "apply:" + c.replace(" ", "%20") + " "
    return base, base[:-1] + "!"


def _opp_keys(p):
    """Probe keys. The application URL is kept in its own ``apply:`` namespace (stored per opportunity as ``apply:<url> <job_id>``)."""
    keys = []
    c = canonical_url(p.get("job_url"))
    en, tn = norm_employer(p.get("employer")), norm_title(p.get("title"))
    # A category/search/listing page names no vacancy: it is never an identity (kept only when nothing else identifies the record).
    if c and not (listing_url(c) and en and tn):
        keys.append("url:" + c)
    ac = canonical_url(p.get("application_url"))
    if ac:
        keys.append("apply:" + ac.replace(" ", "%20"))
    for k in _ats_identity(p):
        keys.append("ats:" + k)
    if en and _s(p.get("ats_req_id")):
        keys.append("req:%s|%s" % (en, _s(p["ats_req_id"]).lower()))
    if en and tn:
        keys.append("et:%s|%s" % (en, tn))
    return keys


def _store_keys(conn, keys, jid):
    for k in keys:
        if k.startswith("apply:"):
            k = "%s %s" % (k, jid)
        elif k.startswith(("et:", "req:")):
            # drop a stale mapping to a row of another employer (left by a wrong merge) so this row can own the key
            for r in conn.execute("SELECT job_id FROM opp_keys WHERE key=? AND job_id<>?", (k, jid)).fetchall():
                if _foreign_employer_key(conn, r["job_id"], k):
                    conn.execute("DELETE FROM opp_keys WHERE key=? AND job_id=?", (k, r["job_id"]))
        conn.execute("INSERT OR IGNORE INTO opp_keys(key,job_id) VALUES(?,?)", (k, jid))


def chain_keys(urls):
    """Identity keys for every URL of an apply chain (listing -> redirects -> ATS form -> confirmation): ATS ids, plus ``apply:`` for
    vacancy-specific URLs only (a shared careers page never identifies a vacancy)."""
    keys = []
    for u in urls or []:
        if not _s(u):
            continue
        for k in ats_keys(u):
            if "ats:" + k not in keys:
                keys.append("ats:" + k)
        ac = canonical_url(u)
        if ac and vacancy_specific_url(ac):
            k = "apply:" + ac.replace(" ", "%20")
            if k not in keys:
                keys.append(k)
    return keys


def persist_chain_keys(conn, jid, urls):
    """Store apply-chain keys on ``jid`` so a later listing of the same vacancy under another URL dedups. Never steals: a key already
    pointing at a different job is left alone. Returns the keys stored."""
    stored = []
    for k in chain_keys(urls):
        if any(h[0] != jid for h in _key_hits(conn, k)):
            continue
        _store_keys(conn, [k], jid)
        stored.append(k)
    return stored


def _key_hits(conn, k):
    """[(job_id, matched stored key without the job suffix)] an opportunity probe key points at.

    ``url:X`` matches a stored job URL X or application URL X; ``apply:X`` matches a stored job URL X, and another record's
    application URL X only when X is vacancy-specific (a shared careers page never merges distinct vacancies).
    """
    ns, _, val = k.partition(":")
    if ns not in ("url", "apply"):
        r = conn.execute("SELECT job_id FROM opp_keys WHERE key=?", (k,)).fetchone()
        return [(r["job_id"], k)] if r else []
    hits = []
    r = conn.execute("SELECT job_id FROM opp_keys WHERE key=?", ("url:" + val,)).fetchone()
    if r:
        hits.append((r["job_id"], "url:" + val))
    if ns == "url" or vacancy_specific_url(val):
        lo, hi = _apply_key_bounds(val)
        for r in conn.execute("SELECT job_id FROM opp_keys WHERE key>=? AND key<? ORDER BY rowid", (lo, hi)).fetchall():
            hits.append((r["job_id"], "apply:" + val))
    return hits


def _row_identity(conn, jid):
    row = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    if not row:
        return None
    d = db.rd(row)
    ats = set(_ats_identity(d)) | {k[4:] for (k,) in conn.execute("SELECT key FROM opp_keys WHERE job_id=? AND key LIKE 'ats:%'", (jid,)).fetchall()}
    return {"row": d, "req": _s(d.get("ats_req_id")).lower(), "ats": ats}


def _by_namespace(keys):
    out = {}
    for k in keys:
        out.setdefault(k.split(":", 1)[0], set()).add(k)
    return out


def _place(d):
    """(normalised country, normalised location) of an opportunity or probe."""
    c = _s(d.get("country"))
    loc = " ".join(re.findall(r"[a-z0-9]+", _s(d.get("location")).lower()))
    return (norm_country(c) if c else ""), loc


def _same_place(a, b):
    """Positive evidence of the same place: equal non-empty country, or (no country on either side) equal non-empty location."""
    (ca, la), (cb, lb) = _place(a), _place(b)
    if ca or cb:
        return bool(ca) and ca == cb
    return bool(la) and la == lb


def _different_place(a, b):
    """Positive evidence of different places: both countries known and different, or (no country on either) both locations known and different."""
    (ca, la), (cb, lb) = _place(a), _place(b)
    if ca and cb:
        return ca != cb
    if not ca and not cb and la and lb:
        return la != lb
    return False


def _et_conflict(conn, jid, p, merge=True):
    """True when an employer+title match must not be trusted.

    Always: different requisition ids, or ATS identities that differ within one namespace. When both records carry ATS
    identities of different namespaces only (``li:`` vs ``gh:``): a merge needs the same country (or location); a duplicate
    check (``merge=False``) is only lifted by positive evidence of a different country (or location).
    """
    ident = _row_identity(conn, jid)
    if not ident:
        return False
    req = _s(p.get("ats_req_id")).lower()
    if req and ident["req"] and req != ident["req"]:
        return True
    mine, theirs = _by_namespace(_ats_identity(p)), _by_namespace(ident["ats"])
    if any(not (ids & theirs[ns]) for ns, ids in mine.items() if ns in theirs):
        return True
    if mine and theirs and not (set(mine) & set(theirs)):
        return not _same_place(p, ident["row"]) if merge else _different_place(p, ident["row"])
    return False


def _foreign_employer_key(conn, jid, key):
    """True when an ``et:``/``req:`` key names an employer other than the row's own (non-empty) ``employer_norm``."""
    row = conn.execute("SELECT employer_norm FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    own = _s(row["employer_norm"]) if row else ""
    return bool(own) and key.partition(":")[2].partition("|")[0] != own


def _match_opp(conn, p, keys, merge=True):
    """[(job_id, [matched keys])] in key order, dropping untrustworthy employer+title matches (see ``_et_conflict``)."""
    found = {}
    order = []
    probe_et = bool(norm_employer(p.get("employer")) and norm_title(p.get("title")))
    for k in keys:
        for jid, mk in _key_hits(conn, k):
            # A listing page (also a legacy stored ``url:`` key) never joins two records that carry employer+title.
            if mk.startswith("url:") and listing_url(mk[4:]) and (probe_et or conn.execute(
                    "SELECT 1 FROM opp_keys WHERE job_id=? AND key LIKE 'et:%'", (jid,)).fetchone()):
                continue
            if mk.startswith(("et:", "req:")) and _foreign_employer_key(conn, jid, mk):
                continue  # legacy key stored by a wrong merge: another employer's key is never this row's identity
            if k.startswith("et:") and _et_conflict(conn, jid, p, merge):
                continue
            if jid not in found:
                found[jid] = []
                order.append(jid)
            if mk not in found[jid]:
                found[jid].append(mk)
    return [(j, found[j]) for j in order]


def opp_upsert(conn, raw):
    p, ignored, truncated, rejected = _normalise_opp_input(raw)
    keys = _opp_keys(p)
    if not keys:
        raise UsageError("opp upsert needs job_url/application_url or employer+title")
    canon = canonical_url(p.get("job_url")) or canonical_url(p.get("application_url"))
    en, tn = norm_employer(p.get("employer")), norm_title(p.get("title"))
    now = db.now_iso()
    run_id = p["run_id"]
    extra = {"ignored_keys": ignored}
    if truncated:
        extra["truncated"] = truncated
    if rejected:
        extra["rejected_linkedin_urls"] = rejected
    with db.tx(conn):
        matched = _match_opp(conn, p, keys)
        if matched:
            jid = matched[0][0]
            mkeys = [k for _j, ks in matched for k in ks]
            cur = db.rd(conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone())
            sets, args, filled = [], [], []
            for f in OPP_TEXT_FIELDS:
                v = p.get(f)
                if not v:
                    continue
                old = _s(cur.get(f))
                if f == "notes":
                    if not old:
                        sets.append("notes=?")
                        args.append(v)
                        filled.append(f)
                    elif v not in old.split("\n---\n"):
                        sets.append("notes=?")
                        args.append(old + "\n---\n" + v)
                        filled.append(f)
                elif not old:
                    sets.append("%s=?" % f)
                    args.append(v)
                    filled.append(f)
            if p["gross_monthly_usd"] is not None and cur.get("gross_monthly_usd") is None:
                sets.append("gross_monthly_usd=?")
                args.append(p["gross_monthly_usd"])
                filled.append("gross_monthly_usd")
            if "employer" in filled:
                sets.append("employer_norm=?")
                args.append(en)
            if "title" in filled:
                sets.append("title_norm=?")
                args.append(tn)
            if not _s(cur.get("canonical_url")) and canon:
                sets.append("canonical_url=?")
                args.append(canon)
            sets += ["duplicate_status=?", "updated_at=?"]
            args += ["DUPLICATE_MERGED", now]
            conn.execute("UPDATE opportunities SET %s WHERE job_id=?" % ", ".join(sets), args + [jid])
            _store_keys(conn, keys, jid)
            _event(conn, run_id, "duplicate_prevented", "opportunity:" + jid, "merged on %s" % ",".join(mkeys))
            _seen_sync(conn, jid)
            out = {"job_id": jid, "created": False, "merged_into": jid, "duplicate_keys": mkeys, "canonical_url": canon, "filled": filled}
            if len(matched) > 1:
                out["also_matched"] = [j for j, _k in matched[1:]]
            out.update(extra)
            return out
        jid = job_id_for(canon or ("et:%s|%s" % (en, tn)))
        if conn.execute("SELECT 1 FROM opportunities WHERE job_id=?", (jid,)).fetchone():
            jid = job_id_for("%s|%s" % (canon or ("et:%s|%s" % (en, tn)), "|".join(keys)))
        status = p["status"] or "NEW"
        if status not in OPP_STATUS:
            raise UsageError("invalid opportunity status %r" % status)
        if p["application_status"] not in APP_STATUS:
            raise UsageError("invalid application_status %r" % p["application_status"])
        if p["outreach_status"] not in OUT_STATUS:
            raise UsageError("invalid outreach_status %r" % p["outreach_status"])
        vals = {f: p.get(f) or "" for f in OPP_TEXT_FIELDS}
        vals["origin"] = vals["origin"] or "board"
        cols = ["job_id", "canonical_url", "employer_norm", "title_norm", "gross_monthly_usd", "duplicate_status", "status", "application_status",
                "outreach_status", "created_run_id", "qualified_run_id", "qualified_at", "created_at", "updated_at"] + OPP_TEXT_FIELDS
        row = [jid, canon, en, tn, p["gross_monthly_usd"], "UNIQUE", status, p["application_status"], p["outreach_status"], run_id,
               run_id if status == "QUALIFIED" else None, now if status == "QUALIFIED" else None, now, now] + [vals[f] for f in OPP_TEXT_FIELDS]
        conn.execute("INSERT INTO opportunities(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))), row)
        _store_keys(conn, keys, jid)
        _seen_sync(conn, jid)
    out = {"job_id": jid, "created": True, "merged_into": None, "duplicate_keys": [], "canonical_url": canon}
    out.update(extra)
    return out


def backfill_keys(conn):
    """Schema upgrade: add ATS identity, location-stripped title and ``apply:`` keys for rows written by an older version, recompute
    ``title_norm`` and drop stale ``et:`` keys that the current normalisation no longer derives for the row.

    Older versions stored every application URL as a ``url:`` key; such a key for a shared (not vacancy-specific) careers page
    that is not the row's own job URL is removed, since it would merge distinct vacancies (the ``apply:`` key replaces it).
    """
    rows = conn.execute("SELECT * FROM opportunities").fetchall()
    for r in rows:
        d = db.rd(r)
        tn = norm_title(d.get("title"))
        if tn and tn != d.get("title_norm"):
            conn.execute("UPDATE opportunities SET title_norm=? WHERE job_id=?", (tn, d["job_id"]))
        ac = canonical_url(d.get("application_url"))
        if ac and ac != canonical_url(d.get("job_url")) and not vacancy_specific_url(ac):
            conn.execute("DELETE FROM opp_keys WHERE key=? AND job_id=?", ("url:" + ac, d["job_id"]))
        keys = _opp_keys(d)
        # employer|title keys written under an older title normalisation (e.g. v2 stripped "(Full Stack)") no longer match any current
        # derivation for this row: drop them (only the et: namespace) so they cannot merge distinct vacancies.
        keep = {k for k in keys if k.startswith("et:")}
        for r in conn.execute("SELECT key FROM opp_keys WHERE job_id=? AND key LIKE 'et:%'", (d["job_id"],)).fetchall():
            if r["key"] not in keep:
                conn.execute("DELETE FROM opp_keys WHERE key=? AND job_id=?", (r["key"], d["job_id"]))
        _store_keys(conn, keys, d["job_id"])
    return len(rows)


def _opp_out(d):
    if d is None:
        return None
    for f in OPP_JSON_FIELDS:
        d[f] = db.jload(d.get(f), None) if d.get(f) else None
    d["nigeria_eligibility"] = d.get("home_eligibility")  # deprecated alias, emitted for one release
    return d


def opp_get(conn, job_id):
    row = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        return {"found": False, "job_id": job_id}
    outreach = db.rds(conn.execute("SELECT * FROM outreach WHERE job_id=? ORDER BY outreach_id", (job_id,)))
    for o in outreach:
        o["violations"] = db.jload(o.get("violations"), [])
    return {"found": True, "opportunity": _opp_out(db.rd(row)),
            "applications": db.rds(conn.execute("SELECT * FROM applications WHERE job_id=? ORDER BY id", (job_id,))),
            "outreach": outreach,
            "contacts": db.rds(conn.execute("SELECT * FROM contacts WHERE job_id=? ORDER BY created_at, contact_id", (job_id,))),
            "keys": [r["key"] for r in conn.execute("SELECT key FROM opp_keys WHERE job_id=? ORDER BY key", (job_id,))]}


JOB_CHECK_SKIP_STATUSES = ("SKIPPED", "APPLIED", "APPLYING", "UNCONFIRMED", "NEEDS_INPUT", "CLOSED", "FAILED", "BLOCKED_MANUAL_VERIFICATION")


def job_check(conn, p):
    """Read-only "have we already handled this card?" lookup (writes nothing). ``action`` is ``skip`` when a matching opportunity
    is in a terminal/in-flight status or has an application record, or (no opportunity) a non-transient skip row has the URL."""
    urls = p.get("urls")
    if urls is None:
        urls = p.get("url")
    if isinstance(urls, str):
        urls = [urls]
    if not isinstance(urls, (list, tuple)) or any(not isinstance(u, str) for u in urls):
        raise UsageError("urls must be a string or a list of strings")
    urls = [u.strip() for u in urls if u.strip()]
    for f in ("employer", "title", "ats_req_id"):
        if p.get(f) is not None and not isinstance(p.get(f), (str, int)):
            raise UsageError("%s must be a string" % f)
    extra = {"employer": p.get("employer"), "title": p.get("title"), "ats_req_id": p.get("ats_req_id")}
    if not urls and not (_s(extra["employer"]) and _s(extra["title"])):
        raise UsageError("job check needs urls or employer+title")
    found, order = {}, []
    for probe in ([dict(extra, job_url=u, application_url=u) for u in urls] or [dict(extra)]):
        for jid, mk in _match_opp(conn, probe, _opp_keys(probe), merge=False):
            if jid not in found:
                found[jid] = []
                order.append(jid)
            found[jid] += [k for k in mk if k not in found[jid]]
    best = None
    for jid in order:
        row = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        if not row:
            continue
        if best is None or (best["status"] in ("NEW", "QUALIFIED") and row["status"] not in ("NEW", "QUALIFIED")):
            best = row
    out = {"known": False, "job_id": None, "status": None, "application_status": None, "outreach_status": None, "employer": None,
           "title": None, "matched_on": [], "last_skip": None, "action": "proceed", "reason": "not seen before"}
    if best is not None:
        jid = best["job_id"]
        out.update(known=True, job_id=jid, status=best["status"], application_status=best["application_status"],
                   outreach_status=best["outreach_status"], employer=best["employer"], title=best["title"], matched_on=found[jid])
        sk = conn.execute("SELECT * FROM skipped_items WHERE job_id=? ORDER BY id DESC LIMIT 1", (jid,)).fetchone()
        # only a submitted/in-flight application row means "handled"; FAILED/SKIPPED rows are retryable history
        has_app = conn.execute("SELECT 1 FROM applications WHERE job_id=? AND result IN ('SUBMITTED','UNCONFIRMED') LIMIT 1", (jid,)).fetchone()
        if best["status"] in JOB_CHECK_SKIP_STATUSES or has_app:
            out["action"] = "skip"
            out["reason"] = "already handled: status %s%s" % (best["status"], ", has an application record" if has_app else "")
        elif conn.execute("SELECT 1 FROM applications WHERE job_id=? LIMIT 1", (jid,)).fetchone():
            out["reason"] = "known %s job with only failed/skipped application attempts: retry with job_id" % best["status"]
        else:
            out["reason"] = "known %s job: continue with job_id" % best["status"]
    else:
        wanted = {canonical_url(u) for u in urls if not listing_url(u)} - {""}  # a listing page names no vacancy
        sk = None
        for r in conn.execute("SELECT * FROM skipped_items WHERE url IS NOT NULL AND url<>'' ORDER BY id DESC"):
            if canonical_url(r["url"]) in wanted:
                if sk is None or (sk["transient"] and not r["transient"]):
                    sk = r
                if not r["transient"]:
                    break
        if sk is not None:
            out["known"] = True
            out["matched_on"] = ["skip:" + canonical_url(sk["url"])]
            if not sk["transient"]:
                out["action"] = "skip"
                out["reason"] = "already skipped (%s)" % sk["code"]
            else:
                out["reason"] = "only a transient skip (%s) recorded: retry" % sk["code"]
    if sk is not None:
        out["last_skip"] = {"code": sk["code"], "reason": sk["reason"], "phase": sk["phase"], "run_id": sk["run_id"],
                            "created_at": sk["created_at"], "transient": bool(sk["transient"])}
    return out


def _seen_outcome(status):
    if status in ("APPLIED", "APPLYING", "UNCONFIRMED"):
        return "applied"
    if status in ("SKIPPED", "CLOSED", "FAILED", "BLOCKED_MANUAL_VERIFICATION"):
        return "skipped"
    return "qualified" if status in ("QUALIFIED", "NEEDS_INPUT") else "seen"


def _seen_sync(conn, jid):
    """Keep the cross-run seen-URL cache in step with an opportunity: update the outcome of any cached URL of this job."""
    opp = conn.execute("SELECT status, canonical_url, job_url, application_url FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    if not opp:
        return
    out, now = _seen_outcome(opp["status"]), db.now_iso()
    for u in {opp["canonical_url"] or "", canonical_url(opp["job_url"]), canonical_url(opp["application_url"])} - {""}:
        conn.execute("UPDATE seen_urls SET outcome=?, last_seen=? WHERE canonical_url=?", (out, now, u))


def job_check_batch(conn, p):
    """`job check` for many card URLs in one call. Per URL: ``action`` proceed|skip plus ``reason``. A URL with no opportunity or
    skip row is cached in seen_urls (outcome 'seen'). A merely-seen card is NOT skipped later: a dispatch stops after a few listings, so
    unopened cards on the same page must stay eligible. Only cached applied/skipped outcomes skip. Listing/search pages are never cached."""
    urls = p.get("urls")
    if not isinstance(urls, (list, tuple)) or any(not isinstance(u, str) for u in urls):
        raise UsageError("urls must be a list of strings")
    run_id, source_id = _s(p.get("run_id")), _s(p.get("source_id"))
    if not run_id:
        raise UsageError("run_id is required")
    now = db.now_iso()
    stale = db.iso(db.utcnow() - datetime.timedelta(days=SEEN_URL_DAYS))
    results, seen_urls = [], set()
    with db.tx(conn):
        for u in [x.strip() for x in urls if x.strip()]:
            c = canonical_url(u)
            if not c or listing_url(u):
                results.append({"url": u, "action": "proceed", "reason": "listing/search page: not cached"})
                continue
            if c in seen_urls:
                results.append({"url": u, "action": "skip", "reason": "duplicate URL in this batch"})
                continue
            seen_urls.add(c)
            chk = job_check(conn, {"urls": [u]})
            item = {"url": u, "action": chk["action"], "reason": chk["reason"], "known": chk["known"], "job_id": chk["job_id"], "status": chk["status"]}
            if chk["known"]:
                outcome = _seen_outcome(chk["status"]) if chk["status"] else ("skipped" if chk["action"] == "skip" else "seen")
            else:
                row = conn.execute("SELECT * FROM seen_urls WHERE canonical_url=?", (c,)).fetchone()
                if row and row["last_seen"] > stale and row["outcome"] in ("applied", "skipped"):
                    item.update(action="skip", reason="seen in earlier run (%s)" % row["outcome"])
                    results.append(item)
                    continue  # a skip never refreshes the cache entry, so it still expires
                outcome = "seen"
            conn.execute("INSERT INTO seen_urls(canonical_url,source_id,first_seen,last_seen,outcome,run_id) VALUES(?,?,?,?,?,?) "
                         "ON CONFLICT(canonical_url) DO UPDATE SET last_seen=excluded.last_seen, outcome=excluded.outcome, run_id=excluded.run_id, "
                         "source_id=COALESCE(excluded.source_id, source_id)", (c, source_id or None, now, now, outcome, run_id))
            results.append(item)
    return {"count": len(results), "proceed": sum(1 for r in results if r["action"] == "proceed"),
            "skip": sum(1 for r in results if r["action"] == "skip"), "results": results}


def _check_enum(name, v, allowed):
    if v not in allowed:
        raise UsageError("invalid %s %r (allowed: %s)" % (name, v, ", ".join(repr(x) for x in allowed)))


def opp_list(conn, status=None, application_status=None, outreach_status=None, limit=100, origin=None):
    q, a = "SELECT * FROM opportunities WHERE 1=1", []
    if status is not None:
        status = norm_opp_status(status)
        _check_enum("status", status, OPP_STATUS)
    if application_status is not None:
        _check_enum("application_status", application_status, APP_STATUS)
    if outreach_status is not None:
        _check_enum("outreach_status", outreach_status, OUT_STATUS)
    if origin is not None:
        _check_enum("origin", origin, ORIGINS)
    for col, v in (("status", status), ("application_status", application_status), ("outreach_status", outreach_status), ("origin", origin)):
        if v is not None:
            q += " AND %s=?" % col
            a.append(v)
    q += " ORDER BY created_at, job_id LIMIT ?"
    a.append(int(limit))
    rows = [_opp_out(r) for r in db.rds(conn.execute(q, a))]
    return {"count": len(rows), "opportunities": rows}


def opp_set(conn, job_id, fields, run_id=None, force=False):
    sets, args = [], []
    clean = {}
    fields = {("home_eligibility" if k == "nigeria_eligibility" else k): v for k, v in fields.items()}  # deprecated alias
    for k, v in fields.items():
        if k not in OPP_SETTABLE:
            raise UsageError("field %r cannot be set" % k)
        if k == "status":
            v = norm_opp_status(v)
            _check_enum("status", v, OPP_STATUS)
        elif k == "application_status":
            _check_enum("application_status", v, APP_STATUS)
        elif k == "outreach_status":
            _check_enum("outreach_status", v, OUT_STATUS)
        elif k == "origin":
            v = _s(v).lower()
            _check_enum("origin", v, ORIGINS)
        elif k in OPP_JSON_FIELDS:
            v = _json_text(k, v)
        elif k == "gross_monthly_usd":
            v = _finite_or_none(k, v)
        elif k == "description":
            v = _s(v)[:DESCRIPTION_MAX]
        elif v is not None and not isinstance(v, str):
            v = str(v)
        clean[k] = v
        sets.append("%s=?" % k)
        args.append(v)
    if not sets:
        raise UsageError("nothing to set")
    now = db.now_iso()
    if clean.get("status") in ("QUALIFIED", "NEW", "NEEDS_INPUT", "APPLYING") and not force and conn.execute(
            "SELECT 1 FROM applications a WHERE a.job_id=? AND " + ACTIVE_UNCONFIRMED, (job_id,)).fetchone():
        raise UsageError("job %s has an UNCONFIRMED application (the form may have been submitted): resolve it with app record SUBMITTED (with "
                         "evidence) or FAILED (with verified_not_submitted), or pass --force to override" % job_id)
    if clean.get("status") == "QUALIFIED":
        sets += ["qualified_at=?", "qualified_run_id=?"]
        args += [now, run_id or ""]
    sets.append("updated_at=?")
    args.append(now)
    with db.tx(conn):
        cur = conn.execute("UPDATE opportunities SET %s WHERE job_id=?" % ", ".join(sets), args + [job_id])
        _seen_sync(conn, job_id)
    return {"updated": cur.rowcount > 0, "job_id": job_id, "fields": sorted(clean)}


def opp_outreach_candidates(conn, limit=50, job_ids=None):
    """``job_ids`` (optional): evaluate only these jobs (same criteria), instead of the whole table."""
    only, args = "", []
    if job_ids is not None:
        job_ids = [j for j in job_ids if j]
        if not job_ids:
            return {"count": 0, "candidates": []}
        only, args = " AND job_id IN (%s)" % ",".join("?" * len(job_ids)), list(job_ids)
    rows = conn.execute(
        """SELECT * FROM opportunities
           WHERE (status IN ('QUALIFIED','APPLIED') OR (status='NEW' AND origin='signal'))
             AND COALESCE(outreach_status,'') IN ('','PENDING')%s
           ORDER BY CASE WHEN COALESCE(origin,'board')='signal' THEN 1 ELSE 0 END, created_at, job_id""" % only, args).fetchall()
    out = []
    for r in rows:
        d = _opp_out(db.rd(r))
        if _dnc_hits(conn, employer=d["employer"], domain=None, email=None, extra_domains=[x for x in [_host(d.get("original_employer_url"))] if x]):
            continue
        out.append(d)
        if len(out) >= int(limit):
            break
    return {"count": len(out), "candidates": out}


def _host(url):
    from .canon import host_of
    h = host_of(url) if url else ""
    return h[4:] if h.startswith("www.") else h


# ------------------------------------------------------------------ DNC
def dnc_add(conn, p):
    require_text(p, "email", "domain", "employer", "reason")
    n = 0
    now = db.now_iso()
    added = []
    with db.tx(conn):
        for kind, val in (("email", norm_email(p.get("email"))), ("domain", _s(p.get("domain")).lower().lstrip("@")),
                          ("employer", norm_employer(p.get("employer")))):
            if val:
                conn.execute("INSERT INTO dnc(kind,value,reason,added_at) VALUES(?,?,?,?) ON CONFLICT(kind,value) DO UPDATE SET reason=excluded.reason",
                             (kind, val, p.get("reason"), now))
                added.append({"kind": kind, "value": val})
                n += 1
    if not n:
        raise UsageError("dnc add needs email, domain or employer")
    return {"added": added}


def _dnc_hits(conn, employer=None, domain=None, email=None, extra_domains=None):
    hits = []
    e = norm_email(email)
    doms = [d for d in [(domain or "").lower().lstrip("@"), email_domain(e)] + list(extra_domains or []) if d]
    if e and conn.execute("SELECT 1 FROM dnc WHERE kind='email' AND value=?", (e,)).fetchone():
        hits.append({"type": "dnc_email", "value": e})
    for d in doms:
        parts = d.split(".")
        for i in range(len(parts) - 1):
            cand = ".".join(parts[i:])
            if conn.execute("SELECT 1 FROM dnc WHERE kind='domain' AND value=?", (cand,)).fetchone():
                hits.append({"type": "dnc_domain", "value": cand})
                break
    en = norm_employer(employer)
    if en and conn.execute("SELECT 1 FROM dnc WHERE kind='employer' AND value=?", (en,)).fetchone():
        hits.append({"type": "dnc_employer", "value": en})
    return hits


def dnc_check(conn, p):
    require_text(p, "email", "domain", "employer")
    hits = _dnc_hits(conn, employer=p.get("employer"), domain=p.get("domain"), email=p.get("email"))
    return {"dnc": bool(hits), "code": "SKIPPED_DO_NOT_CONTACT" if hits else None, "matches": hits}


def excluded_employer(conn, employer, *urls):
    """The user put this employer on the do-not-contact list: no application and no email, ever. Returns the reason or None.
    A card may lack the employer or spell it differently, so the links count too: the site itself, or the employer's name in an
    applicant-tracking address (jobs.ashbyhq.com/<employer>/..)."""
    from . import ats
    squash = lambda x: re.sub(r"[^a-z0-9]", "", str(x or "").lower())  # noqa: E731
    names, hosts = {squash(norm_employer(employer))}, []
    for u in urls:
        h, loc = _host(u), ats.locate(u)
        if loc:
            names.add(squash(loc[1]))
        elif h:
            hosts.append(h)
            labels = h.split(".")
            names.add(squash(labels[-2] if len(labels) > 1 else h))
    names.discard("")
    for r in conn.execute("SELECT value FROM dnc WHERE kind='employer'"):
        if squash(r["value"]) in names:
            return "%s is on your do-not-contact list" % r["value"]
    for h in hosts:
        if _dnc_hits(conn, domain=h):
            return "%s is on your do-not-contact list" % h
    return None


def excluded_opp(conn, opp, *urls):
    return excluded_employer(conn, opp["employer"], opp["job_url"], opp["application_url"], opp["original_employer_url"], *urls)


def applying_elsewhere(conn, jid, opp, urls=()):
    """Another job record of the same vacancy whose application is open right now (its id), else None."""
    for u in list(urls) + [opp["application_url"]]:
        probe = {"job_url": opp["job_url"], "application_url": u, "original_employer_url": opp["original_employer_url"], "employer": opp["employer"],
                 "title": opp["title"], "ats_req_id": opp["ats_req_id"], "country": opp["country"], "location": opp["location"]}
        for other, _keys in _match_opp(conn, probe, _opp_keys(probe), merge=False):
            if other != jid and conn.execute("SELECT 1 FROM opportunities WHERE job_id=? AND status='APPLYING'", (other,)).fetchone():
                return other
        # two records may share an application address that is the key of only one of them
        canon = canonical_url(u) if u else ""
        for r in conn.execute("SELECT job_id, application_url FROM opportunities WHERE status='APPLYING' AND job_id<>?", (jid,)).fetchall() if canon else ():
            if canonical_url(r["application_url"]) == canon:
                return r["job_id"]
    return None


# ------------------------------------------------------------------ dedupe
KEY_REASON = {"url": "same_url", "apply": "same_application_url", "ats": "same_ats_identity", "req": "same_ats_req", "et": "same_employer_title"}


# An UNCONFIRMED application is "active" until a later SUBMITTED or FAILED row for the same job resolves it.
ACTIVE_UNCONFIRMED = ("a.result='UNCONFIRMED' AND NOT EXISTS (SELECT 1 FROM applications b WHERE b.job_id=a.job_id AND b.id>a.id "
                      "AND b.result IN ('SUBMITTED','FAILED'))")


def _live_application(conn, jid, opp=None):
    """A SUBMITTED or active UNCONFIRMED application for this job, or (when opp is given) for the same vacancy under another job id.
    Any such application means the job must never be put back in the apply queue."""
    row = conn.execute("SELECT a.id, a.result FROM applications a WHERE a.job_id=? AND (a.result='SUBMITTED' OR (%s)) ORDER BY a.id DESC"
                       % ACTIVE_UNCONFIRMED, (jid,)).fetchone()
    if row:
        return {"job_id": jid, "application_id": row["id"], "result": row["result"]}
    if opp is not None:
        d = dedupe_application(conn, {"job_id": jid, "job_url": opp["job_url"], "application_url": opp["application_url"],
                                      "original_employer_url": opp["original_employer_url"], "employer": opp["employer"], "title": opp["title"],
                                      "ats_req_id": opp["ats_req_id"], "country": opp["country"], "location": opp["location"]})
        m = (d.get("matches") or [None])[0] if isinstance(d, dict) else None
        if m:
            return {"job_id": m.get("job_id"), "application_id": m.get("application_id"), "result": m.get("result") or "SUBMITTED"}
    return None


def dedupe_application(conn, p, resolving_job=None):
    """Existing SUBMITTED or active UNCONFIRMED applications of the same vacancy. ``resolving_job``: that job's own UNCONFIRMED row is ignored
    (the call is the resolution of it)."""
    matches = []
    seen = set()
    probe = {"job_url": p.get("canonical_url") or p.get("job_url"), "application_url": p.get("application_url"),
             "original_employer_url": p.get("original_employer_url"), "employer": p.get("employer"), "title": p.get("title"),
             "ats_req_id": p.get("ats_req_id"), "country": p.get("country"), "location": p.get("location")}
    cands = []
    if p.get("job_id"):
        cands.append((p["job_id"], "same_job_id"))
    for jid, ks in _match_opp(conn, probe, _opp_keys(probe), merge=False):
        for k in ks:
            cands.append((jid, KEY_REASON[k.split(":", 1)[0]]))
    for jid, why in cands:
        for a in conn.execute("SELECT a.id, a.result, a.submitted_at, a.created_at FROM applications a WHERE a.job_id=? AND (a.result='SUBMITTED' OR (%s))"
                              % ACTIVE_UNCONFIRMED, (jid,)).fetchall():
            if a["result"] == "UNCONFIRMED" and jid == resolving_job:
                continue
            if (jid, a["id"]) not in seen:
                seen.add((jid, a["id"]))
                m = {"job_id": jid, "application_id": a["id"], "submitted_at": a["submitted_at"] or a["created_at"], "reason": why}
                if a["result"] == "UNCONFIRMED":
                    m["result"] = "UNCONFIRMED"
                matches.append(m)
    return {"duplicate": bool(matches), "code": "SKIPPED_DUPLICATE_APPLICATION" if matches else None, "matches": matches}


def _sent_day_count(conn, day):
    a = conn.execute("SELECT count(*) FROM outreach WHERE status='SENT' AND sent_day=?", (day,)).fetchone()[0]
    b = conn.execute("SELECT count(*) FROM followups WHERE status='SENT' AND sent_day=?", (day,)).fetchone()[0]
    return a + b


def dedupe_outreach(conn, p, now=None, override_reason=None, log_override=True):
    email = norm_email(p.get("email"))
    li = canonical_linkedin(p.get("linkedin_url"))
    matches = []
    dnc = _dnc_hits(conn, employer=p.get("employer"), email=email, domain=p.get("domain"))
    for h in dnc:
        matches.append(dict(h, reason="do_not_contact"))
    if email:
        for r in conn.execute("SELECT outreach_id, job_id, sent_at FROM outreach WHERE status IN ('SENT','DRAFTED') AND email=?", (email,)):
            matches.append({"type": "email_already_emailed", "outreach_id": r["outreach_id"], "job_id": r["job_id"], "sent_at": r["sent_at"]})
    if li:
        for r in conn.execute("SELECT outreach_id, job_id, sent_at FROM outreach WHERE status IN ('SENT','DRAFTED') AND linkedin_url=?", (li,)):
            matches.append({"type": "linkedin_already_contacted", "outreach_id": r["outreach_id"], "job_id": r["job_id"], "sent_at": r["sent_at"]})
    if p.get("job_id"):
        for r in conn.execute("SELECT outreach_id, sent_at FROM outreach WHERE status IN ('SENT','DRAFTED') AND job_id=?", (p["job_id"],)):
            matches.append({"type": "job_already_has_outreach", "outreach_id": r["outreach_id"], "sent_at": r["sent_at"]})
    en = norm_employer(p.get("employer"))
    reason = _s(override_reason) or _s(p.get("override_reason"))
    overridden = []
    if en:
        nowdt = _dt(now, "now")
        cutoff = db.iso(nowdt - datetime.timedelta(days=EMPLOYER_WINDOW_DAYS))
        for r in conn.execute("SELECT outreach_id, job_id, COALESCE(sent_at, created_at) sent_at FROM outreach WHERE status IN ('SENT','DRAFTED') AND employer_norm=? AND COALESCE(sent_at, created_at)>=? AND COALESCE(sent_at, created_at)<=?",
                              (en, cutoff, db.iso(nowdt + datetime.timedelta(days=EMPLOYER_WINDOW_DAYS)))):
            m = {"type": "employer_contacted_within_30_days", "outreach_id": r["outreach_id"], "job_id": r["job_id"], "sent_at": r["sent_at"]}
            (overridden if reason else matches).append(m)
    if overridden and log_override:
        with db.tx(conn):
            _event(conn, p.get("run_id"), "employer_window_override", "outreach:%s|%s|%s" % (p.get("job_id") or "", email, en), reason)
    code = None
    if dnc:
        code = "SKIPPED_DO_NOT_CONTACT"
    elif matches:
        code = "SKIPPED_DUPLICATE_OUTREACH"
    out = {"duplicate": bool(matches), "dnc": bool(dnc), "code": code, "matches": matches}
    if overridden:
        out.update({"override_reason": reason, "overridden": overridden})
    return out


# ------------------------------------------------------------------ applications
def _answers_json(p):
    ans = p.get("answers")
    if ans is None:
        return "[]"
    if not isinstance(ans, list) or not all(isinstance(x, dict) for x in ans):
        raise UsageError("answers must be a list of {label, value, source} objects")
    return db.jdump(ans)


def app_record(conn, p):
    jid = _s(p.get("job_id"))
    result = _s(p.get("result")).upper()
    if not jid or result not in ("SUBMITTED", "FAILED", "SKIPPED", "UNCONFIRMED"):
        raise UsageError("app record needs job_id and result SUBMITTED|FAILED|SKIPPED|UNCONFIRMED")
    require_text(p, "reason", "verified_not_submitted")
    answers = _answers_json(p)
    if result == "UNCONFIRMED" and not _s(p.get("reason")):
        raise UsageError("app record UNCONFIRMED requires a reason (what happened at the submit step)")
    run_id = p.get("run_id")
    now = db.now_iso()
    with db.tx(conn):
        opp = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        if not opp:
            return {"recorded": False, "code": "UNKNOWN_JOB", "reason": "job_id %s not in opportunities" % jid}
        unconf = conn.execute("SELECT a.id FROM applications a WHERE a.job_id=? AND " + ACTIVE_UNCONFIRMED + " ORDER BY a.id", (jid,)).fetchone()
        if result == "UNCONFIRMED":
            if conn.execute("SELECT 1 FROM applications WHERE job_id=? AND result='SUBMITTED'", (jid,)).fetchone():
                return {"recorded": False, "code": "ALREADY_SUBMITTED", "reason": "job %s already has a SUBMITTED application" % jid}
            if unconf:
                return {"recorded": True, "application_id": unconf["id"], "job_id": jid, "result": result, "already_unconfirmed": True}
        elif result == "FAILED" and unconf and not _s(p.get("verified_not_submitted")):
            raise UsageError("job %s is UNCONFIRMED: FAILED requires verified_not_submitted (what you checked to confirm nothing was submitted)" % jid)
        elif result == "SKIPPED" and unconf:
            return {"recorded": False, "code": "UNCONFIRMED_ACTIVE", "reason": "job %s has an UNCONFIRMED application: resolve it with SUBMITTED or FAILED first" % jid}
        if result == "SUBMITTED":
            if not _s(p.get("confirmation_evidence")):
                return {"recorded": False, "code": "EVIDENCE_REQUIRED", "reason": "SUBMITTED requires non-empty confirmation_evidence"}
            d = dedupe_application(conn, {"job_id": jid, "job_url": opp["job_url"], "application_url": _s(p.get("application_url")) or opp["application_url"],
                                          "original_employer_url": opp["original_employer_url"], "employer": opp["employer"], "title": opp["title"],
                                          "ats_req_id": opp["ats_req_id"], "country": opp["country"], "location": opp["location"]}, resolving_job=jid)
            if d["duplicate"]:
                _event(conn, run_id, "duplicate_prevented", "application:" + jid, "SUBMITTED rejected: " + ",".join(sorted({m["reason"] for m in d["matches"]})))
                first = d["matches"][0]
                return {"recorded": False, "code": "SKIPPED_DUPLICATE_APPLICATION", "existing_application_id": first["application_id"],
                        "existing_job_id": first["job_id"], "matches": d["matches"],
                        "reason": "vacancy already has a %s application (job %s)" % (first.get("result") or "SUBMITTED", first["job_id"])}
        reason = p.get("reason")
        if result == "FAILED" and unconf:
            reason = "; ".join(x for x in (_s(reason), "verified_not_submitted: " + _s(p.get("verified_not_submitted"))) if x)
        cur = conn.execute(
            """INSERT INTO applications(job_id,application_url,cv_filename,result,code,confirmation_evidence,ats_reference,reason,run_id,submitted_at,created_at,answers_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (jid, p.get("application_url") or opp["application_url"], p.get("cv_filename"), result, p.get("code"), p.get("confirmation_evidence"),
             p.get("ats_reference"), reason, run_id or "", now if result == "SUBMITTED" else None, now, answers))
        if result == "SUBMITTED":
            conn.execute("UPDATE opportunities SET status='APPLIED', application_status='SUBMITTED', cv_selected=COALESCE(NULLIF(?,''),cv_selected), updated_at=? WHERE job_id=?",
                         (_s(p.get("cv_filename")), now, jid))
        elif result == "UNCONFIRMED":
            conn.execute("UPDATE opportunities SET status='UNCONFIRMED', application_status='UNCONFIRMED', updated_at=? WHERE job_id=? AND status<>'APPLIED'", (now, jid))
        elif result == "FAILED":
            conn.execute("UPDATE opportunities SET application_status=CASE WHEN application_status='SUBMITTED' THEN application_status ELSE 'FAILED' END, "
                         "status=CASE WHEN status IN ('APPLYING','UNCONFIRMED') THEN 'QUALIFIED' ELSE status END, updated_at=? WHERE job_id=?", (now, jid))
        else:
            conn.execute("UPDATE opportunities SET application_status=CASE WHEN application_status='SUBMITTED' THEN application_status ELSE 'SKIPPED' END, "
                         "status=CASE WHEN status='APPLIED' THEN status ELSE 'SKIPPED' END, updated_at=? WHERE job_id=?", (now, jid))
        persist_chain_keys(conn, jid, [p.get("application_url")])
        _seen_sync(conn, jid)
    return {"recorded": True, "application_id": cur.lastrowid, "job_id": jid, "result": result}


# ------------------------------------------------------------------ contacts
def _contact_key(email, linkedin):
    e = norm_email(email)
    return e if e else canonical_linkedin(linkedin)


def _norm_person(name):
    import re
    import unicodedata
    s = "".join(c for c in unicodedata.normalize("NFKD", str(name or "")) if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", s))


def _contact_merge_candidate(conn, flds):
    """Row of the same job and person (same LinkedIn, or same name when neither has LinkedIn) that can take this data without
    overwriting a different email. Returns None when job_id is missing or nothing matches."""
    jid = flds["job_id"]
    if not jid:
        return None
    for r in conn.execute("SELECT * FROM contacts WHERE job_id=? ORDER BY created_at, contact_id", (jid,)).fetchall():
        old_email = norm_email(r["email"])
        if old_email and old_email != flds["email"]:
            continue
        li, rli = flds["linkedin_url"], canonical_linkedin(r["linkedin_url"])
        if li or rli:
            same = bool(li) and li == rli
        else:
            same = bool(_norm_person(flds["name"])) and _norm_person(flds["name"]) == _norm_person(r["name"])
        if same:
            return r
    return None


def contact_upsert(conn, p):
    require_text(p, "email", "linkedin_url", "employer", "name", "position", "title", "verification_status", "source_post_url", "job_id",
                 "notes", "email_source", "run_id")
    linkedin_url = _s(p.get("linkedin_url"))
    rejected = []
    if linkedin_url and not rules.check_linkedin_url(linkedin_url, "profile"):
        rejected.append({"field": "linkedin_url", "url": linkedin_url, "reason": "not a linkedin.com/profile URL"})
        linkedin_url = ""
    key = _contact_key(p.get("email"), linkedin_url)
    if not key:
        raise UsageError("contact upsert needs email or linkedin_url")
    cid = "C-" + sha1_hex(key)[:10]
    now = db.now_iso()
    with db.tx(conn):
        row = conn.execute("SELECT * FROM contacts WHERE contact_key=?", (key,)).fetchone()
        flds = {"employer": _s(p.get("employer")), "name": _s(p.get("name")), "position": _s(p.get("position")) or _s(p.get("title")),
                "email": norm_email(p.get("email")), "linkedin_url": canonical_linkedin(linkedin_url),
                "verification_status": _s(p.get("verification_status")), "source_post_url": _s(p.get("source_post_url")),
                "job_id": _s(p.get("job_id")), "notes": _s(p.get("notes")), "email_source": _s(p.get("email_source"))}
        merged = False
        if not row:
            row = _contact_merge_candidate(conn, flds)
            merged = row is not None
        if row:
            sets = ["%s=?" % k for k, v in flds.items() if v]
            args = [v for v in flds.values() if v]
            if flds["employer"]:
                sets.append("employer_norm=?")
                args.append(norm_employer(flds["employer"]))
            sets += ["run_id=COALESCE(NULLIF(?,''),run_id)", "updated_at=?"]
            args += [_s(p.get("run_id")), now]
            conn.execute("UPDATE contacts SET %s WHERE contact_id=?" % ", ".join(sets), args + [row["contact_id"]])
            out = {"contact_id": row["contact_id"], "created": False}
            if merged:
                out["merged"] = True
            if rejected:
                out["rejected_linkedin_urls"] = rejected
            return out
        conn.execute(
            """INSERT INTO contacts(contact_id,contact_key,employer,employer_norm,name,position,email,linkedin_url,verification_status,source_post_url,
                 job_id,notes,run_id,created_at,updated_at,email_source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cid, key, flds["employer"], norm_employer(flds["employer"]), flds["name"], flds["position"], flds["email"], flds["linkedin_url"],
             flds["verification_status"], flds["source_post_url"], flds["job_id"], flds["notes"], _s(p.get("run_id")), now, now, flds["email_source"]))
    out = {"contact_id": cid, "created": True}
    if rejected:
        out["rejected_linkedin_urls"] = rejected
    return out


def contact_list(conn, job_id=None, employer=None, limit=500):
    q, a = "SELECT * FROM contacts WHERE 1=1", []
    if job_id:
        q += " AND job_id=?"
        a.append(job_id)
    if employer:
        q += " AND employer_norm=?"
        a.append(norm_employer(employer))
    q += " ORDER BY created_at, contact_id LIMIT ?"
    a.append(int(limit))
    rows = db.rds(conn.execute(q, a))
    for r in rows:
        r["dnc"] = bool(_dnc_hits(conn, employer=r.get("employer"), email=r.get("email")))
    return {"count": len(rows), "contacts": rows}


# ------------------------------------------------------------------ outreach
def _dt(value, field="timestamp"):
    try:
        return db.parse_dt(value)
    except ValueError:
        raise UsageError("%s is not an ISO-8601 timestamp: %r" % (field, value))


def email_quota(conn, now=None):
    day = db.local_day(_dt(now, "now"))
    n = _sent_day_count(conn, day)
    return {"sent_today": n, "limit": QUOTA_LIMIT, "remaining": max(0, QUOTA_LIMIT - n), "date_local": day, "date_lagos": day}


def _violations_for_send(conn, p, jid, employer, email, li, sent_at, sent_dt, override_reason, exclude_id=None):
    v = []
    if not email:
        v.append({"code": "MISSING_RECIPIENT", "detail": "SENT recorded without a recipient email"})
    d = dedupe_outreach(conn, {"job_id": jid, "employer": employer, "email": email, "linkedin_url": li, "run_id": p.get("run_id")},
                        now=sent_at, override_reason=override_reason)
    if exclude_id is not None:  # the row being upgraded in place is this very send, not a duplicate of it
        d["matches"] = [m for m in d["matches"] if m.get("outreach_id") != exclude_id]
    if d["dnc"]:
        v.append({"code": "DNC_CONTACTED", "matches": [m for m in d["matches"] if m.get("reason") == "do_not_contact"]})
    dups = [m for m in d["matches"] if m.get("reason") != "do_not_contact"]
    if dups:
        v.append({"code": "DUPLICATE_OUTREACH", "matches": dups})
    day = db.local_day(sent_dt)
    n = _sent_day_count(conn, day)
    if n >= QUOTA_LIMIT:
        v.append({"code": "QUOTA_EXCEEDED", "date_local": day, "date_lagos": day, "sent_before": n, "limit": QUOTA_LIMIT})
    return v


def outreach_record(conn, p, profile=None):
    status = _s(p.get("status") or "SENT").upper()
    if status not in ("SENT", "FAILED", "SKIPPED", "DRAFTED"):
        raise UsageError("outreach status must be SENT|DRAFTED|FAILED|SKIPPED")
    run_id = p.get("run_id")
    now = db.now_iso()
    jid = _s(p.get("job_id"))
    override_reason = _s(p.get("override_reason"))
    with db.tx(conn):
        contact = None
        if p.get("contact_id"):
            contact = db.rd(conn.execute("SELECT * FROM contacts WHERE contact_id=?", (p["contact_id"],)).fetchone())
        email = norm_email(p.get("email") or (contact or {}).get("email"))
        li = canonical_linkedin(p.get("linkedin_url") or (contact or {}).get("linkedin_url"))
        employer = _s(p.get("employer") or (contact or {}).get("employer"))
        if not employer and jid:
            r = conn.execute("SELECT employer FROM opportunities WHERE job_id=?", (jid,)).fetchone()
            employer = r["employer"] if r else ""
        ref = _s(p.get("gmail_message_ref"))
        conf = _s(p.get("gmail_confirmation"))
        upgrade_id = None
        if ref:
            ex = conn.execute("SELECT outreach_id, status FROM outreach WHERE gmail_message_ref=?", (ref,)).fetchone()
            if ex:
                if ex["status"] == "SENT" or status != "SENT":
                    return {"recorded": True, "idempotent": True, "outreach_id": ex["outreach_id"], "status": ex["status"]}
                upgrade_id = ex["outreach_id"]  # FAILED/SKIPPED row re-recorded as SENT: upgrade in place
        if status == "SENT" and not (ref or conf):
            return {"recorded": False, "code": "EVIDENCE_REQUIRED", "reason": "SENT requires gmail_message_ref or gmail_confirmation"}
        upgraded_from_draft = False
        if status == "SENT" and upgrade_id is None and email:
            # the draft was sent (by the user from Gmail Drafts, or by the agent): the DRAFTED row becomes the SENT row
            who, who_args = ("job_id=?", [jid]) if jid else ("employer_norm=?", [norm_employer(employer)])
            ex = conn.execute("SELECT outreach_id FROM outreach WHERE status='DRAFTED' AND email=? AND %s ORDER BY outreach_id DESC LIMIT 1" % who,
                              [email] + who_args).fetchone()
            if ex:
                upgrade_id, upgraded_from_draft = ex["outreach_id"], True
        if status == "DRAFTED" and not conf:
            return {"recorded": False, "code": "EVIDENCE_REQUIRED", "reason": "DRAFTED requires gmail_confirmation (draft subject+timestamp or permalink)"}
        template_miss = None
        if profile is not None and status in ("SENT", "DRAFTED") and _s(p.get("body")):
            opp_row = conn.execute("SELECT employer, title FROM opportunities WHERE job_id=?", (jid,)).fetchone() if jid else None
            opp = {"employer": (opp_row["employer"] if opp_row else None) or employer,
                   "title": (opp_row["title"] if opp_row else None) or _s(p.get("title"))}
            cname = _s(p.get("contact_name")) or _s((contact or {}).get("name"))
            if not cname and jid and not contact:
                cr = conn.execute("SELECT name FROM contacts WHERE job_id=? AND name<>'' ORDER BY updated_at DESC LIMIT 1", (jid,)).fetchone()
                cname = _s(cr["name"]) if cr else ""
            exp = outreachmod.compose(profile, opp, cname)
            if not outreachmod.body_matches(exp["body"], p.get("body")):
                # the greeting is the only variable line: a body composed without contact_name is valid too
                fallback = outreachmod.compose(profile, opp, None)
                if not outreachmod.body_matches(fallback["body"], p.get("body")):
                    template_miss = exp
        if status == "DRAFTED" and not _s(p.get("body")):
            return {"recorded": False, "code": "BODY_REQUIRED", "reason": "DRAFTED requires the body produced by `outreach compose`"}
        if status == "DRAFTED" and template_miss:
            return {"recorded": False, "code": "TEMPLATE_MISMATCH", "reason": "body deviates from the fixed template; re-run `outreach compose` and use its output verbatim",
                    "expected_body": template_miss["body"], "expected_subject": template_miss["subject"]}
        sent_dt = _dt(p.get("sent_at"), "sent_at") if status == "SENT" else None
        sent_at = db.iso(sent_dt) if sent_dt else None
        if status == "SENT" and not ref and email and p.get("sent_at"):
            # confirmation-only retry: the same send (recipient + job/employer + sent_at) is never recorded twice
            who, who_args = ("job_id=?", [jid]) if jid else ("employer_norm=?", [norm_employer(employer)])
            ex = conn.execute("SELECT outreach_id, status FROM outreach WHERE status='SENT' AND email=? AND sent_at=? AND %s" % who,
                              [email, sent_at] + who_args).fetchone()
            if ex:
                return {"recorded": True, "idempotent": True, "outreach_id": ex["outreach_id"], "status": ex["status"]}
        violations = []
        if status == "SENT":
            violations = _violations_for_send(conn, p, jid, employer, email, li, sent_at, sent_dt, override_reason, exclude_id=upgrade_id)
            if template_miss:
                violations.append({"code": "TEMPLATE_DEVIATION", "detail": "body differs from the fixed outreach template",
                                   "expected_body": template_miss["body"]})
        if status in ("SENT", "DRAFTED"):
            if not contact and (email or li):
                cu = contact_upsert(conn, {"email": email, "linkedin_url": li, "employer": employer, "job_id": jid,
                                           "verification_status": p.get("verification_status"), "source_post_url": p.get("source_post_url"),
                                           "run_id": run_id})
                contact = {"contact_id": cu["contact_id"]}
        vals = (jid or None, (contact or {}).get("contact_id") or p.get("contact_id"), employer, norm_employer(employer), email or None, li or None,
                p.get("subject"), p.get("body"), p.get("cv_filename"), ref or None, conf or None, sent_at, db.local_day(sent_dt) if sent_dt else None,
                status, p.get("code"), p.get("reason"), p.get("source_post_url"), p.get("verification_status"), run_id or "", db.jdump(violations),
                override_reason or None)
        cols = ("job_id,contact_id,employer,employer_norm,email,linkedin_url,subject,body,cv_filename,gmail_message_ref,gmail_confirmation,"
                "sent_at,sent_day,status,code,reason,source_post_url,verification_status,run_id,violations,override_reason")
        if upgrade_id is not None:
            conn.execute("UPDATE outreach SET %s WHERE outreach_id=?" % ", ".join("%s=?" % c for c in cols.split(",")), vals + (upgrade_id,))
            oid = upgrade_id
        else:
            cur = conn.execute("INSERT INTO outreach(%s, created_at) VALUES(%s)" % (cols, ",".join("?" * (len(vals) + 1))), vals + (now,))
            oid = cur.lastrowid
        out = {"recorded": True, "outreach_id": oid, "status": status, "job_id": jid or None}
        if upgrade_id is not None:
            out["upgraded_from_draft" if upgraded_from_draft else "upgraded_from_failed"] = True
        if status == "SENT":
            if any(v["code"] == "DUPLICATE_OUTREACH" for v in violations):
                out["followup_due_at"] = None  # a duplicate send never gets its own follow-up (the original's follow-up covers it)
            else:
                due = db.iso(sent_dt + datetime.timedelta(days=FOLLOWUP_DAYS))
                conn.execute("INSERT OR IGNORE INTO followups(outreach_id,due_at,status,run_id,created_at) VALUES(?,?,'SCHEDULED',?,?)",
                             (oid, due, run_id or "", now))
                out["followup_due_at"] = due
            q = email_quota(conn, sent_at)
            out.update({"sent_today": q["sent_today"], "remaining": q["remaining"]})
            out["violations"] = [v["code"] for v in violations]
            if violations:
                out["violation_details"] = violations
                _event(conn, run_id, "outreach_violation", "outreach:%s" % oid, ",".join(out["violations"]))
        if jid:
            conn.execute("UPDATE opportunities SET outreach_status=?, updated_at=? WHERE job_id=? AND outreach_status NOT IN ('REPLIED','SENT')",
                         (status, now, jid))
    return out


# ------------------------------------------------------------------ follow-ups
def _followup_blockers(conn, o, fu):
    """Return (code, reason) if a follow-up must not be sent (used by `followup due` and as violations at record time)."""
    if o["reply_status"] and _s(o["reply_status"]).upper() not in AUTO_REPLIES:
        return "FOLLOWUP_BLOCKED_REPLY", "a reply was recorded"
    if fu["status"] == "SENT":
        return "FOLLOWUP_ALREADY_SENT", "only one follow-up per outreach"
    if fu["status"] in ("CANCELLED", "SKIPPED"):
        return "FOLLOWUP_CANCELLED", "follow-up is %s" % fu["status"].lower()
    if any(isinstance(v, dict) and v.get("code") == "DUPLICATE_OUTREACH" for v in db.jload(o.get("violations"), []) or []):
        return "FOLLOWUP_DUPLICATE_OUTREACH", "the original send was itself a duplicate outreach"
    if o.get("email"):
        same_job = ("o.job_id=?", [o["job_id"]]) if o.get("job_id") else ("o.job_id IS NULL AND o.employer_norm=?", [o.get("employer_norm") or ""])
        if conn.execute("SELECT 1 FROM followups f JOIN outreach o ON o.outreach_id=f.outreach_id WHERE f.status='SENT' AND f.outreach_id<>? "
                        "AND o.email=? AND %s LIMIT 1" % same_job[0], [o["outreach_id"], o["email"]] + same_job[1]).fetchone():
            return "FOLLOWUP_ALREADY_SENT", "a follow-up to this recipient for this job was already sent"
    hits = _dnc_hits(conn, employer=o["employer"], email=o["email"])
    if hits:
        return "SKIPPED_DO_NOT_CONTACT", "recipient/employer is on the do-not-contact list"
    return None, None


def followup_due(conn, now=None):
    nowdt = _dt(now, "now")
    rows = conn.execute(
        """SELECT f.followup_id, f.outreach_id, f.due_at, f.status f_status, o.job_id, o.employer, o.email, o.subject, o.sent_at, o.reply_status
           FROM followups f JOIN outreach o ON o.outreach_id=f.outreach_id
           WHERE f.status='SCHEDULED' AND f.due_at<=? AND o.status='SENT' ORDER BY f.due_at""", (db.iso(nowdt),)).fetchall()
    due = []
    for r in rows:
        o = db.rd(conn.execute("SELECT * FROM outreach WHERE outreach_id=?", (r["outreach_id"],)).fetchone())
        code, _ = _followup_blockers(conn, o, {"status": r["f_status"]})
        if not code:
            due.append({k: r[k] for k in ("followup_id", "outreach_id", "job_id", "employer", "email", "subject", "sent_at", "due_at")})
    q = email_quota(conn, db.iso(nowdt))
    return {"count": len(due), "due": due, "quota_remaining": q["remaining"]}


FUTURE_TOLERANCE = datetime.timedelta(hours=12)
FOLLOWUP_VIOLATION = {"FOLLOWUP_BLOCKED_REPLY": "FOLLOWUP_AFTER_REPLY", "FOLLOWUP_CANCELLED": "FOLLOWUP_CANCELLED_SENT",
                      "SKIPPED_DO_NOT_CONTACT": "DNC_CONTACTED", "FOLLOWUP_ALREADY_SENT": "DUPLICATE_FOLLOWUP",
                      "FOLLOWUP_DUPLICATE_OUTREACH": "DUPLICATE_FOLLOWUP"}


def followup_record(conn, p, now=None):
    oid = p.get("outreach_id")
    status = _s(p.get("status") or "SENT").upper()
    if oid is None or status not in ("SENT", "FAILED", "SKIPPED"):
        raise UsageError("followup record needs outreach_id and status SENT|FAILED|SKIPPED")
    if "allow_early" in p:
        raise UsageError("allow_early is no longer supported: a follow-up may only be sent >= 7 days after the original")
    run_id = p.get("run_id")
    with db.tx(conn):
        o = db.rd(conn.execute("SELECT * FROM outreach WHERE outreach_id=?", (oid,)).fetchone())
        fu = db.rd(conn.execute("SELECT * FROM followups WHERE outreach_id=?", (oid,)).fetchone())
        if not o or not fu:
            return {"recorded": False, "code": "UNKNOWN_OUTREACH", "reason": "no scheduled follow-up for outreach %s" % oid}
        if status != "SENT":
            if status == "SKIPPED":
                conn.execute("UPDATE followups SET status='SKIPPED', last_error=? WHERE followup_id=? AND status='SCHEDULED'", (p.get("reason"), fu["followup_id"]))
            else:
                conn.execute("UPDATE followups SET attempts=attempts+1, last_error=? WHERE followup_id=? AND status='SCHEDULED'", (p.get("reason"), fu["followup_id"]))
            return {"recorded": True, "status": status, "outreach_id": oid}
        ref = _s(p.get("gmail_message_ref")) or _s(p.get("gmail_confirmation"))
        if not ref:
            return {"recorded": False, "code": "EVIDENCE_REQUIRED", "reason": "SENT requires gmail_message_ref or gmail_confirmation"}
        if fu["status"] == "SENT" and fu["gmail_message_ref"] == ref:
            return {"recorded": True, "idempotent": True, "status": "SENT", "outreach_id": oid, "followup_id": fu["followup_id"]}
        if ref in (_s(o.get("gmail_message_ref")), _s(o.get("gmail_confirmation"))) or \
                conn.execute("SELECT 1 FROM outreach WHERE gmail_message_ref=? OR gmail_confirmation=?", (ref, ref)).fetchone() or \
                conn.execute("SELECT 1 FROM followups WHERE gmail_message_ref=? AND followup_id<>?", (ref, fu["followup_id"])).fetchone():
            return {"recorded": False, "code": "FOLLOWUP_REF_REUSED",
                    "reason": "the follow-up's Gmail reference must identify a new message, not the original outreach or another email"}
        sent_dt = _dt(p.get("sent_at"), "sent_at")
        if sent_dt > db.utcnow() + FUTURE_TOLERANCE:
            return {"recorded": False, "code": "INVALID_SENT_AT", "reason": "sent_at %s is in the future" % db.iso(sent_dt)}
        if not o.get("sent_at") or o.get("status") != "SENT":
            return {"recorded": False, "code": "UNKNOWN_OUTREACH", "reason": "original outreach %s was not SENT" % oid}
        earliest = db.parse_dt(o["sent_at"]) + datetime.timedelta(days=FOLLOWUP_DAYS)
        if sent_dt < earliest:
            return {"recorded": False, "code": "FOLLOWUP_NOT_DUE", "due_at": db.iso(earliest),
                    "reason": "a follow-up may only be sent >= 7 days after the original (%s)" % o["sent_at"]}
        day = db.local_day(sent_dt)
        violations = []
        if fu["status"] == "SENT":
            # a second follow-up really went out: keep the first row, log the extra send as a violation on it
            extra = db.jload(fu.get("violations"), []) + [{"code": "DUPLICATE_FOLLOWUP", "gmail_message_ref": ref, "sent_at": db.iso(sent_dt),
                                                            "subject": p.get("subject")}]
            conn.execute("UPDATE followups SET violations=? WHERE followup_id=?", (db.jdump(extra), fu["followup_id"]))
            _event(conn, run_id, "outreach_violation", "followup:%s:%s" % (fu["followup_id"], ref), "DUPLICATE_FOLLOWUP")
            return {"recorded": True, "status": "SENT", "outreach_id": oid, "followup_id": fu["followup_id"], "violations": ["DUPLICATE_FOLLOWUP"],
                    "reason": "only one follow-up per outreach; the extra send was logged as a violation"}
        code, reason = _followup_blockers(conn, o, fu)
        if code:
            violations.append({"code": FOLLOWUP_VIOLATION.get(code, code), "detail": reason})
        n = _sent_day_count(conn, day)
        if n >= QUOTA_LIMIT:
            violations.append({"code": "QUOTA_EXCEEDED", "date_local": day, "date_lagos": day, "sent_before": n, "limit": QUOTA_LIMIT})
        conn.execute("UPDATE followups SET status='SENT', subject=?, body=?, gmail_message_ref=?, sent_at=?, sent_day=?, run_id=?, violations=? WHERE followup_id=?",
                     (p.get("subject"), p.get("body"), ref, db.iso(sent_dt), day, run_id or "", db.jdump(violations), fu["followup_id"]))
        if violations:
            _event(conn, run_id, "outreach_violation", "followup:%s" % fu["followup_id"], ",".join(v["code"] for v in violations))
    out = {"recorded": True, "status": "SENT", "outreach_id": oid, "followup_id": fu["followup_id"], "violations": [v["code"] for v in violations]}
    if violations:
        out["violation_details"] = violations
    return out


NON_RESPONSES = ("BOUNCED", "AUTO_REPLY", "AUTOREPLY", "AUTO-REPLY", "OUT_OF_OFFICE")  # never count as a reply from a person
AUTO_REPLIES = ("AUTO_REPLY", "AUTOREPLY", "AUTO-REPLY", "OUT_OF_OFFICE")


def reply_update(conn, p):
    oid = p.get("outreach_id")
    rs = _s(p.get("reply_status"))
    if oid is None or not rs:
        raise UsageError("reply update needs outreach_id and reply_status")
    now = db.now_iso()
    replied = db.iso(_dt(p.get("replied_at"), "replied_at")) if p.get("replied_at") else now
    with db.tx(conn):
        o = conn.execute("SELECT job_id FROM outreach WHERE outreach_id=?", (oid,)).fetchone()
        if not o:
            return {"updated": False, "error": "unknown outreach_id"}
        conn.execute("UPDATE outreach SET reply_status=?, replied_at=?, reply_note=? WHERE outreach_id=?", (rs, replied, p.get("note"), oid))
        real = rs.upper() not in NON_RESPONSES
        cancel = rs.upper() not in AUTO_REPLIES  # an auto-reply/out-of-office is not an answer: the follow-up stays scheduled
        if cancel:
            conn.execute("UPDATE followups SET status='CANCELLED' WHERE outreach_id=? AND status='SCHEDULED'", (oid,))
        if o["job_id"] and real:
            conn.execute("UPDATE opportunities SET outreach_status='REPLIED', updated_at=? WHERE job_id=?", (now, o["job_id"]))
    return {"updated": True, "outreach_id": oid, "reply_status": rs, "followup_cancelled": cancel, "counts_as_response": real}


# ------------------------------------------------------------------ skips / locks / checkpoints
PHASES = ("discovery", "qualification", "application", "signal", "outreach", "followup")
PHASE_ALIASES = {"job_discovery": "discovery", "job_qualification": "qualification", "application_execution": "application",
                 "hiring_signal_discovery": "signal", "signals": "signal", "followups": "followup"}
PHASE_JOB = ("discovery", "qualification", "application")
PHASE_OUTREACH = ("signal", "outreach")
TRANSIENT_CODES = ("SKIPPED_EMAIL_QUOTA_REACHED", "SKIPPED_GMAIL_UNAVAILABLE", "SKIPPED_BROWSER_UNAVAILABLE", "SKIPPED_ATTACHMENT_FAILED",
                   "SKIPPED_CV_UNAVAILABLE", "SKIPPED_FORM_EXTRACTION_UNVERIFIED")
# Transient failures of the vacancy's own form (not of the browser, Gmail or the CV file). Retried on a later run, but a form
# that fails the same way in MAX_TRANSIENT_RUNS runs is not going to load: the skip becomes permanent and the job is listed
# under "Apply manually" instead of costing a dispatch in every future run.
RETRY_CAPPED_CODES = ("SKIPPED_FORM_EXTRACTION_UNVERIFIED", "SKIPPED_ATTACHMENT_FAILED")
MAX_TRANSIENT_RUNS = 2
MAX_LOCK_TTL = 7 * 24 * 3600
LOCK_PREFIXES = ("", "job:", "app:", "outreach:")  # per-job keys (job_lock_keys); lock claim accepts any non-empty key
WORK_LOCK_PREFIXES = ("source:", "country:")  # parallel discovery: `source next --claim` and `lock claim --key country:<ISO2>`


def norm_phase(v):
    ph = _s(v).lower()
    ph = PHASE_ALIASES.get(ph, ph)
    if ph not in PHASES:
        raise UsageError("skip record needs phase in %s (got %r)" % ("|".join(PHASES), v))
    return ph


def job_lock_keys(jid):
    return [pre + jid for pre in LOCK_PREFIXES] if jid else []


def lock_release_keys(conn, keys, owner=None):
    n = 0
    nowi = db.now_iso()
    for k in keys:
        if not k:
            continue
        if owner:
            n += conn.execute("DELETE FROM locks WHERE key=? AND (owner=? OR expires_at<=?)", (k, owner, nowi)).rowcount
        else:  # no owner: never release a live lock that may belong to another agent
            n += conn.execute("DELETE FROM locks WHERE key=? AND expires_at<=?", (k, nowi)).rowcount
    return n


def skip_record(conn, p):
    require_text(p, "code", "phase", "url", "employer", "title", "source_id", "country", "job_id", "run_id", "owner", "lock_key")
    if not isinstance(p.get("alternative_source_used"), (str, bool, type(None))):
        raise UsageError("alternative_source_used must be a string or boolean, got %s" % type(p["alternative_source_used"]).__name__)
    code = _s(p.get("code"))
    if code not in SKIP_CODES:
        raise UsageError("unknown skip code %r" % code)
    phase = norm_phase(p.get("phase"))
    transient = code in TRANSIENT_CODES
    run_id = _s(p.get("run_id"))
    url = _s(p.get("url"))
    now = db.now_iso()
    reason = p.get("reason")
    if isinstance(reason, (list, tuple)):
        reason = "; ".join(_s(x) for x in reason if _s(x))
    elif reason is not None and not isinstance(reason, str):
        reason = json.dumps(reason) if isinstance(reason, dict) else str(reason)
    with db.tx(conn):
        jid = _s(p.get("job_id"))
        if not jid:
            probe = {"job_url": url, "employer": p.get("employer"), "title": p.get("title")}
            m = _match_opp(conn, probe, _opp_keys(probe))
            if m:
                jid = m[0][0]
        exhausted = False
        if transient and jid and code in RETRY_CAPPED_CODES and phase in PHASE_JOB:
            earlier = conn.execute("SELECT count(DISTINCT run_id) FROM skipped_items WHERE job_id=? AND code=? AND transient=1 AND run_id<>? "
                                   "AND phase IN (%s)" % ",".join("?" * len(PHASE_JOB)),  # a Gmail attachment failure is not the form's
                                   (jid, code, run_id) + PHASE_JOB).fetchone()[0]
            if earlier >= MAX_TRANSIENT_RUNS - 1:
                transient, exhausted = False, True
                reason = "%s (failed the same way in %d runs: no further automatic retry, apply manually)" % (reason or code, earlier + 1)
        has_et = bool(_s(p.get("employer")) and _s(p.get("title")))
        # a board listing/category page with no employer+title names no vacancy: record the skip row only, never a stub opportunity
        if not jid and not transient and phase in PHASE_JOB and (has_et or (url and not listing_url(url))):
            jid = opp_upsert(conn, {"job_url": url, "employer": p.get("employer"), "title": p.get("title"), "country": p.get("country"),
                                    "source_id": p.get("source_id"), "status": "SKIPPED", "application_status": "SKIPPED", "run_id": run_id})["job_id"]
        key = sha1_hex("|".join([url, _s(p.get("employer")), _s(p.get("title")), phase, code, run_id, jid]))
        cur = conn.execute(
            """INSERT OR IGNORE INTO skipped_items(skip_key,url,employer,title,source_id,country,code,reason,alternative_source_used,job_id,phase,run_id,created_at,transient)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (key, url, p.get("employer"), p.get("title"), p.get("source_id"), p.get("country"), code, reason,
             _s(p.get("alternative_source_used")), jid or None, phase, run_id, now, 1 if transient else 0))  # a boolean is stored as "True"/"False", as before
        manual_verification = (not transient and phase in PHASE_JOB and code == MANUAL_VERIFICATION_CODE and bool(p.get("form_filled")))
        if jid:
            if transient:
                if phase in PHASE_OUTREACH:
                    conn.execute("UPDATE opportunities SET outreach_status='PENDING', updated_at=? WHERE job_id=? AND outreach_status IN ('','PENDING','FAILED')", (now, jid))
                elif phase in PHASE_JOB:
                    conn.execute("UPDATE opportunities SET status='QUALIFIED', updated_at=? WHERE job_id=? AND status='APPLYING'", (now, jid))
            elif phase in PHASE_OUTREACH:
                conn.execute("UPDATE opportunities SET outreach_status=CASE WHEN outreach_status IN ('SENT','REPLIED') THEN outreach_status ELSE 'SKIPPED' END, updated_at=? WHERE job_id=?", (now, jid))
            elif manual_verification:
                conn.execute("UPDATE opportunities SET status=CASE WHEN status IN ('APPLIED','UNCONFIRMED') THEN status ELSE 'BLOCKED_MANUAL_VERIFICATION' END, "
                             "application_status=CASE WHEN application_status IN ('SUBMITTED','UNCONFIRMED') THEN application_status ELSE 'BLOCKED_MANUAL_VERIFICATION' END, "
                             "updated_at=? WHERE job_id=?", (now, jid))
            elif phase in PHASE_JOB:
                conn.execute("UPDATE opportunities SET status=CASE WHEN status IN ('APPLIED','UNCONFIRMED') THEN status ELSE 'SKIPPED' END, "
                             "application_status=CASE WHEN application_status IN ('SUBMITTED','UNCONFIRMED') THEN application_status ELSE 'SKIPPED' END, updated_at=? WHERE job_id=?", (now, jid))
        if code in DUP_CODES:
            _event(conn, run_id, "duplicate_prevented", "%s:%s" % ("application" if "APPLICATION" in code else "outreach", jid or url or _s(p.get("employer"))), code)
        if jid:
            _seen_sync(conn, jid)
        released = lock_release_keys(conn, job_lock_keys(jid) + [url, canonical_url(url) if url else "", _s(p.get("lock_key"))], owner=_s(p.get("owner")) or None)
    sid = conn.execute("SELECT id FROM skipped_items WHERE skip_key=?", (key,)).fetchone()["id"]
    return {"recorded": True, "next": "continue", "skip_id": sid, "created": cur.rowcount > 0, "job_id": jid or None, "locks_released": released,
            "phase": phase, "transient": transient, "retryable": transient, "manual_verification": manual_verification, "retry_exhausted": exhausted}


def lock_claim(conn, key, ttl=1800, owner=None):
    owner = _s(owner)
    if not owner:
        raise UsageError("lock claim requires --owner (use <run_id>:<agent>)")
    if not _s(key):
        raise UsageError("lock claim requires --key")
    if not 0 < int(ttl) <= MAX_LOCK_TTL:
        raise UsageError("--ttl must be between 1 and %d seconds" % MAX_LOCK_TTL)
    now = db.utcnow()
    nowi = db.iso(now)
    exp = db.iso(now + datetime.timedelta(seconds=int(ttl)))
    with db.tx(conn):
        conn.execute("DELETE FROM locks WHERE expires_at<=?", (nowi,))
        row = conn.execute("SELECT * FROM locks WHERE key=?", (key,)).fetchone()
        if row and row["owner"] != owner:
            return {"claimed": False, "key": key, "held_by": row["owner"], "expires_at": row["expires_at"]}
        conn.execute("INSERT INTO locks(key,owner,claimed_at,expires_at) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET expires_at=excluded.expires_at, owner=excluded.owner",
                     (key, owner, nowi, exp))
    return {"claimed": True, "key": key, "owner": owner, "expires_at": exp, "refreshed": bool(row)}


def lock_release(conn, key, owner=None):
    owner = _s(owner)
    if not owner:
        raise UsageError("lock release requires --owner (the owner that claimed it)")
    with db.tx(conn):
        row = conn.execute("SELECT * FROM locks WHERE key=?", (key,)).fetchone()
        if not row:
            return {"released": False, "key": key, "reason": "no such lock"}
        expired = row["expires_at"] <= db.now_iso()
        if row["owner"] != owner and not expired:
            return {"released": False, "key": key, "code": "LOCK_HELD_BY_OTHER", "held_by": row["owner"], "expires_at": row["expires_at"]}
        conn.execute("DELETE FROM locks WHERE key=?", (key,))
    return {"released": True, "key": key, "was_expired": expired}


def checkpoint_save(conn, p):
    mode = _s(p.get("mode"))
    if mode not in ("run", "emails", "job-board"):
        raise UsageError("checkpoint mode must be run|emails|job-board")
    known = {"mode", "run_id", "phase", "source_id", "country", "page", "next_action", "pending"}
    extra = {k: v for k, v in p.items() if k not in known}
    with db.tx(conn):
        cur = conn.execute("INSERT INTO checkpoints(mode,run_id,phase,source_id,country,page,next_action,pending_json,extra_json,saved_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (mode, p.get("run_id"), p.get("phase"), p.get("source_id"), p.get("country"), p.get("page"), p.get("next_action"),
                            db.jdump(p.get("pending") or []), db.jdump(extra), db.now_iso()))
        conn.execute("DELETE FROM checkpoints WHERE mode=? AND id NOT IN (SELECT id FROM checkpoints WHERE mode=? ORDER BY id DESC LIMIT 50)", (mode, mode))
    return {"saved": True, "checkpoint_id": cur.lastrowid, "mode": mode}


def _cp(row):
    if not row:
        return None
    d = db.rd(row)
    d["pending"] = db.jload(d.pop("pending_json"), [])
    d["extra"] = db.jload(d.pop("extra_json"), {})
    return d


def checkpoint_load(conn, mode):
    own = _cp(conn.execute("SELECT * FROM checkpoints WHERE mode=? ORDER BY id DESC LIMIT 1", (mode,)).fetchone())
    out = {"found": own is not None, "mode": mode, "checkpoint": own, "sub_checkpoints": {}}
    latest = own
    if mode == "run":
        for sub in ("job-board", "emails"):
            c = _cp(conn.execute("SELECT * FROM checkpoints WHERE mode=? ORDER BY id DESC LIMIT 1", (sub,)).fetchone())
            if c:
                out["sub_checkpoints"][sub] = c
                if latest is None or c["id"] > latest["id"]:
                    latest = c
        out["found"] = latest is not None
        out["resume_from"] = latest
    else:
        out["resume_from"] = own
    out["in_progress_sources"] = [{"id": r["id"], "kind": r["kind"], "last_page": r["last_page"]} for r in
                                  conn.execute("SELECT id, kind, last_page FROM sources WHERE status='in_progress' ORDER BY seq")]
    return out


# ------------------------------------------------------------------ input requests (parked jobs awaiting facts from the user)
NON_RESOLVABLE_CATEGORIES = ("third_party", "external_task", "eeo", "unlabelled", "options_unverified")  # mirrors rules.UNRESOLVABLE_CATEGORIES
INPUT_STATUSES = ("OPEN", "RESOLVED", "DISMISSED")


def _norm_label(v):
    return re.sub(r"\s+", " ", _s(v)).rstrip("*").strip().lower()


def _question_key(f):
    return _s(f.get("question_key")) or "label:" + _norm_label(f.get("label"))


def _field_resolvable(f):
    r = f.get("resolvable")
    if r is None:
        return _s(f.get("category")) not in NON_RESOLVABLE_CATEGORIES
    return bool(r)


def _find_unknown_fields(ev):
    """unknown_fields from a full `rules evaluate` output, a bare check_form detail, or either wrapped under detail/evaluation."""
    seen = ev
    for _ in range(3):
        if not isinstance(seen, dict):
            break
        if isinstance(seen.get("unknown_fields"), list):
            return seen["unknown_fields"]
        seen = seen.get("detail") or seen.get("evaluation")
    raise UsageError("evaluation must contain unknown_fields (a `rules evaluate` output or a check_form detail)")


def input_park(conn, p):
    require_text(p, "job_id", "run_id", "owner", "lock_key")
    jid, run_id = _s(p.get("job_id")), _s(p.get("run_id"))
    if not jid:
        raise UsageError("input park needs job_id")
    form, ev = p.get("form"), p.get("evaluation")
    if not isinstance(form, dict) or not isinstance(form.get("fields") or [], list):
        raise UsageError("input park needs form: the exact form object given to rules evaluate")
    if not isinstance(ev, dict):
        raise UsageError("input park needs evaluation: the rules evaluate output (or check_form detail)")
    unknown = _find_unknown_fields(ev)
    if not unknown or not all(isinstance(f, dict) for f in unknown):
        raise UsageError("evaluation has no unknown_fields: nothing to park (a form with all answers known needs no input)")
    bad = [f.get("label") for f in unknown if not _field_resolvable(f)]
    if bad:
        raise UsageError("cannot park: these fields cannot be answered by the user ahead of time %s; use skip record instead" % bad)
    meta = {}
    for f in form.get("fields") or []:
        if isinstance(f, dict):
            meta.setdefault(_norm_label(f.get("label")), f)
    now = db.now_iso()
    keys = []
    with db.tx(conn):
        opp = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        if not opp:
            raise UsageError("job_id %s not in opportunities" % jid)
        if opp["status"] in ("APPLIED", "UNCONFIRMED") or opp["application_status"] in ("SUBMITTED", "UNCONFIRMED"):
            raise UsageError("job %s is %s/%s: it cannot be parked" % (jid, opp["status"], opp["application_status"]))
        live = _live_application(conn, jid)
        if live:
            raise UsageError("job %s has a %s application (id %s): it cannot be parked" % (jid, live["result"], live["application_id"]))
        conn.execute("INSERT INTO form_snapshots(job_id,form_json,captured_at,run_id) VALUES(?,?,?,?) "
                     "ON CONFLICT(job_id) DO UPDATE SET form_json=excluded.form_json, captured_at=excluded.captured_at, run_id=excluded.run_id",
                     (jid, db.jdump(form), now, run_id))
        for f in unknown:
            key = _question_key(f)
            if key in keys:
                continue
            keys.append(key)
            src = meta.get(_norm_label(f.get("label")), {})
            kind = _s(f.get("kind") or src.get("kind")) or None
            options = src.get("options") if isinstance(src.get("options"), list) else []
            conn.execute(
                """INSERT INTO input_requests(job_id,run_id,question_key,label,category,kind,options_json,legal,status,created_at)
                   VALUES(?,?,?,?,?,?,?,?,'OPEN',?)
                   ON CONFLICT(job_id,question_key) DO UPDATE SET status='OPEN', resolved_at=NULL, run_id=excluded.run_id, label=excluded.label,
                     category=excluded.category, kind=excluded.kind, options_json=excluded.options_json, legal=excluded.legal""",
                (jid, run_id, key, _s(f.get("label")), _s(f.get("category")), kind, db.jdump(options), 1 if f.get("legal") else 0, now))
        # a re-park replaces the job's question set: keys the current form no longer asks are closed, so dismissing them can't skip the job
        conn.execute("UPDATE input_requests SET status='RESOLVED', resolved_at=? WHERE job_id=? AND status='OPEN' AND question_key NOT IN (%s)"
                     % ",".join("?" * len(keys)), (now, jid, *keys))
        conn.execute("UPDATE opportunities SET status='NEEDS_INPUT', application_status='NEEDS_INPUT', updated_at=? WHERE job_id=?", (now, jid))
        _event(conn, run_id, "input_parked", jid, ",".join(keys))
        released = lock_release_keys(conn, job_lock_keys(jid) + [opp["job_url"] or "", opp["application_url"] or "", _s(p.get("lock_key"))],
                                     owner=_s(p.get("owner")) or None)
        n_open = conn.execute("SELECT count(*) FROM input_requests WHERE job_id=? AND status='OPEN'", (jid,)).fetchone()[0]
    return {"ok": True, "job_id": jid, "question_keys": keys, "open_requests": n_open, "locks_released": released}


def input_list(conn, status="OPEN"):
    status = _s(status).upper() or "OPEN"
    _check_enum("status", status, INPUT_STATUSES)
    sql = ("SELECT r.*, o.employer, o.title FROM input_requests r JOIN opportunities o ON o.job_id=r.job_id WHERE r.status=?"
           + (" AND o.status='NEEDS_INPUT'" if status == "OPEN" else "") + " ORDER BY r.question_key, r.job_id")
    groups = {}
    for r in conn.execute(sql, (status,)):
        g = groups.setdefault(r["question_key"], {"question_key": r["question_key"], "category": r["category"], "legal": False, "jobs": [], "count": 0})
        g["legal"] = g["legal"] or bool(r["legal"])
        g["jobs"].append({"job_id": r["job_id"], "employer": r["employer"], "title": r["title"], "label": r["label"],
                          "options": db.jload(r["options_json"], [])})
        g["count"] = len(g["jobs"])
    out = sorted(groups.values(), key=lambda g: (-g["count"], g["question_key"]))
    return {"status": status, "questions": out, "total_jobs_waiting": len({j["job_id"] for g in out for j in g["jobs"]})}


def input_resolve(conn, profile, dry_run=False):
    """Re-run the form check of every parked job against the (possibly updated) profile; requeue the ones now fully answerable."""
    now = db.now_iso()
    requeued, waiting, no_snap, errors, blocked = [], [], [], [], []
    with db.tx(conn):
        for o in conn.execute("SELECT * FROM opportunities WHERE status='NEEDS_INPUT' ORDER BY job_id").fetchall():
            jid = o["job_id"]
            live = _live_application(conn, jid, o)
            if live:
                # already submitted (or possibly submitted) for this vacancy: never requeue; restore the status the application implies
                blocked.append({"job_id": jid, "application": live})
                if not dry_run:
                    if live["job_id"] == jid:
                        st = ("APPLIED", "SUBMITTED") if live["result"] == "SUBMITTED" else ("UNCONFIRMED", "UNCONFIRMED")
                    else:  # same vacancy already applied to under another job id
                        st = ("SKIPPED", "SKIPPED")
                    conn.execute("UPDATE opportunities SET status=?, application_status=?, updated_at=? WHERE job_id=?", (st[0], st[1], now, jid))
                    conn.execute("UPDATE input_requests SET status='RESOLVED', resolved_at=? WHERE job_id=? AND status='OPEN'", (now, jid))
                    _event(conn, "", "duplicate_prevented", "%s@%s" % (jid, now), "input resolve: %s application %s on job %s"
                           % (live["result"], live["application_id"], live["job_id"]))
                continue
            snap = conn.execute("SELECT form_json FROM form_snapshots WHERE job_id=?", (jid,)).fetchone()
            form = db.jload(snap["form_json"]) if snap else None
            if not isinstance(form, dict):
                no_snap.append(jid)
                continue
            try:
                _code, _rs, detail = rules.check_form(form, profile)
            except UsageError as exc:
                errors.append({"job_id": jid, "error": str(exc)})
                continue
            unknown = detail.get("unknown_fields") or []
            keys = []
            for f in unknown:
                k = _question_key(f)
                if k not in keys:
                    keys.append(k)
            if not keys:
                requeued.append(jid)
                if not dry_run:
                    conn.execute("UPDATE input_requests SET status='RESOLVED', resolved_at=? WHERE job_id=? AND status='OPEN'", (now, jid))
                    conn.execute("UPDATE opportunities SET status='QUALIFIED', application_status='', updated_at=? WHERE job_id=?", (now, jid))
                    _event(conn, "", "input_resolved", "%s@%s" % (jid, now), "all fields answerable")
                continue
            waiting.append({"job_id": jid, "question_keys": keys})
            if dry_run:
                continue
            for r in conn.execute("SELECT question_key FROM input_requests WHERE job_id=? AND status='OPEN'", (jid,)).fetchall():
                if r["question_key"] not in keys:
                    conn.execute("UPDATE input_requests SET status='RESOLVED', resolved_at=? WHERE job_id=? AND question_key=?", (now, jid, r["question_key"]))
            have = {r["question_key"] for r in conn.execute("SELECT question_key FROM input_requests WHERE job_id=?", (jid,))}
            src = {_norm_label(f.get("label")): f for f in (form.get("fields") or []) if isinstance(f, dict)}
            for f in unknown:
                k = _question_key(f)
                if k in have:
                    conn.execute("UPDATE input_requests SET status='OPEN', resolved_at=NULL WHERE job_id=? AND question_key=? AND status<>'OPEN'", (jid, k))
                    continue
                have.add(k)
                sf = src.get(_norm_label(f.get("label")), {})
                conn.execute("INSERT INTO input_requests(job_id,run_id,question_key,label,category,kind,options_json,legal,status,created_at) VALUES(?,?,?,?,?,?,?,?,'OPEN',?)",
                             (jid, "", k, _s(f.get("label")), _s(f.get("category")), _s(f.get("kind") or sf.get("kind")) or None,
                              db.jdump(sf.get("options") if isinstance(sf.get("options"), list) else []), 1 if f.get("legal") else 0, now))
    out = {"requeued": requeued, "still_waiting": waiting, "no_snapshot": no_snap, "blocked_by_application": blocked, "dry_run": bool(dry_run)}
    if errors:
        out["errors"] = errors
    return out


# Skip codes that reflect the current policy/profile config (home country, minimum_compensation, locality,
# apply_if_unstated, ...) rather than the vacancy or the site itself. Only these are worth re-checking after a
# config change; a technical mismatch, a closed vacancy or a login wall does not become true or false by editing
# candidate-profile.json, so re-running those checks would be a no-op at best and misleading at worst.
RECONSIDERABLE_CODES = ("SKIPPED_GEO_RESTRICTED", "SKIPPED_GEO_UNVERIFIED", "SKIPPED_WORK_AUTH_REQUIRED",
                        "SKIPPED_LOCALITY_OUT_OF_SCOPE", "SKIPPED_BELOW_MIN_COMPENSATION", "SKIPPED_COMPENSATION_UNVERIFIED")


# what the program or an agent wrote when the live form itself asked for a visa, work authorization or a move
_FORM_SAID_RX = re.compile(r"the application asks about|^\W*(the )?(application|form)\b.{0,60}\b(asks?|requires?)\b.*(authori[sz]|visa|sponsor|relocat|legally)", re.I | re.S)


_RELOCATION_SAID_RX = re.compile(r"the application asks about office attendance / on-site, hybrid or relocation: (['\"])(?P<q>.+?)\1\s*(;|$)", re.S)


def _form_still_bars(reason, profile):
    """A skip the live form itself caused stands, except one for a relocation question the candidate now applies to."""
    if not _FORM_SAID_RX.search(reason or ""):
        return False
    m = _RELOCATION_SAID_RX.match((reason or "").strip())
    return not (m and rules.apply_if_relocation_asked(profile) and rules.asks_relocation_only(m.group("q")))


def requalify_sweep(conn, profile, fx_fn, country_regions=None, country_subregions=None, dry_run=False, evidence=None, form_block=None):
    """Re-run the geography/compensation (and, when a score is stored, technical-fit) checks of every SKIPPED job whose last qualification skip was one of
    RECONSIDERABLE_CODES against the CURRENT profile, using the geo/compensation facts recorded at qualify time
    (opportunities.geo_facts/comp_facts). A job that now passes both checks is requeued to QUALIFIED (application
    status cleared) for the next run to pick up; nothing else (CV selection, technical fit, form answers) is
    re-derived here, since job qualify/start-apply redoes that fresh anyway.

    ``evidence(row)`` is the stored post and form text a residence quote must appear in (an invented quote no longer counts).
    ``form_block(row)`` is the reason the job's own application form rules it out, if it does: such a job is never requeued, or
    every sweep would send the same jobs to the browser again. A technical mismatch is reconsidered only when its stored score
    reaches the profile's current cutoff."""
    now = db.now_iso()
    requeued, unchanged, blocked, no_facts, recheck_geo = [], [], [], [], []
    cutoff = rules.min_technical_fit(profile)

    def fits_now(r):
        try:
            return r["latest_code"] == "SKIPPED_TECHNICAL_MISMATCH" and float(r["technical_fit"]) >= cutoff
        except (TypeError, ValueError):
            return False
    with db.tx(conn):
        rows = conn.execute(
            "SELECT o.*, "
            "(SELECT code FROM skipped_items si WHERE si.job_id=o.job_id AND si.phase='qualification' "
            " ORDER BY si.id DESC LIMIT 1) AS last_code, "
            # a later skip of any phase (vacancy closed, login wall, unanswerable form) is the job's real state: never undo it
            "(SELECT code FROM skipped_items si WHERE si.job_id=o.job_id ORDER BY si.id DESC LIMIT 1) AS latest_code, "
            "(SELECT reason FROM skipped_items si WHERE si.job_id=o.job_id ORDER BY si.id DESC LIMIT 1) AS latest_reason "
            "FROM opportunities o WHERE o.status='SKIPPED' ORDER BY o.job_id").fetchall()
        for r in rows:
            jid, code = r["job_id"], r["last_code"]
            if code not in RECONSIDERABLE_CODES:
                code = r["latest_code"]  # an application-time location skip (the form tied the job to a place) is reconsiderable too
            if fits_now(r):
                code = r["latest_code"]
            elif code not in RECONSIDERABLE_CODES or r["latest_code"] not in RECONSIDERABLE_CODES:
                continue
            geo, comp = db.jload(r["geo_facts"]), db.jload(r["comp_facts"])
            barred = excluded_opp(conn, r)
            if barred:
                unchanged.append({"job_id": jid, "code": code, "still_failing": barred})
                continue
            if _form_still_bars(r["latest_reason"], profile) or (form_block and form_block(r)):
                unchanged.append({"job_id": jid, "code": code, "still_failing": "the application form ties the job to a place"})
                continue
            if evidence is not None:
                geo = rules.verify_geo_evidence(geo, evidence(r))[0]
            # dropped only for an unconfirmed location or a relocation question, with nothing recorded: the post has to be read after all
            unread = geo is None and comp is None
            if unread and not (r["latest_code"] == "SKIPPED_GEO_UNVERIFIED" and rules.geo_lenient(profile)) \
                    and not _FORM_SAID_RX.search(r["latest_reason"] or ""):  # one that still bars the job was handled above
                no_facts.append(jid)
                continue
            live = _live_application(conn, jid, r)
            if live:
                blocked.append({"job_id": jid, "application": live})
                continue
            rq = {"checks": ["geography"] if unread else ["geography", "compensation"], "geo": geo, "compensation": comp, "country": r["country"]}
            try:
                tf = float(r["technical_fit"])
                if math.isfinite(tf):
                    rq["checks"].append("technical")
                    rq["technical_fit"] = {"score": tf}
            except (TypeError, ValueError):
                pass
            ev = rules.evaluate(rq, profile, [], fx_fn, country_regions, country_subregions)
            if ev["decision"] == "proceed":
                requeued.append(jid)
                # A stored residence list without the post's own words may have been either a location label or a real
                # requirement recorded before the quote existed: requeue as NEW so job qualify re-reads the post first.
                recheck = unread or isinstance(geo, dict) and bool(rules.as_list(geo.get("requires_residence_in"))) and not rules.residence_quote(geo)
                if recheck:
                    recheck_geo.append(jid)
                recheck = recheck or not _s(r["technical_fit"])  # never judged for fit: that comes first
                if not dry_run:
                    conn.execute("UPDATE opportunities SET status=?, application_status='', updated_at=? WHERE job_id=?",
                                 ("NEW" if recheck else "QUALIFIED", now, jid))
                    _event(conn, "", "requalify_resolved", "%s@%s" % (jid, now), "was %s, now passes under the current profile" % code)
            else:
                unchanged.append({"job_id": jid, "code": code, "still_failing": ev["code"]})
    return {"requeued": requeued, "requeued_for_geo_recheck": recheck_geo, "unchanged": unchanged, "blocked_by_application": blocked,
            "no_facts": no_facts, "dry_run": bool(dry_run)}


def input_dismiss(conn, key, reason=None, run_id=None):
    key = _s(key)
    if not key:
        raise UsageError("input dismiss requires --key")
    now = db.now_iso()
    run_id = _s(run_id)
    affected, skipped, skipped_jobs = [], [], []
    with db.tx(conn):
        rows = conn.execute("SELECT DISTINCT job_id FROM input_requests WHERE question_key=? AND status='OPEN'", (key,)).fetchall()
        for r in rows:
            jid = r["job_id"]
            conn.execute("UPDATE input_requests SET status='DISMISSED', resolved_at=? WHERE job_id=? AND question_key=? AND status='OPEN'", (now, jid, key))
            affected.append(jid)
            opp = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
            if not opp or opp["status"] != "NEEDS_INPUT":
                continue
            legal = conn.execute("SELECT 1 FROM input_requests WHERE job_id=? AND legal=1", (jid,)).fetchone()
            conn.execute("UPDATE input_requests SET status='DISMISSED', resolved_at=? WHERE job_id=? AND status='OPEN'", (now, jid))
            res = skip_record(conn, {
                "job_id": jid, "run_id": run_id, "phase": "application", "url": opp["job_url"] or opp["application_url"] or "",
                "employer": opp["employer"], "title": opp["title"], "source_id": opp["source_id"], "country": opp["country"],
                "code": "SKIPPED_UNKNOWN_LEGAL_DECLARATION" if legal else "SKIPPED_UNKNOWN_MANDATORY_FIELD",
                "reason": "input request dismissed by user: %s%s" % (key, " (%s)" % _s(reason) if _s(reason) else "")})
            skipped.append(res["skip_id"])
            skipped_jobs.append(jid)
    return {"ok": True, "question_key": key, "job_ids": affected, "skipped_job_ids": skipped_jobs, "skip_ids": skipped}
