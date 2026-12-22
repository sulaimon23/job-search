"""Compound commands built on the existing ops/rules/cv functions: `job qualify|start-apply|finish` (one job) and
`run next|verify` (orchestrator scheduling). They perform the same sequences the agent prompts describe, deterministically."""
import datetime
import math
import re
import time

from . import audit as auditmod
from . import cv as cvmod
from . import feeds, screen, triage
from . import db, fx as fxmod, locality as localitymod, ops, registry, roles as roles_mod, rules
from . import watch as watchmod
from .paths import UsageError

BACKLOG_UNITS_PER_SOURCE = 2  # stored jobs sent to the browser between two source searches: unsearched sites always get a turn
TRIAGE_WEIGHT = 0.5  # a triage unit opens no browser and takes about half as long: four of them in a row also end with a source search
SCREEN_BUDGET_S = 60  # seconds one `run next` may spend reading stored vacancies over HTTP, less what the feeds took
SCREEN_MIN_S = 20  # but at least this long, so that stored jobs move on while feeds are being read
DRY_SOURCE_LIMIT = 30
DRY_PARK_TTL = 14400
NO_PROGRESS_LIMIT = 2  # consecutive source dispatches with no listing handled and no page advanced -> parked for the run
NOTHING_NEW_QUERIES = 3  # a search unit that tried this many queries and met no unknown listing: the source is done until its refresh
COUNTRY_REFRESH_DAYS = 30  # a searched country is not searched again for this long
COUNTRY_TRIES = 2  # nor one that was dispatched this often in that time without recording any coverage
MAX_SOURCE_DISPATCHES = 20  # hard cap per (run, source): `run next` always terminates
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


def _evidence_text(conn, opp, post_text=""):
    """What a location restriction may be quoted from: the stored post (or, only when none is stored, the post text the agent
    read on the page), the stored location line, and the labels of the application form captured for this job."""
    parts = [opp["title"], _s(opp["description"]) or _s(post_text), opp["location"]]
    snap = conn.execute("SELECT form_json FROM form_snapshots WHERE job_id=?", (opp["job_id"],)).fetchone()
    form = db.jload(snap["form_json"], {}) if snap else {}
    for f in (form.get("fields") or []) if isinstance(form, dict) else []:
        if isinstance(f, dict):
            parts += [f.get("label")] + [str(o) for o in (f.get("options") or [])]
    return "\n".join(_s(x) for x in parts if _s(x))


def evidence_for(conn, opp):
    """_evidence_text, or "" when no post is stored: then no quote can be checked and none counts."""
    return _evidence_text(conn, opp) if _has_post(opp) else ""


def _has_post(opp, post_text=""):
    return bool(_s(opp["description"]) or _s(post_text))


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
    post_text = _s(j.get("post_text"))
    if isinstance(ev_in.get("geo"), dict):
        # checked by code, not trusted: a restriction the post does not state never rejects the job
        ev_in["geo"], notes = rules.verify_geo_evidence(ev_in["geo"], _evidence_text(conn, opp, post_text) if _has_post(opp, post_text) else "")
        j = dict(j, geo=ev_in["geo"])
    else:
        notes = []
    ev = rules.evaluate(ev_in, prof, registry.load_excluded(ctx.registry_dir), _fx_fn(ctx),
                        localitymod.country_regions(ctx.registry_dir), localitymod.country_subregions(ctx.registry_dir))
    facts = derive_facts(j, ev)
    if post_text and not _s(opp["description"]):
        facts["description"] = post_text  # kept, so the same check can be repeated later without opening the page again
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
    out["stored"] = {k: v for k, v in facts.items() if k != "description"}
    if notes:
        out["ignored_restrictions"] = notes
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
    barred = ops.excluded_opp(conn, opp, *rules.norm_urls(j.get("urls")))
    if barred:
        p = _skip_base(opp, jid, run_id)
        p.update({"code": "SKIPPED_DO_NOT_CONTACT", "phase": "application", "owner": owner, "lock_key": key, "reason": barred})
        return {"proceed": False, "code": p["code"], "reason": barred, "lock_key": key, "skip": ops.skip_record(conn, p), "job": ops.opp_get(conn, jid)}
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
            other = None if why else ops.applying_elsewhere(conn, jid, opp, chain)
            if other:
                why = "the same vacancy is being applied to right now as job %s" % other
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
    return dict({"proceed": True, "code": None, "reason": None, "lock_key": key, "job": triage.job_brief(conn, jid)}, **_prepared(ctx, jid))


def _cv_of(ctx, opp, prof):
    name = _s(opp["cv_selected"])
    if not name:
        r = cvmod.select({"title": opp["title"] or "", "description": opp["description"] or ""}, ctx.workspace, profile=prof)
        return {"filename": r["filename"], "path": r["path"], "available": r["available"]}
    info = cvmod.check_cv_file(ctx.workspace, name)
    return {"filename": name, "path": info["path"], "available": bool(info["exists"] and info["valid_pdf"])}


def _sheet(ev, cv):
    """The evaluated form as a fill sheet: what to type or pick, what to write from the CV, what to leave empty."""
    fill, write, blank = [], [], []
    for f in ev["form_fields"]:
        if f.get("status") == "answered":
            item = {"label": f["label"], "kind": f["kind"], "value": cv["path"] if f.get("value") == "<CV>" else f.get("value")}
            if f.get("typeahead"):
                item["typeahead"] = True
            fill.append(item)
        elif f.get("status") == "generate":
            write.append({"label": f["label"], "kind": f["kind"], "required": f["required"], "max_words": (f.get("grounding") or {}).get("max_words", 150)})
        elif f.get("status") == "blank_optional":
            blank.append(f["label"])
    return {"fill": fill, "write": write, "leave_blank": blank}


def _prepared(ctx, jid):
    """Answers worked out from the stored copy of the form (read over HTTP), so the agent can fill in one go. The live form is
    still sent to `job form`, which has the last word."""
    conn = ctx.conn
    prof = _profile(ctx)
    opp = _opp_row(conn, jid)
    cv = _cv_of(ctx, opp, prof)
    out = {"cv": cv, "prepared": None}
    form = screen.stored_form(conn, jid)
    if form:
        ev = screen.evaluate_form(screen.form_context(conn, opp, form), prof)
        if ev["decision"] == "proceed":
            out["prepared"] = _sheet(ev, cv)
    return out


# ------------------------------------------------------------------ job form
def _wrong_page(ctx, jid, run_id, owner, opp, url):
    """The last check before anything is typed, on the address the form is REALLY at: a board post often leads somewhere else, to
    an excluded platform, an excluded employer, or a vacancy already applied to under another link. Records the skip, or None."""
    conn = ctx.conn
    if not re.match(r"^https?://", url, re.I):
        raise UsageError("url (the address of the page the form is on, as the browser shows it) is required")
    hit = rules.check_platform([url], registry.load_excluded(ctx.registry_dir))
    with db.tx(conn):
        dup = ops.dedupe_application(conn, {"job_id": jid, "job_url": opp["job_url"], "application_url": url, "original_employer_url": opp["original_employer_url"],
                                            "employer": opp["employer"], "title": opp["title"], "ats_req_id": opp["ats_req_id"], "country": opp["country"],
                                            "location": opp["location"]})
        other = ops.applying_elsewhere(conn, jid, opp, [url])
        if not (hit or dup["duplicate"] or other):
            ops.persist_chain_keys(conn, jid, [url])  # from here on every other link to this vacancy finds this application
    barred = ops.excluded_opp(conn, opp, url)
    if hit:
        code, why = "SKIPPED_EXCLUDED_PLATFORM", "excluded platform host %s (%s)" % (hit[0]["host"], hit[0]["platform"])
    elif barred:
        code, why = "SKIPPED_DO_NOT_CONTACT", barred
    elif dup["duplicate"]:
        code, why = "SKIPPED_DUPLICATE_APPLICATION", "this vacancy already has an application (job %s)" % dup["matches"][0]["job_id"]
    elif other:
        code, why = "SKIPPED_DUPLICATE_APPLICATION", "the same vacancy is being applied to right now as job %s" % other
    else:
        return None
    p = _skip_base(opp, jid, run_id, url)
    p.update({"code": code, "phase": "application", "owner": owner, "lock_key": _lock_key(jid), "reason": why})
    ops.skip_record(conn, p)
    return {"decision": "stop", "result": "skipped", "code": code, "reason": why, "lock_released": _release_job_lock(conn, jid, owner),
            "next": "this job is finished and recorded: do not submit, hand back"}


def live_form(ctx, mode, j):
    """`job form`: judge the form the agent reads on the live page. Answers with a fill sheet, or records the outcome itself
    (parked for the user's answer, or skipped), releases the lock and says stop. ``uncovered``: labels from ``write`` that the
    CV does not answer truthfully; a required one parks the job."""
    if ops.mode_forbids(mode, "formal_application"):
        return ops.forbidden_result(mode, "formal_application")
    conn = ctx.conn
    _need(j, "job_id", "run_id", "owner")
    jid, run_id, owner = _s(j["job_id"]), _s(j["run_id"]), _s(j["owner"])
    opp = _opp_row(conn, jid)
    lk = conn.execute("SELECT owner FROM locks WHERE key=? AND expires_at>?", (_lock_key(jid), db.now_iso())).fetchone()
    if opp["status"] != "APPLYING" or not lk or lk["owner"] != owner:
        return {"decision": "stop", "result": "not_yours", "reason": "job is %s and its lock is %s: run `job start-apply` first"
                % (opp["status"], "held by %s" % lk["owner"] if lk else "free")}
    ended = _wrong_page(ctx, jid, run_id, owner, opp, _s(j.get("url")))
    if ended:
        return ended
    form = _dict(j, "form")
    if not isinstance(form.get("fields"), list) or not form["fields"]:
        raise UsageError("form.fields (the fields read on the live page) is required")
    prof = _profile(ctx)
    form = {"fields": form["fields"]}
    if isinstance(j.get("uncovered"), list) and j["uncovered"]:
        form["uncovered"] = [_s(x) for x in j["uncovered"] if _s(x)]
    r = screen.settle(conn, prof, run_id, opp, form, owner, _lock_key(jid), live=True)
    ev = r["evaluation"]
    if r["form"] != "ready":
        out = {"decision": "stop", "result": r["form"], "code": r.get("code"), "reason": _s("; ".join(r.get("reasons") or []))[:400]}
        if r.get("question_keys"):
            out["question_keys"] = r["question_keys"]
        out["lock_released"] = _release_job_lock(conn, jid, owner)
        out["next"] = "this job is finished and recorded: do not submit, hand back"
        return out
    sheet = _sheet(ev, _cv_of(ctx, opp, prof))
    form["answers"] = [{"label": f["label"], "value": f.get("value"), "source": f.get("source")} for f in ev["form_fields"] if f.get("status") == "answered"]
    screen.save_form(conn, jid, form, run_id, "live")
    return dict({"decision": "fill"}, **sheet)


def _with_form_answers(conn, jid, app):
    """The application record lists every answer sent: those of the last `job form`, plus what the agent adds (its own texts)."""
    given = [a for a in app.get("answers") or [] if isinstance(a, dict)] if isinstance(app.get("answers"), list) else None
    form = screen.stored_form(conn, jid)
    if app.get("answers") is not None and given is None or not form or form.get("via") != "live":
        return app
    have = {rules.norm_label(a.get("label") or "") for a in given or []}
    return dict(app, answers=[a for a in form.get("answers") or [] if rules.norm_label(a["label"]) not in have] + (given or []))


PLACE_CODES = ("SKIPPED_GEO_RESTRICTED", "SKIPPED_WORK_AUTH_REQUIRED")


def unverified_place_skip(code, profile):
    """"Could not confirm the location" is never an agent's reason to drop a job while ``apply_if_geo_unverified`` is on, in any
    phase, stored job or not. Returns the refusal, or None. (The program's own verdicts do not pass through here.)"""
    if code != "SKIPPED_GEO_UNVERIFIED" or not rules.geo_lenient(profile):
        return None
    return {"recorded": False, "code": "UNVERIFIED_IS_NOT_A_SKIP",
            "reason": "an unconfirmed location never skips a job: work_preferences.apply_if_geo_unverified is on",
            "next": "keep the job: store it if it is not stored yet, otherwise continue with it"}


def unproven_place_skip(conn, jid, code, phase, quote):
    """A stored job is never rejected for its location on an agent's word: the skip needs ``quote``, a sentence that is in the
    stored post or on the captured form. Returns the refusal, or None when the skip may be recorded."""
    if code not in PLACE_CODES or _s(phase or "application").lower() not in ("qualification", "application"):
        return None
    row = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    if not row:
        return None
    opp = db.rd(row)
    if _s(quote) and rules.quote_in_text(quote, _evidence_text(conn, opp)):
        return None
    if not _has_post(opp) and screen.stored_form(conn, jid) is None:
        return None  # nothing stored to check against
    return {"recorded": False, "code": "PLACE_NOT_PROVEN", "job_id": jid,
            "reason": "%s needs `quote`: the sentence of the post or the form question that says so, word for word; it was not found there" % code,
            "next": "a country on a listing is not a restriction: continue with this job (its form is judged by `job form`)"}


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
        j = dict(j, app=_with_form_answers(conn, jid, _dict(j, "app")))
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
        refused = (unverified_place_skip(_s(sk["code"]), _profile(ctx))
                   or unproven_place_skip(conn, jid, _s(sk["code"]), sk.get("phase"), sk.get("quote")))
        if refused:
            return dict(refused, lock_released=False)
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


def _selection(ctx):
    try:
        return cvmod.load_selection(ctx.workspace)
    except (OSError, ValueError):
        return None


def _software_candidate(ctx, sel=None):
    """cv.title_off_discipline is written for software titles ("names no engineering role" ends a job): it is only applied to a
    candidate who has a software role. For anyone else the title alone never decides; the description is judged by the triage agent."""
    try:
        return roles_mod.is_software(_profile(ctx), sel)
    except (OSError, ValueError):
        return True


def _title_score(title, sel):
    """Best CV score of a title alone (0 when cv-selection.json is unusable): how squarely the vacancy sits in the user's field."""
    try:
        scores, _d = cvmod.score_cvs(title or "", "", None, selection=sel)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0.0
    return max(scores.values()) if scores else 0.0


TRIAGE_NOTE = "decided from the title alone, no browser used; if it is your field add it to cv-selection.json and run `requalify`"


def _triage_backlog(ctx, run_id, sel):
    """Skip stored NEW jobs whose title alone puts them outside every CV (cv.title_off_discipline), without a browser agent:
    a "Staff Security Engineer" stored by a prefetch crawl must not cost a dispatch to be told it is not a frontend role.
    Only jobs no agent has scored yet (empty technical_fit) are judged. Returns the skipped jobs."""
    if sel is None or not _software_candidate(ctx, sel):
        return []
    out = []
    rows = ctx.conn.execute("SELECT job_id, title, employer, job_url, application_url, source_id, country FROM opportunities WHERE status='NEW' "
                            "AND COALESCE(origin,'board')='board' AND COALESCE(technical_fit,'')='' ORDER BY created_at, job_id").fetchall()
    for r in rows:
        why = cvmod.title_off_discipline(r["title"], sel)
        if not why:
            continue
        ops.skip_record(ctx.conn, {"job_id": r["job_id"], "run_id": run_id, "url": r["job_url"] or r["application_url"] or "",
                                   "employer": r["employer"], "title": r["title"], "source_id": r["source_id"], "country": r["country"],
                                   "code": "SKIPPED_TECHNICAL_MISMATCH", "phase": "qualification",
                                   "reason": "title %r matches no CV category or keyword and %s (%s)" % (r["title"], why, TRIAGE_NOTE)})
        out.append({"job_id": r["job_id"], "title": r["title"], "employer": r["employer"], "why": why})
    return out


def requalify_titles(ctx, dry_run=False):
    """`requalify` companion: jobs skipped from their title alone (prefetch or backlog triage) are re-judged against the
    CURRENT cv-selection.json and go back to NEW when a CV now covers the title. A job an agent scored is never touched."""
    sel = _selection(ctx)
    if sel is None or not _software_candidate(ctx, sel):
        return []
    conn = ctx.conn
    out = []
    rows = conn.execute(
        "SELECT o.*, (SELECT code FROM skipped_items si WHERE si.job_id=o.job_id ORDER BY si.id DESC LIMIT 1) AS latest_code, "
        "(SELECT reason FROM skipped_items si WHERE si.job_id=o.job_id ORDER BY si.id DESC LIMIT 1) AS latest_reason "
        "FROM opportunities o WHERE o.status='SKIPPED' AND COALESCE(o.technical_fit,'')='' ORDER BY o.job_id").fetchall()
    with db.tx(conn):
        for r in rows:
            if r["latest_code"] != "SKIPPED_TECHNICAL_MISMATCH" or "matches no CV category or keyword" not in (r["latest_reason"] or ""):
                continue
            if cvmod.title_off_discipline(r["title"], sel) or ops._live_application(conn, r["job_id"], r) or ops.excluded_opp(conn, r):
                continue
            out.append(r["job_id"])
            if not dry_run:
                conn.execute("UPDATE opportunities SET status='NEW', application_status='', updated_at=? WHERE job_id=?", (db.now_iso(), r["job_id"]))
                ops._event(conn, "", "requalify_resolved", "%s@%s" % (r["job_id"], db.now_iso()), "title now matches a CV in cv-selection.json")
    return out


def _drop_excluded_employers(conn, run_id):
    """Stored jobs of an employer the user excluded are skipped before anyone looks at them. Returns how many."""
    n = 0
    for r in conn.execute("SELECT * FROM opportunities WHERE status IN ('NEW','QUALIFIED') AND COALESCE(application_status,'')=''").fetchall():
        why = ops.excluded_opp(conn, r)
        if why and not screen.busy(conn, r["job_id"]):
            p = _skip_base(db.rd(r), r["job_id"], run_id)
            p.update({"code": "SKIPPED_DO_NOT_CONTACT", "phase": "qualification", "reason": why})
            ops.skip_record(conn, p)
            n += 1
    return n


def _drop_excluded_places(conn, run_id, locality):
    """Stored jobs located only in ``locality.excluded_countries`` are skipped before anyone looks at them. Returns how many."""
    if not locality or not locality.get("excluded"):
        return 0
    n = 0
    for r in conn.execute("SELECT * FROM opportunities WHERE status IN ('NEW','QUALIFIED') AND COALESCE(application_status,'')=''").fetchall():
        if localitymod.job_tier(locality, r["country"], r["location"]) is None and not screen.busy(conn, r["job_id"]):
            p = _skip_base(db.rd(r), r["job_id"], run_id)
            p.update({"code": "SKIPPED_GEO_RESTRICTED", "phase": "qualification",
                      "reason": "located only in an excluded country (%s)" % (r["location"] or r["country"])})
            ops.skip_record(conn, p)
            n += 1
    return n


def _drop_other_language_boards(conn, run_id, locality):
    """Stored jobs from a board in a language outside ``locality.board_languages`` are skipped unread. Returns how many."""
    if not locality or not locality.get("board_languages"):
        return 0
    n = 0
    rows = conn.execute("SELECT o.*, s.extra_json AS source_extra FROM opportunities o JOIN sources s ON s.id=o.source_id "
                        "WHERE o.status IN ('NEW','QUALIFIED') AND COALESCE(o.application_status,'')=''").fetchall()
    for r in rows:
        lang = db.jload(r["source_extra"], {}).get("language")
        if not localitymod.language_allowed(locality, lang) and not screen.busy(conn, r["job_id"]):
            p = _skip_base(db.rd(r), r["job_id"], run_id)
            p.update({"code": "SKIPPED_TECHNICAL_MISMATCH", "phase": "qualification", "reason": "from a job board in another language (%s)" % lang})
            ops.skip_record(conn, p)
            n += 1
    return n


def _job_tiers(conn, locality):
    return {r["job_id"]: localitymod.job_tier(locality, r["country"], r["location"])
            for r in conn.execute("SELECT job_id, country, location FROM opportunities WHERE status IN ('NEW','QUALIFIED')")}


def _backlog(conn, run_id, sel=None, locality=None):
    """Job ids still to handle: preferred places first; within them QUALIFIED-and-unapplied, then NEW ones, the titles closest
    to the user's CVs first."""
    seen = _dispatched(conn, run_id, "job")
    ids = [r["job_id"] for r in conn.execute("SELECT job_id FROM opportunities WHERE status='QUALIFIED' AND COALESCE(application_status,'')='' "
                                              "ORDER BY created_at, job_id") if r["job_id"] not in seen]
    new = [(r["job_id"], r["title"]) for r in conn.execute("SELECT job_id, title FROM opportunities WHERE status='NEW' AND "
                                                            "COALESCE(origin,'board')='board' ORDER BY created_at, job_id") if r["job_id"] not in seen]
    if sel is not None:
        scored = {jid: _title_score(title, sel) for jid, title in new}
        new.sort(key=lambda x: -scored[x[0]])  # stable: creation order inside a score
    tiers = _job_tiers(conn, locality)
    return sorted(ids + [jid for jid, _t in new], key=lambda j: tiers.get(j) or 0)  # stable


def _backlog_units_since_source(conn, run_id):
    """Work on stored jobs since this run last searched a source or country, in browser units (a triage unit: TRIAGE_WEIGHT of one)."""
    n = 0
    for r in conn.execute("SELECT ref FROM dispatches WHERE run_id=? AND kind='unit' ORDER BY id DESC", (run_id,)).fetchall():
        kind = r["ref"].partition(":")[0]
        if kind not in ("job", "read", "triage"):
            break
        n += TRIAGE_WEIGHT if kind == "triage" else 1
    return n


def _excluded_sources(conn, run_id):
    """Sources this run must never serve again: parked (dry or no progress) in this run, or dispatched MAX_SOURCE_DISPATCHES times."""
    out = {r["source_id"] for r in conn.execute("SELECT source_id FROM run_source_stats WHERE run_id=? AND parked=1", (run_id,))}
    out |= {r["ref"] for r in conn.execute("SELECT ref FROM dispatches WHERE run_id=? AND kind='source' GROUP BY ref HAVING count(*)>=?",
                                           (run_id, MAX_SOURCE_DISPATCHES))}
    return out


def _countries_done(conn):
    """Countries searched, or tried COUNTRY_TRIES times, within COUNTRY_REFRESH_DAYS, over all runs. "searched" in `coverage status`
    asks for two kinds of search, which an agent rarely records: on its own it served the same countries again in every run."""
    since = db.iso(db.utcnow() - datetime.timedelta(days=COUNTRY_REFRESH_DAYS))
    out = {r["country"] for r in conn.execute("SELECT DISTINCT country FROM coverage WHERE at>=?", (since,))}
    return out | {r["ref"] for r in conn.execute("SELECT ref FROM dispatches WHERE kind='country' AND dispatched_at>=? GROUP BY ref HAVING count(*)>=?",
                                                 (since, COUNTRY_TRIES))}


def _country_boards(conn, locality):
    """Boards an agent can search by country, the one used for a country longest ago first. Feeds and static listings have no such search."""
    used = {r["source_id"]: r["at"] for r in conn.execute("SELECT source_id, max(at) at FROM coverage WHERE country<>'GLOBAL' GROUP BY source_id")}
    boards = [ops._src(r) for r in conn.execute("SELECT * FROM sources WHERE kind='job_board' AND status NOT IN ('blocked','skipped') ORDER BY seq, id")
              if ops._in_locality(r, locality)]
    return sorted((b for b in boards if not b["extra"].get("feed") and not b["extra"].get("fetch")), key=lambda b: used.get(b["id"], ""))


def _country_turn(conn):
    """The last search of any run was a board search, so a country is due."""
    r = conn.execute("SELECT kind FROM dispatches WHERE kind IN ('source','country') ORDER BY id DESC LIMIT 1").fetchone()
    return bool(r) and r["kind"] == "source"


def _serves(board, iso2):
    """A board for one country, or for the part of a region its ``countries`` tag lists, is no tool for any other country."""
    tagged = board["extra"].get("countries")
    return (board["country"] or iso2).upper() == iso2 and (not tagged or iso2 in tagged)


def _country_unit(ctx, run_id, locality, held=False, preferred=False, only=()):
    conn = ctx.conn
    try:
        prof = _profile(ctx)
        home = rules.home_from_profile(prof, localitymod.country_subregions(ctx.registry_dir), localitymod.country_regions(ctx.registry_dir))
    except (OSError, ValueError):
        home = {"iso2": None, "region": None}
    seen = _dispatched(conn, run_id, "country") | _countries_done(conn)
    tried = {r["ref"]: r["at"] for r in conn.execute("SELECT ref, max(dispatched_at) at FROM dispatches WHERE kind='country' GROUP BY ref")}
    cands = [c for c in ops.coverage_status(conn, None, None, locality)["countries"] if c["status"] in ("not_started", "in_progress") and c["iso2"] not in seen]

    ordered = bool(locality and (locality.get("last") or locality.get("priority_regions")))
    if ordered:
        cands = [c for c in cands if (localitymod.country_tier(locality, c["iso2"]) == localitymod.LAST) == held]
    if preferred:
        cands = [c for c in cands if localitymod.country_tier(locality, c["iso2"]) == 0]
    positions = localitymod.country_positions(ctx.registry_dir) if ordered else {}
    if only:
        cands = [c for c in cands if c["iso2"] in only]
        positions = {iso: i for i, iso in enumerate(only)}

    def rank(c):
        if ordered:
            return localitymod.country_tier(locality, c["iso2"])
        if home["iso2"] and c["iso2"] == home["iso2"]:
            return 0
        return 1 if home["region"] and (c["region"] or "").lower() == home["region"] else 2
    cands.sort(key=lambda c: (rank(c), tried.get(c["iso2"], ""), positions.get(c["iso2"], 0)))  # stable: ISO order when unordered
    boards = _country_boards(conn, locality)
    for c in cands:
        reg = (c["region"] or "").lower()
        usable = [s for s in boards if _serves(s, c["iso2"])]
        pick = next((s for s in usable if (s["region"] or "").lower() == reg and reg), None)
        if pick is None:
            pick = next((s for s in usable if (s["region"] or "").lower() == "global"), None)
        if pick is None:
            continue
        row = conn.execute("SELECT portals_json FROM countries WHERE iso2=?", (c["iso2"],)).fetchone()
        local = registry.local_language_terms(ctx.registry_dir, c["iso2"], ctx.workspace)
        lt = {lang: v for lang, v in local.items() if localitymod.language_allowed(locality, lang)}
        # a country's national portals are in its own language; Canada's are also in English
        portals = [] if local and not lt and c["iso2"] != "CA" else (db.jload(row["portals_json"], []) if row else [])
        return {"action": "country", "country": c["iso2"], "country_name": c["name"], "country_status": c["status"], "source": pick,
                "national_portals": portals,
                **({"local_language_terms": lt} if lt else {})}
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
    _drop_excluded_employers(conn, run_id)
    _drop_excluded_places(conn, run_id, _locality(ctx))
    _drop_other_language_boards(conn, run_id, _locality(ctx))
    sel = _selection(ctx)
    triaged = _triage_backlog(ctx, run_id, sel)
    if triaged:
        extra["triaged"] = {"skipped": len(triaged), "code": "SKIPPED_TECHNICAL_MISMATCH", "sample": triaged[:5],
                            "line": "%d stored jobs skipped without a browser: the title is outside every CV (%s)"
                                    % (len(triaged), "; ".join(sorted({t["why"] for t in triaged})))}
    terms = registry.default_search_terms(ctx.registry_dir, ctx.workspace)
    locality = _locality(ctx)
    started = time.monotonic()
    read_feeds = feeds.sweep(ctx, run_id, locality)
    screen_s = max(min(SCREEN_MIN_S, SCREEN_BUDGET_S), SCREEN_BUDGET_S - (time.monotonic() - started))
    if feeds.line(read_feeds):
        extra["feeds"] = {"stored": sum(r["stored"] for r in read_feeds), "line": feeds.line(read_feeds)}
    excluded = _excluded_sources(conn, run_id)
    locked = [0]

    last_sources = {r["id"] for r in conn.execute("SELECT id, region, country FROM sources")
                    if localitymod.source_tier(locality, r["region"], r["country"]) == localitymod.LAST}

    def source_unit(held=False):
        locked[0] = 0  # may run twice in one call (dry backlog, then an emptied batch): count in-flight sources once
        unit = None
        r = ops.source_claim_next(conn, SOURCE_KINDS, _owner(run_id), ops.SOURCE_LOCK_TTL, terms, False, locality,
                                  exclude=excluded if held else excluded | last_sources)
        if r.get("found"):
            unit = {"action": "source", "source": r["source"], "kind": r["source"]["kind"], "last_page": r["last_page"], "resumed": r["resumed"],
                    "search_terms": r["search_terms"], "queries": r["queries"], "resume": r["resume"], "country_scope": r["country_scope"],
                    "remaining": r["remaining"], "lock_key": r["lock_key"]}
        else:
            locked[0] += r.get("in_flight", 0)
        if unit is not None:
            _record(conn, run_id, "source", [unit["source"]["id"]])
            _record(conn, run_id, "unit", ["source:%s" % unit["source"]["id"]])
            unit.update(extra)
            unit["unit_id"] = watchmod.start_unit(conn, run_id, "job-pipeline", "source:%s" % unit["source"]["id"])["unit_id"]
        return unit

    def backlog(held=False):
        tiers = _job_tiers(conn, locality)
        return [j for j in _backlog(conn, run_id, sel, locality) if (tiers.get(j) == localitymod.LAST) == held]

    ids = backlog()
    retired = screen.retire_hopeless(ctx, run_id, ids + backlog(True))  # the jobs kept for last are handed out by this call too
    if retired:
        extra["apply_manually"] = {"job_ids": retired, "line": "%d stored job%s moved to \"Apply manually\": the browser cannot finish %s"
                                   % (len(retired), "" if len(retired) == 1 else "s", "it" if len(retired) == 1 else "them")}
    try:
        prof = _profile(ctx)
    except (OSError, ValueError):
        prof = None
    read = screen.screen(ctx, run_id, [j for j in ids if j not in set(retired)], screen_s, prof)
    line = screen.screen_line(read)
    if line:
        extra["screened"] = {"described": read["described"], "closed": len(read["closed"]), "skipped": len(read["skipped"]), "parked": len(read["parked"]),
                             "unreadable": read["unreadable"], "not_read_yet": read["remaining"], "line": line}
    ids = backlog()

    def job_unit(jid):
        _record(conn, run_id, "job", [jid])
        _record(conn, run_id, "browser", [jid])
        _record(conn, run_id, "unit", ["job:%s" % jid])
        o = _opp_row(conn, jid)
        out = {"action": "job", "job_ids": [jid], "name": watchmod._name(o["employer"], o["title"]), "status": o["status"], "backlog_remaining": len(ids) - 1}
        out.update(extra)
        out["unit_id"] = watchmod.start_unit(conn, run_id, "job-apply", "backlog", [jid])["unit_id"]
        return out

    def country_unit(held, preferred=False, only=()):
        unit = _country_unit(ctx, run_id, locality, held, preferred, only)
        if unit is not None:
            _record(conn, run_id, "country", [unit["country"]])
            _record(conn, run_id, "unit", ["country:%s" % unit["country"]])
            unit.update(extra)
            unit["unit_id"] = watchmod.start_unit(conn, run_id, "job-pipeline", "country:%s" % unit["country"])["unit_id"]
        return unit

    def search_unit(held):
        """A board, or with ``priority_regions`` every other time one country of those regions: countries would otherwise wait
        until every stored job and board is used up, which a run never reaches. ``main_countries`` come before any board: every
        search is one of them, in the listed order, until none is due."""
        if not held and locality and locality.get("main"):
            unit = country_unit(False, only=locality["main"])
            if unit is not None:
                return unit
        if not held and locality and locality.get("priority_regions") and _country_turn(conn):
            unit = country_unit(False, preferred=True)
            if unit is not None:
                return unit
        return source_unit(held)

    def pick(ids, held):
        if ids and _backlog_units_since_source(conn, run_id) >= BACKLOG_UNITS_PER_SOURCE:
            unit = search_unit(held)
            if unit is not None:
                what = "country (%s)" % unit["country"] if unit["action"] == "country" else "source (%s)" % unit["source"]["id"]
                unit["interleaved"] = {"backlog_remaining": len(ids), "line": "searching a fresh %s before returning to the %d stored jobs"
                                                                              % (what, len(ids))}
                return unit
        state = {r["job_id"]: r for r in conn.execute("SELECT job_id, status, COALESCE(description,'')<>'' AS has_text FROM opportunities WHERE status IN ('NEW','QUALIFIED')")}
        ready = [j for j in ids if state[j]["status"] == "QUALIFIED"]
        if ready:
            return job_unit(ready[0])
        judged = _dispatched(conn, run_id, "triage")
        todo = [j for j in ids if state[j]["has_text"] and j not in judged][:triage.UNIT_JOBS]
        if todo:
            _record(conn, run_id, "triage", todo)
            _record(conn, run_id, "unit", ["triage:%d" % len(todo)])
            out = {"action": "triage", "job_ids": todo, "backlog_remaining": len(ids) - len(todo)}
            out.update(extra)
            out["unit_id"] = watchmod.start_unit(conn, run_id, "job-triage", "triage", todo)["unit_id"]
            return out
        opened = _dispatched(conn, run_id, "read")
        textless = [j for j in ids if not state[j]["has_text"] and j not in opened][:triage.READ_JOBS]
        if textless:  # pages only a browser can read: read and judged several at a time, applied to later one by one
            _record(conn, run_id, "read", textless)
            _record(conn, run_id, "unit", ["read:%d" % len(textless)])
            out = {"action": "read", "job_ids": textless, "jobs": [triage.card(conn, j) for j in textless], "backlog_remaining": len(ids) - len(textless)}
            out.update(extra)
            out["unit_id"] = watchmod.start_unit(conn, run_id, "job-pipeline", "read", textless)["unit_id"]
            return out
        unit = search_unit(held)
        if unit is not None:
            return unit
        unit = country_unit(held)
        if unit is not None:
            return unit
        return None

    unit = pick(ids, False)
    if unit is None:
        unit = pick(backlog(True), True)
    if unit is not None:
        return unit
    out = {"action": "done", "locked_sources": locked[0], "parked_sources": sorted(excluded)}
    hidden = ops.hidden_sources(conn, locality)
    if hidden:  # sources this candidate cannot use (other regions, other professions): one count, never one line per source
        out["sources_not_offered"] = {"count": len(hidden), "reason": "outside the candidate's locality or profession"}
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


def _search_finished(conn, run_id, sid, terms):
    """Why this source has nothing more to give until its refresh, or None: every query is exhausted, or the unit tried several
    queries and met no listing that was not known already (a site that ignores the search term shows the same list for each)."""
    row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
    if row["status"] != "in_progress":
        return None
    if ops.source_queries(conn, row, terms)[1]:
        return "every search exhausted"
    since = conn.execute("SELECT max(dispatched_at) FROM dispatches WHERE run_id=? AND kind='source' AND ref=?", (run_id, sid)).fetchone()[0]
    if not since:
        return None
    count = lambda sql: conn.execute(sql, (sid, since)).fetchone()[0]  # noqa: E731
    tried = count("SELECT count(*) FROM source_progress WHERE source_id=? AND updated_at>=?")
    if tried >= NOTHING_NEW_QUERIES and not count("SELECT count(*) FROM opportunities WHERE source_id=? AND created_at>=?") \
            and not count("SELECT count(*) FROM skipped_items WHERE source_id=? AND created_at>=?"):
        return "%d searches in a row showed no new listing" % tried
    return None


def _manage_source(conn, run_id, sid, summary, unit, terms=None):
    """Source-unit bookkeeping: dry counting, no-progress counting, parking, release. Returns the `source` output object."""
    owner = _owner(run_id)
    got = ops.source_get(conn, sid)
    if not got.get("found"):
        return {"id": sid, "status": None, "last_page": None, "parked": False, "error": "unknown source id"}
    ended = _search_finished(conn, run_id, sid, terms)
    if ended:
        ops.source_update(conn, sid, "done", note=ended, run_id=run_id)
        got = ops.source_get(conn, sid)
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
    else:  # its page is saved: every other source that is due gets its turn before this one continues
        out["release"] = ops.source_release(conn, sid, owner)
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
        source = _manage_source(conn, run_id, sid, summary, unit, registry.default_search_terms(ctx.registry_dir, ctx.workspace))
    elif sid and action == "country":
        source, d = _country_source(conn, run_id, sid, unit)
        disc.extend(d)
    pending = [i["job_id"] for i in jobs if i["status"] in ("QUALIFIED", "NEW") and not i["application_status"] and i["job_id"] not in claims]
    cp = ops.checkpoint_save(conn, {"mode": mode, "run_id": run_id, "phase": "job_pipeline", "source_id": sid or None,
                                    "country": unit.get("country"), "page": (source or {}).get("last_page"),
                                    "next_action": summary.get("next_action"), "pending": pending, "unit_action": action})
    line = "listings %d, qualified %d, applied %d" % (_count(summary.get("listings_handled")), _count(summary.get("qualified")), _count(summary.get("submitted")))
    totals = watchmod.run_totals(conn, run_id)
    return {"discrepancies": disc, "jobs": jobs, "outreach_job_ids": outreach, "source": source, "line": line,
            "outcomes": [_outcome(conn, run_id, i) for i in jobs if i["status"] is not None], "run_totals": totals,
            "progress": "run so far: %s" % watchmod._fmt_tally(totals), "checkpoint_id": cp["checkpoint_id"]}


def _outcome(conn, run_id, info):
    """One line a person can read for a job this unit touched: what happened and why (from the database, not the agent)."""
    jid = info["job_id"]
    o = conn.execute("SELECT employer, title FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    name = watchmod._name(o["employer"], o["title"]) if o else jid
    status = info["status"]
    if status == "APPLIED":
        return "APPLIED: %s" % name
    if status == "NEEDS_INPUT":
        keys = [r["question_key"] for r in conn.execute("SELECT question_key FROM input_requests WHERE job_id=? AND status='OPEN' ORDER BY id", (jid,))]
        return "WAITING ON YOUR ANSWER: %s (%s)" % (name, watchmod._short(", ".join(keys), 120))
    sk = conn.execute("SELECT code, reason, transient FROM skipped_items WHERE job_id=? AND run_id=? ORDER BY id DESC LIMIT 1", (jid, run_id)).fetchone()
    if sk:
        why = "%s%s" % (sk["code"].replace("SKIPPED_", "").lower().replace("_", " "), ": %s" % watchmod._short(sk["reason"], 140) if sk["reason"] else "")
        return "%s: %s (%s)" % ("RETRY LATER" if sk["transient"] else status, name, why)
    return "%s: %s" % (status, name)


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
