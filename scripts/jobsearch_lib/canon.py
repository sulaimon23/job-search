"""URL canonicalisation and text normalisation."""
import hashlib
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, unquote, quote

TRACK_PREFIXES = ("utm_", "mc_", "hsa_", "pk_", "vero_", "ga_")
TRACK_NAMES = {
    "gclid", "fbclid", "msclkid", "dclid", "yclid", "igshid", "_hsenc", "_hsmi", "ref", "referrer",
    "refid", "ref_src", "source", "src", "trk", "trkid", "trackingid", "tracking_id", "gh_src",
    "lever-source", "lever-origin", "sid", "cid", "campaign", "mkt_tok", "_ga", "fromsearch",
    "origin", "li_fat_id", "trackinginfo", "from", "dcr_ci",
}
# Bump whenever ats_keys / canonical_url / norm_title / _opp_keys logic changes: db.connect re-runs ops.backfill_keys when the stored
# meta 'keys_version' differs, so rows written under the old logic gain the new identity keys.
KEYS_VERSION = 3
COMPANY_SUFFIX = {
    "inc", "incorporated", "ltd", "limited", "llc", "llp", "plc", "gmbh", "ag", "sa", "sas", "bv", "nv",
    "corp", "corporation", "co", "company", "pty", "srl", "oy", "ab", "lp", "pllc", "kg", "ug",
}
TITLE_SYN = [
    (r"\bfront[\s-]+end\b", "frontend"), (r"\bback[\s-]+end\b", "backend"),
    (r"\bfull[\s-]+stack\b", "fullstack"), (r"\bsr\b", "senior"), (r"\bjr\b", "junior"),
    (r"\bdev ops\b", "devops"), (r"\bengineers\b", "engineer"), (r"\bdevelopers\b", "developer"),
]


def canonical_url(url):
    if not url:
        return ""
    u = str(url).strip()
    if not u:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
        u = "https://" + u.lstrip("/")
    try:
        p = urlsplit(u)
        host = (p.hostname or "").lower().rstrip(".")
        port = p.port
    except ValueError:
        return u.lower()
    if host.startswith("www."):
        host = host[4:]
    netloc = host + (":%d" % port if port and port not in (80, 443) else "")
    path = re.sub(r"/{2,}", "/", unquote(p.path))
    path = quote(path, safe="/:@!$&'()*+,;=-._~")
    path = path.rstrip("/")
    if host == "jobs.smartrecruiters.com" and path.startswith("/oneclick-ui/"):
        path = re.sub(r"/success$", "", path)  # post-submit confirmation page of the same publication
    q = []
    for k, v in parse_qsl(p.query, keep_blank_values=True):
        lk = k.lower()
        if lk in TRACK_NAMES or lk.startswith(TRACK_PREFIXES):
            continue
        q.append((k, v))
    q.sort()
    frag = p.fragment if (p.fragment.startswith("/") or p.fragment.startswith("!/")) else ""
    return urlunsplit(("https", netloc, path, urlencode(q), frag))


def host_of(url):
    try:
        s = str(url).strip()
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
            s = "https://" + s
        return (urlsplit(s).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm_employer(name):
    if not name:
        return ""
    s = _strip_accents(str(name)).lower().replace("&", " and ")
    # Drop parenthetical qualifiers a scraper or recruiter appends to the same employer, e.g.
    # "Pavago (client)", "Acme (confidential)" — never a different company.
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    toks = [t for t in s.split() if t]
    while toks and toks[0] == "the":
        toks.pop(0)
    while len(toks) > 1 and toks[-1] in COMPANY_SUFFIX:
        toks.pop()
    return " ".join(toks)


LOCATION_WORDS = {
    "remote", "remotely", "hybrid", "onsite", "on", "site", "in", "office", "fully", "100", "work", "from", "home", "wfh", "anywhere", "worldwide",
    "global", "globally", "international", "emea", "apac", "latam", "amer", "americas", "europe", "eu", "uk", "us", "usa", "u", "s", "k", "na",
    "north", "south", "east", "west", "central", "eastern", "western", "northern", "southern", "africa", "asia", "pacific", "middle", "america",
    "european", "union", "only", "based", "time", "zone", "timezone", "timezones", "zones", "cet", "cest", "est", "pst", "gmt", "utc", "wat",
    "or", "and", "f", "m", "d", "w", "x", "region", "countries", "country", "nigeria", "lagos",
}


def _is_location_segment(seg):
    from . import countries as _c
    parts = [x.strip() for x in re.split(r"[-,/|&;:+\u2013\u2014]+|\s+(?:and|or)\s+", seg) if x.strip()]
    if not parts:
        return False
    for part in parts:
        if _c.country_by_name(part):
            continue
        toks = [t for t in re.split(r"[^a-z0-9]+", part) if t]
        if not toks or not all(t in LOCATION_WORDS or _c.is_country_word(t) or t.isdigit() or re.match(r"^(utc|gmt)\d+$", t) for t in toks):
            return False
    return True


def strip_location_suffix(title):
    """Remove trailing location/work-mode qualifiers: "(Remote)", "- Remote", "– EMEA", "| Remote, US", "[Hybrid]"."""
    s = str(title)
    for _ in range(4):
        m = re.search(r"\s*[\(\[]([^\(\)\[\]]*)[\)\]]\s*$", s)
        if m and _is_location_segment(m.group(1).lower()):
            s = s[:m.start()]
            continue
        m = re.search(r"(?:\s+(?:-|\u2013|\u2014|\||/|:)|\s*,)\s*([^-\u2013\u2014|/,:]+)$", s)
        if m and _is_location_segment(m.group(1).lower()) and s[:m.start()].strip():
            s = s[:m.start()]
            continue
        break
    return s.strip() or str(title)


QUALIFIER_WORDS = {
    "exp", "experience", "needed", "required", "at", "least", "minimum", "min", "contract", "contractor", "contractual", "temporary", "temp",
    "permanent", "freelance", "urgent", "urgently", "hiring", "immediate", "immediately", "unpaid", "negotiable", "wfh", "remote", "hybrid",
    "onsite", "fulltime", "parttime", "fixedterm", "of", "plus",
}
DURATION_UNITS = {"year", "years", "yr", "yrs", "month", "months", "mo", "mos"}
_PHRASES = (("full-time", "fulltime"), ("full time", "fulltime"), ("part-time", "parttime"), ("part time", "parttime"),
            ("fixed-term", "fixedterm"), ("fixed term", "fixedterm"))


def _is_qualifier_group(text):
    """True when every token of a bracketed group is a posting qualifier word or a duration ("4 years", "3+ yrs", "6 months"). A bare
    number, a technology, a level or any other word ("Angular 9", "L5", "Level 2", "New Grad", "Intern", "Full Stack") makes it a role name."""
    t = text.lower()
    for a, b in _PHRASES:
        t = t.replace(a, b)
    toks = [x for x in re.split(r"[^a-z0-9+]+", t) if x]
    if not toks:
        return False
    i = 0
    while i < len(toks):
        tok = toks[i]
        if re.fullmatch(r"\d+\+?(?:-\d+\+?)?", tok):
            if i + 1 < len(toks) and toks[i + 1] in DURATION_UNITS:
                i += 2
                continue
            return False
        if tok in QUALIFIER_WORDS:
            i += 1
            continue
        return False
    return True


def strip_trailing_groups(title):
    """Remove trailing parenthetical/bracket groups that qualify the posting rather than name the role: "(4 Years Exp Needed At least)",
    "[Contract]", "(Urgent)". A group naming a specialisation or level, e.g. "(Angular)", "(Full Stack)", "(L5)", "(New Grad)", is kept:
    it separates distinct vacancies."""
    s = str(title)
    for _ in range(6):
        m = re.search(r"\s*[\(\[]([^\(\)\[\]]*)[\)\]]\s*$", s)
        if not m or not s[:m.start()].strip():
            break
        if not _is_qualifier_group(m.group(1)):
            break
        s = s[:m.start()]
    return s.strip() or str(title)


def norm_title(title):
    if not title:
        return ""
    s = strip_trailing_groups(strip_location_suffix(str(title)))
    s = _strip_accents(strip_location_suffix(s)).lower()
    s = re.sub(r"[\(\[]?\b[mfwdx]\s*/\s*[mfwdx](\s*/\s*[mfwdx])?\b[\)\]]?", " ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9+#/ -]+", " ", s)
    for pat, rep in TITLE_SYN:
        s = re.sub(pat, rep, s)
    s = re.sub(r"[^a-z0-9+#]+", " ", s)
    return " ".join(s.split())


def sha1_hex(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def job_id_for(canonical_or_key):
    return "J-" + sha1_hex(canonical_or_key)[:12]


def norm_email(email):
    return (email or "").strip().lower()


def email_domain(email):
    e = norm_email(email)
    return e.split("@", 1)[1] if "@" in e else ""


def canonical_linkedin(url):
    if not url:
        return ""
    c = canonical_url(url)
    p = urlsplit(c)
    return urlunsplit(("https", p.netloc.replace("uk.", "", 1) if p.netloc.startswith("uk.linkedin") else p.netloc,
                       p.path.lower(), "", ""))


# ------------------------------------------------------------------ ATS identity keys (BUILD-SPEC 8B)
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def ats_keys(url):
    """Stable vacancy identity derived from an ATS / board URL, e.g. ``gh:123``, ``lever:<uuid>``, ``li:456``."""
    out = []
    if not url:
        return out
    u = str(url).strip()
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
        u = "https://" + u.lstrip("/")
    try:
        p = urlsplit(u)
        host = (p.hostname or "").lower().rstrip(".")
    except ValueError:
        return out
    path = unquote(p.path or "")
    q = {}
    for k, v in parse_qsl(p.query, keep_blank_values=True):
        q.setdefault(k.lower(), v.strip())

    def add(k):
        if k not in out:
            out.append(k)
    if re.fullmatch(r"\d{3,}", q.get("gh_jid", "")):
        add("gh:" + q["gh_jid"])
    if host == "greenhouse.io" or host.endswith(".greenhouse.io"):
        m = re.search(r"/jobs/(\d{3,})(?:/|$)", path)
        if m:
            add("gh:" + m.group(1))
        if re.fullmatch(r"\d{3,}", q.get("token", "")) and "job_app" in path:
            add("gh:" + q["token"])
    if host == "jobs.lever.co" or host.endswith(".lever.co"):
        m = re.match(r"^/[^/]+/(%s)(?:/apply)?/?$" % _UUID, path, re.I)
        if m:
            add("lever:" + m.group(1).lower())
    if host == "jobs.ashbyhq.com":
        m = re.match(r"^/[^/]+/(%s)(?:/application)?/?$" % _UUID, path, re.I)
        if m:
            add("ashby:" + m.group(1).lower())
    if host == "apply.workable.com" or host.endswith(".workable.com"):
        m = re.search(r"/j/([A-Za-z0-9]{6,})(?:/apply)?/?$", path)
        if m:
            add("workable:" + m.group(1).lower())
        # jobs.workable.com/view/<token>/<slug>: a separate board-listing URL format Workable issues
        # for the same vacancy, with its own token unrelated to the apply:// /j/<code> above (so this
        # cannot be merged into the "workable:" key by regex alone, only self-deduped across repeats
        # of this same view link).
        m = re.search(r"/view/([A-Za-z0-9]{10,})(?:/|$)", path)
        if m:
            add("workable_view:" + m.group(1).lower())
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if re.fullmatch(r"\d{5,}", q.get("currentjobid", "")):
            add("li:" + q["currentjobid"])
        m = re.match(r"^/(?:comm/)?jobs/view/(?:[^/]*?-)?(\d{5,})/?$", path)
        if m:
            add("li:" + m.group(1))
    if host == "indeed.com" or host.endswith(".indeed.com") or re.match(r"^([a-z]{2}\.)?indeed\.[a-z.]+$", host):
        jk = q.get("jk") or q.get("vjk") or ""
        if re.fullmatch(r"[0-9a-fA-F]{8,}", jk):
            add("indeed:" + jk.lower())
    # SmartRecruiters: /Company/744000160531111 or /Company/744000160531111-title-slug
    # The numeric req ID is globally unique; strip any trailing slug for a stable key.
    if host == "jobs.smartrecruiters.com":
        m = re.match(r"^/[^/]+/(\d{10,})(?:-[^/]*)?/?$", path)
        if m:
            add("sr:" + m.group(1))
        # One-click apply flow: /oneclick-ui/company/<co>/publication/<uuid>(/success|/apply)? names the posting by publication uuid
        # (the job page uses the numeric id, so the two link only through the stored apply chain).
        m = re.match(r"^/oneclick-ui/company/[^/]+/publication/(%s)(?:/(?:success|apply))?/?$" % _UUID, path, re.I)
        if m:
            add("srpub:" + m.group(1).lower())
    if host == "wellfound.com" or host.endswith(".wellfound.com"):
        m = re.match(r"^/jobs/(\d+)(?:-[^/]*)?/?$", path)
        if m:
            add("wf:" + m.group(1))
    if host == "speedrun-talent-network.com" or host.endswith(".speedrun-talent-network.com"):
        m = re.match(r"^/jobs/(?:[^/]*-)?([0-9a-fA-F]{8})/?$", path)
        if m:
            add("srn:" + m.group(1).lower())
    return out
