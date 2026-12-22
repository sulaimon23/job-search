"""Settle as much as possible about a stored job before any browser opens.

``screen_job`` reads the vacancy and its form over HTTP (ats.py): a closed vacancy is closed, an unread one gets its text.
``form_gate`` runs the normal form rules on the stored form once a job has passed the fit check: a form that ties the job to
a place is skipped, one with questions only the user can answer is parked, anything else is ready for the browser.
``hopeless`` says when the browser should not be used again: two attempts already made, or a site whose form never accepts
our upload. ``login_wall`` says the same of a job whose site already ended one application at a login. Such jobs go to
"Apply manually" in the report.

The live form is always evaluated again in the browser (``job form``): nothing here can cause a submission."""
import datetime
import re
import time
from urllib.parse import urlsplit

from . import ats, db, fetch, ops, prefetch, rules

MAX_ATTEMPTS = 2          # browser dispatches per job, over all runs
SITE_FAILURES = 2         # upload/dialog failures on a site that never took an application
SITE_MEMORY_DAYS = 60
RETRY_LIMIT_CODE = "SKIPPED_RETRY_LIMIT"
LOGIN_WALL_CODES = ("SKIPPED_LOGIN_REQUIRED", "SKIPPED_ACCOUNT_CREATION_REQUIRED")
DEFAULT_BUDGET_S = 60
MISS_DAYS = 7             # a page that could not be read over HTTP is not asked for again in this time, in any run
HOST_FAILURES = 3         # a host that failed this often in one screening is left alone for the rest of it
SKIP_FORM_CODES = ("SKIPPED_WORK_AUTH_REQUIRED", "SKIPPED_GEO_RESTRICTED")
_DIALOG_RX = re.compile(r"dialog|alert|prompt", re.I)


def _s(v):
    return "" if v is None else str(v).strip()


def _opp(conn, jid):
    r = conn.execute("SELECT * FROM opportunities WHERE job_id=?", (jid,)).fetchone()
    return db.rd(r) if r else None


def ats_url(opp):
    return next((u for u in (opp["application_url"], opp["original_employer_url"], opp["job_url"]) if ats.locate(u)), None)


# ------------------------------------------------------------------ forms
def country_of(text):
    """The one country a location line names ("Remote - US"), else ""."""
    found = rules._countries_in_label(_s(text))
    return found.pop() if len(found) == 1 else ""


def form_context(conn, opp, form):
    """The form plus what the rules need to know about the vacancy: title, country, and where the job was found."""
    out = dict(form)
    src = conn.execute("SELECT name, kind FROM sources WHERE id=?", (opp["source_id"] or "",)).fetchone()
    for key, val in (("job_title", opp["title"]), ("country", _s(opp["country"]) or country_of(opp["location"])),
                     ("source_name", src["name"] if src else ""), ("source_kind", src["kind"] if src else "")):
        if not _s(out.get(key)) and _s(val):
            out[key] = val
    return out


def save_form(conn, jid, form, run_id, via):
    with db.tx(conn):
        conn.execute("INSERT INTO form_snapshots(job_id,form_json,captured_at,run_id) VALUES(?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET "
                     "form_json=excluded.form_json, captured_at=excluded.captured_at, run_id=excluded.run_id",
                     (jid, db.jdump(dict(form, via=via)), db.now_iso(), run_id))


def stored_form(conn, jid):
    r = conn.execute("SELECT form_json FROM form_snapshots WHERE job_id=?", (jid,)).fetchone()
    form = db.jload(r["form_json"]) if r else None
    return form if isinstance(form, dict) and form.get("fields") else None


def evaluate_form(form, profile):
    return rules.evaluate({"checks": ["form"], "form": form}, profile, [], None)


def settle(conn, profile, run_id, opp, form, owner="", lock_key="", live=False):
    """Evaluate a form and record the outcome that is not an application. Returns {"form": ready|skipped|parked|unclear, ...}.
    ``live`` is the form the agent read on the page; a form read over HTTP only decides when it was read completely."""
    jid = opp["job_id"]
    form = form_context(conn, opp, form)
    ev = evaluate_form(form, profile)
    out = {"form": "ready", "evaluation": ev}
    if ev["decision"] == "proceed":
        return out
    code = ev["code"]
    out.update(code=code, reasons=ev["reasons"][:4])
    if not live and (form.get("partial") or code == "SKIPPED_FORM_EXTRACTION_UNVERIFIED"):
        return dict(out, form="unclear")
    if code not in SKIP_FORM_CODES and ev["all_resolvable"]:
        r = ops.input_park(conn, {"job_id": jid, "run_id": run_id, "owner": owner, "lock_key": lock_key, "form": form, "evaluation": ev})
        return dict(out, form="parked", question_keys=r["question_keys"])
    r = ops.skip_record(conn, {"job_id": jid, "run_id": run_id, "owner": owner, "lock_key": lock_key, "url": opp["application_url"] or opp["job_url"] or "",
                               "employer": opp["employer"], "title": opp["title"], "source_id": opp["source_id"], "country": opp["country"],
                               "code": code, "phase": "application" if opp["status"] != "NEW" else "qualification", "reason": ev["reasons"]})
    return dict(out, form="skipped", transient=r["transient"])


def form_gate(ctx, run_id, jid, profile):
    """Judge a job's stored form. Returns settle()'s answer without the evaluation, or None when there is no form."""
    conn = ctx.conn
    opp = _opp(conn, jid)
    if not opp or opp["status"] not in ("NEW", "QUALIFIED") or _s(opp["application_status"]) or busy(conn, jid):
        return None
    form = stored_form(conn, jid)
    if form is None or (opp["status"] == "NEW" and not place_block(conn, opp, profile)):
        return None  # before the fit check only a visa/office form ends a job; a question for the user waits until it fits
    r = settle(conn, profile, run_id, opp, form)
    r.pop("evaluation", None)
    return r


def place_block(conn, opp, profile):
    """Reason the stored form ties the job to a place the candidate cannot work from (visa, office, relocation), else None."""
    form = stored_form(conn, opp["job_id"])
    if form is None or form.get("partial"):
        return None
    ev = evaluate_form(form_context(conn, opp, form), profile)
    return ev["reasons"][0] if ev["code"] in SKIP_FORM_CODES else None


def busy(conn, jid):
    return bool(conn.execute("SELECT 1 FROM locks WHERE key=? AND expires_at>?", ("job:" + jid, db.now_iso())).fetchone())


# ------------------------------------------------------------------ reading over HTTP
def screen_job(ctx, run_id, jid):
    """One job: {job_id, result: described|closed|unreadable|none, reason?}. ``none``: nothing to fetch for it."""
    conn = ctx.conn
    opp = _opp(conn, jid)
    if not opp or opp["status"] not in ("NEW", "QUALIFIED") or _s(opp["application_status"]):
        return {"job_id": jid, "result": "none"}
    url = ats_url(opp)
    has_text, has_form = bool(_s(opp["description"])), stored_form(conn, jid) is not None
    if not url:
        return prefetch.backfill(ctx, run_id, jid) or {"job_id": jid, "result": "none"}
    if has_text and (has_form or not ats.has_form(url)):
        return {"job_id": jid, "result": "none"}
    status = opp["status"]

    def changed():
        now = _opp(conn, jid)
        return now is None or now["status"] != status or busy(conn, jid)  # another session picked it up while we were reading
    try:
        got = ats.read(url)
    except ats.Closed as exc:
        if changed():
            return {"job_id": jid, "result": "none"}
        ops.skip_record(conn, {"job_id": jid, "run_id": run_id, "url": url, "employer": opp["employer"], "title": opp["title"], "source_id": opp["source_id"],
                               "country": opp["country"], "code": "SKIPPED_VACANCY_CLOSED", "phase": "qualification",
                               "reason": "%s (checked over HTTP, no browser used)" % exc})
        return {"job_id": jid, "result": "closed", "reason": str(exc)}
    except ats.AtsError as exc:
        r = None if has_text else prefetch.backfill(ctx, run_id, jid)  # the board's own page may still have the text
        return r or {"job_id": jid, "result": "unreadable", "reason": str(exc)}
    if changed():
        return {"job_id": jid, "result": "none"}
    fields = {"description": got["description"]}  # the employer's own post: it replaces a board's copy
    if got["location"] and not _s(opp["location"]):
        fields["location"] = got["location"]
    ops.opp_set(conn, jid, fields, run_id)
    if got.get("form"):
        save_form(conn, jid, got["form"], run_id, "ats:%s" % got["ats"])
    return {"job_id": jid, "result": "described", "form": bool(got.get("form"))}


def _missed(conn):
    """Jobs whose page or form could not be read over HTTP within MISS_DAYS, whatever the run."""
    since = db.iso(db.utcnow() - datetime.timedelta(days=MISS_DAYS))
    return {r["ref"] for r in conn.execute("SELECT DISTINCT ref FROM dispatches WHERE kind='screen_miss' AND dispatched_at>=?", (since,))}


def screen(ctx, run_id, ids, budget_s=DEFAULT_BUDGET_S, profile=None, clock=time.monotonic):
    """Screen ``ids`` in order until the time budget is used. QUALIFIED jobs whose form is now known are settled at once.
    A job is tried once per run, and one that could not be read not again for MISS_DAYS: it is left to the browser."""
    conn = ctx.conn
    out = {"described": 0, "closed": [], "unreadable": 0, "skipped": [], "parked": [], "remaining": 0}
    if ctx.offline:
        return out
    tried = {r["ref"] for r in conn.execute("SELECT ref FROM dispatches WHERE run_id=? AND kind='screen'", (run_id,))}
    todo = [j for j in ids if j not in tried]
    missed, failures = _missed(conn), {}
    t0 = clock()
    for n, jid in enumerate(todo):
        if clock() - t0 >= budget_s:
            out["remaining"] = len(todo) - n
            break
        opp = _opp(conn, jid)
        host = _host((ats_url(opp) or opp["job_url"]) if opp else "")
        if jid in missed or failures.get(host, 0) >= HOST_FAILURES:
            r = {"job_id": jid, "result": "none"}
        else:
            try:
                r = screen_job(ctx, run_id, jid)
            except Exception as exc:  # one odd page or record must not stop the run from getting its next unit
                r = {"job_id": jid, "result": "unreadable", "reason": str(exc)}
            if r["result"] == "unreadable":
                failures[host] = failures.get(host, 0) + 1
            elif r["result"] == "described":
                failures.pop(host, None)
        with db.tx(conn):
            conn.execute("INSERT INTO dispatches(run_id,kind,ref,dispatched_at) VALUES(?,?,?,?)", (run_id, "screen", jid, db.now_iso()))
            if r["result"] == "unreadable" or (r["result"] == "described" and r.get("form") is False and ats.has_form(ats_url(opp))):
                conn.execute("INSERT INTO dispatches(run_id,kind,ref,dispatched_at) VALUES(?,?,?,?)", (run_id, "screen_miss", jid, db.now_iso()))
        if r["result"] == "closed":
            out["closed"].append(jid)
            continue
        if r["result"] in ("described", "unreadable"):
            out[r["result"]] += 1
        g = form_gate(ctx, run_id, jid, profile) if profile else None
        if g and g["form"] in ("skipped", "parked"):
            out[g["form"]].append(jid)
    return out


def screen_line(r):
    parts = []
    for key, one, many in (("described", "job read over HTTP", "jobs read over HTTP"), ("closed", "closed vacancy removed", "closed vacancies removed"),
                           ("skipped", "skipped from its form", "skipped from their forms"), ("parked", "waiting on your answers", "waiting on your answers"),
                           ("unreadable", "needs the browser to be read", "need the browser to be read")):
        n = r[key] if isinstance(r[key], int) else len(r[key])
        if n:
            parts.append("%d %s" % (n, one if n == 1 else many))
    return "; ".join(parts)


# ------------------------------------------------------------------ when to stop trying
def attempts(conn, jid):
    """Browser attempts made on this job in all runs. One lost to a dead browser (not to the site) is not counted."""
    served = {}
    for r in conn.execute("SELECT run_id, kind, count(*) n FROM dispatches WHERE ref=? AND kind IN ('browser','applying') GROUP BY run_id, kind", (jid,)):
        served.setdefault(r["run_id"], {})[r["kind"]] = r["n"]
    n = sum(max(x.values()) for x in served.values())
    lost = {r["run_id"] for r in conn.execute("SELECT run_id, reason FROM skipped_items WHERE job_id=? AND code='SKIPPED_BROWSER_UNAVAILABLE'", (jid,))
            if not _DIALOG_RX.search(r["reason"] or "")}
    lost -= {r["run_id"] for r in conn.execute("SELECT run_id FROM dispatches WHERE ref=? AND kind='lost'", (jid,))}  # already not counted
    return max(0, n - len(lost & set(served)))


def allowed_attempts(conn, jid):
    """Two, plus one for every time the user answered the job's parked questions."""
    return MAX_ATTEMPTS + conn.execute("SELECT count(*) FROM events WHERE type='input_resolved' AND ref LIKE ?", (jid + "@%",)).fetchone()[0]


def _host(url):
    try:
        h = (urlsplit(_s(url)).hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def _board_hosts(conn):
    out = set()
    for r in conn.execute("SELECT urls_json FROM sources WHERE kind='job_board'"):
        out |= {_host(u if isinstance(u, str) else (u or {}).get("url")) for u in db.jload(r["urls_json"], []) or [] if isinstance(u, (str, dict))}
    return out - {""}


def blocked_sites(conn):
    """{"host:x" | "employer:y": reason} for sites whose form failed on upload or a native dialog in two or more attempts of the
    last 60 days and that never accepted an application. A job board's own host is not a site here: the form is elsewhere."""
    since = db.iso(db.utcnow() - datetime.timedelta(days=SITE_MEMORY_DAYS))
    boards = _board_hosts(conn)

    def keys(url, employer):
        h, e = _host(url), ops.norm_employer(employer or "")
        return (["host:" + h] if h and h not in boards else []) + (["employer:" + e] if e else [])
    fails, why = {}, {}
    for r in conn.execute("SELECT s.job_id, s.run_id, s.code, s.reason, s.url, o.application_url, COALESCE(NULLIF(o.employer,''), s.employer) employer "
                          "FROM skipped_items s LEFT JOIN opportunities o ON o.job_id=s.job_id WHERE s.phase='application' AND s.created_at>=? "
                          "AND s.code IN ('SKIPPED_ATTACHMENT_FAILED','SKIPPED_BROWSER_UNAVAILABLE')", (since,)):
        if r["code"] == "SKIPPED_BROWSER_UNAVAILABLE" and not _DIALOG_RX.search(r["reason"] or ""):
            continue
        for k in set(keys(r["application_url"] or r["url"], r["employer"]) + keys(r["url"], "")):
            fails.setdefault(k, set()).add((r["job_id"], r["run_id"]))
            why[k] = _s(r["reason"])[:160]
    worked = set()
    for r in conn.execute("SELECT a.application_url au, o.application_url, o.employer FROM applications a JOIN opportunities o ON o.job_id=a.job_id "
                          "WHERE a.result='SUBMITTED'"):
        worked |= set(keys(r["au"], r["employer"]) + keys(r["application_url"], ""))
    return {k: "its form failed %d times: %s" % (len(v), why[k]) for k, v in fails.items() if len(v) >= SITE_FAILURES and k not in worked}


def _apply_site(opp, boards):
    """What a login wall is remembered by. A direct application link to an employer's own site names its host
    ("careers.acme.example"): the form is there, and so is the wall. On a host many employers share (an applicant tracking
    system, a job board) and for a job without a direct link, whose application starts on the page it was found on, all that is
    known is that this employer's jobs on that site end at a wall ("acme on board.example"): one employer's wall says nothing
    about the other employers there, nor about the same employer found somewhere else."""
    h = _host(opp["application_url"])
    if h and h not in boards and not fetch._ats_host(h):
        return h
    h, e = h or _host(opp["job_url"]), ops.norm_employer(opp["employer"] or "")
    return "%s on %s" % (e, h) if h and e else ""


def login_walls(conn, boards):
    """{site: reason} for the sites (see _apply_site) where an application of the last 60 days ended at a login or at account
    creation. One is enough: the wall is the same for every job behind it. A site that has taken an application is never one."""
    since = db.iso(db.utcnow() - datetime.timedelta(days=SITE_MEMORY_DAYS))
    walls = {}
    for r in conn.execute("SELECT s.code, s.created_at, o.application_url, o.job_url, o.employer FROM skipped_items s JOIN opportunities o ON o.job_id=s.job_id "
                          "WHERE s.phase='application' AND s.created_at>=? AND s.code IN (%s) ORDER BY s.id" % ",".join("?" * len(LOGIN_WALL_CODES)),
                          (since,) + LOGIN_WALL_CODES):
        site = _apply_site(r, boards)
        if site:
            walls[site] = "it asked for %s on %s" % ("a new account" if r["code"] == "SKIPPED_ACCOUNT_CREATION_REQUIRED" else "a login", r["created_at"][:10])
    for r in conn.execute("SELECT a.application_url form_url, o.application_url, o.job_url, o.employer FROM applications a "
                          "JOIN opportunities o ON o.job_id=a.job_id WHERE a.result='SUBMITTED'"):
        walls.pop(_apply_site(r, boards), None)  # the job as it was queued,
        walls.pop(_apply_site(dict(r, application_url=r["form_url"]), boards), None)  # and the form the application really went to
    return walls


def login_wall(opp, walls, boards):
    """Why a job that is ready to be applied to is not given to the browser: its site is known to end at a login. Else None.
    A job nobody has judged yet is left alone: it is judged first, so that only a job worth applying to reaches "Apply manually"."""
    site = _apply_site(opp, boards) if opp["status"] == "QUALIFIED" else ""
    if site not in walls:
        return None
    return "%s cannot be applied to without signing in (%s): apply manually" % (site, walls[site])


def hopeless(conn, opp, blocked):
    """Why the browser must not be opened (again) for this job, or None."""
    reads = conn.execute("SELECT count(*) FROM dispatches WHERE ref=? AND kind='read'", (opp["job_id"],)).fetchone()[0]
    if reads >= MAX_ATTEMPTS and opp["status"] == "NEW" and not _s(opp["description"]):
        return "its page was opened %d times and could not be read: apply manually" % reads
    n, limit = attempts(conn, opp["job_id"]), allowed_attempts(conn, opp["job_id"])
    if n >= limit:
        return "%d browser attempts made without a result: apply manually" % n
    for k in ("host:" + _host(opp["application_url"] or opp["job_url"]), "employer:" + ops.norm_employer(opp["employer"] or "")):
        if k in blocked:
            return "%s cannot be completed automatically (%s): apply manually" % (k.split(":", 1)[1], blocked[k])
    return None


def retire_hopeless(ctx, run_id, ids):
    """Move jobs the browser cannot finish to "Apply manually". Returns their ids."""
    conn = ctx.conn
    blocked = blocked_sites(conn)
    boards = _board_hosts(conn)
    walls = login_walls(conn, boards)
    out = []
    for jid in ids:
        opp = _opp(conn, jid)
        if not opp or opp["status"] not in ("NEW", "QUALIFIED") or busy(conn, jid):
            continue
        why = hopeless(conn, opp, blocked) or login_wall(opp, walls, boards)
        if why:
            ops.skip_record(conn, {"job_id": jid, "run_id": run_id, "url": opp["application_url"] or opp["job_url"] or "", "employer": opp["employer"],
                                   "title": opp["title"], "source_id": opp["source_id"], "country": opp["country"], "code": RETRY_LIMIT_CODE,
                                   "phase": "application", "reason": why})
            out.append(jid)
    return out
