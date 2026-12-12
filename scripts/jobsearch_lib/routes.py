"""Mode routes (BUILD-SPEC section 5)."""

A = {
    "pipeline": "job-pipeline", "signals": "hiring-signal-discovery", "outreach": "outreach", "auditor": "database-auditor",
}
PHASES = {
    "preflight": (None, "Run `preflight --mode M`: init DB, verify CVs and registry, open run, load resume checkpoint, email quota."),
    "chrome_check": (None, "Load Claude in Chrome tools and call tabs_context_mcp; failure means browser unavailable for the whole run."),
    "gmail_check": (None, "Verify Gmail web UI in Chrome (the connector is read-only); failure means sends are skipped with SKIPPED_GMAIL_UNAVAILABLE."),
    "job_pipeline": (A["pipeline"], "Loop `run step`: it hands out one unit at a time (apply to one qualified job, judge stored jobs from text, search one source) with its agent and prompt; applying is interleaved with searching."),
    "hiring_signal_discovery": (A["signals"], "Search LinkedIn posts/Google/people for hiring signals and verified contacts; upsert contacts and opportunities."),
    "outreach": (A["outreach"], "Send at most 10 emails/day: DB outreach candidates plus new signals; dedupe, quota, attach CV, record with Gmail evidence."),
    "followups": (A["outreach"], "Send the single +7 day follow-up for due outreach without replies; never for DNC."),
    "audit": (A["auditor"], "Run `audit`; resolve or report integrity issues."),
    "export": (None, "Run `export xlsx` to regenerate job-search-tracker.xlsx."),
    "report": (None, "Run `report --mode M --run-id R` and `run finish`; present counts and continuation point."),
}
ROUTES = {
    "job-board": ["preflight", "chrome_check", "job_pipeline", "audit", "export", "report"],
    "emails": ["preflight", "chrome_check", "gmail_check", "hiring_signal_discovery", "outreach", "followups", "audit", "export", "report"],
    "run": ["preflight", "chrome_check", "gmail_check", "job_pipeline",
            "hiring_signal_discovery", "outreach", "followups", "audit", "export", "report"],
}
FORBIDDEN = {"job-board": ["send_email", "followup_email"], "emails": ["formal_application"], "run": []}
OUTREACH_DESC = "outreach (db candidates via `opp outreach-candidates` + new signals)"


def route(mode):
    if mode not in ROUTES:
        raise ValueError("unknown mode %r" % mode)
    phases = []
    for name in ROUTES[mode]:
        agent, desc = PHASES[name]
        if name == "outreach":
            desc = OUTREACH_DESC + ". " + desc
        phases.append({"phase": name, "agent": agent, "description": desc})
    return {"mode": mode, "phases": phases, "order": list(ROUTES[mode]), "forbidden": list(FORBIDDEN[mode])}
