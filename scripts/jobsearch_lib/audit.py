"""Integrity audit."""
from . import db, ops


def run_audit(conn):
    issues = []

    def add(code, severity, detail, **kw):
        d = {"code": code, "severity": severity, "detail": detail}
        d.update(kw)
        issues.append(d)

    for r in conn.execute("SELECT job_id, count(*) n FROM applications WHERE result='SUBMITTED' GROUP BY job_id HAVING n>1"):
        add("DUPLICATE_SUBMITTED", "error", "job has %d SUBMITTED applications" % r["n"], job_id=r["job_id"])
    for r in conn.execute("SELECT id, job_id FROM applications WHERE result='SUBMITTED' AND COALESCE(trim(confirmation_evidence),'')=''"):
        add("SUBMITTED_WITHOUT_EVIDENCE", "error", "SUBMITTED application has no confirmation evidence", application_id=r["id"], job_id=r["job_id"])
    for r in conn.execute("SELECT outreach_id, job_id FROM outreach WHERE status='SENT' AND COALESCE(trim(gmail_message_ref),'')='' AND COALESCE(trim(gmail_confirmation),'')=''"):
        add("SENT_WITHOUT_GMAIL_REF", "error", "SENT outreach has no Gmail message reference or confirmation", outreach_id=r["outreach_id"], job_id=r["job_id"])
    for r in conn.execute("SELECT outreach_id, job_id FROM outreach WHERE status='DRAFTED' AND COALESCE(trim(gmail_confirmation),'')=''"):
        add("DRAFTED_WITHOUT_EVIDENCE", "error", "DRAFTED outreach has no draft confirmation evidence", outreach_id=r["outreach_id"], job_id=r["job_id"])
    for r in conn.execute("SELECT followup_id, outreach_id FROM followups WHERE status='SENT' AND COALESCE(trim(gmail_message_ref),'')=''"):
        add("FOLLOWUP_SENT_WITHOUT_GMAIL_REF", "error", "SENT follow-up has no Gmail message reference", followup_id=r["followup_id"], outreach_id=r["outreach_id"])
    days = {}
    for r in conn.execute("SELECT sent_day, count(*) n FROM outreach WHERE status='SENT' GROUP BY sent_day"):
        days[r["sent_day"]] = days.get(r["sent_day"], 0) + r["n"]
    for r in conn.execute("SELECT sent_day, count(*) n FROM followups WHERE status='SENT' GROUP BY sent_day"):
        days[r["sent_day"]] = days.get(r["sent_day"], 0) + r["n"]
    for d, n in sorted(days.items()):
        if d and n > ops.QUOTA_LIMIT:
            add("QUOTA_EXCEEDED", "error", "%d emails sent on %s (limit %d)" % (n, d, ops.QUOTA_LIMIT), date_lagos=d)
    seen_violation = set()
    for table, idcol in (("outreach", "outreach_id"), ("followups", "followup_id")):
        for r in conn.execute("SELECT %s rid, violations FROM %s WHERE COALESCE(violations,'') NOT IN ('','[]')" % (idcol, table)):
            for v in db.jload(r["violations"], []) or []:
                c = v.get("code") if isinstance(v, dict) else str(v)
                if c == "QUOTA_EXCEEDED":
                    continue  # reported once per local day below/above from the counts
                k = (table, r["rid"], c)
                if k in seen_violation:
                    continue
                seen_violation.add(k)
                add(c, "error", "%s %s recorded with violation %s" % (table, r["rid"], c), **{idcol: r["rid"]})
    for r in conn.execute("SELECT key, owner, expires_at FROM locks"):
        if r["expires_at"] <= db.now_iso():
            if r["key"].startswith(ops.WORK_LOCK_PREFIXES):  # discovery work locks: the next claim reclaims them, nothing is stuck
                add("ORPHAN_LOCK", "warning", "expired source/country lock (reclaimable by the next claim)", key=r["key"], owner=r["owner"],
                    expires_at=r["expires_at"], reclaimable=True)
            else:
                add("ORPHAN_LOCK", "error", "expired lock still present", key=r["key"], owner=r["owner"], expires_at=r["expires_at"])
    for r in conn.execute("SELECT job_id, updated_at FROM opportunities WHERE status='APPLYING'"):
        keys = ops.job_lock_keys(r["job_id"])
        if not conn.execute("SELECT 1 FROM locks WHERE key IN (%s) AND expires_at>?" % ",".join("?" * len(keys)), keys + [db.now_iso()]).fetchone():
            add("STUCK_APPLYING", "error", "opportunity in APPLYING with no live lock", job_id=r["job_id"], updated_at=r["updated_at"])
    for r in conn.execute("SELECT id, kind FROM sources WHERE status='in_progress'"):
        if not conn.execute("SELECT 1 FROM checkpoints WHERE source_id=?", (r["id"],)).fetchone():
            add("SOURCE_IN_PROGRESS_WITHOUT_CHECKPOINT", "warning", "source in_progress but no checkpoint references it", source_id=r["id"])
    errors = [i for i in issues if i["severity"] == "error"]
    return {"ok": not errors, "error_count": len(errors), "warning_count": len(issues) - len(errors), "issues": issues}
