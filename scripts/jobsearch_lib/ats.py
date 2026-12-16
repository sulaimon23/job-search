"""Read a vacancy and its application form straight from the applicant tracking system, over plain HTTP.

Greenhouse has a public API; Lever has a public posting API and a static apply page; Ashby and Workable answer the query their own
job pages send (undocumented: any unexpected answer is an AtsError and the caller falls back to the browser); Workable gives the
post without its form. Nothing is ever submitted here, and the live form is always evaluated again in the browser before an application is sent."""
import html as htmllib
import json
import re
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from . import fetch
from .canon import _UUID
from .fetch import plain_text

TIMEOUT_S = 12
DESCRIPTION_MAX = 20000  # location and visa wording is often in the last paragraph: keep the whole post


class AtsError(Exception):
    """Could not read the posting; says nothing about whether the vacancy is open."""


class Closed(Exception):
    """The ATS itself says this vacancy is no longer published."""


def locate(url):
    """(kind, organisation, vacancy id, host) for a Greenhouse, Lever, Ashby or jobs.workable.com vacancy URL, else None. A Workable
    link does not name the organisation ("")."""
    try:
        p = urlsplit(str(url or "").strip())
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    path, q = p.path or "", dict(parse_qsl(p.query))
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        m = re.match(r"^/([A-Za-z0-9_-]+)/jobs/(\d{3,})(?:/|$)", path)
        if m:
            return "greenhouse", m.group(1), m.group(2), host
        if path.startswith("/embed/job_app") and re.fullmatch(r"\d{3,}", q.get("token", "")) and re.fullmatch(r"[A-Za-z0-9_-]+", q.get("for", "")):
            return "greenhouse", q["for"], q["token"], host
    if host in ("jobs.lever.co", "jobs.eu.lever.co"):
        m = re.match(r"^/([^/]+)/(%s)(?:/|$)" % _UUID, path, re.I)
        if m:
            return "lever", unquote(m.group(1)), m.group(2).lower(), host
    if host == "jobs.ashbyhq.com":
        m = re.match(r"^/([^/]+)/(%s)(?:/|$)" % _UUID, path, re.I)
        if m:
            return "ashby", unquote(m.group(1)), m.group(2).lower(), host
    if host == "jobs.workable.com":
        m = re.match(r"^/view/([A-Za-z0-9]{16,})(?:/|$)", path)
        if m:
            return "workable", "", m.group(1), host
    return None


def has_form(url):
    """Whether ``read`` can also give the application form of this vacancy."""
    loc = locate(url)
    return bool(loc) and loc[0] != "workable"


def _json(url, **kw):
    fetch.pause(url)
    try:
        return json.loads(fetch.get(url, timeout=TIMEOUT_S, **kw))
    except fetch.FetchError as exc:
        if exc.status in (404, 410):
            raise Closed("HTTP %s from the applicant tracking system" % exc.status)
        raise AtsError(str(exc))
    except ValueError:
        raise AtsError("unexpected answer (not JSON) from %s" % urlsplit(url).netloc)


def _text(html):
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def _label(text):
    return re.sub(r"\s*[✱*]+\s*$", "", " ".join(str(text or "").split())).strip()


def _describe(location, extra, body):
    head = ["Location: %s" % location if location else ""] + list(extra)
    return ("\n".join(x for x in head if x) + "\n\n" + body).strip()[:DESCRIPTION_MAX]


# ------------------------------------------------------------------ Greenhouse
_GH_KINDS = {"input_text": "text", "textarea": "textarea", "input_file": "file", "multi_value_single_select": "select",
             "multi_value_multi_select": "checkbox"}


def parse_greenhouse(d):
    if not isinstance(d, dict) or not d.get("title"):
        raise AtsError("the Greenhouse answer has no vacancy")
    fields, partial = [], d.get("education") == "education_required"  # school/degree pickers are not listed by the API
    for q in (d.get("questions") or []) + (d.get("location_questions") or []):
        ff = [f for f in q.get("fields") or [] if f.get("type") != "input_hidden"]
        if not ff:
            continue
        f = next((x for x in ff if x.get("type") == "input_file"), ff[0])
        kind = _GH_KINDS.get(f.get("type"))
        if kind is None:
            partial = partial or bool(q.get("required"))
            kind = "text"
        item = {"label": _label(_text(q.get("label"))), "required": bool(q.get("required")), "kind": kind,
                "options": [_s(v.get("label")) for v in f.get("values") or [] if isinstance(v, dict)]}
        if not any(x["label"] == item["label"] for x in fields if item["label"] == "Location"):
            fields.append(item)
    demo = d.get("demographic_questions") if isinstance(d.get("demographic_questions"), dict) else {}
    for q in demo.get("questions") or []:
        if q.get("required"):
            fields.append({"label": _label(_text(q.get("label"))), "required": True, "kind": "select",
                           "options": [_s(v.get("label")) for v in q.get("answer_options") or []]})
    loc = _s((d.get("location") or {}).get("name")) if isinstance(d.get("location"), dict) else ""
    return {"title": _s(d["title"]), "location": loc, "description": _describe(loc, [], plain_text(_unescape_once(d.get("content")), DESCRIPTION_MAX)),
            "form": _form(fields, partial)}


def _unescape_once(v):
    return htmllib.unescape(_s(v))  # the API escapes the post's HTML once


# ------------------------------------------------------------------ Lever
def parse_lever_posting(d):
    if not isinstance(d, dict) or not d.get("text"):
        raise AtsError("the Lever answer has no vacancy")
    cat = d.get("categories") if isinstance(d.get("categories"), dict) else {}
    body = [_s(d.get("descriptionPlain"))]
    for x in d.get("lists") or []:
        if isinstance(x, dict):
            body += [_s(x.get("text")), plain_text(x.get("content"), DESCRIPTION_MAX)]
    body.append(_s(d.get("additionalPlain")))
    sal = d.get("salaryRange") if isinstance(d.get("salaryRange"), dict) else None
    extra = ["Workplace: %s" % d["workplaceType"] if _s(d.get("workplaceType")) else "",
             "Type: %s" % cat["commitment"] if _s(cat.get("commitment")) else "",
             "Salary: %s-%s %s %s" % (sal.get("min"), sal.get("max"), sal.get("currency"), sal.get("interval")) if sal else ""]
    loc = _s(cat.get("location"))
    return {"title": _s(d["text"]), "location": loc, "description": _describe(loc, extra, "\n".join(x for x in body if x))}


_LEVER_INPUT_RX = re.compile(r"<(input|textarea|select)\b([^>]*)>", re.I)


def _attr(attrs, name):
    m = re.search(r"""\b%s\s*=\s*(?:"([^"]*)"|'([^']*)')""" % name, attrs, re.I)
    return htmllib.unescape(m.group(1) if m.group(1) is not None else m.group(2)) if m else ""


def parse_lever_form(page):
    if 'id="application-form"' not in page:
        raise AtsError("no application form on the Lever page")
    page = re.sub(r"(?is)<(script|style|svg)\b.*?</\1>", "", page)
    fields, partial = [], False
    for chunk in re.split(r"<li\b[^>]*class=\"application-question\b", page)[1:]:
        chunk = chunk.split("</ul></div></div></li>")[0] if "data-qa=\"multiple-choice\"" in chunk or "data-qa=\"checkboxes\"" in chunk else chunk
        m = re.search(r"application-label[^>]*>(?:\s*<div class=\"text\">)?(.*?)</div>", chunk, re.S)
        label = _label(_text(m.group(1))) if m else ""
        inputs = [(t.lower(), a) for t, a in _LEVER_INPUT_RX.findall(chunk) if _attr(a, "type").lower() not in ("hidden", "button", "submit")]
        if not label or not inputs:
            continue  # the "Apply with LinkedIn" row
        tag, attrs = inputs[0]
        typ = _attr(attrs, "type").lower()
        required = "✱" in m.group(1) or bool(re.search(r"\brequired\b", attrs))
        options = []
        if typ in ("radio", "checkbox"):
            kind = typ
            options = [_attr(a, "value") for t, a in inputs if _attr(a, "type").lower() == typ]
        elif tag == "select":
            kind = "select"
            options = [_text(x) for v, x in re.findall(r"<option\b([^>]*)>(.*?)</option>", chunk, re.S | re.I) if _attr(v, "value")]
        elif tag == "textarea":
            kind = "textarea"
        else:
            kind = "file" if typ == "file" else "text"
        fields.append({"label": label, "required": required, "kind": kind, "options": list(dict.fromkeys(o for o in options if o))})
    if not any(f["kind"] == "file" for f in fields) or len(fields) < 2:
        raise AtsError("the Lever form could not be read")
    return _form(fields, partial)


# ------------------------------------------------------------------ Ashby
_ASHBY_QUERY = ("query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { jobPosting(organizationHostedJobsPageName: "
                "$organizationHostedJobsPageName, jobPostingId: $jobPostingId) { id title locationName secondaryLocationNames workplaceType employmentType "
                "compensationTierSummary descriptionHtml applicationForm { id sections { title fieldEntries { id isRequired field } } } } }")
_ASHBY_KINDS = {"String": "text", "Email": "text", "Phone": "text", "Url": "text", "SocialLink": "text", "Number": "text", "LongText": "textarea", "File": "file",
                "Location": "select", "ValueSelect": "select", "MultiValueSelect": "checkbox", "Boolean": "radio", "Date": "date"}


def parse_ashby(d):
    jp = (d.get("data") or {}).get("jobPosting") if isinstance(d, dict) and isinstance(d.get("data"), dict) else None
    if not isinstance(jp, dict) or not jp.get("title"):
        raise AtsError("the Ashby answer has no vacancy")
    fields, partial = [], False
    for sec in (jp.get("applicationForm") or {}).get("sections") or []:
        for e in sec.get("fieldEntries") or []:
            f = e.get("field") if isinstance(e.get("field"), dict) else {}
            if f.get("isDeactivated"):
                continue
            kind = _ASHBY_KINDS.get(f.get("type"))
            if kind is None:
                partial = partial or bool(e.get("isRequired"))
                kind = "text"
            options = ["Yes", "No"] if f.get("type") == "Boolean" else [_s(v.get("label")) for v in f.get("selectableValues") or [] if isinstance(v, dict)]
            fields.append({"label": _label(f.get("title")), "required": bool(e.get("isRequired")), "kind": kind, "options": options})
    loc = "; ".join(x for x in [_s(jp.get("locationName"))] + [_s(x) for x in jp.get("secondaryLocationNames") or []] if x)
    extra = ["Workplace: %s" % jp["workplaceType"] if _s(jp.get("workplaceType")) else "", "Type: %s" % jp["employmentType"] if _s(jp.get("employmentType")) else "",
             "Salary: %s" % jp["compensationTierSummary"] if _s(jp.get("compensationTierSummary")) else ""]
    return {"title": _s(jp["title"]), "location": loc, "description": _describe(loc, extra, plain_text(jp.get("descriptionHtml"), DESCRIPTION_MAX)),
            "form": _form(fields, partial) if fields else None}


# ------------------------------------------------------------------ Workable
def parse_workable(d):
    """One record of jobs.workable.com, as the search and the single-job address give it."""
    if not isinstance(d, dict) or not d.get("title"):
        raise AtsError("the Workable answer has no vacancy")
    if _s(d.get("state")) not in ("", "published"):
        raise Closed("Workable lists this vacancy as %s" % _s(d["state"]))
    places = [_s(x) for x in d.get("locations") or [] if isinstance(x, str) and x != "TELECOMMUTE"]
    loc = "; ".join(x for x in places if x)
    low, high = d.get("salaryFrom"), d.get("salaryTo")
    sal = "-".join(_s(x) for x in (low, high) if x)
    extra = ["Workplace: %s" % _s(d["workplace"]) if _s(d.get("workplace")) else "", "Type: %s" % _s(d["employmentType"]) if _s(d.get("employmentType")) else "",
             "Salary: %s %s per %s" % (sal, _s(d.get("salaryCurrencyIsoCode")), _s(d.get("salaryFrequency"))) if sal else ""]
    body = [plain_text(d.get(k), DESCRIPTION_MAX) for k in ("description", "requirementsSection", "benefitsSection")]
    body = "\n".join(x for x in body if x)
    company = d.get("company") if isinstance(d.get("company"), dict) else {}
    return {"title": _s(d["title"]), "employer": _s(company.get("title")), "location": loc, "salary": sal, "form": None,
            "description": _describe(loc, extra, body) if body else ""}


def _s(v):
    return "" if v is None else str(v).strip()


def _form(fields, partial):
    """``partial``: a required field of a type this reader does not know. Such a form is never used to skip or park a job."""
    return {"fields": fields, "partial": bool(partial)}


# ------------------------------------------------------------------ read
def read(url):
    """{ats, title, location, description, form} of one vacancy. Raises Closed or AtsError. At most two requests, 1 s apart."""
    loc = locate(url)
    if not loc:
        raise AtsError("not a Greenhouse, Lever, Ashby or Workable vacancy URL")
    kind, org, vid, host = loc
    if kind == "workable":
        out = parse_workable(_json("https://jobs.workable.com/api/v1/jobs/%s" % vid))
    elif kind == "greenhouse":
        out = parse_greenhouse(_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s?questions=true" % (org, vid)))
    elif kind == "lever":
        api = "https://api.eu.lever.co" if host == "jobs.eu.lever.co" else "https://api.lever.co"
        out = parse_lever_posting(_json("%s/v0/postings/%s/%s?mode=json" % (api, quote(org, safe=""), vid)))
        page = "https://%s/%s/%s/apply" % (host, quote(org, safe=""), vid)
        fetch.pause(page)
        try:
            out["form"] = parse_lever_form(fetch.get(page, timeout=TIMEOUT_S))
        except (fetch.FetchError, AtsError):
            out["form"] = None  # the post is still useful without its form
    else:
        d = _json("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting", json_body={
            "operationName": "ApiJobPosting", "query": _ASHBY_QUERY, "variables": {"organizationHostedJobsPageName": org, "jobPostingId": vid}})
        if isinstance(d, dict) and not d.get("errors") and isinstance(d.get("data"), dict) and "jobPosting" in d["data"] and d["data"]["jobPosting"] is None:
            # the query is undocumented: a vacancy is closed only when its own page says so too
            page = "https://jobs.ashbyhq.com/%s/%s" % (quote(org, safe=""), vid)
            fetch.pause(page)
            try:
                page = fetch.get(page, timeout=TIMEOUT_S)
            except fetch.FetchError as exc:
                if exc.status in (404, 410):
                    raise Closed("HTTP %s on the job page" % exc.status)
                raise AtsError(str(exc))
            if re.search(r'"posting"\s*:\s*null', page):
                raise Closed("the Ashby page shows no such job")
            raise AtsError("the Ashby query returned nothing but the page may still be open")
        out = parse_ashby(d)
    if not out["description"]:
        raise AtsError("the posting has no description")
    out["ats"] = kind
    return out
