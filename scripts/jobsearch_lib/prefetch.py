"""`job prefetch`: reject or shortlist the cards of a static job board listing page over plain HTTP, using the schema.org
JobPosting JSON-LD of each detail page, so the browser is only opened for listings that can still be applied to.

Policy is never re-implemented here: the structured facts are mapped onto the input of ``rules.evaluate`` (platform, geography,
compensation) and ``jobflow.qualify``. A card is rejected only on a clear verdict (see REJECT_CODES); anything unverified,
ambiguous or unreadable stays a candidate."""
import datetime
import html as htmllib
import json
import re
import time
from urllib.parse import urlsplit, urlunsplit

from . import cv as cvmod
from . import db, fetch, jobflow, locality as localitymod, ops, registry, rules
from .canon import canonical_url
from .countries import country_iso2
from .paths import UsageError

DEFAULT_MAX = 60  # a speedrun listing page has 50-51 cards
HARD_MAX = 100
# Verdicts decisive enough to reject on structured data alone. *_UNVERIFIED codes are deliberately absent: they mean "not stated".
REJECT_CODES = ("SKIPPED_EXCLUDED_PLATFORM", "SKIPPED_GEO_RESTRICTED", "SKIPPED_WORK_AUTH_REQUIRED", "SKIPPED_LOCALITY_OUT_OF_SCOPE",
                "SKIPPED_BELOW_MIN_COMPENSATION")
WORLDWIDE_WORDS = {"worldwide", "global", "anywhere", "world", "anywhere in the world", "remote worldwide", "international"}
US_STATES = {s.lower() for s in (
    "Alabama Alaska Arizona Arkansas California Colorado Connecticut Delaware Florida Georgia Hawaii Idaho Illinois Indiana Iowa Kansas "
    "Kentucky Louisiana Maine Maryland Massachusetts Michigan Minnesota Mississippi Missouri Montana Nebraska Nevada Ohio Oklahoma Oregon "
    "Pennsylvania Tennessee Texas Utah Vermont Virginia Washington Wisconsin Wyoming").split()} | {
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "rhode island", "south carolina",
    "south dakota", "west virginia", "district of columbia"}
CA_PROVINCES = {"alberta", "british columbia", "manitoba", "new brunswick", "newfoundland and labrador", "nova scotia", "ontario",
                "prince edward island", "quebec", "saskatchewan"}


def _s(v):
    return "" if v is None else str(v).strip()


DESCRIPTION_MAX = 6000


def plain_text(html, limit=DESCRIPTION_MAX):
    """A JobPosting description (HTML) as plain text: block tags become line breaks, entities are decoded, trimmed to ``limit``."""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", _s(html))
    text = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h[1-6]|/tr)\b[^>]*>", "\n", text)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\r\f\v\u00a0]+", " ", text)
    text = re.sub(r" ?\n[ \n]*", "\n", text).strip()
    return text[:limit]


# ------------------------------------------------------------------ JSON-LD -> rule inputs
def _names(node):
    """Names in an applicantLocationRequirements-like value (object, list or plain string)."""
    out = []
    if isinstance(node, list):
        for x in node:
            out += _names(x)
    elif isinstance(node, dict):
        n = node.get("name")
        if isinstance(n, str) and n.strip():
            out.append(n.strip())
        elif isinstance(n, list):
            out += [x.strip() for x in n if isinstance(x, str) and x.strip()]
    elif isinstance(node, str) and node.strip():
        out.append(node.strip())
    return out


def _role_country(posting):
    locs = posting.get("jobLocation")
    for loc in (locs if isinstance(locs, list) else [locs]):
        addr = loc.get("address") if isinstance(loc, dict) else None
        c = addr.get("addressCountry") if isinstance(addr, dict) else addr if isinstance(addr, str) else None
        if isinstance(c, dict):
            c = c.get("name")
        if isinstance(c, str) and country_iso2(c):
            return country_iso2(c)
    return ""


def geo_from_posting(posting):
    """(geo dict in the `job qualify` vocabulary, applicant location names). Empty geo when nothing structured is stated."""
    geo = {}
    jlt = posting.get("jobLocationType")
    if "TELECOMMUTE" in [str(x).upper() for x in (jlt if isinstance(jlt, list) else [jlt])]:
        geo["work_mode"] = "remote"
    rc = _role_country(posting)
    if rc:
        geo["role_country"] = rc
    names = _names(posting.get("applicantLocationRequirements"))
    if names:
        countries, areas, worldwide = [], [], False
        for n in names:
            low = n.lower()
            if low in WORLDWIDE_WORDS:
                worldwide = True
            elif country_iso2(n):
                countries.append(n)
            elif low in US_STATES:
                countries.append("United States")
            elif low in CA_PROVINCES:
                countries.append("Canada")
            else:
                areas.append(low)
        countries = list(dict.fromkeys(countries))
        if worldwide:
            geo["explicit_worldwide"] = True
        if countries:
            geo["accepted_countries"] = countries
        if areas:
            geo["accepted_regions"] = areas
        if countries and not areas and not worldwide and geo.get("work_mode") == "remote":
            # Listed applicant countries only: structured metadata is not the post saying applicants must be there, so
            # no residence_requirement_quote and the rules never reject on it (the agent reads the post when applying).
            geo["requires_residence_in"] = countries
    return geo, names


def comp_from_posting(posting):
    """`compensation` input from baseSalary (a stated base pay), or None."""
    bs = posting.get("baseSalary")
    if not isinstance(bs, dict):
        return None
    val = bs.get("value") if isinstance(bs.get("value"), dict) else bs
    out = {}
    for src, dst in (("minValue", "min_amount"), ("maxValue", "max_amount")):
        v = val.get(src)
        if isinstance(v, str):
            try:
                v = float(v.replace(",", ""))
            except ValueError:
                v = None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            out[dst] = v
    if not out and isinstance(val.get("value"), (int, float)) and not isinstance(val.get("value"), bool) and val["value"] > 0:
        out["min_amount"] = val["value"]
    cur = _s(bs.get("currency") or val.get("currency"))
    unit = _s(val.get("unitText")).lower()
    per = {"year": "year", "annual": "year", "yearly": "year", "month": "month", "monthly": "month", "week": "week", "weekly": "week",
           "day": "day", "daily": "day", "hour": "hour", "hourly": "hour"}.get(unit)
    if not out or not cur or not per:
        return None
    out.update({"currency": cur.upper(), "period": per, "guaranteed": True})
    return out


def _parse_date(v):
    t = _s(v)
    if not t:
        return None
    try:
        if len(t) == 10:
            return datetime.datetime.strptime(t, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
        d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def closed_reason(posting, now=None):
    now = now or db.utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    vt = _parse_date(posting.get("validThrough"))
    if vt and vt < now:
        return "validThrough %s is in the past" % _s(posting.get("validThrough"))
    return None  # datePosted age is never a reason: long-open vacancies are real; only validThrough (or HTTP 404/410) closes one


def off_discipline(ctx, title):
    """cv.title_off_discipline against the workspace's cv-selection.json (None when it cannot be read)."""
    try:
        return cvmod.title_off_discipline(title, cvmod.load_selection(ctx.workspace))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ command
def _clean_url(url):
    u = urlsplit(url)
    return urlunsplit((u.scheme, u.netloc.lower(), u.path.rstrip("/") or "/", "", ""))


def _first_reject(ev):
    for name in rules.CHECK_ORDER:
        c = ev["checks"].get(name) or {}
        if c.get("status") == "fail" and c.get("code") in REJECT_CODES:
            return c["code"], list(c.get("reasons") or [])
    return None, []


def _source_extra(conn, sid):
    row = conn.execute("SELECT extra_json FROM sources WHERE id=?", (sid,)).fetchone()
    return db.jload(row["extra_json"], {}) if row else {}


def _record_reject(conn, run_id, source_id, url, apply_url, employer, title, country, facts, code, reasons):
    fields = {"job_url": url, "application_url": apply_url or "", "employer": employer, "title": title, "country": country,
              "source_id": source_id, "run_id": run_id, "status": "NEW"}
    fields.update({k: v for k, v in facts.items() if k in ops.OPP_TEXT_FIELDS})
    if facts.get("gross_monthly_usd") is not None:
        fields["gross_monthly_usd"] = facts["gross_monthly_usd"]
    jid = ops.opp_upsert(conn, fields)["job_id"]
    sk = ops.skip_record(conn, {"job_id": jid, "run_id": run_id, "url": url, "employer": employer, "title": title, "source_id": source_id,
                                "country": country, "code": code, "phase": "qualification", "reason": reasons})
    return {"url": url, "code": code, "reason": "; ".join(reasons), "job_id": sk.get("job_id") or jid}


BACKFILL_TIMEOUT_S = 8  # `run next` calls backfill inline: a slow board must not make the run wait


def http_source(conn, source_id):
    return _s(_source_extra(conn, source_id).get("fetch")) == "http_jsonld"


def backfill(ctx, run_id, job_id):
    """Give a stored NEW job of an HTTP board the description it was stored without, with one HTTP request to its board
    page, so the agent can qualify it from `opp get` without a browser. A vacancy the board no longer serves (HTTP 404/410,
    validThrough in the past) is closed here. Returns None when the job needs nothing (not NEW, already described, not an
    HTTP board), else {job_id, result: described|closed|unreadable, reason?}. Changes nothing else about the job."""
    conn = ctx.conn
    r = conn.execute("SELECT job_id, status, job_url, title, employer, source_id, country, description, notes FROM opportunities WHERE job_id=?",
                     (job_id,)).fetchone()
    if (not r or r["status"] != "NEW" or _s(r["description"]) or not re.match(r"^https?://", _s(r["job_url"]), re.I)
            or not http_source(conn, r["source_id"])):
        return None

    def changed():
        """The request can take seconds: another session may have picked the job up meanwhile. Then nothing is written."""
        now = conn.execute("SELECT status, description FROM opportunities WHERE job_id=?", (job_id,)).fetchone()
        return not now or now["status"] != "NEW" or bool(_s(now["description"]))

    def unreadable(reason):
        return {"job_id": job_id, "result": "unreadable", "reason": reason}

    def closed(reason):
        if changed():
            return unreadable("the job changed while its page was being fetched")
        ops.skip_record(conn, {"job_id": job_id, "run_id": run_id, "url": r["job_url"], "employer": r["employer"], "title": r["title"],
                               "source_id": r["source_id"], "country": r["country"], "code": "SKIPPED_VACANCY_CLOSED", "phase": "qualification",
                               "reason": "%s (checked over HTTP before dispatch, no browser used)" % reason})
        return {"job_id": job_id, "result": "closed", "reason": reason}

    fetch.pause()
    try:
        page = fetch.get(r["job_url"], timeout=BACKFILL_TIMEOUT_S)
    except fetch.FetchError as exc:
        if exc.status in (404, 410):
            return closed("detail page returned HTTP %s" % exc.status)
        return unreadable(str(exc))
    posting = fetch.parse_jsonld_jobposting(page)
    if posting is None:
        return unreadable("no JobPosting JSON-LD on the board page")
    # a redirect or a "similar jobs" page can serve some OTHER vacancy: only the stored one may close this job or describe it
    org = posting.get("hiringOrganization")
    employer = _s(org.get("name") if isinstance(org, dict) else org)
    if not _s(r["title"]) or ops.norm_title(posting.get("title")) != ops.norm_title(r["title"]) or (
            _s(r["employer"]) and employer and ops.norm_employer(employer) != ops.norm_employer(r["employer"])):
        return unreadable("the page describes %r, not the stored vacancy %r" % (_s(posting.get("title")), _s(r["title"])))
    gone = closed_reason(posting)
    if gone:
        return closed(gone)
    description = plain_text(posting.get("description"))
    if not description:
        return unreadable("the posting has no description")
    if changed():
        return unreadable("the job changed while its page was being fetched")
    fields = {"description": description}
    if not _s(r["notes"]) or _s(r["notes"]).startswith("prefetch:"):  # only the crawl's own note is replaced
        fields["notes"] = "prefetch: description fetched over HTTP: qualify from the stored record, no browser needed until applying"
    ops.opp_set(conn, job_id, fields, run_id)
    return {"job_id": job_id, "result": "described"}


def prefetch(ctx, j):
    t0 = time.monotonic()
    conn = ctx.conn
    source_id, run_id, url = _s(j.get("source_id")), _s(j.get("run_id")), _s(j.get("url"))
    if not source_id or not run_id or not url:
        raise UsageError("source_id, run_id and url are required")
    if not re.match(r"^https?://", url, re.I):
        raise UsageError("url must be an http(s) listing URL")
    mx = j.get("max", DEFAULT_MAX)
    if isinstance(mx, bool) or not isinstance(mx, int) or mx < 1:
        raise UsageError("max must be a positive integer")
    mx = min(mx, HARD_MAX)
    extra = _source_extra(conn, source_id)
    pattern = _s(j.get("card_pattern")) or _s(extra.get("card_pattern")) or fetch.DEFAULT_CARD_PATTERN
    try:
        re.compile(pattern)
    except re.error as exc:
        raise UsageError("invalid card_pattern: %s" % exc)

    out = {"listing": url, "cards": 0, "skipped_known": 0, "rejected": [], "candidates": [], "unprocessed": 0, "next_page_url": None,
           "errors": []}
    try:
        listing_html = fetch.get(url)
    except fetch.FetchError as exc:
        out.update(error="listing fetch failed: %s" % exc, elapsed_s=round(time.monotonic() - t0, 2))
        return out, 1
    cards = fetch.extract_card_links(listing_html, url, pattern)
    out["cards"] = len(cards)
    out["next_page_url"] = fetch.next_page_url(listing_html, url)
    if not cards:
        out["errors"].append("no card links matched %s: layout changed or page empty" % pattern)
    batch = ops.job_check_batch(conn, {"urls": cards, "run_id": run_id, "source_id": source_id}) if cards else {"results": []}
    todo = []
    for r in batch["results"]:
        if r["action"] == "skip":
            out["skipped_known"] += 1
        else:
            todo.append(r)
    if len(todo) > mx:
        out["unprocessed"] = len(todo) - mx
        todo = todo[:mx]

    prof = jobflow._profile(ctx)
    excluded = registry.load_excluded(ctx.registry_dir)
    fx_fn = jobflow._fx_fn(ctx)
    cr, cs = localitymod.country_regions(ctx.registry_dir), localitymod.country_subregions(ctx.registry_dir)
    mode = _s(j.get("mode")) or "job-board"

    def rejected(item):
        out["rejected"].append(item)

    def handle(r):
            card = r["url"]
            if r.get("status") == "QUALIFIED" and r.get("job_id"):  # already qualified earlier: nothing to learn from the page
                opp = ops.opp_get(conn, r["job_id"])["opportunity"]
                out["candidates"].append({"job_id": r["job_id"], "url": card, "apply_url": opp.get("application_url") or None, "title": opp.get("title"),
                                          "employer": opp.get("employer"), "status": "QUALIFIED", "location_facts": opp.get("geo_facts")})
                return
            fetch.pause()
            try:
                page = fetch.get(card)
            except fetch.FetchError as exc:
                if exc.status in (404, 410):
                    rejected(_record_reject(conn, run_id, source_id, card, "", "", "", "", {}, "SKIPPED_VACANCY_CLOSED", ["detail page returned HTTP %s" % exc.status]))
                else:
                    out["errors"].append("%s: %s" % (card, exc))
                    out["candidates"].append({"job_id": r.get("job_id"), "url": card, "apply_url": None, "title": None, "employer": None,
                                              "status": None, "location_facts": None, "note": "detail page unreadable: open it in the browser"})
                return
            posting = fetch.parse_jsonld_jobposting(page)
            if posting is None:
                out["candidates"].append({"job_id": r.get("job_id"), "url": card, "apply_url": fetch.extract_apply_url(page, None, card), "title": None,
                                          "employer": None, "status": None, "location_facts": None, "note": "no JobPosting JSON-LD: open it in the browser"})
                return
            title = _s(posting.get("title"))
            description = plain_text(posting.get("description"))
            org = posting.get("hiringOrganization")
            employer = _s(org.get("name") if isinstance(org, dict) else org)
            apply_url = fetch.extract_apply_url(page, posting, card)
            geo, applicant = geo_from_posting(posting)
            comp = comp_from_posting(posting)
            country = geo.get("role_country", "")
            urls = [u for u in (card, apply_url) if u]

            chk = ops.job_check(conn, {"urls": urls, "employer": employer, "title": title})
            if chk["action"] == "skip":  # the same vacancy was handled through its ATS URL: link the board URL to it and move on
                ops.opp_upsert(conn, {"job_url": card, "application_url": apply_url or "", "employer": employer, "title": title, "run_id": run_id})
                out["skipped_known"] += 1
                return

            code, reasons, facts = None, [], {}
            ev = rules.evaluate({"urls": urls, "geo": geo, "compensation": comp, "country": country,
                                 "checks": ["platform", "geography", "compensation"]}, prof, excluded, fx_fn, cr, cs)
            facts = jobflow.derive_facts({"geo": geo, "compensation": comp or {}}, ev)
            closed = closed_reason(posting)
            off = None if closed else off_discipline(ctx, title)
            if closed:
                code, reasons = "SKIPPED_VACANCY_CLOSED", [closed]
            elif off:
                code, reasons = "SKIPPED_TECHNICAL_MISMATCH", ["title %r matches no CV category or keyword and %s" % (title, off)]
            else:
                code, reasons = _first_reject(ev)
            if code:
                rejected(_record_reject(conn, run_id, source_id, card, apply_url, employer, title, country, facts, code, reasons))
                return

            upsert = ops.opp_upsert(conn, dict(
                {k: v for k, v in facts.items() if k in ops.OPP_TEXT_FIELDS},
                job_url=card, application_url=apply_url or "", gross_monthly_usd=facts.get("gross_monthly_usd"), employer=employer, title=title, country=country, source_id=source_id,
                posted_at=_s(posting.get("datePosted")), run_id=run_id, status="NEW", description=description,
                notes=("prefetch: structured facts and the description are stored: qualify from them, no browser needed until applying"
                       if description else "prefetch: JSON-LD facts only; description not read, technical fit not scored")))
            jid = upsert["job_id"]
            item = {"job_id": jid, "url": card, "apply_url": apply_url, "title": title, "employer": employer, "status": "NEW",
                    "description_stored": bool(description),
                    "location_facts": dict(geo, applicant_locations=applicant, geo_check=ev["checks"]["geography"]["status"],
                                           geo_reasons=ev["checks"]["geography"]["reasons"])}
            if comp:
                item["compensation"] = comp
            if ev["decision"] == "proceed":  # every structured check passed: qualify through the normal flow (CV selection included)
                q = jobflow.qualify(ctx, mode, {"job_id": jid, "run_id": run_id, "urls": urls, "geo": geo, "compensation": comp,
                                                "country": country})
                if q.get("decision") == "skip":
                    rejected({"url": card, "code": q.get("code"), "reason": "; ".join(q.get("reasons") or []), "job_id": jid})
                    return
                item["status"] = q.get("status") or item["status"]
            out["candidates"].append(item)

    for r in todo:
        try:
            handle(r)
        except Exception as exc:  # one malformed card (e.g. baseSalary min > max) must not abort the crawl: it stays a candidate
            out["errors"].append("%s: %s" % (r.get("url"), exc))
            out["candidates"].append({"job_id": r.get("job_id"), "url": r.get("url"), "apply_url": None, "title": None, "employer": None, "status": None,
                                      "location_facts": None, "error": str(exc), "note": "prefetch error (%s): open it in the browser" % exc})
    out["elapsed_s"] = round(time.monotonic() - t0, 2)
    out["rejected_by_code"] = {}
    for x in out["rejected"]:
        out["rejected_by_code"][x["code"]] = out["rejected_by_code"].get(x["code"], 0) + 1
    return out, 0
