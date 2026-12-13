"""argparse CLI: every command prints exactly one JSON object to stdout."""
import argparse
import json
import os
import sys
import traceback

from . import audit as auditmod
from . import configcheck
from . import cv as cvmod
from . import maintenance
from . import outreach as outreachmod
from . import prefetch
from . import setupq
from . import screen, triage
from . import step as stepmod
from . import watch as watchmod
from . import db, fx as fxmod, jobflow, locality as localitymod, ops, paths, registry, report as reportmod, routes, rules, xlsx
from .ctx import Ctx
from .paths import UsageError

MODES = ["run", "emails", "job-board"]
KINDS = ["job_board", "employer", "ats", "outreach_linkedin", "outreach_people", "outreach_google", "email_tool"]


# Commands that act on the candidate's profile: without a real config they would use the bundled example person, so they refuse.
NEEDS_CONFIG = {("profile", "brief"), ("cv", "select"), ("run", "step"), ("input", "resolve"), ("outreach", "compose"), ("outreach", "record")}


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError("%s (%s)" % (message, self.prog))


def _emit(out, obj):
    out.write(json.dumps(obj, ensure_ascii=False, sort_keys=False, default=str) + "\n")


def _read_json(args, stdin):
    raw = None
    if getattr(args, "json_file", None):
        try:
            with open(args.json_file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise UsageError("cannot read --json-file %s: %s" % (args.json_file, exc))
    elif getattr(args, "json", None) is not None:
        raw = stdin.read() if args.json == "-" else args.json
    if raw is None:
        raise UsageError("this command needs --json '<object>', --json-file PATH or --json -")
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise UsageError("invalid JSON: %s" % exc)
    if not isinstance(obj, dict):
        raise UsageError("JSON input must be an object")
    return _clean(obj)


def _mode(a, j):
    mode = a.mode or j.get("mode")
    if mode is not None and not isinstance(mode, str):
        raise UsageError("mode must be a string, got %s" % type(mode).__name__)
    return mode


def _clean(v):
    """Replace lone UTF-16 surrogates (legal in JSON escapes, unstorable in SQLite/XML) with U+FFFD."""
    if isinstance(v, str):
        try:
            v.encode("utf-8")
            return v
        except UnicodeEncodeError:
            return v.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(v, dict):
        return {_clean(k): _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _rates(items):
    out = {}
    for it in items or []:
        try:
            k, v = it.split("=", 1)
            out[k.strip().upper()] = float(v)
        except ValueError:
            raise UsageError("--rate expects CUR=VALUE (units of CUR per 1 USD), got %r" % it)
    return out


def _fx_fn(ctx):
    def fn(amount, currency, period):
        return fxmod.convert(amount, currency, period, ctx.state_dir, offline=ctx.offline, rates=ctx.rates)
    return fn


# ------------------------------------------------------------------ handlers
def h_init(ctx, a, j):
    conn = ctx.conn
    counts, errors, missing = registry.seed(conn, ctx.registry_dir, ctx.workspace)
    try:
        registry.load_excluded(ctx.registry_dir)
    except (IOError, OSError, ValueError) as exc:
        errors.append(str(exc))
    out = {"ok": not errors, "workspace": str(ctx.workspace), "db": str(paths.db_path(ctx.workspace)), "registry_dir": str(ctx.registry_dir),
           "counts": counts,
           "totals": {"sources": conn.execute("SELECT count(*) FROM sources").fetchone()[0], "countries": conn.execute("SELECT count(*) FROM countries").fetchone()[0]}}
    if errors:
        out.update({"error": "REGISTRY_ERROR: " + "; ".join(errors), "missing": missing})
    return out, (1 if errors else 0)


_SETUP_MESSAGE = ("Setup required: put your CV PDF(s) in <workspace>/cvs/ and run /job-search-setup to generate "
                  "<workspace>/job-search-config/. Do not run discovery, applications or outreach until this is done.")


def h_preflight(ctx, a, j):
    mode = a.mode
    conn = ctx.conn
    counts, errors, missing = registry.seed(conn, ctx.registry_dir, ctx.workspace)
    try:
        registry.load_excluded(ctx.registry_dir)
    except (IOError, OSError, ValueError) as exc:
        errors.append(str(exc))
    cfg = cvmod.config_status(ctx.workspace)
    if cfg["using_example"]:  # nothing of the user's own yet: say so once, without CV or registry noise
        return {"ok": False, "setup_required": True, "mode": mode, "setup_message": _SETUP_MESSAGE, "config": cfg, "workspace": str(ctx.workspace),
                "errors": ["no personal config found in %s" % paths.user_config_dir(ctx.workspace)], "warnings": [_SETUP_MESSAGE],
                "cv_status": {}, "cv_unavailable": [], "setup_gaps": setupq.gaps({}, ctx.registry_dir),
                "parallel_browser_agents": configcheck.DEFAULT_PARALLEL_AGENTS, "emails_as_drafts": configcheck.DEFAULT_EMAILS_AS_DRAFTS}, 0
    try:
        prof = cvmod.load_profile(ctx.workspace)
    except (OSError, ValueError) as exc:
        return {"ok": False, "setup_required": True, "mode": mode, "config": cfg, "workspace": str(ctx.workspace),
                "errors": ["cannot read candidate profile: %s" % exc], "setup_message": _SETUP_MESSAGE,
                "parallel_browser_agents": configcheck.DEFAULT_PARALLEL_AGENTS,
                "emails_as_drafts": configcheck.DEFAULT_EMAILS_AS_DRAFTS, "setup_gaps": setupq.gaps({}, ctx.registry_dir)}, 0
    setup_gaps = setupq.gaps(prof, ctx.registry_dir)
    parallel, parallel_warning = configcheck.parallel_browser_agents(prof)
    drafts, drafts_warning = configcheck.emails_as_drafts(prof)
    ploc = prof.get("location") if isinstance(prof.get("location"), dict) else {}
    location = {"country_iso2": rules.home_from_profile(prof, localitymod.country_subregions(ctx.registry_dir), localitymod.country_regions(ctx.registry_dir))["iso2"], "region": str(ploc.get("region") or "").strip().lower() or None}
    cv_status = {k: cvmod.check_cv_file(ctx.workspace, v["file"]) for k, v in prof["cvs"].items()}
    unavailable = [k for k, v in cv_status.items() if not (v["exists"] and v["valid_pdf"])]
    try:
        with db.tx(conn):
            conn.execute("INSERT INTO meta(key,value) VALUES('last_preflight',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (db.now_iso(),))
        db_ok = True
    except Exception as exc:  # DB not writable
        db_ok, errors = False, errors + ["database not writable: %s" % exc]
    run_id = ops.open_run(conn, mode) if db_ok else None
    cp = ops.checkpoint_load(conn, mode)
    warnings = ["CV unavailable: %s (%s)" % (k, cv_status[k].get("error")) for k in unavailable]
    if parallel_warning:
        warnings.append(parallel_warning)
    if drafts_warning:
        warnings.append(drafts_warning)
    placeholder = configcheck.example_copy(ctx.workspace)
    if placeholder:
        errors = errors + ["%s is still the unchanged example (placeholder person): run /job-search-setup" % ", ".join(placeholder)]
        warnings.append(_SETUP_MESSAGE)
    return {"ok": not errors, "mode": mode, "run_id": run_id, "route": routes.route(mode), "resume_checkpoint": cp,
            "email_quota_remaining": ops.email_quota(conn)["remaining"], "cv_status": cv_status, "cv_unavailable": unavailable,
            "cv_warnings": prof.get("cv_warnings", []), "warnings": warnings, "registry": {"counts": counts, "errors": errors, "missing": missing},
            "workspace": str(ctx.workspace), "config": cfg, "setup_required": bool(placeholder), "location": location,
            "setup_message": _SETUP_MESSAGE if placeholder else None,
            "parallel_browser_agents": parallel, "emails_as_drafts": drafts, "setup_gaps": setup_gaps}, 0


def h_config_validate(ctx, a, j):
    return configcheck.validate(ctx.workspace), 0


def h_config_migrate(ctx, a, j):
    try:
        return setupq.migrate(ctx.workspace, ctx.registry_dir, dry_run=a.dry_run), 0
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 1


def _setup_profile(ctx):
    try:
        return setupq.read_profile(ctx.workspace)
    except ValueError as exc:
        raise UsageError(str(exc))


def h_setup_questions(ctx, a, j):
    prof = _setup_profile(ctx)
    out = setupq.list_questions(prof, ctx.registry_dir, tier=a.tier, show_all=a.all)
    out["profile_exists"] = prof is not None
    return out, 0


def h_setup_answer(ctx, a, j):
    try:
        out = setupq.answer(ctx.workspace, j.get("answers"), ctx.registry_dir)
    except ValueError as exc:
        raise UsageError(str(exc))
    return out, (0 if out["ok"] else 1)


def h_setup_decline(ctx, a, j):
    try:
        out = setupq.decline(ctx.workspace, a.id, ctx.registry_dir)
    except ValueError as exc:
        raise UsageError(str(exc))
    return out, (0 if out["ok"] else 1)


def h_setup_status(ctx, a, j):
    return setupq.status(_setup_profile(ctx), ctx.registry_dir), 0


def h_setup_scaffold(ctx, a, j):
    out = setupq.scaffold(ctx.workspace, j, ctx.registry_dir, force=a.force)
    return out, (0 if out["ok"] else 1)


def h_route(ctx, a, j):
    return routes.route(a.mode), 0


def h_run_finish(ctx, a, j):
    out = ops.finish_run(ctx.conn, a.run_id, a.status)
    out["released_sources"] = jobflow.release_run_sources(ctx.conn, a.run_id)
    watchmod.close_run(ctx.conn, a.run_id)
    return out, 0


def h_run_next(ctx, a, j):
    return jobflow.next_unit(ctx, a.mode, a.run_id), 0


def h_run_dispatch(ctx, a, j):
    unit = watchmod.start_unit(ctx.conn, a.run_id, a.agent, a.ref)
    return {"unit_id": unit["unit_id"], "agent": unit["agent"], "started_at": unit["started_at"],
            "next": "put unit_id in the dispatch prompt, dispatch the agent, then `run watch --unit %s`" % unit["unit_id"]}, 0


def h_run_handback(ctx, a, j):
    return watchmod.handback(ctx.conn, a.unit, _read_json(a, sys.stdin) if a.json is not None or a.json_file else None), 0


def h_run_step(ctx, a, j):
    return stepmod.step(ctx, a.mode, a.run_id, a.unit, a.tab_id, a.agent_ended), 0


def h_run_watch(ctx, a, j):
    return watchmod.watch(ctx.conn, a.unit, a.timeout, a.stall_after, progress=a.progress), 0


def h_run_verify(ctx, a, j):
    return jobflow.verify(ctx, a.mode, a.run_id, j), 0


def h_job_qualify(ctx, a, j):
    return jobflow.qualify(ctx, _mode(a, j), j), 0


def h_job_check(ctx, a, j):
    return ops.job_check(ctx.conn, j), 0


def h_job_check_batch(ctx, a, j):
    return ops.job_check_batch(ctx.conn, j), 0


def h_job_prefetch(ctx, a, j):
    return prefetch.prefetch(ctx, j)


def h_job_start_apply(ctx, a, j):
    return jobflow.start_apply(ctx, _mode(a, j), j), 0


def h_job_form(ctx, a, j):
    return jobflow.live_form(ctx, _mode(a, j), j), 0


def h_job_triage_batch(ctx, a, j):
    return triage.triage_batch(ctx, a.unit), 0


def h_job_qualify_batch(ctx, a, j):
    return triage.qualify_batch(ctx, _mode(a, j), j), 0


def h_job_add_batch(ctx, a, j):
    return triage.add_batch(ctx, j), 0


def h_job_screen(ctx, a, j):
    ids = j.get("job_ids")
    if not str(j.get("run_id") or "").strip() or not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise UsageError("run_id and job_ids (a list of job ids) are required")
    out = screen.screen(ctx, j["run_id"], ids, min(300, max(1, int(j.get("budget_s") or screen.DEFAULT_BUDGET_S))), cvmod.load_profile(ctx.workspace))
    return dict(out, line=screen.screen_line(out)), 0


def h_profile_brief(ctx, a, j):
    return triage.profile_brief(ctx.workspace, ctx.registry_dir), 0


def h_job_finish(ctx, a, j):
    return jobflow.finish(ctx, _mode(a, j), j), 0


def _locality(ctx):
    """Resolved profile locality (workspace config, else the bundled example); None means no filtering."""
    try:
        prof = cvmod.load_profile(ctx.workspace)
    except (OSError, ValueError):
        return None
    return localitymod.resolve(prof, localitymod.country_regions(ctx.registry_dir))


def h_source_next(ctx, a, j):
    if not a.claim:
        if a.owner is not None or a.ttl is not None:
            raise UsageError("--owner/--ttl only apply with --claim")
        return ops.source_next(ctx.conn, a.kind, registry.default_search_terms(ctx.registry_dir, ctx.workspace), a.include_blocked, _locality(ctx)), 0
    ttl = ops.SOURCE_LOCK_TTL if a.ttl is None else a.ttl
    return ops.source_claim_next(ctx.conn, a.kind, a.owner, ttl, registry.default_search_terms(ctx.registry_dir, ctx.workspace), a.include_blocked, _locality(ctx)), 0


def h_source_release(ctx, a, j):
    return ops.source_release(ctx.conn, a.id, a.owner), 0


def h_source_update(ctx, a, j):
    return ops.source_update(ctx.conn, a.id, a.status, a.last_page, a.note, a.run_id, a.query, a.exhausted), 0


def h_source_get(ctx, a, j):
    return ops.source_get(ctx.conn, a.id), 0


def h_source_list(ctx, a, j):
    return ops.source_list(ctx.conn, a.kind, a.status), 0


def h_cov_record(ctx, a, j):
    return ops.coverage_record(ctx.conn, a.country, a.source_id, a.query, a.results, a.qualifying, a.run_id, a.scope), 0


def h_cov_status(ctx, a, j):
    return ops.coverage_status(ctx.conn, a.region, a.country, _locality(ctx)), 0


def h_cov_mark(ctx, a, j):
    return ops.coverage_mark(ctx.conn, a.country, a.status), 0


def h_opp_upsert(ctx, a, j):
    return ops.opp_upsert(ctx.conn, j), 0


def h_opp_get(ctx, a, j):
    return (triage.job_brief(ctx.conn, a.job_id, 8000) if a.brief else ops.opp_get(ctx.conn, a.job_id)), 0


def h_opp_list(ctx, a, j):
    return ops.opp_list(ctx.conn, a.status, a.application_status, a.outreach_status, a.limit, a.origin), 0


def h_opp_cands(ctx, a, j):
    return ops.opp_outreach_candidates(ctx.conn, a.limit), 0


def h_opp_set(ctx, a, j):
    fields = {}
    if a.json is not None or a.json_file:
        fields.update(_read_json(a, sys.stdin))
    for name in ("status", "application_status", "outreach_status", "cv", "notes", "home_eligibility", "technical_fit", "last_verified",
                 "duplicate_status", "salary_qualification", "gross_monthly_usd", "geo_facts", "comp_facts", "visa_sponsorship", "work_mode"):
        v = getattr(a, name, None)
        if v is not None:
            fields["cv_selected" if name == "cv" else name] = v
    if getattr(a, "home_eligibility_legacy", None) is not None and "home_eligibility" not in fields:
        fields["home_eligibility"] = a.home_eligibility_legacy
    fields.pop("run_id", None)
    return ops.opp_set(ctx.conn, a.job_id, fields, a.run_id, force=a.force), 0


def h_rules_eval(ctx, a, j):
    mode = _mode(a, j)
    if ops.mode_forbids(mode, "formal_application"):
        return ops.forbidden_result(mode, "formal_application"), 0
    prof = cvmod.load_profile(ctx.workspace)
    return rules.evaluate(j, prof, registry.load_excluded(ctx.registry_dir), _fx_fn(ctx),
                          localitymod.country_regions(ctx.registry_dir), localitymod.country_subregions(ctx.registry_dir)), 0


def h_rules_platform(ctx, a, j):
    m = rules.check_platform(a.url, registry.load_excluded(ctx.registry_dir))
    return {"excluded": bool(m), "decision": "skip" if m else "proceed", "code": "SKIPPED_EXCLUDED_PLATFORM" if m else None, "matches": m,
            "urls": a.url}, 0


def h_cv_select(ctx, a, j):
    return cvmod.select(j, ctx.workspace), 0


def h_fx_convert(ctx, a, j):
    return fxmod.convert(a.amount, a.currency, a.period, ctx.state_dir, offline=ctx.offline, rates=ctx.rates), 0


def h_dedupe_app(ctx, a, j):
    return ops.dedupe_application(ctx.conn, j), 0


def h_dedupe_out(ctx, a, j):
    return ops.dedupe_outreach(ctx.conn, j, now=a.now, override_reason=a.override_reason), 0


def h_app_record(ctx, a, j):
    mode = _mode(a, j)
    if ops.mode_forbids(mode, "formal_application"):
        return ops.forbidden_result(mode, "formal_application"), 0
    return ops.app_record(ctx.conn, j), 0


def h_contact_upsert(ctx, a, j):
    return ops.contact_upsert(ctx.conn, j), 0


def h_contact_list(ctx, a, j):
    return ops.contact_list(ctx.conn, a.job_id, a.employer, a.limit), 0


def h_out_record(ctx, a, j):
    mode = _mode(a, j)
    if ops.mode_forbids(mode, "send_email"):
        return ops.forbidden_result(mode, "send_email"), 0
    return ops.outreach_record(ctx.conn, j, cvmod.load_profile(ctx.workspace)), 0


def h_out_compose(ctx, a, j):
    j = j or {}
    jid = str(j.get("job_id") or "").strip()
    row = None
    if jid:
        r = ctx.conn.execute("SELECT employer, title FROM opportunities WHERE job_id=?", (jid,)).fetchone()
        row = {"employer": r["employer"], "title": r["title"]} if r else None
    opp = {"employer": (row or {}).get("employer") or j.get("employer") or "", "title": (row or {}).get("title") or j.get("title") or ""}
    if not str(opp["employer"]).strip():
        raise UsageError("no employer known for this job; pass employer (the email names the company)")
    out = outreachmod.compose(cvmod.load_profile(ctx.workspace), opp, j.get("contact_name"))
    out["job_id"] = jid or None
    return out, 0


def h_email_quota(ctx, a, j):
    return ops.email_quota(ctx.conn, a.now), 0


def h_fu_due(ctx, a, j):
    return ops.followup_due(ctx.conn, a.now), 0


def h_fu_record(ctx, a, j):
    mode = _mode(a, j)
    if ops.mode_forbids(mode, "followup_email"):
        return ops.forbidden_result(mode, "followup_email"), 0
    return ops.followup_record(ctx.conn, j), 0


def h_reply(ctx, a, j):
    return ops.reply_update(ctx.conn, j), 0


def h_dnc_add(ctx, a, j):
    return ops.dnc_add(ctx.conn, j), 0


def h_dnc_check(ctx, a, j):
    return ops.dnc_check(ctx.conn, j), 0


def h_skip(ctx, a, j):
    for k in ("job_id", "code", "phase"):  # wrong types are reported by skip_record
        if j.get(k) is not None and not isinstance(j[k], str):
            return ops.skip_record(ctx.conn, j), 0
    refused = jobflow.unverified_place_skip(j.get("code"), cvmod.load_profile(ctx.workspace)) if j.get("code") == "SKIPPED_GEO_UNVERIFIED" else None
    if not refused and j.get("job_id"):
        refused = jobflow.unproven_place_skip(ctx.conn, j["job_id"], j.get("code"), j.get("phase"), j.get("quote"))
    if refused:
        return refused, 0
    return ops.skip_record(ctx.conn, j), 0


def h_lock_claim(ctx, a, j):
    return ops.lock_claim(ctx.conn, a.key, a.ttl, a.owner), 0


def h_lock_release(ctx, a, j):
    return ops.lock_release(ctx.conn, a.key, a.owner), 0


def h_cp_save(ctx, a, j):
    return ops.checkpoint_save(ctx.conn, j), 0


def h_cp_load(ctx, a, j):
    return ops.checkpoint_load(ctx.conn, a.mode), 0


def h_export(ctx, a, j):
    out = a.out or str(ctx.workspace / "job-search-tracker.xlsx")
    if not out.lower().endswith(".xlsx"):
        raise UsageError("--out must name an .xlsx file, got %s" % out)
    if os.path.exists(out):
        with open(out, "rb") as fh:
            if fh.read(2) not in (b"PK", b""):
                raise UsageError("%s exists and is not a spreadsheet; choose another name" % out)
    return xlsx.export(ctx.conn, out), 0


def h_report(ctx, a, j):
    return reportmod.build(ctx.conn, a.mode, a.run_id, _locality(ctx)), 0


def h_input_park(ctx, a, j):
    return ops.input_park(ctx.conn, j), 0


def h_input_list(ctx, a, j):
    return ops.input_list(ctx.conn, a.status), 0


def h_input_resolve(ctx, a, j):
    return ops.input_resolve(ctx.conn, cvmod.load_profile(ctx.workspace), a.dry_run), 0


def h_input_dismiss(ctx, a, j):
    return ops.input_dismiss(ctx.conn, a.key, a.reason, a.run_id), 0


def h_requalify(ctx, a, j):
    prof = cvmod.load_profile(ctx.workspace)
    out = ops.requalify_sweep(ctx.conn, prof, _fx_fn(ctx), localitymod.country_regions(ctx.registry_dir),
                              localitymod.country_subregions(ctx.registry_dir), a.dry_run,
                              evidence=lambda r: jobflow.evidence_for(ctx.conn, db.rd(r)), form_block=lambda r: screen.place_block(ctx.conn, db.rd(r), prof))
    out["requeued_by_title"] = jobflow.requalify_titles(ctx, a.dry_run)  # title-only skips re-judged against the current cv-selection.json
    return out, 0


def h_maint_prune(ctx, a, j):
    try:
        return maintenance.prune(ctx.conn, ctx.workspace, a.dry_run, a.min_listings, a.stale_hours, a.now), 0
    except ValueError as exc:
        raise UsageError(str(exc))


def h_maint_unretire(ctx, a, j):
    try:
        return maintenance.unretire(ctx.conn, a.id), 0
    except ValueError as exc:
        raise UsageError(str(exc))


def h_audit(ctx, a, j):
    return auditmod.run_audit(ctx.conn), 0


# ------------------------------------------------------------------ parser
def _build():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", default=argparse.SUPPRESS)
    common.add_argument("--registry-dir", default=argparse.SUPPRESS)
    common.add_argument("--offline", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--rate", action="append", default=argparse.SUPPRESS, metavar="CUR=VALUE")
    top = JsonParser(prog="jobsearch.py", description="job-search data layer")
    top.add_argument("--workspace", default=None)
    top.add_argument("--registry-dir", default=None)
    top.add_argument("--offline", action="store_true", default=False)
    top.add_argument("--rate", action="append", default=None, metavar="CUR=VALUE")
    groups = top.add_subparsers(dest="group", parser_class=JsonParser)
    table = {}

    def cmd(group, action, handler, args=(), json_in=False, parent_group=None):
        gp = parent_group
        if action is None:
            p = groups.add_parser(group, parents=[common])
        else:
            p = gp.add_parser(action, parents=[common])
        if json_in:
            p.add_argument("--json", default=None)
            p.add_argument("--json-file", default=None)
        for flags, kw in args:
            p.add_argument(*flags if isinstance(flags, tuple) else (flags,), **kw)
        table[(group, action)] = (handler, json_in)
        return p

    def grp(name):
        g = groups.add_parser(name, parents=[common])
        sub = g.add_subparsers(dest="action", parser_class=JsonParser)
        return sub

    mode_req = [("--mode", dict(required=True, choices=MODES))]
    mode_opt = [("--mode", dict(default=None, choices=MODES))]
    cmd("init", None, h_init)
    cmd("preflight", None, h_preflight, mode_req)
    cmd("route", None, h_route, mode_req)
    s = grp("config")
    cmd("config", "validate", h_config_validate, parent_group=s)
    cmd("config", "migrate", h_config_migrate, [("--dry-run", dict(action="store_true"))], parent_group=s)
    s = grp("setup")
    cmd("setup", "questions", h_setup_questions, [("--tier", dict(default=None, choices=list(setupq.TIERS))), ("--all", dict(action="store_true"))], parent_group=s)
    cmd("setup", "answer", h_setup_answer, json_in=True, parent_group=s)
    cmd("setup", "decline", h_setup_decline, [("--id", dict(action="append", required=True))], parent_group=s)
    cmd("setup", "status", h_setup_status, parent_group=s)
    cmd("setup", "scaffold", h_setup_scaffold, [("--force", dict(action="store_true"))], json_in=True, parent_group=s)
    s = grp("run")
    cmd("run", "finish", h_run_finish, [("--run-id", dict(required=True)), ("--status", dict(default="completed", choices=["completed", "partial"]))], parent_group=s)
    cmd("run", "next", h_run_next, mode_req + [("--run-id", dict(required=True))], parent_group=s)
    cmd("run", "verify", h_run_verify, mode_req + [("--run-id", dict(required=True))], json_in=True, parent_group=s)
    cmd("run", "dispatch", h_run_dispatch, [("--run-id", dict(required=True)), ("--agent", dict(required=True)), ("--ref", dict(default=None))], parent_group=s)
    cmd("run", "step", h_run_step, mode_req + [("--run-id", dict(required=True)), ("--unit", dict(default=None)), ("--tab-id", dict(default=None)),
                                              ("--agent-ended", dict(action="store_true"))], parent_group=s)
    cmd("run", "handback", h_run_handback, [("--unit", dict(required=True)), ("--json", dict(default=None)), ("--json-file", dict(default=None))], parent_group=s)
    cmd("run", "watch", h_run_watch, [("--unit", dict(required=True)), ("--timeout", dict(type=int, default=watchmod.WATCH_TIMEOUT)),
                                      ("--stall-after", dict(type=int, default=watchmod.STALL_AFTER)),
                                      ("--progress", dict(action="store_true"))], parent_group=s)
    s = grp("job")
    cmd("job", "qualify", h_job_qualify, mode_req, json_in=True, parent_group=s)
    cmd("job", "check", h_job_check, json_in=True, parent_group=s)
    cmd("job", "check-batch", h_job_check_batch, json_in=True, parent_group=s)
    cmd("job", "prefetch", h_job_prefetch, json_in=True, parent_group=s)
    cmd("job", "start-apply", h_job_start_apply, mode_req, json_in=True, parent_group=s)
    cmd("job", "form", h_job_form, mode_req, json_in=True, parent_group=s)
    cmd("job", "finish", h_job_finish, mode_req, json_in=True, parent_group=s)
    cmd("job", "screen", h_job_screen, json_in=True, parent_group=s)
    cmd("job", "triage-batch", h_job_triage_batch, [("--unit", dict(required=True))], parent_group=s)
    cmd("job", "qualify-batch", h_job_qualify_batch, mode_req, json_in=True, parent_group=s)
    cmd("job", "add-batch", h_job_add_batch, json_in=True, parent_group=s)
    s = grp("profile")
    cmd("profile", "brief", h_profile_brief, parent_group=s)
    s = grp("source")
    cmd("source", "next", h_source_next, [("--kind", dict(required=True, choices=KINDS)), ("--include-blocked", dict(action="store_true")),
                                          ("--claim", dict(action="store_true")), ("--owner", dict(default=None)), ("--ttl", dict(type=int, default=None))],
        parent_group=s)
    cmd("source", "release", h_source_release, [("--id", dict(required=True)), ("--owner", dict(required=True))], parent_group=s)
    cmd("source", "update", h_source_update, [("--id", dict(required=True)), ("--status", dict(required=True, choices=ops.SOURCE_STATUS)),
                                              ("--last-page", dict(type=int, default=None)), ("--note", dict(default=None)), ("--run-id", dict(default=None)),
                                              ("--query", dict(default=None)), ("--exhausted", dict(action="store_true"))], parent_group=s)
    cmd("source", "get", h_source_get, [("--id", dict(required=True))], parent_group=s)
    cmd("source", "list", h_source_list, [("--kind", dict(default=None)), ("--status", dict(default=None))], parent_group=s)
    s = grp("coverage")
    cmd("coverage", "record", h_cov_record, [("--country", dict(required=True)), ("--source-id", dict(required=True)), ("--query", dict(required=True)),
                                             ("--results", dict(type=int, required=True)), ("--qualifying", dict(type=int, default=0)),
                                             ("--run-id", dict(default=None)), ("--scope", dict(default=None, choices=["global_remote", "country", "google"]))], parent_group=s)
    cmd("coverage", "status", h_cov_status, [("--region", dict(default=None)), ("--country", dict(default=None))], parent_group=s)
    cmd("coverage", "mark", h_cov_mark, [("--country", dict(required=True)), ("--status", dict(required=True, choices=ops.COVERAGE_MARKS))], parent_group=s)
    s = grp("opp")
    cmd("opp", "upsert", h_opp_upsert, json_in=True, parent_group=s)
    cmd("opp", "get", h_opp_get, [("--job-id", dict(required=True)), ("--brief", dict(action="store_true"))], parent_group=s)
    cmd("opp", "list", h_opp_list, [("--status", dict(default=None)), ("--application-status", dict(default=None)), ("--outreach-status", dict(default=None)),
                                    ("--origin", dict(default=None, choices=list(ops.ORIGINS))), ("--limit", dict(type=int, default=100))], parent_group=s)
    cmd("opp", "outreach-candidates", h_opp_cands, [("--limit", dict(type=int, default=50))], parent_group=s)
    cmd("opp", "set", h_opp_set, [("--job-id", dict(required=True)), ("--status", dict(default=None)), ("--application-status", dict(default=None)),
                                  ("--outreach-status", dict(default=None)), ("--cv", dict(default=None)), ("--notes", dict(default=None)),
                                  ("--home-eligibility", dict(default=None)), ("--nigeria-eligibility", dict(default=None, dest="home_eligibility_legacy", help=argparse.SUPPRESS)), ("--technical-fit", dict(default=None)), ("--last-verified", dict(default=None)),
                                  ("--duplicate-status", dict(default=None)), ("--salary-qualification", dict(default=None)),
                                  ("--gross-monthly-usd", dict(default=None)), ("--geo-facts", dict(default=None)), ("--comp-facts", dict(default=None)),
                                  ("--visa-sponsorship", dict(default=None)), ("--work-mode", dict(default=None)), ("--run-id", dict(default=None)),
                                  ("--force", dict(action="store_true"))],
        json_in=True, parent_group=s)
    s = grp("rules")
    cmd("rules", "evaluate", h_rules_eval, mode_opt, json_in=True, parent_group=s)
    cmd("rules", "platform", h_rules_platform, [("--url", dict(action="append", required=True))], parent_group=s)
    s = grp("cv")
    cmd("cv", "select", h_cv_select, json_in=True, parent_group=s)
    s = grp("fx")
    cmd("fx", "convert", h_fx_convert, [("--amount", dict(type=float, required=True)), ("--currency", dict(required=True)),
                                         ("--period", dict(required=True, choices=["hour", "day", "week", "month", "year"]))], parent_group=s)
    s = grp("dedupe")
    cmd("dedupe", "application", h_dedupe_app, json_in=True, parent_group=s)
    cmd("dedupe", "outreach", h_dedupe_out, [("--override-reason", dict(default=None)), ("--now", dict(default=None))], json_in=True, parent_group=s)
    s = grp("app")
    cmd("app", "record", h_app_record, mode_opt, json_in=True, parent_group=s)
    s = grp("contact")
    cmd("contact", "upsert", h_contact_upsert, json_in=True, parent_group=s)
    cmd("contact", "list", h_contact_list, [("--job-id", dict(default=None)), ("--employer", dict(default=None)), ("--limit", dict(type=int, default=500))],
        parent_group=s)
    s = grp("outreach")
    cmd("outreach", "record", h_out_record, mode_opt, json_in=True, parent_group=s)
    cmd("outreach", "compose", h_out_compose, json_in=True, parent_group=s)
    s = grp("email")
    cmd("email", "quota", h_email_quota, [("--now", dict(default=None))], parent_group=s)
    s = grp("followup")
    cmd("followup", "due", h_fu_due, [("--now", dict(default=None))], parent_group=s)
    cmd("followup", "record", h_fu_record, mode_opt, json_in=True, parent_group=s)
    s = grp("reply")
    cmd("reply", "update", h_reply, json_in=True, parent_group=s)
    s = grp("dnc")
    cmd("dnc", "add", h_dnc_add, json_in=True, parent_group=s)
    cmd("dnc", "check", h_dnc_check, json_in=True, parent_group=s)
    s = grp("skip")
    cmd("skip", "record", h_skip, json_in=True, parent_group=s)
    s = grp("lock")
    cmd("lock", "claim", h_lock_claim, [("--key", dict(required=True)), ("--ttl", dict(type=int, default=1800)), ("--owner", dict(required=True))], parent_group=s)
    cmd("lock", "release", h_lock_release, [("--key", dict(required=True)), ("--owner", dict(required=True))], parent_group=s)
    s = grp("checkpoint")
    cmd("checkpoint", "save", h_cp_save, json_in=True, parent_group=s)
    cmd("checkpoint", "load", h_cp_load, mode_req, parent_group=s)
    s = grp("input")
    cmd("input", "park", h_input_park, json_in=True, parent_group=s)
    cmd("input", "list", h_input_list, [("--status", dict(default="OPEN"))], parent_group=s)
    cmd("input", "resolve", h_input_resolve, [("--dry-run", dict(action="store_true"))], parent_group=s)
    cmd("input", "dismiss", h_input_dismiss, [("--key", dict(required=True)), ("--reason", dict(default=None)), ("--run-id", dict(default=None))], parent_group=s)
    s = grp("export")
    cmd("export", "xlsx", h_export, [("--out", dict(default=None))], parent_group=s)
    cmd("report", None, h_report, mode_req + [("--run-id", dict(required=True))])
    cmd("audit", None, h_audit)
    cmd("requalify", None, h_requalify, [("--dry-run", dict(action="store_true"))])
    s = grp("maintenance")
    cmd("maintenance", "prune", h_maint_prune, [("--dry-run", dict(action="store_true")), ("--min-listings", dict(type=int, default=30)),
                                                ("--stale-hours", dict(type=int, default=24)), ("--now", dict(default=None))], parent_group=s)
    cmd("maintenance", "unretire", h_maint_unretire, [("--id", dict(required=True))], parent_group=s)
    return top, table


def _heartbeat(ctx, key, a, j):
    """Record that a command just ran (the watchdog's sign of life). Never fails a command and never creates a database."""
    try:
        if os.path.isfile(os.path.join(str(ctx.workspace), ".job-search-state", "jobsearch.db")):  # paths.db_path would create the folder
            run_id = getattr(a, "run_id", None) or (j.get("run_id") if isinstance(j, dict) else None)
            if not run_id and getattr(a, "unit", None):
                run_id = (watchmod._get(ctx.conn, "unit:" + a.unit, {}) or {}).get("run_id")
            watchmod.touch(ctx.conn, key[0], key[1], run_id if isinstance(run_id, str) else None)
    except Exception:  # a heartbeat must never turn a successful command into an error
        pass


def main(argv=None, stdout=None, stdin=None):
    out = stdout or sys.stdout
    inp = stdin or sys.stdin
    ctx = None
    try:
        top, table = _build()
        a = top.parse_args(argv)
        if not a.group:
            raise UsageError("a command is required")
        key = (a.group, getattr(a, "action", None))
        if key not in table:
            raise UsageError("an action is required for %r" % a.group)
        handler, json_in = table[key]
        j = _read_json(a, inp) if json_in and handler is not h_opp_set else {}
        ctx = Ctx(a.workspace, a.registry_dir, a.offline, _rates(a.rate), getattr(a, "mode", None))
        if key in NEEDS_CONFIG or key[0] == "job":
            missing = configcheck.example_copy(ctx.workspace, include_missing=True)
            if missing:
                _emit(out, {"ok": False, "setup_required": True, "error": "No personal config (%s). Run /job-search-setup first." % ", ".join(missing),
                            "setup_message": _SETUP_MESSAGE})
                return 1
        result, code = handler(ctx, a, j)
        _heartbeat(ctx, key, a, j)
        _emit(out, result)
        return code
    except UsageError as exc:
        _emit(out, {"error": str(exc), "usage": True})
        return 2
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    except Exception as exc:  # internal error
        _emit(out, {"error": "%s: %s" % (type(exc).__name__, exc), "internal": True, "trace": traceback.format_exc(limit=6)})
        return 1
    finally:
        if ctx is not None:
            ctx.close()
