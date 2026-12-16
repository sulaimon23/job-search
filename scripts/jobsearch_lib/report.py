"""Run reports: only recorded evidence is counted."""
from . import db, ops

VISITED = ("done", "in_progress", "blocked")
NON_RESPONSES = ops.NON_RESPONSES
OUTREACH_PHASES = ("signal", "outreach", "followup", "hiring_signal_discovery", "followups")


def _run_window(conn, run_id):
    row = conn.execute("SELECT started_at, finished_at FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return None, None
    return row["started_at"], row["finished_at"] or db.iso(db.utcnow() + __import__("datetime").timedelta(seconds=1))


def _scope(run_col, ts_col, run_id, win):
    """SQL fragment + params selecting rows of this run (explicit run_id, or untagged rows inside the run window)."""
    if win[0] is None:
        return "(%s = ?)" % run_col, [run_id]
    return "(%s = ? OR (COALESCE(%s,'')='' AND %s >= ? AND %s <= ?))" % (run_col, run_col, ts_col, ts_col), [run_id, win[0], win[1]]


def _count(conn, table, run_col, ts_col, run_id, win, extra="", params=None, select="count(*)"):
    frag, ps = _scope(run_col, ts_col, run_id, win)
    sql = "SELECT %s FROM %s WHERE %s %s" % (select, table, frag, ("AND " + extra) if extra else "")
    return conn.execute(sql, ps + list(params or [])).fetchone()[0]


HANDOFF_CODES = ("SKIPPED_RETRY_LIMIT", "SKIPPED_CAPTCHA_OR_VERIFICATION", "SKIPPED_ACCOUNT_CREATION_REQUIRED", "SKIPPED_LOGIN_REQUIRED")


def _input_sections(conn, run_id):
    """Items that need the user: parked questions, skips a human has to finish by hand, submissions that could not be confirmed."""
    handoff = db.rds(conn.execute(
        "SELECT code, url, employer, title, reason, job_id FROM skipped_items WHERE run_id=? AND (code IN (%s) OR lower(COALESCE(reason,'')) LIKE '%%external task%%' "
        "OR (transient=0 AND code IN (%s))) ORDER BY id"  # a form that failed to load in ops.MAX_TRANSIENT_RUNS runs is the user's to finish
        % (",".join("?" * len(HANDOFF_CODES)), ",".join("?" * len(ops.RETRY_CAPPED_CODES))), (run_id,) + HANDOFF_CODES + ops.RETRY_CAPPED_CODES))
    # A fully-filled application blocked only on CAPTCHA/verification (BLOCKED_MANUAL_VERIFICATION) is never a
    # permanent skip, so unlike the run-scoped handoff above it must keep appearing in every run's report until the
    # user finishes it by hand (app record) or gives up (skip record), not just the run that hit the block.
    blocked = db.rds(conn.execute(
        "SELECT job_id, employer, title, application_url AS url, 'manual verification required (CAPTCHA/verification wall after the form was filled in)' AS reason "
        "FROM opportunities WHERE status='BLOCKED_MANUAL_VERIFICATION' ORDER BY updated_at, job_id"))
    unconfirmed = conn.execute(
        "SELECT o.job_id, o.employer, o.title, o.application_url, o.updated_at, (SELECT a.reason FROM applications a WHERE a.job_id=o.job_id AND a.result='UNCONFIRMED' "
        "ORDER BY a.id DESC LIMIT 1) reason FROM opportunities o WHERE o.status='UNCONFIRMED' OR EXISTS (SELECT 1 FROM applications a WHERE "
        "a.job_id=o.job_id AND " + ops.ACTIVE_UNCONFIRMED + ") ORDER BY o.updated_at, o.job_id")
    seen = {r["job_id"] for r in handoff}
    manual_handoff = handoff + [dict(r, code="SKIPPED_CAPTCHA_OR_VERIFICATION") for r in blocked if r["job_id"] not in seen]
    return {"needs_input": ops.input_list(conn), "manual_handoff": manual_handoff, "unconfirmed": db.rds(unconfirmed)}


def build(conn, mode, run_id, locality=None):
    win = _run_window(conn, run_id)
    c = lambda *a, **k: _count(conn, *a, **k)  # noqa: E731
    visited_kinds = lambda kinds: conn.execute(  # noqa: E731
        "SELECT count(DISTINCT e.source_id) FROM source_events e JOIN sources s ON s.id=e.source_id WHERE e.run_id=? AND e.status IN ('done','in_progress','blocked') AND s.kind IN (%s)"
        % ",".join("?" * len(kinds)), [run_id] + list(kinds)).fetchone()[0]
    job_kinds, out_kinds = ("job_board", "employer", "ats"), ("outreach_linkedin", "outreach_google", "email_tool", "outreach_people")
    dups = conn.execute("SELECT count(*) FROM events WHERE run_id=? AND type='duplicate_prevented'", (run_id,)).fetchone()[0]
    skips = {r["code"]: r["n"] for r in conn.execute("SELECT code, count(*) n FROM skipped_items WHERE run_id=? GROUP BY code", (run_id,))}
    remaining_sources = sum(1 for r in conn.execute("SELECT region, country, extra_json FROM sources WHERE status IN ('pending','in_progress')")
                            if ops._in_locality(r, locality))
    remaining_countries = sum(1 for r in ops.coverage_status(conn, locality=locality)["countries"] if r["status"] in ("not_started", "in_progress"))
    cp = ops.checkpoint_load(conn, mode).get("resume_from")
    sent = c("outreach", "run_id", "created_at", run_id, win, "status='SENT'")
    drafted = c("outreach", "run_id", "created_at", run_id, win, "status='DRAFTED'")
    verified = c("contacts", "run_id", "updated_at", run_id, win,
                 "lower(COALESCE(verification_status,'')) IN (%s)" % ",".join("'%s'" % v for v in ops.VERIFIED_STATUSES))
    contacts = c("contacts", "run_id", "created_at", run_id, win)
    real_reply = "COALESCE(reply_status,'')<>'' AND upper(reply_status) NOT IN (%s)" % ",".join("'%s'" % x for x in NON_RESPONSES)
    responses = conn.execute("SELECT count(*) FROM outreach WHERE %s AND replied_at>=? AND replied_at<=?" % real_reply,
                             (win[0] or "", win[1] or "9999")).fetchone()[0] if win[0] else conn.execute(
        "SELECT count(*) FROM outreach WHERE %s AND run_id=?" % real_reply, (run_id,)).fetchone()[0]
    fsent = conn.execute("SELECT count(*) FROM followups WHERE status='SENT' AND run_id=?", (run_id,)).fetchone()[0]
    fdue = ops.followup_due(conn)["count"]
    submitted = c("applications", "run_id", "created_at", run_id, win, "result='SUBMITTED'")
    new_vac = c("opportunities", "created_run_id", "created_at", run_id, win)
    qualified = c("opportunities", "qualified_run_id", "qualified_at", run_id, win, "qualified_at IS NOT NULL")
    countries = conn.execute("SELECT count(DISTINCT country) FROM coverage WHERE run_id=? AND country<>'GLOBAL'", (run_id,)).fetchone()[0]
    def seen(kinds):
        return conn.execute("SELECT COALESCE(sum(c.results),0) FROM coverage c JOIN sources s ON s.id=c.source_id WHERE c.run_id=? AND s.kind IN (%s)"
                            % ",".join("?" * len(kinds)), [run_id] + list(kinds)).fetchone()[0]
    base = {"mode": mode, "run_id": run_id, "run_found": win[0] is not None}
    base.update(_input_sections(conn, run_id))
    if mode == "run":
        base.update({
            "websites_visited": visited_kinds(job_kinds + out_kinds),
            "websites_skipped": conn.execute("SELECT count(DISTINCT source_id) FROM source_events WHERE run_id=? AND status='skipped'", (run_id,)).fetchone()[0],
            "countries_checked": countries, "new_vacancies": new_vac, "search_results_seen": seen(job_kinds + out_kinds[:2]), "qualified_vacancies": qualified, "applications_submitted": submitted,
            "contacts_identified": contacts, "emails_verified": verified, "emails_sent": sent, "emails_drafted": drafted, "responses": responses, "followups_sent": fsent,
            "followups_due": fdue, "duplicates_prevented": dups, "skips_by_reason": skips, "remaining_sources": remaining_sources,
            "remaining_countries": remaining_countries, "continuation_point": cp})
    elif mode == "emails":
        sig_frag, sig_ps = _scope("created_run_id", "created_at", run_id, win)
        posts = conn.execute(
            "SELECT count(*) FROM opportunities WHERE origin='signal' AND (%s OR job_id IN (SELECT substr(ref, 13) FROM events WHERE run_id=? AND type='duplicate_prevented' AND ref LIKE 'opportunity:%%'))" % sig_frag,
            sig_ps + [run_id]).fetchone()[0]
        employers = conn.execute("SELECT count(DISTINCT employer_norm) FROM contacts WHERE run_id=? AND COALESCE(employer_norm,'')<>''", (run_id,)).fetchone()[0]
        managers = c("contacts", "run_id", "updated_at", run_id, win, "COALESCE(job_id,'')<>''")
        osk = conn.execute("SELECT count(*) FROM skipped_items WHERE run_id=? AND phase IN (%s)" % ",".join("'%s'" % x for x in OUTREACH_PHASES), (run_id,)).fetchone()[0]
        base.update({
            "hiring_posts_inspected": posts, "search_results_seen": seen(out_kinds[:2]), "direct_employers_found": employers, "hiring_managers_identified": managers, "emails_verified": verified,
            "emails_sent": sent, "emails_drafted": drafted, "emails_skipped": osk, "responses": responses,
            "remaining_outreach_opportunities": ops.opp_outreach_candidates(conn, 100000)["count"], "skips_by_reason": skips,
            "continuation_point": cp})
    elif mode == "job-board":
        askip = conn.execute("SELECT count(*) FROM skipped_items WHERE run_id=? AND phase NOT IN (%s)" % ",".join("'%s'" % x for x in OUTREACH_PHASES), (run_id,)).fetchone()[0]
        rem = {}
        for r in conn.execute("SELECT kind, region, country FROM sources WHERE kind IN ('job_board','employer','ats') AND status IN ('pending','in_progress')"):
            if ops._in_locality(r, locality):
                rem[r["kind"]] = rem.get(r["kind"], 0) + 1
        base.update({
            "job_boards_visited": visited_kinds(job_kinds), "countries_processed": countries, "vacancies_found": new_vac, "search_results_seen": seen(job_kinds),
            "qualified_jobs": qualified, "applications_completed": submitted, "applications_skipped": askip, "duplicates_prevented": dups,
            "remaining_source_coverage": rem, "skips_by_reason": skips, "continuation_point": cp})
    else:
        raise ValueError("unknown mode %r" % mode)
    return base
