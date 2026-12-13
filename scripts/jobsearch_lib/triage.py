"""Judge stored jobs in text-only batches, and hand agents small inputs instead of whole records.

``page`` gives the triage agent the next undecided jobs of its unit as short digests; ``qualify_batch`` records its verdicts
through the normal ``jobflow.qualify`` (nothing is decided differently here), settles the stored application form of each job
that passed, and returns the next page in the same answer. ``profile_brief`` replaces reading the 40 KB profile file."""
import json
import re

from . import ats, cv as cvmod
from . import db, ops, registry, rules, screen
from .paths import UsageError

UNIT_JOBS = 20         # jobs per triage dispatch
READ_JOBS = 6          # pages per browser reading dispatch
PAGE_SKIPS = ("SKIPPED_VACANCY_CLOSED", "SKIPPED_EMPLOYER_UNVERIFIED", "SKIPPED_LOGIN_REQUIRED", "SKIPPED_ACCOUNT_CREATION_REQUIRED",
              "SKIPPED_CAPTCHA_OR_VERIFICATION", "SKIPPED_SITE_INACCESSIBLE", "SKIPPED_BROWSER_UNAVAILABLE")  # what a page itself can end a job with
PAGE_CHARS = 22000     # one page of digests; a Bash result over ~30k characters is cut off
DIGEST_CHARS = 2800    # one job
_PLACE_RX = re.compile(r"\b(remote|on-?site|hybrid|relocat|visa|sponsor|authori[sz]|eligib\w* to work|right to work|citizen|resid(e|ent|ence|ing)|based in|located in|"
                       r"time ?zones?|\butc\b|\bgmt\b|\best\b|\bpst\b|\bcet\b|countries|worldwide|anywhere|location)\b", re.I)
_PAY_RX = re.compile(r"(salary|compensation|pay range|base pay|per (hour|month|year|annum)|\b(usd|eur|gbp|cad)\b|[$€£]\s?\d)", re.I)
_SKILL_RX = re.compile(r"(\byears?\b|experience|proficien|must have|required|requirements|qualifications|familiar|expertise|strong|stack|react|typescript|"
                       r"python|node|java|\bgo\b|rust|ruby|php|kubernetes|aws|terraform|docker|llm|machine learning)", re.I)


def _s(v):
    return "" if v is None else str(v).strip()


# ------------------------------------------------------------------ briefs
def profile_brief(workspace, registry_dir=None):
    """What an agent needs to know about the candidate (about 2 KB). Form answers come from `job form`, not from here."""
    prof = cvmod.load_profile(workspace)
    facts = rules.merged_facts(prof)
    years = facts.get("skill_years") if isinstance(facts.get("skill_years"), dict) else {}
    skills = sorted(years.items(), key=lambda kv: (-(kv[1] if isinstance(kv[1], (int, float)) else 0), kv[0]))
    named = [e.get("name") for e in (prof.get("facts") or {}).get("skills") or [] if isinstance(e, dict) and e.get("name")]
    loc, wp = prof.get("location") or {}, prof.get("work_preferences") or {}
    role = facts.get("current_role") if isinstance(facts.get("current_role"), dict) else {}
    return {"name": (prof.get("identity") or {}).get("full_name"), "email": (prof.get("identity") or {}).get("email"), "location": loc.get("display") or loc.get("country"),
            "timezone": (prof.get("timezone") or {}).get("label") or (prof.get("timezone") or {}).get("name"),
            "years_experience": prof.get("years_experience"), "current_role": role.get("title"),
            "skill_years": {k: v for k, v in skills[:30]}, "other_skills": [n for n in named if rules._norm_tech(n) not in years][:30],
            "experience": [_s(e.get("name"))[:90] for e in prof.get("experience") or [] if isinstance(e, dict)][:10],
            "applies_as": [_s(v.get("title")) for v in (prof.get("cvs") or {}).values() if isinstance(v, dict) and _s(v.get("title"))],
            "target_titles": list(registry.default_search_terms(registry_dir, workspace)) if registry_dir else [],
            "cvs": {k: (v or {}).get("file") for k, v in (prof.get("cvs") or {}).items() if isinstance(v, dict)},
            "education": [_s(e.get("qualification")) for e in prof.get("education") or [] if isinstance(e, dict)][:2],
            "relocates": wp.get("relocation") is True, "fit_cutoff": rules.min_technical_fit(prof),
            "minimum_pay": {k: (prof.get("minimum_compensation") or {}).get(k) for k in ("amount", "currency", "period")}}


def digest(text, limit=DIGEST_CHARS):
    """The parts of a post that decide: its opening, then the lines on place, pay and skills, in the post's own order."""
    text = _s(text)
    if len(text) <= limit:
        return text
    lines = [x.strip() for x in text.split("\n") if x.strip()]
    keep, used = {}, 0  # line number -> longest text kept of it
    n = 0
    while n < len(lines) and used < limit // 4:
        keep[n] = 500
        used += min(len(lines[n]), 500) + 7
        n += 1
    for rx, cap in ((_PLACE_RX, 420), (_PAY_RX, 300), (_SKILL_RX, 260)):
        for i, line in enumerate(lines):
            if i in keep or not rx.search(line):
                continue
            cost = min(len(line), cap) + 13  # its line break, "..." and a "[...]" before it
            if used + cost > limit:
                continue
            keep[i] = cap
            used += cost
    out, prev = [], -1
    for i in sorted(keep):
        if prev >= 0 and i != prev + 1:
            out.append("[...]")
        out.append(_around(lines[i], keep[i]))
        prev = i
    return "\n".join(out)


def _around(line, cap=500):
    """A long paragraph cut to the part that names a place, pay or a skill."""
    if len(line) <= cap:
        return line
    m = _PLACE_RX.search(line) or _PAY_RX.search(line)
    start = max(0, m.start() - cap // 3) if m and m.start() > cap - 80 else 0
    return ("..." if start else "") + line[start:start + cap] + "..."


def job_brief(conn, jid, chars=DIGEST_CHARS):
    """`opp get --brief`: what is needed to judge or apply to one job."""
    r = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    if not r:
        return {"found": False, "job_id": jid}
    o = db.rd(r)
    out = {"found": True, "job_id": jid, "status": o["status"], "title": o["title"], "employer": o["employer"], "location": o["location"],
           "country": o["country"], "url": o["application_url"] or o["job_url"], "cv": o["cv_selected"], "technical_fit": o["technical_fit"],
           "geo": db.jload(o["geo_facts"], None), "pay": db.jload(o["comp_facts"], None) or o["salary_text"] or o["salary"],
           "text": digest(o["description"], chars)}
    if o["job_url"] and o["job_url"] != out["url"]:
        out["listing_url"] = o["job_url"]
    return {k: v for k, v in out.items() if v not in (None, "", {}, [])}


def card(conn, jid):
    """One job of a reading unit: where its page is."""
    o = db.rd(conn.execute("SELECT job_id, title, employer, job_url, application_url FROM opportunities WHERE job_id=?", (jid,)).fetchone())
    out = {"job_id": jid, "title": o["title"], "employer": o["employer"], "url": o["job_url"] or o["application_url"]}
    if o["application_url"] and o["application_url"] != out["url"]:
        out["apply_url"] = o["application_url"]
    return {k: v for k, v in out.items() if v}


# ------------------------------------------------------------------ triage unit
def undecided(conn, ids):
    """The unit's jobs that still wait for a verdict and have a text to judge."""
    out = []
    for jid in ids:
        r = conn.execute("SELECT status, description FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        if r and r["status"] == "NEW" and _s(r["description"]) and not screen.busy(conn, jid):
            out.append(jid)
    return out


def page(conn, unit):
    left = undecided(conn, unit.get("job_ids") or [])
    jobs, used = [], 0
    for jid in left:
        b = job_brief(conn, jid)
        for k in ("found", "status", "url", "listing_url", "cv"):
            b.pop(k, None)
        size = len(json.dumps(b, ensure_ascii=False))
        if jobs and used + size > PAGE_CHARS:
            break
        jobs.append(b)
        used += size
    return {"jobs": jobs, "left_after_this_page": len(left) - len(jobs)}


def triage_batch(ctx, unit_id):
    from . import watch
    unit = watch._unit(ctx.conn, unit_id)
    out = page(ctx.conn, unit)
    return dict({"unit_id": unit["unit_id"], "run_id": unit["run_id"],
                 "candidate": {k: v for k, v in profile_brief(ctx.workspace, ctx.registry_dir).items() if k not in ("name", "email", "cvs")}}, **out)


_GEO_KEYS = ("work_mode", "role_country", "accepted_countries", "accepted_regions", "excluded_countries", "requires_residence_in", "residence_requirement_quote", "sponsorship_refusal_quote",
             "requires_existing_work_authorization", "visa_sponsorship", "relocation_support", "explicit_worldwide", "timezone_utc_min", "timezone_utc_max",
             "region_includes_home_country_explicitly")


def qualify_batch(ctx, mode, j):
    """{run_id, unit_id?, jobs:[{job_id, fit, why?, geo?, compensation?}]} -> one short verdict per job, then the next page.
    For a page read in the browser an entry also has ``text`` (the post) and ``apply_url``, or ``skip`` (a PAGE_SKIPS code)."""
    from . import jobflow, watch
    if ops.mode_forbids(mode, "formal_application"):
        return ops.forbidden_result(mode, "formal_application")
    run_id, jobs = _s(j.get("run_id")), j.get("jobs")
    if not run_id or not isinstance(jobs, list) or not jobs or not all(isinstance(x, dict) for x in jobs):
        raise UsageError("run_id and jobs (a non-empty list of objects) are required")
    unit = watch._unit(ctx.conn, j["unit_id"]) if _s(j.get("unit_id")) else None
    prof = cvmod.load_profile(ctx.workspace)
    results = []
    for x in jobs:
        jid = _s(x.get("job_id"))
        try:
            if unit and jid not in (unit.get("job_ids") or []):
                raise UsageError("job is not part of this unit")
            if x.get("skip"):
                results.append(_page_skip(ctx, run_id, jid, x))
                continue
            fit = x.get("fit")
            if isinstance(fit, bool) or not isinstance(fit, (int, float)) or not 0 <= fit <= 1:
                raise UsageError("fit must be a number from 0 to 1")
            results.append(_qualify_one(ctx, mode, run_id, jid, x, prof, jobflow))
        except UsageError as exc:  # one bad entry never loses the other verdicts
            results.append({"job_id": jid, "result": "error", "error": str(exc)})
    out = {"results": results, "counts": {}}
    for r in results:
        out["counts"][r["result"]] = out["counts"].get(r["result"], 0) + 1
    if unit and unit["agent"] == "job-triage":
        out.update(page(ctx.conn, unit))
        if not out["jobs"]:
            out["next"] = "every job of this unit is decided: run `run handback`"
    return out


def _page_skip(ctx, run_id, jid, x):
    from . import jobflow
    opp = jobflow._opp_row(ctx.conn, jid)
    if _s(x["skip"]) not in PAGE_SKIPS:
        raise UsageError("skip must be one of %s; judge anything else with fit and geo" % ", ".join(PAGE_SKIPS))
    if opp["status"] != "NEW":
        return {"job_id": jid, "result": "not_qualifiable", "reason": "job is %s" % opp["status"]}
    p = jobflow._skip_base(opp, jid, run_id)
    p.update(code=_s(x["skip"]), phase="qualification", reason=_s(x.get("why")) or "seen on its page")
    ops.skip_record(ctx.conn, p)
    return {"job_id": jid, "result": "skipped", "code": p["code"]}


def _found_application_page(ctx, run_id, jid, opp, url, jobflow):
    """The page the Apply button leads to: refused, a vacancy already handled, or stored (and its form read when the ATS allows)."""
    conn = ctx.conn
    hit = rules.check_platform([url], registry.load_excluded(ctx.registry_dir))
    p = jobflow._skip_base(opp, jid, run_id, url)
    p["phase"] = "qualification"
    barred = ops.excluded_opp(conn, opp, url)
    if hit:
        p.update(code="SKIPPED_EXCLUDED_PLATFORM", reason="excluded platform host %s (%s)" % (hit[0]["host"], hit[0]["platform"]))
    elif barred:
        p.update(code="SKIPPED_DO_NOT_CONTACT", reason=barred)
    else:
        dup = ops.dedupe_application(conn, {"job_id": jid, "job_url": opp["job_url"], "application_url": url, "employer": opp["employer"], "title": opp["title"],
                                            "country": opp["country"], "location": opp["location"]})
        if not dup["duplicate"]:
            ops.opp_set(conn, jid, {"application_url": url}, run_id)
            ops.persist_chain_keys(conn, jid, [url])
            if ats.locate(url) and not ctx.offline:
                screen.screen_job(ctx, run_id, jid)
            return None
        p.update(code="SKIPPED_DUPLICATE_APPLICATION", reason="vacancy already has an application (job %s)" % dup["matches"][0]["job_id"])
    ops.skip_record(conn, p)
    return {"job_id": jid, "result": "skipped", "code": p["code"], "reason": p["reason"]}


def _qualify_one(ctx, mode, run_id, jid, x, prof, jobflow):
    opp = jobflow._opp_row(ctx.conn, jid)
    url = _s(x.get("apply_url"))
    if url and url != _s(opp["application_url"]) and opp["status"] == "NEW":
        if not re.match(r"^https?://", url, re.I):
            raise UsageError("apply_url must be a full http(s) URL")
        ended = _found_application_page(ctx, run_id, jid, opp, url, jobflow)
        if ended:
            return ended
        opp = jobflow._opp_row(ctx.conn, jid)
    geo = db.jload(opp["geo_facts"], {}) or {}
    geo = dict(geo if isinstance(geo, dict) else {})
    if isinstance(x.get("geo"), dict):
        geo.update({k: v for k, v in x["geo"].items() if k in _GEO_KEYS and v is not None})
    comp = x.get("compensation") if isinstance(x.get("compensation"), dict) and x["compensation"] else db.jload(opp["comp_facts"], None)
    q = {"job_id": jid, "run_id": run_id, "geo": geo, "technical_fit": {"score": x["fit"], "notes": _s(x.get("why"))[:200]},
         "country": opp["country"] or screen.country_of(opp["location"])}
    if comp:
        q["compensation"] = comp
    if _s(x.get("text")):
        q["post_text"] = _s(x["text"])
        q["cv_query"] = {"title": opp["title"], "description": _s(opp["description"]) or q["post_text"]}
    if _s(x.get("why")):
        q["notes"] = "triage: " + _s(x["why"])[:300]
    r = jobflow.qualify(ctx, mode, q)
    if r["decision"] != "proceed":
        out = {"job_id": jid, "result": "skipped" if r["decision"] == "skip" else r["decision"], "code": r["code"], "reason": _s("; ".join(r["reasons"]))[:160]}
    else:
        g = screen.form_gate(ctx, run_id, jid, prof)
        if g and g["form"] in ("parked", "skipped"):
            out = {"job_id": jid, "result": "waiting_for_user" if g["form"] == "parked" else "skipped", "code": g.get("code"),
                   "reason": _s("; ".join(g.get("reasons") or []))[:160]}
        else:
            out = {"job_id": jid, "result": "ready"}
    if r.get("ignored_restrictions"):
        out["ignored"] = r["ignored_restrictions"]
    return out


# ------------------------------------------------------------------ discovery: store what a listing page shows
def add_batch(ctx, j):
    """`job add-batch`: {run_id, source_id, country?, jobs:[{url, title, employer, apply_url?, location?, description?, posted_at?}]}.
    Stores each job not handled before as NEW; screening, triage and applying happen in later units."""
    conn = ctx.conn
    run_id, sid, jobs = _s(j.get("run_id")), _s(j.get("source_id")), j.get("jobs")
    if not run_id or not isinstance(jobs, list) or not all(isinstance(x, dict) for x in jobs):
        raise UsageError("run_id and jobs (a list of objects) are required")
    stored, known, rejected, errors = [], 0, {}, []
    excluded = registry.load_excluded(ctx.registry_dir)
    try:
        sel = cvmod.load_selection(ctx.workspace)
    except (OSError, ValueError):
        sel = None
    for x in jobs:
        url, title = _s(x.get("url")), _s(x.get("title"))
        try:
            if not url or not title:
                raise UsageError("url and title are required")
            urls = [u for u in (url, _s(x.get("apply_url"))) if u]
            if any(ops.job_check(conn, p)["known"] for p in ([{"urls": urls}] + ([{"urls": urls, "employer": x["employer"], "title": title}] if _s(x.get("employer")) else []))):
                known += 1
                continue
            hit = rules.check_platform(urls, excluded)
            off = cvmod.title_off_discipline(title, sel) if sel is not None else None
            barred = ops.excluded_employer(conn, x.get("employer"), *urls)
            if hit or barred or off:
                code = "SKIPPED_EXCLUDED_PLATFORM" if hit else "SKIPPED_DO_NOT_CONTACT" if barred else "SKIPPED_TECHNICAL_MISMATCH"
                ops.skip_record(conn, {"run_id": run_id, "url": url, "employer": _s(x.get("employer")), "title": title, "source_id": sid, "code": code,
                                       "country": _s(x.get("country")) or _s(j.get("country")), "phase": "discovery",
                                       "reason": "excluded platform %s" % hit[0]["host"] if hit else barred or "title %r: %s" % (title, off)})
                rejected[code] = rejected.get(code, 0) + 1
                continue
            r = ops.opp_upsert(conn, {"job_url": url, "application_url": _s(x.get("apply_url")), "title": title, "employer": _s(x.get("employer")),
                                      "country": _s(x.get("country")) or _s(j.get("country")), "location": _s(x.get("location")), "source_id": sid,
                                      "description": _s(x.get("description")), "posted_at": _s(x.get("posted_at")), "salary_text": _s(x.get("salary")),
                                      "run_id": run_id, "status": "NEW"})
            stored.append(r["job_id"])
        except UsageError as exc:
            errors.append({"url": url, "error": str(exc)})
    return {"stored": len(stored), "already_known": known, "rejected": rejected, "errors": errors}
