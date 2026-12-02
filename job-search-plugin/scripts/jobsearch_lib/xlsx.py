"""Minimal XLSX writer (SpreadsheetML, inline strings) and tracker export."""
import math
import os
import re
import tempfile
import zipfile
from xml.sax.saxutils import escape

from . import db

# characters that are illegal in XML 1.0: C0 controls (except tab/LF/CR), lone surrogates, U+FFFE and U+FFFF
CTRL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
SHEETS = [
    ("Opportunities", ["Unique Job ID", "Employer", "Job title", "Country", "Region", "Location", "Job URL", "Original employer URL", "Application URL",
                       "Source platform", "Salary", "Currency", "Gross monthly USD", "Salary qualification", "Remote/hybrid/onsite", "Home-country eligibility",
                       "Visa sponsorship", "Technical fit", "CV selected", "Duplicate status", "Application status", "Outreach status",
                       "Last verified date", "Notes"]),
    ("Applications", ["Job ID", "Employer", "Role", "Application URL", "Submission date", "CV filename", "Submission result", "Confirmation evidence",
                      "ATS reference", "Failure or skip reason"]),
    ("Direct Outreach", ["Job ID", "Employer", "Hiring manager", "Contact position", "LinkedIn profile", "Professional email", "Email verification status",
                         "Source post URL", "Email subject", "Complete email body", "CV filename", "Gmail message reference", "Date sent", "Follow-up date",
                         "Reply status"]),
    ("Contacts", ["Contact ID", "Employer", "Name", "Position", "Email", "Email verification status", "LinkedIn profile", "Source post URL", "Do not contact",
                  "Updated"]),
    ("Email Log", ["Outreach ID", "Job ID", "Employer", "Recipient", "Subject", "Type", "Status", "Gmail message reference", "Date sent (UTC)",
                   "Date sent (local day)", "Reason"]),
    ("Country Coverage", ["ISO2", "Country", "Region", "Subregion", "Status", "Searches", "Global-remote searches", "Country-specific searches",
                          "Qualifying results", "Last searched"]),
    ("Source Registry", ["Source ID", "Name", "Kind", "Region", "Country", "URLs", "Status", "Last page", "Updated", "Note"]),
    ("Follow-up Queue", ["Outreach ID", "Job ID", "Employer", "Email", "Due date", "Status", "Reply status"]),
    ("Do Not Contact", ["Type", "Value", "Reason", "Added"]),
    ("Execution Checkpoints", ["Checkpoint ID", "Mode", "Run ID", "Phase", "Source ID", "Country", "Page", "Next action", "Pending", "Saved"]),
    ("Skipped Opportunities", ["URL", "Employer", "Position", "Source website", "Country", "Reason skipped", "Date", "Whether another source was used"]),
]


def col_letter(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref, v, style=0):
    st = ' s="%d"' % style if style else ""
    if v is None or v == "":
        return '<c r="%s"%s/>' % (ref, st)
    if isinstance(v, bool):
        v = "TRUE" if v else "FALSE"
    if isinstance(v, float) and not math.isfinite(v):
        return '<c r="%s"%s/>' % (ref, st)
    if isinstance(v, (int, float)):
        return '<c r="%s"%s t="n"><v>%s</v></c>' % (ref, st, repr(v) if isinstance(v, float) else v)
    t = CTRL.sub("", str(v))[:32000]
    return '<c r="%s"%s t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, st, escape(t))


def _sheet_xml(headers, rows):
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
           '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
           "<cols>%s</cols>" % "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i + 1, i + 1, min(60, max(14, len(h) + 4)))
                                      for i, h in enumerate(headers)),
           "<sheetData>"]
    out.append('<row r="1">%s</row>' % "".join(_cell("%s1" % col_letter(i), h, 1) for i, h in enumerate(headers)))
    for n, row in enumerate(rows, start=2):
        out.append('<row r="%d">%s</row>' % (n, "".join(_cell("%s%d" % (col_letter(i), n), v) for i, v in enumerate(row))))
    out.append("</sheetData></worksheet>")
    return "".join(out)


def write_workbook(path, sheets):
    """sheets: list of (name, headers, rows). Written to a temp file then renamed atomically."""
    path = str(path)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".xlsx.tmp", dir=d)
    os.close(fd)
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
          + "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1)
                    for i in range(len(sheets))) + "</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
          + "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(n, {'"': "&quot;"}), i + 1, i + 1) for i, (n, _h, _r) in enumerate(sheets))
          + "</sheets></workbook>")
    wbrels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
              + "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1)
                        for i in range(len(sheets)))
              + '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' % (len(sheets) + 1))
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
              '</styleSheet>')
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct)
            z.writestr("_rels/.rels", rels)
            z.writestr("xl/workbook.xml", wb)
            z.writestr("xl/_rels/workbook.xml.rels", wbrels)
            z.writestr("xl/styles.xml", styles)
            for i, (_n, h, r) in enumerate(sheets):
                z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), _sheet_xml(h, r))
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def _q(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def build_sheets(conn):
    from . import ops
    data = {}
    data["Opportunities"] = [[r["job_id"], r["employer"], r["title"], r["country"], r["region"], r["location"], r["job_url"], r["original_employer_url"],
                              r["application_url"], r["source_platform"] or r["source_id"], r["salary"], r["currency"], r["gross_monthly_usd"],
                              r["salary_qualification"], r["work_mode"], r["nigeria_eligibility"], r["visa_sponsorship"], r["technical_fit"],
                              r["cv_selected"], r["duplicate_status"], r["application_status"], r["outreach_status"], r["last_verified"], r["notes"]]
                             for r in _q(conn, "SELECT * FROM opportunities ORDER BY created_at, job_id")]
    data["Applications"] = [[r["job_id"], r["employer"], r["title"], r["application_url"], r["submitted_at"] or r["created_at"], r["cv_filename"],
                             r["result"], r["confirmation_evidence"], r["ats_reference"], r["reason"] or r["code"]]
                            for r in _q(conn, "SELECT a.*, o.employer, o.title FROM applications a LEFT JOIN opportunities o ON o.job_id=a.job_id ORDER BY a.id")]
    data["Direct Outreach"] = [[r["job_id"], r["employer"], r["cname"], r["cposition"], r["linkedin_url"], r["email"], r["verification_status"] or r["cver"],
                                r["source_post_url"], r["subject"], r["body"], r["cv_filename"], r["gmail_message_ref"] or r["gmail_confirmation"],
                                r["sent_at"], r["due_at"], r["reply_status"]]
                               for r in _q(conn, """SELECT o.*, c.name cname, c.position cposition, c.verification_status cver, f.due_at
                                                    FROM outreach o LEFT JOIN contacts c ON c.contact_id=o.contact_id
                                                    LEFT JOIN followups f ON f.outreach_id=o.outreach_id ORDER BY o.outreach_id""")]
    data["Contacts"] = []
    for r in _q(conn, "SELECT * FROM contacts ORDER BY created_at, contact_id"):
        dnc = bool(ops._dnc_hits(conn, employer=r["employer"], email=r["email"]))
        data["Contacts"].append([r["contact_id"], r["employer"], r["name"], r["position"], r["email"], r["verification_status"], r["linkedin_url"],
                                 r["source_post_url"], "YES" if dnc else "", r["updated_at"]])
    log = [[r["outreach_id"], r["job_id"], r["employer"], r["email"], r["subject"], "Outreach", r["status"], r["gmail_message_ref"] or r["gmail_confirmation"],
            r["sent_at"], r["sent_day"], r["reason"] or r["code"]] for r in _q(conn, "SELECT * FROM outreach ORDER BY outreach_id")]
    log += [[r["outreach_id"], r["job_id"], r["employer"], r["email"], r["subject"], "Follow-up", r["status"], r["gmail_message_ref"], r["sent_at"],
             r["sent_day"], r["last_error"]] for r in _q(conn, "SELECT f.*, o.job_id, o.employer, o.email FROM followups f JOIN outreach o ON o.outreach_id=f.outreach_id ORDER BY f.followup_id")
            if r["status"] in ("SENT", "SKIPPED")]
    data["Email Log"] = log
    data["Country Coverage"] = [[c["iso2"], c["name"], c["region"], c["subregion"], c["status"], c["searches"], c["global_remote_searches"],
                                 c["country_specific_searches"], c["qualifying"], c["last_searched"]] for c in ops.coverage_status(conn)["countries"]]
    data["Source Registry"] = [[r["id"], r["name"], r["kind"], r["region"], r["country"], " | ".join(db.jload(r["urls_json"], [])), r["status"], r["last_page"],
                                r["updated_at"], r["note"]] for r in _q(conn, "SELECT * FROM sources ORDER BY seq, id")]
    data["Follow-up Queue"] = [[r["outreach_id"], r["job_id"], r["employer"], r["email"], r["due_at"], r["status"], r["reply_status"]]
                               for r in _q(conn, "SELECT f.*, o.job_id, o.employer, o.email, o.reply_status FROM followups f JOIN outreach o ON o.outreach_id=f.outreach_id ORDER BY f.due_at")]
    data["Do Not Contact"] = [[r["kind"], r["value"], r["reason"], r["added_at"]] for r in _q(conn, "SELECT * FROM dnc ORDER BY id")]
    data["Execution Checkpoints"] = [[r["id"], r["mode"], r["run_id"], r["phase"], r["source_id"], r["country"], r["page"], r["next_action"], r["pending_json"], r["saved_at"]]
                                     for r in _q(conn, "SELECT * FROM checkpoints ORDER BY id")]
    data["Skipped Opportunities"] = [[r["url"], r["employer"], r["title"], r["sname"] or r["source_id"], r["country"], (r["code"] + (": " + r["reason"] if r["reason"] else "")),
                                      r["created_at"], r["alternative_source_used"]]
                                     for r in _q(conn, "SELECT k.*, s.name sname FROM skipped_items k LEFT JOIN sources s ON s.id=k.source_id ORDER BY k.id")]
    return [(n, h, data[n]) for n, h in SHEETS]


def export(conn, out_path):
    sheets = build_sheets(conn)
    write_workbook(out_path, sheets)
    return {"path": str(out_path), "sheets": {n: len(r) for n, _h, r in sheets}}
