"""Compound commands built on the existing ops/rules/cv functions: `job qualify|start-apply|finish` (one job) and
`run next|verify` (orchestrator scheduling). They perform the same sequences the agent prompts describe, deterministically."""
import math

from . import audit as auditmod
from . import cv as cvmod
from . import db, fx as fxmod, locality as localitymod, ops, registry, rules
from .paths import UsageError

DRY_SOURCE_LIMIT = 30
DRY_PARK_TTL = 14400
NO_PROGRESS_LIMIT = 2  # consecutive source dispatches with no listing handled and no page advanced -> parked for the run
MAX_SOURCE_DISPATCHES = 20  # hard cap per (run, source): `run next` always terminates
MAX_BACKLOG_BATCH = 3
QUALIFIABLE_STATUSES = ("NEW", "QUALIFIED")
STUCK_REASON = ("run ended while APPLYING (no live job lock); submission state unknown: check the employer portal/mailbox, then record "
                "SUBMITTED (with confirmation_evidence) or FAILED (with verified_not_submitted)")
SOURCE_KINDS = ("job_board", "employer", "ats")
PIPELINE_MODES = ("run", "job-board")


# ------------------------------------------------------------------ helpers
def _s(v):
    return "" if v is None else str(v).strip()


def _need(j, *keys):
    for k in keys:
        if not _s(j.get(k)):
            raise UsageError("%s is required" % k)


def _dict(j, key):
    v = j.get(key)
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise UsageError("%s must be an object" % key)
    return v


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _fx_fn(ctx):
    def fn(amount, currency, period):
        return fxmod.convert(amount, currency, period, ctx.state_dir, offline=ctx.offline, rates=ctx.rates)
    return fn


def _profile(ctx):
    return cvmod.load_profile(ctx.workspace)


def _locality(ctx):
    try:
        prof = cvmod.load_profile(ctx.workspace)
    except (OSError, ValueError):
        return None
    return localitymod.resolve(prof, localitymod.country_regions(ctx.registry_dir))


def _opp_row(conn, jid):
    row = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    if not row:
        raise UsageError("unknown job_id %s (not in opportunities)" % jid)
    return db.rd(row)


def _lock_key(jid):
    return "job:%s" % jid


def _release_job_lock(conn, jid, owner):
    """True when no lock of this owner remains on job:<id> (released now, expired, or already released by the write)."""
    r = ops.lock_release(conn, _lock_key(jid), owner)
    return bool(r.get("released") or r.get("reason") == "no such lock")


def _skip_base(opp, jid, run_id, url=None):
    return {"job_id": jid, "run_id": run_id, "url": url or opp["application_url"] or opp["job_url"] or "", "employer": opp["employer"] or "",
            "title": opp["title"] or "", "source_id": opp["source_id"] or "", "country": opp["country"] or ""}


def _stored_status(conn, jid):
    row = conn.execute("SELECT status, application_status FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    return (row["status"], row["application_status"]) if row else (None, None)


# ------------------------------------------------------------------ job qualify
def derive_facts(j, ev):
    """Opportunity facts derived ONLY from the qualify input and the rules.evaluate output. Anything not derivable is omitted."""
    out = {}
    geo = j.get("geo") if isinstance(j.get("geo"), dict) else {}
    comp = j.get("compensation") if isinstance(j.get("compensation"), dict) else {}
    if geo:
        out["geo_facts"] = geo
    if comp:
        out["comp_facts"] = comp
    tf = j.get("technical_fit")
    score = _num(tf.get("score")) if isinstance(tf, dict) else None
    if score is not None:
        out["technical_fit"] = score
    mode = rules.norm_work_mode(geo.get("work_mode")) if geo.get("work_mode") is not None else None
    if mode in ("remote", "hybrid", "onsite"):
        out["work_mode"] = mode
    if geo.get("visa_sponsorship") is True:
        out["visa_sponsorship"] = "Yes"
    elif geo.get("visa_sponsorship") is False:
        out["visa_sponsorship"] = "No"
    g = ev["checks"]["geography"]
    if g["status"] == "pass" and g.get("unverified_allowed"):
        out["home_eligibility"] = "Unverified"  # applied to under apply_if_geo_unverified; the listing never confirmed it
    elif g["status"] == "pass":
        out["home_eligibility"] = "Yes"
    elif g["code"] in ("SKIPPED_GEO_RESTRICTED", "SKIPPED_WORK_AUTH_REQUIRED"):
        out["home_eligibility"] = "No"
    elif g["code"] == "SKIPPED_GEO_UNVERIFIED":
        out["home_eligibility"] = "Unverified"
    c = ev["checks"]["compensation"]
    info = c.get("info") or {}
    monthly = _num(info.get("monthly_usd"))
    if c["code"] == "SKIPPED_BELOW_MIN_COMPENSATION":
        out["salary_qualification"] = "below"
    elif c["status"] == "pass" and (monthly is not None or _num(info.get("requires_accepting_monthly_usd")) is not None):
        out["salary_qualification"] = "meets"
    elif c["code"] or c["status"] == "pass":
        out["salary_qualification"] = "unverified"
    if monthly is not None:
        out["gross_monthly_usd"] = monthly
    return out


def _qualify_block(conn, jid, opp):
    """Why this job must not be (re-)qualified, or None. Only NEW/QUALIFIED jobs with no SUBMITTED/active UNCONFIRMED application
    qualify; applied, possibly-submitted, in-flight, parked, closed and skipped jobs keep their state."""
    status, astat = opp["status"], _s(opp["application_status"])
    if status not in QUALIFIABLE_STATUSES:
        return "job is %s/%s" % (status, astat or "-")
    if astat in ("SUBMITTED", "UNCONFIRMED", "NEEDS_INPUT"):
        return "job is %s with application_status %s" % (status, astat)
    live = ops._live_application(conn, jid)
    if live:
        return "job has a %s application (id %s)" % (live["result"], live["application_id"])
    return None


def qualify(ctx, mode, j):
    if ops.mode_forbids(mode, "formal_application"):
        return ops.forbidden_result(mode, "formal_application")
    conn = ctx.conn
    _need(j, "job_id", "run_id")
    jid, run_id = _s(j["job_id"]), _s(j["run_id"])
    opp = _opp_row(conn, jid)
    why = _qualify_block(conn, jid, opp)
    if why:
        return {"job_id": jid, "decision": "not_qualifiable", "code": "NOT_QUALIFIABLE", "reason": why, "reasons": [why],
                "status": opp["status"], "application_status": opp["application_status"], "stored": {}}
    prof = _profile(ctx)
    cvq = _dict(j, "cv_query")
    cv_in = {"title": cvq.get("title") or opp["title"] or "", "description": cvq.get("description") or opp["description"] or "",
             "required_skills": cvq.get("required_skills")}
    cvres = cvmod.select(cv_in, ctx.workspace, profile=prof)
    ev_in = {k: j[k] for k in ("urls", "access", "geo", "compensation", "technical_fit", "country") if k in j}
    if not rules.norm_urls(ev_in.get("urls")):
        ev_in["urls"] = [u for u in (opp["application_url"], opp["job_url"]) if u]
    ev = rules.evaluate(ev_in, prof, registry.load_excluded(ctx.registry_dir), _fx_fn(ctx),
                        localitymod.country_regions(ctx.registry_dir), localitymod.country_subregions(ctx.registry_dir))
    facts = derive_facts(j, ev)
    if ev["decision"] == "skip":
        decision, code, reasons = "skip", ev["code"], list(ev["reasons"])
    elif cvres["decision"] != "proceed":
        decision, code, reasons = "skip", cvres["code"], [cvres["reason"]]
    else:
        decision, code, reasons = "proceed", None, list(ev["reasons"])
    out = {"job_id": jid, "decision": decision, "code": code, "reasons": reasons, "checks": ev["checks"],
           "cv": {"key": cvres["cv_key"], "filename": cvres["filename"], "path": cvres["path"], "available": cvres["available"]}}
    if decision == "proceed":
        fields = dict(facts)
        fields.update({"status": "QUALIFIED", "cv_selected": cvres["filename"]})
        if _s(j.get("notes")):
            fields["notes"] = j["notes"]
        ops.opp_set(conn, jid, fields, run_id)
    else:
        if facts:
            ops.opp_set(conn, jid, facts, run_id)
        url = (rules.norm_urls(ev_in.get("urls")) or [None])[0]
        p = _skip_base(opp, jid, run_id, url)
        p.update({"code": code, "phase": "qualification", "reason": reasons})
        out["skip"] = ops.skip_record(conn, p)
        if _s(j.get("notes")):
            ops.opp_set(conn, jid, {"notes": j["notes"]}, run_id)
    out["status"], out["application_status"] = _stored_status(conn, jid)
    out["stored"] = facts
    return out


# ------------------------------------------------------------------ job start-apply
def _apply_block(conn, jid):
    """Why this job must not enter APPLYING, or None: only QUALIFIED with no application status and no SUBMITTED/active
    UNCONFIRMED application. Covers NEW (never qualified), SKIPPED, APPLIED, UNCONFIRMED, NEEDS_INPUT and APPLYING (also re-entry)."""
    status, astat = _stored_status(conn, jid)
    if status != "QUALIFIED" or _s(astat):
        return "job is %s/%s (start-apply needs QUALIFIED with no application status)" % (status, _s(astat) or "-")
    live = ops._live_application(conn, jid)
    if live:
        return "job has a %s application (id %s)" % (live["result"], live["application_id"])
    return None


def start_apply(ctx, mode, j):
    if ops.mode_forbids(mode, "formal_application"):
        return ops.forbidden_result(mode, "formal_application")
    conn = ctx.conn
    _need(j, "job_id", "run_id", "owner")
    jid, run_id, owner = _s(j["job_id"]), _s(j["run_id"]), _s(j["owner"])
    opp = _opp_row(conn, jid)
    key = _lock_key(jid)
    why = _apply_block(conn, jid)
    if why:
        return {"proceed": False, "code": "NOT_APPLYABLE", "reason": why, "lock_key": key, "status": opp["status"],
                "application_status": opp["application_status"], "job": ops.opp_get(conn, jid)}
    urls = rules.norm_urls(j.get("urls")) + [u for u in (opp["application_url"], opp["job_url"]) if u]
    matches = rules.check_platform(urls, registry.load_excluded(ctx.registry_dir))
    if matches:
        p = _skip_base(opp, jid, run_id, matches[0]["url"])
        p.update({"code": "SKIPPED_EXCLUDED_PLATFORM", "phase": "application", "owner": owner, "lock_key": key,
                  "reason": "excluded platform host %s (%s)" % (matches[0]["host"], matches[0]["platform"])})
        sk = ops.skip_record(conn, p)
        return {"proceed": False, "code": "SKIPPED_EXCLUDED_PLATFORM", "reason": p["reason"], "lock_key": key, "matches": matches, "skip": sk,
                "job": ops.opp_get(conn, jid)}
    dd = ops.dedupe_application(conn, {"job_id": jid, "job_url": opp["job_url"], "application_url": opp["application_url"],
                                       "original_employer_url": opp["original_employer_url"], "employer": opp["employer"], "title": opp["title"],
                                       "ats_req_id": opp["ats_req_id"], "country": opp["country"], "location": opp["location"]})
    chain = rules.norm_urls(j.get("urls"))
    for cu in chain:  # every URL of the apply chain (redirects, ATS form, confirmation page) may identify an already-applied vacancy
        if dd["duplicate"]:
            break
        dd = ops.dedupe_application(conn, {"job_id": jid, "job_url": opp["job_url"], "application_url": cu,
                                           "original_employer_url": opp["original_employer_url"], "employer": opp["employer"], "title": opp["title"],
                                           "ats_req_id": opp["ats_req_id"], "country": opp["country"], "location": opp["location"]})
    if dd["duplicate"]:
        first = dd["matches"][0]
        reason = "vacancy already has a %s application (job %s)" % (first.get("result") or "SUBMITTED", first["job_id"])
        p = _skip_base(opp, jid, run_id)
        p.update({"code": "SKIPPED_DUPLICATE_APPLICATION", "phase": "application", "owner": owner, "lock_key": key, "reason": reason})
        sk = ops.skip_record(conn, p)
        return {"proceed": False, "code": "SKIPPED_DUPLICATE_APPLICATION", "reason": reason, "lock_key": key, "matches": dd["matches"], "skip": sk,
                "job": ops.opp_get(conn, jid)}
    lk = ops.lock_claim(conn, key, 1800, owner)
    if not lk.get("claimed"):
        return {"proceed": False, "code": "LOCKED", "reason": "locked", "lock_key": key, "held_by": lk.get("held_by"), "expires_at": lk.get("expires_at"),
                "job": ops.opp_get(conn, jid)}
    try:
        with db.tx(conn):  # re-check under the lock and in one transaction with the status change
            why = _apply_block(conn, jid)
            if not why:
                ops.opp_set(conn, jid, {"status": "APPLYING"}, run_id)
                ops.persist_chain_keys(conn, jid, chain)
                conn.execute("INSERT INTO dispatches(run_id,kind,ref,dispatched_at) VALUES(?,?,?,?)", (run_id, "applying", jid, db.now_iso()))
        if why:
            ops.lock_release(conn, key, owner)
            return {"proceed": False, "code": "NOT_APPLYABLE", "reason": why, "lock_key": key, "job": ops.opp_get(conn, jid)}
    except UsageError as exc:
        ops.lock_release(conn, key, owner)
        return {"proceed": False, "code": "STATUS_REFUSED", "reason": str(exc), "lock_key": key, "job": ops.opp_get(conn, jid)}
    except Exception:
        ops.lock_release(conn, key, owner)
        raise
    return {"proceed": True, "code": None, "reason": None, "lock_key": key, "job": ops.opp_get(conn, jid)}


# ------------------------------------------------------------------ job finish
def finish(ctx, mode, j):
    conn = ctx.conn
    outcome = _s(j.get("outcome")).lower()
    if outcome not in ("app", "skip", "park"):
        raise UsageError("outcome must be app|skip|park")
    _need(j, "job_id", "run_id", "owner")
    jid, run_id, owner = _s(j["job_id"]), _s(j["run_id"]), _s(j["owner"])
    key = _lock_key(jid)
    if outcome == "app":
        if ops.mode_forbids(mode, "formal_application"):
            out = ops.forbidden_result(mode, "formal_application")
            out["lock_released"] = False
            return out
        app = dict(_dict(j, "app"))
        app.setdefault("job_id", jid)
        app.setdefault("run_id", run_id)
        if _s(app["job_id"]) != jid:
            raise UsageError("app.job_id (%s) differs from job_id (%s)" % (app["job_id"], jid))
        out = ops.app_record(conn, app)
        if not out.get("recorded"):
            out["lock_released"] = False
            return out
    elif outcome == "skip":
        sk = _dict(j, "skip")
        if not _s(sk.get("code")):
            raise UsageError("skip.code is required")
        opp = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        opp = db.rd(opp) if opp else {k: "" for k in ("application_url", "job_url", "employer", "title", "source_id", "country")}
        p = _skip_base(opp, jid, run_id, _s(sk.get("url")) or None)
        for k in ("alternative_source_used", "employer", "title", "source_id", "country"):
            if sk.get(k) is not None:
                p[k] = sk[k]
        p.update({"code": sk["code"], "phase": sk.get("phase") or "application", "reason": sk.get("reason"), "owner": owner, "lock_key": key})
        if sk.get("form_filled") is not None:
            p["form_filled"] = bool(sk["form_filled"])
        out = ops.skip_record(conn, p)
    else:
        park = _dict(j, "park")
        out = ops.input_park(conn, {"job_id": jid, "run_id": run_id, "owner": owner, "lock_key": key, "form": park.get("form"),
                                    "evaluation": park.get("evaluation")})
    out["lock_released"] = _release_job_lock(conn, jid, owner)
    return out


# ------------------------------------------------------------------ run next
def _check_mode(mode):
    if mode not in PIPELINE_MODES:
        raise UsageError("run next/verify work in --mode run|job-board (the job pipeline never runs in %s mode)" % mode)


def _owner(run_id):
    return "%s:pipeline" % run_id


def _record(conn, run_id, kind, refs):
    now = db.now_iso()
    with db.tx(conn):
        for r in refs:
            conn.execute("INSERT INTO dispatches(run_id,kind,ref,dispatched_at) VALUES(?,?,?,?)", (run_id, kind, r, now))


def _dispatched(conn, run_id, kind):
    return {r["ref"] for r in conn.execute("SELECT ref FROM dispatches WHERE run_id=? AND kind=?", (run_id, kind))}


def _unconfirm_stuck(conn, run_id):
    """APPLYING jobs with no live job lock: their submit state is unknown, so they become UNCONFIRMED (never requeued)."""
    done, failed = [], []
    for it in auditmod.stuck_applying(conn):
        jid = it["job_id"]
        try:
            r = ops.app_record(conn, {"job_id": jid, "result": "UNCONFIRMED", "run_id": run_id, "reason": STUCK_REASON})
        except UsageError as exc:
            failed.append({"job_id": jid, "error": str(exc)})
            continue
        if r.get("recorded") and _stored_status(conn, jid)[0] == "UNCONFIRMED":
            done.append(jid)
        else:
            failed.append({"job_id": jid, "error": r.get("reason") or r.get("code") or "status still %s" % _stored_status(conn, jid)[0]})
    return done, failed


def _backlog(conn, run_id):
    seen = _dispatched(conn, run_id, "job")
    ids = []
    for status, extra in (("QUALIFIED", " AND COALESCE(application_status,'')=''"), ("NEW", " AND COALESCE(origin,'board')='board'")):
        for r in conn.execute("SELECT job_id FROM opportunities WHERE status=?%s ORDER BY created_at, job_id" % extra, (status,)):
            if r["job_id"] not in seen:
                ids.append(r["job_id"])
    return ids


def _source_unit(conn, row, default_terms, remaining, lock_key):
    out = ops._next_payload(conn, row, default_terms, remaining)
    return {"action": "source", "source": out["source"], "kind": row["kind"], "last_page": out["last_page"], "resumed": out["resumed"],
            "search_terms": out["search_terms"], "queries": out["queries"], "resume": out["resume"], "country_scope": out["country_scope"], "remaining": remaining, "lock_key": lock_key}


def _excluded_sources(conn, run_id):
    """Sources this run must never serve again: parked (dry or no progress) in this run, or dispatched MAX_SOURCE_DISPATCHES times."""
    out = {r["source_id"] for r in conn.execute("SELECT source_id FROM run_source_stats WHERE run_id=? AND parked=1", (run_id,))}
    out |= {r["ref"] for r in conn.execute("SELECT ref FROM dispatches WHERE run_id=? AND kind='source' GROUP BY ref HAVING count(*)>=?",
                                           (run_id, MAX_SOURCE_DISPATCHES))}
    return out


def _resume_source(conn, run_id, terms, excluded):
    """A source this run still holds (re-claimed by `run verify` after a dispatch that left it in_progress), unless it was parked."""
    owner = _owner(run_id)
    for r in conn.execute("SELECT s.*, l.key lock_key FROM locks l JOIN sources s ON l.key='source:'||s.id "
                          "WHERE l.owner=? AND l.expires_at>? AND s.status='in_progress' ORDER BY s.seq, s.id", (owner, db.now_iso())).fetchall():
        if r["id"] in excluded:
            continue
        ops.lock_claim(conn, r["lock_key"], ops.SOURCE_LOCK_TTL, owner)
        return _source_unit(conn, r, terms, 0, r["lock_key"])
    return None


def _country_unit(ctx, run_id, locality):
    conn = ctx.conn
    try:
        prof = _profile(ctx)
        home = rules.home_from_profile(prof, localitymod.country_subregions(ctx.registry_dir), localitymod.country_regions(ctx.registry_dir))
    except (OSError, ValueError):
        home = {"iso2": None, "region": None}
    seen = _dispatched(conn, run_id, "country")
    cands = [c for c in ops.coverage_status(conn, None, None, locality)["countries"] if c["status"] in ("not_started", "in_progress") and c["iso2"] not in seen]

    def rank(c):
        if home["iso2"] and c["iso2"] == home["iso2"]:
            return 0
        return 1 if home["region"] and (c["region"] or "").lower() == home["region"] else 2
    cands.sort(key=rank)  # stable: ISO order inside a rank
    boards = [ops._src(r) for r in conn.execute("SELECT * FROM sources WHERE kind='job_board' AND status NOT IN ('blocked','skipped') ORDER BY seq, id")]
    for c in cands:
        reg = (c["region"] or "").lower()
        pick = next((s for s in boards if (s["region"] or "").lower() == reg and reg and (not s["country"] or s["country"].upper() == c["iso2"])), None)
        if pick is None:
            pick = next((s for s in boards if (s["region"] or "").lower() == "global" and not s["country"]), None)
        if pick is None:
            continue
        row = conn.execute("SELECT portals_json FROM countries WHERE iso2=?", (c["iso2"],)).fetchone()
        return {"action": "country", "country": c["iso2"], "country_name": c["name"], "country_status": c["status"], "source": pick,
                "national_portals": db.jload(row["portals_json"], []) if row else []}
    return None


def next_unit(ctx, mode, run_id):
    _check_mode(mode)
    conn = ctx.conn
    run_id = _s(run_id)
    if not run_id:
        raise UsageError("--run-id is required")
    extra = {}
    if not conn.execute("SELECT 1 FROM dispatches WHERE run_id=? AND kind='reset'", (run_id,)).fetchone():
        done, failed = _unconfirm_stuck(conn, run_id)
        _record(conn, run_id, "reset", ["stuck_applying"])
        extra["unconfirmed_stuck"] = done
        if failed:
            extra["unconfirmed_failed"] = failed
    ids = _backlog(conn, run_id)
    if ids:
        batch = ids[:MAX_BACKLOG_BATCH]
        _record(conn, run_id, "job", batch)
        out = {"action": "job", "job_ids": batch, "backlog_remaining": len(ids) - len(batch)}
        out.update(extra)
        return out
    terms = registry.default_search_terms(ctx.registry_dir)
    locality = _locality(ctx)
    excluded = _excluded_sources(conn, run_id)
    unit = _resume_source(conn, run_id, terms, excluded)
    locked = 0
    if unit is None:
        for kind in SOURCE_KINDS:
            r = ops.source_claim_next(conn, kind, _owner(run_id), ops.SOURCE_LOCK_TTL, terms, False, locality, exclude=excluded)
            if r.get("found"):
                unit = {"action": "source", "source": r["source"], "kind": kind, "last_page": r["last_page"], "resumed": r["resumed"],
                        "search_terms": r["search_terms"], "queries": r["queries"], "resume": r["resume"], "country_scope": r["country_scope"],
                        "remaining": r["remaining"], "lock_key": r["lock_key"]}
                break
            locked += r.get("in_flight", 0)
    if unit is not None:
        _record(conn, run_id, "source", [unit["source"]["id"]])
        unit.update(extra)
        return unit
    unit = _country_unit(ctx, run_id, locality)
    if unit is not None:
        _record(conn, run_id, "country", [unit["country"]])
        unit.update(extra)
        return unit
    out = {"action": "done", "locked_sources": locked, "parked_sources": sorted(excluded)}
    out.update(extra)
    return out


# ------------------------------------------------------------------ run verify
def _count(v):
    n = _num(v)
    return int(n) if n is not None and n >= 0 else 0


def _check_job(conn, jid, claim):
    """(job summary, discrepancies) for one job, comparing the DB with what the agent claimed (claim may be None)."""
    d = []
    got = ops.opp_get(conn, jid)
    if not got.get("found"):
        return {"job_id": jid, "status": None, "application_status": None}, [{"job_id": jid, "code": "UNKNOWN_JOB", "detail": "job id not in the database"}]
    o = got["opportunity"]
    status, astat = o["status"], o["application_status"]
    apps = got["applications"]
    if status == "APPLYING":
        d.append({"job_id": jid, "code": "STILL_APPLYING", "detail": "job is still APPLYING after the dispatch returned"})
    if claim is not None:
        res = _s(claim.get("result")).upper()
        code = _s(claim.get("code"))
        if res == "SUBMITTED":
            sub = [a for a in apps if a["result"] == "SUBMITTED"]
            if not sub:
                d.append({"job_id": jid, "code": "SUBMITTED_NOT_RECORDED", "detail": "summary says SUBMITTED but no SUBMITTED application is recorded (db: %s/%s)" % (status, astat)})
            elif not any(_s(a.get("confirmation_evidence")) for a in sub):
                d.append({"job_id": jid, "code": "SUBMITTED_WITHOUT_EVIDENCE", "detail": "SUBMITTED application has no confirmation evidence"})
            elif status != "APPLIED":
                d.append({"job_id": jid, "code": "STATUS_MISMATCH", "detail": "summary SUBMITTED, db status %s/%s" % (status, astat)})
        elif res == "UNCONFIRMED":
            if status != "UNCONFIRMED" and astat != "UNCONFIRMED":
                d.append({"job_id": jid, "code": "STATUS_MISMATCH", "detail": "summary UNCONFIRMED, db status %s/%s" % (status, astat)})
        elif res == "NEEDS_INPUT":
            if status != "NEEDS_INPUT":
                d.append({"job_id": jid, "code": "STATUS_MISMATCH", "detail": "summary NEEDS_INPUT, db status %s/%s" % (status, astat)})
        elif res == "FAILED":
            if status == "APPLIED" or (astat != "FAILED" and not any(a["result"] == "FAILED" for a in apps)):
                d.append({"job_id": jid, "code": "STATUS_MISMATCH", "detail": "summary FAILED, db status %s/%s" % (status, astat)})
        elif res == "SKIPPED":
            transient = code in ops.TRANSIENT_CODES and status not in ("APPLIED", "UNCONFIRMED")
            if status != "SKIPPED" and not transient:
                d.append({"job_id": jid, "code": "STATUS_MISMATCH", "detail": "summary SKIPPED, db status %s/%s" % (status, astat)})
        else:
            d.append({"job_id": jid, "code": "UNKNOWN_RESULT", "detail": "summary result %r is not SUBMITTED|UNCONFIRMED|NEEDS_INPUT|FAILED|SKIPPED" % claim.get("result")})
    return {"job_id": jid, "status": status, "application_status": astat}, d


def _stats_row(conn, run_id, sid):
    r = conn.execute("SELECT * FROM run_source_stats WHERE run_id=? AND source_id=?", (run_id, sid)).fetchone()
    return (r["consecutive_without_qualified"], bool(r["parked"]), r["no_progress"], r["park_reason"], r["platform_excluded_seen"]) if r else (0, False, 0, None, 0)


def _save_stats(conn, run_id, sid, count, parked, no_progress, park_reason, platform_excluded_seen):
    with db.tx(conn):
        conn.execute("INSERT INTO run_source_stats(run_id,source_id,consecutive_without_qualified,parked,updated_at,no_progress,park_reason,"
                     "platform_excluded_seen) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(run_id,source_id) DO UPDATE SET "
                     "consecutive_without_qualified=excluded.consecutive_without_qualified, parked=excluded.parked, updated_at=excluded.updated_at, "
                     "no_progress=excluded.no_progress, park_reason=excluded.park_reason, platform_excluded_seen=excluded.platform_excluded_seen",
                     (run_id, sid, count, 1 if parked else 0, db.now_iso(), no_progress, park_reason, platform_excluded_seen))


def _platform_excluded_count(conn, run_id, sid):
    """How many SKIPPED_EXCLUDED_PLATFORM listings have been recorded for this source in this run so far
    (cumulative, not just this dispatch): a deterministic count from skipped_items, never the agent's own
    self-reported totals, so a platform-excluded listing can never consume the dry/no-progress budget."""
    row = conn.execute("SELECT COUNT(*) AS n FROM skipped_items WHERE run_id=? AND source_id=? AND code='SKIPPED_EXCLUDED_PLATFORM'",
                        (run_id, sid)).fetchone()
    return row["n"] if row else 0


def _page(v):
    n = _num(v)
    return int(n) if n is not None else None


def _manage_source(conn, run_id, sid, summary, unit):
    """Source-unit bookkeeping: dry counting, no-progress counting, parking, release/re-claim. Returns the `source` output object."""
    owner = _owner(run_id)
    got = ops.source_get(conn, sid)
    if not got.get("found"):
        return {"id": sid, "status": None, "last_page": None, "parked": False, "error": "unknown source id"}
    s = got["source"]
    count, parked, no_progress, park_reason, plat_seen = _stats_row(conn, run_id, sid)
    plat_total = _platform_excluded_count(conn, run_id, sid)
    plat_delta = max(0, plat_total - plat_seen)  # excluded-platform listings this dispatch recorded: never dry/no-progress budget
    tail = summary.get("consecutive_without_qualified")
    if _count(summary.get("qualified")) > 0:
        count = max(0, _count(tail) - plat_delta)  # the listings since the last QUALIFIED one in this dispatch
    else:
        count += max(0, _count(tail if tail is not None else summary.get("listings_handled")) - plat_delta)
    # page progress only when the unit (as `run next` returned it) says where the dispatch started
    advanced = "last_page" in unit and s["last_page"] is not None and s["last_page"] != _page(unit.get("last_page"))
    handled = max(0, _count(summary.get("listings_handled")) - plat_delta)
    if handled > 0 or advanced or s["status"] in ("done", "skipped", "blocked"):
        no_progress = 0
    else:
        no_progress += 1
    out = {"id": sid, "status": s["status"], "last_page": s["last_page"], "parked": parked, "consecutive_without_qualified": count,
           "no_progress": no_progress}
    if s["status"] in ("done", "skipped", "blocked"):
        out["release"] = ops.source_release(conn, sid, owner)
        parked, park_reason = False, None
    elif parked:
        pass  # parked earlier in this run: keep the long lock; `run next` never serves it again in this run
    elif count >= DRY_SOURCE_LIMIT or no_progress >= NO_PROGRESS_LIMIT:
        out["park"] = ops.lock_claim(conn, ops.source_lock_key(sid), DRY_PARK_TTL, owner)
        parked, park_reason = True, ("dry" if count >= DRY_SOURCE_LIMIT else "no_progress")
        out["parked_until"] = ops.source_park(conn, sid, park_reason)  # cross-run: not served again until it passes
    else:
        out["reclaim"] = ops.lock_claim(conn, ops.source_lock_key(sid), ops.SOURCE_LOCK_TTL, owner)
    out["parked"] = parked
    if park_reason:
        out["park_reason"] = park_reason
    _save_stats(conn, run_id, sid, count, parked, no_progress, park_reason, plat_total)
    return out


def _country_source(conn, run_id, sid, unit):
    """Country unit: the board is only the search tool. Never touch its lock; undo any status/last_page change the agent made
    (a `done` board used for a country pass stays done), unless another run holds the board (its own source work moved it), or the
    agent marked it skipped/blocked (a real access problem). Returns (source output, discrepancies)."""
    got = ops.source_get(conn, sid)
    if not got.get("found"):
        return {"id": sid, "status": None, "last_page": None, "parked": False, "error": "unknown source id"}, []
    s = got["source"]
    disp = unit.get("source") if isinstance(unit.get("source"), dict) else {}
    st0, lp0 = _s(disp.get("status")), _page(disp.get("last_page"))
    out = {"id": sid, "status": s["status"], "last_page": s["last_page"], "parked": False}
    d = []
    prefix = "%s:" % run_id
    other = conn.execute("SELECT 1 FROM locks WHERE key=? AND expires_at>? AND substr(owner,1,?)<>?",
                         (ops.source_lock_key(sid), db.now_iso(), len(prefix), prefix)).fetchone()
    if (st0 in ops.SOURCE_STATUS and "last_page" in disp and not other and (s["status"] != st0 or s["last_page"] != lp0)
            and s["status"] not in ("skipped", "blocked")):
        r = ops.source_update(conn, sid, st0, last_page=lp0 if lp0 is not None else s["last_page"])
        if lp0 is None and s["last_page"] is not None:  # source_update keeps the current page when given None: clear it explicitly
            with db.tx(conn):
                conn.execute("UPDATE sources SET last_page=NULL WHERE id=?", (sid,))
        d.append({"job_id": None, "source_id": sid, "code": "COUNTRY_UNIT_CHANGED_SOURCE",
                  "detail": "country unit changed board %s from %s/%s to %s/%s; restored" % (sid, st0, lp0, s["status"], s["last_page"])})
        out.update({"status": r.get("status"), "last_page": lp0, "restored": True})
    return out, d


def verify(ctx, mode, run_id, j):
    _check_mode(mode)
    conn = ctx.conn
    run_id = _s(run_id)
    if not run_id:
        raise UsageError("--run-id is required")
    unit, summary = _dict(j, "unit"), _dict(j, "summary")
    claims = {}
    order = []
    for it in summary.get("jobs") or []:
        if isinstance(it, dict) and _s(it.get("job_id")):
            claims[_s(it["job_id"])] = it
            order.append(_s(it["job_id"]))
    for jid in unit.get("job_ids") or []:
        if _s(jid) and _s(jid) not in order:
            order.append(_s(jid))
    prefix = "%s:" % run_id
    for r in conn.execute("SELECT o.job_id FROM opportunities o WHERE o.status='APPLYING' AND ("
                          "EXISTS (SELECT 1 FROM locks l WHERE l.key='job:'||o.job_id AND substr(l.owner,1,?)=?) OR "
                          "EXISTS (SELECT 1 FROM dispatches d WHERE d.run_id=? AND d.kind='applying' AND d.ref=o.job_id)) ORDER BY o.job_id",
                          (len(prefix), prefix, run_id)).fetchall():
        if r["job_id"] not in order:
            order.append(r["job_id"])  # left APPLYING by this run but not listed by the agent
    jobs, disc = [], []
    for jid in order:
        info, d = _check_job(conn, jid, claims.get(jid))
        jobs.append(info)
        disc.extend(d)
    no_mail = ops.mode_forbids(mode, "send_email")
    ids = [i["job_id"] for i in jobs if i["status"] is not None]
    cands = set() if no_mail else {c["job_id"] for c in ops.opp_outreach_candidates(conn, len(ids) or 1, job_ids=ids)["candidates"]}
    outreach = []
    for info in jobs:
        info["outreach_candidate"] = info["job_id"] in cands
        if info["outreach_candidate"] and (info["application_status"] == "SUBMITTED" or (info["status"] == "QUALIFIED" and not info["application_status"])):
            outreach.append(info["job_id"])
    action = unit.get("action")
    sid = _s((unit.get("source") or {}).get("id")) if isinstance(unit.get("source"), dict) else ""
    sid = sid or _s(summary.get("source_id"))
    source = None
    if sid and action == "source":
        source = _manage_source(conn, run_id, sid, summary, unit)
    elif sid and action == "country":
        source, d = _country_source(conn, run_id, sid, unit)
        disc.extend(d)
    pending = [i["job_id"] for i in jobs if i["status"] in ("QUALIFIED", "NEW") and not i["application_status"] and i["job_id"] not in claims]
    cp = ops.checkpoint_save(conn, {"mode": mode, "run_id": run_id, "phase": "job_pipeline", "source_id": sid or None,
                                    "country": unit.get("country"), "page": (source or {}).get("last_page"),
                                    "next_action": summary.get("next_action"), "pending": pending, "unit_action": action})
    line = "listings %d, qualified %d, applied %d" % (_count(summary.get("listings_handled")), _count(summary.get("qualified")), _count(summary.get("submitted")))
    return {"discrepancies": disc, "jobs": jobs, "outreach_job_ids": outreach, "source": source, "line": line, "checkpoint_id": cp["checkpoint_id"]}


# ------------------------------------------------------------------ run finish
def release_run_sources(conn, run_id):
    """Release every source lock whose owner starts with '<run_id>:' (parked sources). Returns the source ids."""
    prefix = "%s:" % run_id
    ids = []
    with db.tx(conn):
        for r in conn.execute("SELECT key FROM locks WHERE key LIKE 'source:%' AND substr(owner,1,?)=?", (len(prefix), prefix)).fetchall():
            conn.execute("DELETE FROM locks WHERE key=?", (r["key"],))
            ids.append(r["key"][len("source:"):])
    return ids
