"""Deterministic skip-rule engine (BUILD-SPEC section 4)."""
import datetime
import difflib
import math
import os
import re
from functools import lru_cache
from urllib.parse import urlsplit, parse_qsl, unquote

from . import fx as fxmod
from . import locality as localitymod
from .countries import as_list, country_by_name, country_iso2, norm_country
from .paths import UsageError

SKIP_CODES = [
    "SKIPPED_EXCLUDED_PLATFORM", "SKIPPED_LOGIN_REQUIRED", "SKIPPED_ACCOUNT_CREATION_REQUIRED", "SKIPPED_CAPTCHA_OR_VERIFICATION",
    "SKIPPED_SITE_INACCESSIBLE", "SKIPPED_VACANCY_CLOSED", "SKIPPED_EMPLOYER_UNVERIFIED", "SKIPPED_UNKNOWN_MANDATORY_FIELD",
    "SKIPPED_UNKNOWN_LEGAL_DECLARATION", "SKIPPED_GEO_RESTRICTED", "SKIPPED_GEO_UNVERIFIED", "SKIPPED_WORK_AUTH_REQUIRED",
    "SKIPPED_BELOW_MIN_COMPENSATION", "SKIPPED_COMPENSATION_UNVERIFIED", "SKIPPED_TECHNICAL_MISMATCH", "SKIPPED_CV_UNAVAILABLE",
    "SKIPPED_DUPLICATE_APPLICATION", "SKIPPED_DUPLICATE_OUTREACH", "SKIPPED_DO_NOT_CONTACT", "SKIPPED_NO_VERIFIED_EMAIL",
    "SKIPPED_NO_CONTACT_FOUND", "SKIPPED_EMAIL_QUOTA_REACHED", "SKIPPED_GMAIL_UNAVAILABLE", "SKIPPED_ATTACHMENT_FAILED",
    "SKIPPED_BROWSER_UNAVAILABLE", "SKIPPED_MODE_FORBIDDEN", "SKIPPED_LOCALITY_OUT_OF_SCOPE", "SKIPPED_FORM_EXTRACTION_UNVERIFIED",
    "SKIPPED_RETRY_LIMIT",
]
CHECK_ORDER = ["platform", "access", "geography", "compensation", "technical", "form"]
WORLDWIDE_REGIONS = {"worldwide", "global", "anywhere", "world"}


# ---------------------------------------------------------------- platform
def _looks_like_host(v):
    return re.match(r"^(https?://)?[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?(/|\?|#|$)", v, re.I) is not None


def _embedded_candidates(blob):
    cands = []
    cur = blob or ""
    for _ in range(3):
        cur = unquote(cur)
        for m in re.finditer(r"(?:https?:)?//[^\s\"'<>]+", cur, re.I):
            cands.append(m.group(0))
        if _looks_like_host(cur.strip()):
            cands.append(cur.strip())
    return cands


def hosts_in_url(url, depth=0):
    """Hostnames in a URL, including URLs embedded in query/fragment redirect parameters."""
    out = []
    s = str(url or "").strip()
    if not s:
        return out
    if s.startswith("//"):
        s = "https:" + s
    if not re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
        s = "https://" + s
    try:
        p = urlsplit(s)
        host = (p.hostname or "").lower().rstrip(".")
    except ValueError:
        return out
    if host:
        out.append((host, "url"))
    if depth < 3:
        blobs = [v for _, v in parse_qsl(p.query, keep_blank_values=True)] + [p.query, p.fragment]
        for b in blobs:
            for cand in _embedded_candidates(b):
                for h, _via in hosts_in_url(cand, depth + 1):
                    out.append((h, "embedded"))
    return out


def host_matches(host, plat):
    for suf in plat.get("host_suffixes", []):
        if host == suf or host.endswith("." + suf):
            return True
    for rx in plat.get("host_regex", []):
        if re.search(rx, host):
            return True
    for sub in plat.get("host_contains", []):
        if sub in host:
            return True
    return False


def norm_urls(urls):
    """``urls`` may be a string (wrapped) or a list of strings; empty entries are dropped (BUILD-SPEC 8E)."""
    if urls is None:
        return []
    if isinstance(urls, str):
        urls = [urls]
    if not isinstance(urls, (list, tuple)):
        raise UsageError("urls must be a string or a list of strings")
    out = []
    for u in urls:
        if u is None:
            continue
        if not isinstance(u, str):
            raise UsageError("urls must contain only strings, got %r" % (u,))
        if u.strip():
            out.append(u.strip())
    return out


def check_platform(urls, excluded):
    matches = []
    for u in norm_urls(urls):
        for host, via in hosts_in_url(u):
            for plat in excluded.get("platforms", []):
                if host_matches(host, plat):
                    m = {"url": u, "host": host, "platform": plat.get("id"), "via": via}
                    if m not in matches:
                        matches.append(m)
    return matches


# ---------------------------------------------------------------- LinkedIn URL shape (hiring-signal discovery)
LINKEDIN_HOST = {"host_suffixes": ["linkedin.com"]}
_LINKEDIN_PATH_KINDS = (
    ("post", re.compile(r"^/(posts|feed/update|pulse)(/|$)", re.I)),
    ("profile", re.compile(r"^/in/", re.I)),
    ("company", re.compile(r"^/company/", re.I)),
    ("jobs", re.compile(r"^/jobs/", re.I)),
)


def _url_host(url):
    u = str(url or "").strip()
    if not u:
        return None, None
    if not re.match(r"^[a-z][a-z0-9+.-]*://", u, re.I):
        u = "https://" + u
    try:
        p = urlsplit(u)
    except ValueError:
        return None, None
    return (p.hostname or "").lower().rstrip("."), p.path or "/"


def linkedin_url_kind(url):
    """Classify a LinkedIn URL as 'post' (/posts/, /feed/update/, /pulse/), 'profile' (/in/), 'company' (/company/)
    or 'jobs' (/jobs/). None when the host is not really linkedin.com (a lookalike or a non-LinkedIn aggregator)
    or the path matches none of the recognised shapes."""
    host, path = _url_host(url)
    if not host or not host_matches(host, LINKEDIN_HOST):
        return None
    for kind, rx in _LINKEDIN_PATH_KINDS:
        if rx.match(path):
            return kind
    return None


def check_linkedin_url(url, expect):
    """True when ``url`` is really linkedin.com and shaped like ``expect`` ('post'/'profile'/'company'/'jobs')."""
    return linkedin_url_kind(url) == expect


# ---------------------------------------------------------------- strict typing helpers (BUILD-SPEC 8E)
def is_true(d, key):
    """Permissive flag: counts only when exactly JSON true."""
    return isinstance(d, dict) and d.get(key) is True


def is_restrictive(d, key):
    """Restrictive flag: counts unless absent or exactly JSON false (strings, numbers and null all count)."""
    return isinstance(d, dict) and key in d and d[key] is not False


def finite_number(v):
    """float for a real finite JSON number (not bool), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


_TZ_RX = re.compile(r"^\s*(?:utc|gmt)?\s*([+-]?\d{1,2}(?:\.\d+)?)\s*$", re.I)
_TZ_HM_RX = re.compile(r"^\s*(?:utc|gmt)?\s*([+-])?(\d{1,2}):(\d{2})\s*$", re.I)  # "UTC+05:30"


def tz_offset(v):
    """UTC offset as float from a number or a numeric string ("-5", "UTC+1"); None when not numeric/finite/in range."""
    f = finite_number(v)
    if f is None and isinstance(v, str):
        m = _TZ_RX.match(v)
        f = float(m.group(1)) if m else None
        hm = None if m else _TZ_HM_RX.match(v)
        if hm and int(hm.group(3)) < 60:
            f = (-1 if hm.group(1) == "-" else 1) * (int(hm.group(2)) + int(hm.group(3)) / 60.0)
    if f is None or not -14.0 <= f <= 14.0:
        return None
    return f


# ---------------------------------------------------------------- access / geo / compensation
RESTRICTIVE_ACCESS = ("captcha", "mfa", "account_creation_required", "login_required", "inaccessible", "closed")


def check_access(access):
    a = access if isinstance(access, dict) else {}
    if access not in (None, {}) and not isinstance(access, dict):
        return "SKIPPED_SITE_INACCESSIBLE", ["access facts are malformed (expected an object)"]
    if is_restrictive(a, "captcha") or is_restrictive(a, "mfa"):
        return "SKIPPED_CAPTCHA_OR_VERIFICATION", ["CAPTCHA/verification or MFA required"]
    if is_restrictive(a, "account_creation_required"):
        return "SKIPPED_ACCOUNT_CREATION_REQUIRED", ["account creation required"]
    if is_restrictive(a, "login_required") and not is_true(a, "already_logged_in"):
        return "SKIPPED_LOGIN_REQUIRED", ["login required and no existing session"]
    if is_restrictive(a, "inaccessible"):
        return "SKIPPED_SITE_INACCESSIBLE", ["site inaccessible"]
    if is_restrictive(a, "closed"):
        return "SKIPPED_VACANCY_CLOSED", ["vacancy closed"]
    return None, []


def _lc_list(v):
    return [str(x).strip().lower() for x in as_list(v)]


# Whole-region synonyms: every country of the region matches.
REGION_ALIASES = {
    "africa": {"africa"},
    "europe": {"europe"},
    "americas": {"americas"},
    "asia": {"asia"},
    "oceania": {"oceania"},
}
# Political blocs: only actual member states match (never "all of Europe"). Switzerland and the UK are in neither.
EU27 = frozenset("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split())
EEA = EU27 | {"IS", "LI", "NO"}
ISO_SET_ALIASES = {"eu": EU27, "european union": EU27, "eea": EEA, "european economic area": EEA}
# Sub-region names: match only when the candidate's country is in one of the listed registry sub-regions
# (registry/countries.json ``subregion``), or in ``SUBREGION_EXTRA_COUNTRIES``.
SUBREGION_ALIASES = {
    "west africa": {"Western Africa"}, "western africa": {"Western Africa"},
    "east africa": {"Eastern Africa"}, "eastern africa": {"Eastern Africa"},
    "north africa": {"Northern Africa"}, "northern africa": {"Northern Africa"},
    "southern africa": {"Southern Africa"}, "central africa": {"Central Africa"},
    "sub-saharan africa": {"Western Africa", "Eastern Africa", "Southern Africa", "Central Africa"},
    "sub saharan africa": {"Western Africa", "Eastern Africa", "Southern Africa", "Central Africa"},
    "ssa": {"Western Africa", "Eastern Africa", "Southern Africa", "Central Africa"},
    "western europe": {"Western Europe"}, "northern europe": {"Northern Europe"}, "southern europe": {"Southern Europe"},
    "eastern europe": {"Central/Eastern Europe"}, "central europe": {"Central/Eastern Europe"},
    "north america": {"Northern America"}, "namer": {"Northern America"},
    "south america": {"South America"}, "central america": {"Central America"}, "caribbean": {"Caribbean"},
    "latam": {"South America", "Central America", "Caribbean"}, "latin america": {"South America", "Central America", "Caribbean"},
    "southeast asia": {"Southeast Asia"}, "sea": {"Southeast Asia"},
    "south asia": {"Southern Asia"},
    "east asia": {"Eastern Asia", "Eastern Asia (distinct employment market)"},
    "anz": {"Australia and New Zealand"}, "australasia": {"Australia and New Zealand"},
}
SUBREGION_EXTRA_COUNTRIES = {"latam": {"MX"}, "latin america": {"MX"}}
APAC_NAMES = ("apac", "asia pacific", "asia-pacific")
# Asia-Pacific in the narrow (acceptance) sense leaves out the Middle East, Central Asia and the Caucasus.
APAC_EXCLUDED_SUBREGION_WORDS = ("western asia", "central asia", "caucasus")
# Broad blocs used only to decide whether an *exclusion* covers the candidate (never enough to accept on their own):
# EMEA = Europe + Africa + Western Asia; MENA = Northern Africa + Western Asia; APAC (broad) = all of Asia and Oceania.
EXCLUSION_ONLY_NAMES = ("emea", "mena") + APAC_NAMES


@lru_cache(maxsize=1)
def _default_subregions():
    return localitymod.country_subregions()


@lru_cache(maxsize=1)
def _default_regions():
    return localitymod.country_regions()


def _home_region_names(region, iso2, subregion_of):
    """(accept, exclude): names that confirm the candidate's eligibility, and the broader set an exclusion may hit."""
    names = set(REGION_ALIASES.get(region, set()))
    sub = (subregion_of or {}).get(iso2 or "", "")
    for alias, subs in SUBREGION_ALIASES.items():
        if (sub and sub in subs) or (iso2 and iso2 in SUBREGION_EXTRA_COUNTRIES.get(alias, ())):
            names.add(alias)
    for alias, members in ISO_SET_ALIASES.items():
        if iso2 and iso2 in members:
            names.add(alias)
    lsub = sub.lower()
    if region in ("asia", "oceania") and sub and not any(w in lsub for w in APAC_EXCLUDED_SUBREGION_WORDS):
        names.update(APAC_NAMES)
    excl = set(names)
    if region in ("europe", "africa") or "western asia" in lsub:
        excl.add("emea")
    if sub == "Northern Africa" or "western asia" in lsub:
        excl.add("mena")
    if region in ("asia", "oceania"):
        excl.update(APAC_NAMES)
    return names, excl


KNOWN_AREA_NAMES = (set().union(*REGION_ALIASES.values()) | set(ISO_SET_ALIASES) | set(SUBREGION_ALIASES) | set(EXCLUSION_ONLY_NAMES))


def _resolvable_area(v):
    """True when an exclusion term is a country or an area name the rules can map to countries."""
    t = str(v).strip().lower()
    return t in KNOWN_AREA_NAMES or bool(country_iso2(v))


def home_from_profile(profile, subregion_of=None, region_of=None, now=None):
    """Home-country facts for the geography check, read from the candidate profile (location/timezone).

    The home region comes from ``location.region`` when it is one of the registry regions, else from the country registry.
    """
    loc = (profile or {}).get("location") or {}
    tzc = (profile or {}).get("timezone") or {}
    iso2 = str(loc.get("country_iso2") or "").upper() or None
    if not iso2 and loc.get("country"):
        n = norm_country(loc["country"])
        iso2 = n if not n.startswith("?") else None
    region = str(loc.get("region") or "").strip().lower()
    if region not in localitymod.REGIONS:
        region = (region_of if region_of is not None else _default_regions()).get(iso2 or "", "")
    offset = zone_offset(tzc.get("name"), now)
    if offset is None and tzc.get("utc_offset_hours") is not None:
        offset = tz_offset(tzc.get("utc_offset_hours"))
    accept, excl = _home_region_names(region, iso2, subregion_of if subregion_of is not None else _default_subregions())
    authorized, listed, status = _authorized_countries(profile, iso2)
    wp = (profile or {}).get("work_preferences") if isinstance((profile or {}).get("work_preferences"), dict) else {}
    return {"iso2": iso2, "country": loc.get("country") or iso2 or "the candidate's country", "region": region or None,
            "regions": accept, "exclusion_regions": excl, "utc_offset": offset, "authorized": authorized, "authorization_listed": listed,
            "authorization_status": status, "apply_if_sponsorship_needed": wp.get("apply_if_sponsorship_needed") is True}


def zone_offset(name, now=None):
    """Current UTC offset in hours of an IANA zone ("America/New_York" is -5 in winter, -4 in summer), None when it cannot be
    resolved (no zoneinfo, or no tz database as on Windows without the tzdata package). Never raises."""
    if not name or not isinstance(name, str):
        return None
    try:
        from zoneinfo import ZoneInfo
        when = now if now is not None else datetime.datetime.now(datetime.timezone.utc)
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        return when.astimezone(ZoneInfo(name.strip())).utcoffset().total_seconds() / 3600.0
    except Exception:
        return None


def _authorized_countries(profile, home_iso):
    """({ISO2 the candidate may work in}, listed, status text). ``listed`` is true when the profile states the list
    (facts.work_authorization.countries): then only those countries count. Without a stated list the candidate's own country
    counts, because someone living and working in a country is, absent anything saying otherwise, entitled to work there; it
    is the only country assumed. An empty stated list means no country."""
    facts = (profile or {}).get("facts") if isinstance((profile or {}).get("facts"), dict) else {}
    wa = facts.get("work_authorization") if isinstance(facts.get("work_authorization"), dict) else {}
    status = wa.get("status") if isinstance(wa.get("status"), str) else ""
    if isinstance(wa.get("countries"), list):
        return {c for c in (country_iso2(x) for x in wa["countries"]) if c}, True, status
    return ({home_iso} if home_iso else set()), False, status


def _mentions_home(values, home, key="regions"):
    names = home.get(key, home["regions"])
    for v in as_list(values):
        t = str(v).strip().lower()
        if t in names:
            return True
        if t in KNOWN_AREA_NAMES:  # an area name never doubles as a 2-letter country code ("EU", "SEA")
            continue
        if home["iso2"] and norm_country(v) == home["iso2"]:
            return True
    return False


def norm_work_mode(v):
    """remote/hybrid/onsite from free text ("On-site", "in office", "Hybrid "); unknown text is returned lower-cased."""
    raw = str(v or "").strip().lower()
    m = re.sub(r"[\s_-]+", "", raw)
    if "hybrid" in m:
        return "hybrid"
    if m in ("remote", "onsite"):
        return m
    if re.search(r"on[\s_-]?site|\boffice|office\b|in[\s_-]?person|on[\s_-]?premise", raw):
        return "onsite"
    return raw


def check_locality(g, mode, locality_res, role_country=None):
    """Hybrid/onsite roles must be in a country inside the candidate's ``locality``. Unknown role country: no verdict here."""
    if mode not in ("hybrid", "onsite") or not locality_res or locality_res["worldwide"]:
        return None, []
    iso = country_iso2(g.get("role_country") or g.get("country") or role_country)
    if not iso:
        return None, []
    if localitymod.country_allowed(locality_res, iso):
        return None, ["%s role country %s is inside the candidate's locality" % (mode, iso)]
    return "SKIPPED_LOCALITY_OUT_OF_SCOPE", ["%s role in %s is outside the candidate's locality setting" % (mode, iso)]


LENIENT_GEO_REASON = "eligibility not explicitly confirmed; allowed by work_preferences.apply_if_geo_unverified"


def geo_lenient(profile):
    """``work_preferences.apply_if_geo_unverified`` (default true): a remote role that neither confirms nor excludes the
    candidate's country is applied to instead of skipped as SKIPPED_GEO_UNVERIFIED. Explicit exclusions, residence
    requirements, work-authorization requirements and timezone windows still skip; hybrid/onsite roles abroad proceed only
    when the candidate relocates (``work_preferences.relocation``) or the listing offers relocation/visa support. Only
    exactly ``false`` turns it off."""
    wp = (profile or {}).get("work_preferences")
    return not (isinstance(wp, dict) and wp.get("apply_if_geo_unverified") is False)


def residence_quote(g):
    """``geo.residence_requirement_quote``: the post's own sentence saying applicants must be located in, or the work must
    be performed in, the countries of ``requires_residence_in``. Without it ``requires_residence_in`` never blocks."""
    q = g.get("residence_requirement_quote") if isinstance(g, dict) else None
    q = q.strip()[:300] if isinstance(q, str) and q.strip() else ""
    return q if _REQUIREMENT_RX.search(q) else ""


# The words that make a sentence a requirement. A quote without any of them ("Remote (United States)", "Remote - US",
# "Remote within Canada", "$150,000 - $210,000 USD", "Berlin, Germany") is a location label or unrelated text pasted into
# the quote field: it names where the role is and never blocks, exactly like a missing quote.
_REQUIREMENT_RX = re.compile(
    r"\bmust\b|\brequire[sd]?\b|\brequirements?\b|\bneeds?\s+to\b|\b(have|has)\s+to\b|\bshould\s+be\b|\bonly\b|\bexclusively\b|\beligib|"
    r"\bresid(e|es|ing|ent|ents|ency|ence)\b|\bcitizens?\b|\bauthori[sz]|\bperform(ed)?\b|\bhome\s+base\b|"
    r"\b(be|are|is|currently|you.re|applicants?|candidates?|employees?|staff)\s+(physically\s+|currently\s+)?(based|located|living|domiciled)\s+(in|within)\b|"
    r"\b(live|living)\s+(in|within)\b|\b(applicants?|candidates?)\s+(in|from|within|outside)\b|-based\s+(candidates?|applicants?|talent)\b|"
    r"\bcan(not|.t)\b|\bunable\s+to\b|\bnot\s+(able|open|available|eligible|considering|accepting|hiring|sponsor)|"
    r"\brestricted\s+to\b|\blimited\s+to\b|\bopen\s+to\b", re.I)


def _quote_norm(text):
    text = re.sub(r"[\u2018\u2019\u02bc']", "", str(text or "").lower())
    return " ".join(re.findall(r"[^\W_]+", text))


def quote_in_text(quote, text):
    """True when ``quote`` is really in ``text``. Case, punctuation and spacing are ignored; a quote shortened with "..."
    counts only when its parts are in order inside ONE sentence, so that words of unrelated sentences never make a rule."""
    parts = [x for x in (_quote_norm(x) for x in re.split(r"\.{3,}|\u2026|\[\s*\]", str(quote or ""))) if x]
    for hay in [text] if len(parts) < 2 else _sentences(text):
        hay, pos = " %s " % _quote_norm(hay), 0
        for part in parts:
            i = hay.find(" %s " % part, pos)
            if i < 0:
                break
            pos = i + len(part) + 1
        else:
            return bool(parts)
    return False


def _sentences(text):
    return [x for x in re.split(r"(?<=[.!?;])\s+(?=[^a-z\W])|\n+", str(text or "")) if x.strip()]


# Wording about the right to work. Without any of it in the post, "existing work authorization required" is an agent's guess.
_WORK_AUTH_TEXT_RX = re.compile(r"authori[sz]|\bsponsor|\bvisas?\b|right\s+to\s+work|work\s+permit|eligib\w*\s+to\s+(?:\w+\s+){0,2}work|legally|"
                                r"\bcitizen|\bclearance\b|green\s+card|permanent\s+resident|\bEAD\b", re.I)


# a sentence that REQUIRES the right to work or refuses sponsorship; one that offers sponsorship is the opposite
_NO_SPONSOR_RX = re.compile(r"(\b(not|no|never|unable|cannot|without)\b|n.t\b)[^.?!]{0,50}\b(sponsor|visas?\b)|sponsor\w*[^.?!]{0,30}\b(not|unavailable)\b", re.I)
_SPONSOR_OFFER_RX = re.compile(r"\bsponsor|\bvisas?\b", re.I)
_AUTH_REQUIRED_RX = re.compile(r"authori[sz]ed\s+to\s+work|authori[sz]ation|right\s+to\s+work|eligib\w*\s+to\s+(\w+\s+){0,2}work|work\s+permit|legally|\bcitizen|"
                               r"\bclearance\b|green\s+card|permanent\s+resident|\bEAD\b", re.I)
_TIMEZONE_TEXT_RX = re.compile(r"time\s?-?zones?|\b(utc|gmt|est|edt|cst|cdt|mst|pst|pdt|cet|cest|bst|ist|et|pt)\b|overlap|(core|business|working|office)\s+hours", re.I)
_EXCLUDES_RX = re.compile(r"\b(not|except|exclud\w*|unable|cannot|outside|ineligible|prohibited|restricted|sanction\w*)\b|n.t\b", re.I)


def _auth_sentence(text):
    """The sentence of the post that requires existing work authorization, else "". Form questions are judged by the form rules."""
    for s in _sentences(text):
        if s.rstrip().endswith("?") or not _WORK_AUTH_TEXT_RX.search(s):
            continue
        if _NO_SPONSOR_RX.search(s) or (_AUTH_REQUIRED_RX.search(s) and not _SPONSOR_OFFER_RX.search(s)):
            return s
    return ""


def _named_exclusion(codes, text):
    """Those of ``codes`` that a sentence of the post excludes by the country's own name."""
    out = []
    for c in as_list(codes):
        iso = country_iso2(c)
        if any(_EXCLUDES_RX.search(s) and (iso in _countries_in_label(s) or re.search(r"\b%s\b" % re.escape(str(c)), s)) for s in _sentences(text)):
            out.append(c)
    return out


def verify_geo_evidence(geo, text):
    """(geo without the restrictions its post does not support, notes). ``text`` is the stored post plus the application form's
    own labels. A residence requirement counts only when its quote is in that text: a model's summary ("stored geo_facts
    indicate US residence") never rejects a job. With no text at all nothing can be checked, so a residence quote never counts."""
    if not isinstance(geo, dict):
        return geo, []
    g, notes = dict(geo), []
    quote = residence_quote(g)
    if quote and not quote_in_text(g.get("residence_requirement_quote"), text):
        g.pop("residence_requirement_quote", None)
        notes.append("residence requirement ignored: the quote %r is not in the stored post or the application form" % quote[:160])
    if text and is_restrictive(g, "requires_existing_work_authorization") and not _auth_sentence(text):
        g["requires_existing_work_authorization"] = False
        notes.append("work-authorization requirement ignored: no sentence of the post requires it")
    if text:
        refusal = next((x for x in _sentences(text) if not x.rstrip().endswith("?") and _WORK_AUTH_TEXT_RX.search(x) and _NO_SPONSOR_RX.search(x)), "")
        if refusal:
            g["sponsorship_refusal_quote"] = refusal.strip()[:300]
        elif g.get("sponsorship_refusal_quote"):
            g.pop("sponsorship_refusal_quote", None)
            notes.append("sponsorship refusal ignored: no sentence of the post refuses sponsorship")
    if text and as_list(g.get("excluded_countries")):
        named = _named_exclusion(g["excluded_countries"], text)
        if len(named) < len(as_list(g["excluded_countries"])):
            notes.append("excluded countries ignored: the post does not exclude them by name")
            g["excluded_countries"] = named
    if text and (g.get("timezone_utc_min") is not None or g.get("timezone_utc_max") is not None) and not _TIMEZONE_TEXT_RX.search(text):
        g.pop("timezone_utc_min", None)
        g.pop("timezone_utc_max", None)
        notes.append("time-zone window ignored: the post says nothing about time zones or hours")
    return g, notes


def accepts_relocation(profile):
    """``work_preferences.relocation`` is exactly true: the candidate will move for a hybrid/onsite role abroad."""
    wp = (profile or {}).get("work_preferences")
    return isinstance(wp, dict) and wp.get("relocation") is True


_RESIDENCE_WORDS_RX = re.compile(r"\bresid|\blive\b|\bliving\b|\bbased\b|\blocated\b|\bhome\s+base\b|\bperform|\bphysically\b", re.I)
_CITIZEN_RX = re.compile(r"citizen|national|passport", re.I)


def _covers(home, entries):
    """True when the candidate may work in one of ``entries`` (country names/codes, or EU/EEA). A bloc counts when the candidate is
    authorised in a member state and the stated status is not a mere permit: a citizen of a member state may work anywhere in
    the bloc, the holder of a national work permit may not."""
    auth = home.get("authorized") or set()
    status = home.get("authorization_status") or ""
    for v in as_list(entries):
        t = str(v).strip().lower()
        members = ISO_SET_ALIASES.get(t)
        if members is not None:
            if auth & members and (not status or _CITIZEN_RX.search(status) or "eu" in status.lower()):
                return True
        elif t not in KNOWN_AREA_NAMES and country_iso2(v) in auth:
            return True
    return False


def _auth_concerned(g, role_country):
    """The countries a work-authorization requirement is about: where residence is required, else the role's country, else the accepted ones."""
    req = as_list(g.get("requires_residence_in"))
    if req:
        return req
    rc = g.get("role_country") or g.get("country") or role_country
    if rc:
        return [rc]
    return as_list(g.get("accepted_countries"))


def sponsorship_refused(g):
    """The post's own words refusing sponsorship, else "". ``geo.sponsorship_refusal_quote`` must read as a refusal."""
    q = g.get("sponsorship_refusal_quote") if isinstance(g, dict) else None
    q = q.strip()[:300] if isinstance(q, str) else ""
    return q if q and _NO_SPONSOR_RX.search(q) else ""


def check_geography(geo, home=None, locality_res=None, role_country=None, lenient=False, relocate=False):
    """``lenient`` lets an unverified role proceed: remote always, hybrid/onsite only when ``relocate`` (the candidate
    relocates). A listing's location alone never blocks; only an explicit residence/work-authorization requirement,
    exclusion, timezone window or the candidate's own locality setting does (those return other codes first)."""
    code, rs = _check_geography(geo, home, locality_res, role_country)
    if code == "SKIPPED_GEO_UNVERIFIED" and lenient:
        g = geo if isinstance(geo, dict) else {}
        # A post that states no location at all restricts nobody: it proceeds like plain remote.
        if relocate or norm_work_mode(g.get("work_mode")) not in ("hybrid", "onsite"):
            return None, rs + [LENIENT_GEO_REASON]
    return code, rs


def _check_geography(geo, home=None, locality_res=None, role_country=None):
    home = home or home_from_profile(None)
    name = home["country"]
    g = geo if isinstance(geo, dict) else {}
    if not g:
        return "SKIPPED_GEO_UNVERIFIED", ["no geography information recorded; plain remote is never sufficient"]
    mode = norm_work_mode(g.get("work_mode"))
    code, rs = check_locality(g, mode, locality_res, role_country)
    if code:
        return code, rs
    if mode in ("hybrid", "onsite"):
        iso_role = country_iso2(g.get("role_country") or g.get("country") or role_country)
        if iso_role and home["iso2"] and iso_role == home["iso2"]:
            return None, ["%s role located in the candidate's own country (%s)" % (mode, home["iso2"])]
    relocation = is_true(g, "relocation_support") or is_true(g, "visa_sponsorship")
    req = as_list(g.get("requires_residence_in"))
    quote = residence_quote(g)
    if req and not quote:
        # A country shown on the listing ("Remote - US", "Cairo, Egypt") is not a restriction: without the post's own words
        # requiring applicants to be in (or the work to be performed in) that country, it only names where the role is.
        req = []
    auth_quote = bool(req) and bool(_WORK_AUTH_TEXT_RX.search(quote)) and not _RESIDENCE_WORDS_RX.search(quote)
    if req and not _mentions_home(req, home) and not (relocation and mode in ("hybrid", "onsite")) and not (auth_quote and _covers(home, req)):
        return "SKIPPED_GEO_RESTRICTED", ["residence in %s required (post says: %s); candidate resides in %s"
                                          % (",".join(str(x) for x in req), quote, home["iso2"] or name)]
    if is_restrictive(g, "requires_existing_work_authorization"):
        concerned = _auth_concerned(g, role_country)
        if concerned and _covers(home, concerned):
            pass  # the candidate may already work in the country the post is about
        elif home["apply_if_sponsorship_needed"] and not sponsorship_refused(g):
            pass  # work_preferences.apply_if_sponsorship_needed: only the post's own refusal to sponsor ends the job
        else:
            why = sponsorship_refused(g)
            return "SKIPPED_WORK_AUTH_REQUIRED", ["existing work authorization in %s is required%s; the candidate is authorised in %s" % (
                ",".join(str(x) for x in concerned) or "the hiring country", " and the post refuses sponsorship (%s)" % why if why else "",
                ",".join(sorted(home["authorized"])) or "no stated country")]
    if _mentions_home(g.get("excluded_countries"), home, "exclusion_regions"):
        return "SKIPPED_GEO_RESTRICTED", ["%s (or its region) is explicitly excluded" % name]
    unresolved = [str(v) for v in as_list(g.get("excluded_countries")) if not _resolvable_area(v)]
    if unresolved:
        return "SKIPPED_GEO_UNVERIFIED", ["cannot tell whether the exclusion %s covers %s" % (", ".join(unresolved), name)]
    window = {}
    for key in ("timezone_utc_min", "timezone_utc_max"):
        if key in g and g[key] is not None:
            off = tz_offset(g[key])
            if off is None:
                return "SKIPPED_GEO_UNVERIFIED", ["%s=%r is not a numeric UTC offset" % (key, g[key])]
            window[key] = off
    tmin, tmax = window.get("timezone_utc_min"), window.get("timezone_utc_max")
    if tmin is not None and tmax is not None and tmin > tmax:
        return "SKIPPED_GEO_UNVERIFIED", ["timezone window [%s, %s] is inverted" % (tmin, tmax)]
    off = home["utc_offset"]
    if off is not None and ((tmin is not None and off < tmin) or (tmax is not None and off > tmax)):
        return "SKIPPED_GEO_RESTRICTED", ["required timezone window [%s, %s] excludes the candidate's UTC%+g" % (tmin, tmax, off)]
    regions = set(_lc_list(g.get("accepted_regions")))
    if _mentions_home(g.get("accepted_countries"), home):
        return None, ["%s listed in accepted countries" % name]
    if regions & home["regions"]:
        return None, ["candidate's region accepted (%s)" % ", ".join(sorted(regions & home["regions"]))]
    if is_true(g, "explicit_worldwide") or (regions & WORLDWIDE_REGIONS):
        return None, ["explicit worldwide hiring"]
    if "emea" in regions and (is_true(g, "region_includes_home_country_explicitly") or is_true(g, "region_includes_nigeria_explicitly")):
        return None, ["EMEA region explicitly includes %s" % name]
    if mode in ("hybrid", "onsite") and relocation:
        return None, ["%s role with relocation/visa support" % mode]
    return "SKIPPED_GEO_UNVERIFIED", ["%s eligibility not explicitly confirmed (plain remote / region without explicit %s)" % (name, name)]


_ISO_CCY = re.compile(r"^[A-Za-z]{3}$")
_COMP_AMOUNTS = ("min_amount", "max_amount", "requires_accepting_amount")
_COMP_KEYS = set(_COMP_AMOUNTS) | {"currency", "period", "guaranteed", "hours_per_week"}


def resolve_floor(profile, fx_fn):
    """Profile ``minimum_compensation`` as gross monthly USD: {"monthly_usd", "label", "error"}.

    Absent block -> 3000 USD/month. A malformed block raises UsageError (exit 2, like other bad rule input; ``config validate``
    reports the same fault). USD amounts are converted locally; other currencies go through ``fx_fn`` and yield
    ``monthly_usd=None`` plus an ``error`` when the rate is unavailable.
    """
    mc = (profile or {}).get("minimum_compensation")
    if mc is None:
        return {"monthly_usd": 3000.0, "label": "3000 USD/month", "error": None}
    if not isinstance(mc, dict):
        raise UsageError("profile minimum_compensation must be an object with amount/currency/period (run config validate)")
    amount = finite_number(mc.get("amount"))
    if amount is None or amount <= 0:
        raise UsageError("profile minimum_compensation.amount must be a positive number, got %r (run config validate)" % (mc.get("amount"),))
    raw_cur = mc.get("currency", "USD")
    if not isinstance(raw_cur, str) or not _ISO_CCY.match(fxmod.norm_currency(raw_cur)):
        raise UsageError("profile minimum_compensation.currency must be an ISO 4217 code, got %r (run config validate)" % (raw_cur,))
    cur = fxmod.norm_currency(raw_cur)
    per = fxmod.norm_period(mc.get("period", "month"))
    if not per:
        raise UsageError("profile minimum_compensation.period must be hour/day/week/month/year, got %r (run config validate)" % (mc.get("period"),))
    basis = mc.get("basis", "gross")
    if basis is not None and (not isinstance(basis, str) or basis.strip().lower() != "gross"):
        raise UsageError("profile minimum_compensation.basis must be \"gross\" (enter the gross amount), got %r (run config validate)" % (basis,))
    label = "%g %s/%s" % (amount, cur, per)
    out = {"label": label, "error": None, "period": per, "hourly_usd": None, "apply_if_unstated": mc.get("apply_if_unstated") is True}
    if cur == "USD":
        out["monthly_usd"] = round(fxmod.monthly_local(amount, per), 2)
        if per == "hour":
            out["hourly_usd"] = amount
        return out
    r = fx_fn(amount, cur, per)
    m = r.get("monthly_usd")
    if finite_number(m) is None:
        m = r.get("monthly_usd_approx")  # no verified rate: an approximate floor, which never decides a close call (APPROX_BAND)
        if finite_number(m) is None:
            return dict(out, monthly_usd=None, error=r.get("error", "fx unavailable"))
        out["approximate"] = True
    out["monthly_usd"] = float(m)
    if per == "hour":
        out["hourly_usd"] = float(m) / fxmod.monthly_local(1, "hour")
    return out


APPROX_BAND = 0.30  # an approximate (fallback) exchange rate never decides within +-30% of the pay floor


def check_compensation(comp, floor, fx_fn):
    """``floor`` is a resolve_floor() dict or a plain USD/month number."""
    if not isinstance(floor, dict):
        floor = {"monthly_usd": float(floor), "label": "%s USD/month" % floor, "error": None}
    c = comp if isinstance(comp, dict) else {}
    lenient = floor.get("apply_if_unstated") is True
    # lenient: only pay that is stated and below the floor blocks. Misnamed or malformed input still fails closed.
    if (lenient and (comp is None or isinstance(comp, dict)) and set(c) <= _COMP_KEYS and c.get("guaranteed") is not False
            and all(c.get(k) is None for k in _COMP_AMOUNTS)):
        return None, ["no pay stated; allowed by minimum_compensation.apply_if_unstated"], {}
    if not c:
        return "SKIPPED_COMPENSATION_UNVERIFIED", ["no compensation information"], {}
    info = {}
    unv = "SKIPPED_COMPENSATION_UNVERIFIED"
    amounts = {}
    for key in ("min_amount", "max_amount", "requires_accepting_amount", "hours_per_week"):
        if c.get(key) is None:
            continue
        f = finite_number(c[key])
        if f is None or f <= 0:
            return unv, ["%s=%r is not a finite positive number" % (key, c[key])], info
        amounts[key] = f
    if "min_amount" in amounts and "max_amount" in amounts and amounts["min_amount"] > amounts["max_amount"]:
        raise UsageError("compensation.min_amount (%s) is greater than max_amount (%s)" % (amounts["min_amount"], amounts["max_amount"]))
    if c.get("guaranteed") is False or (c.get("guaranteed") is not True and not lenient):
        return unv, ["compensation not confirmed as guaranteed (guaranteed must be exactly true; equity/commission/bonus-only or unknown)"], info
    raw_cur = c.get("currency")
    if not isinstance(raw_cur, str) or not _ISO_CCY.match(raw_cur.strip()):
        return unv, ["currency %r is not an ISO 4217 code (a bare symbol such as $ is ambiguous)" % (raw_cur,)], info
    cur = raw_cur.strip().upper()
    per = fxmod.norm_period(c.get("period"))
    if not per:
        return unv, ["a valid period (hour/day/week/month/year) is required"], info
    hpw = amounts.get("hours_per_week")
    if hpw is not None and hpw > 168:
        return unv, ["hours_per_week=%s is impossible" % hpw], info

    # an hourly floor against an hourly role compares hourly rates (currency conversion only, no hours assumption)
    hourly = per == "hour" and floor.get("period") == "hour" and floor.get("hourly_usd") is not None
    unit = "USD/hour" if hourly else "USD/month"

    def monthly(amount):
        if hourly:
            r = fx_fn(amount, cur, "hour")
        elif per == "hour" and hpw is not None:
            r = fx_fn(amount * hpw, cur, "week")
        else:
            r = fx_fn(amount, cur, per)
        m = r.get("monthly_usd")
        if finite_number(m) is None and finite_number(r.get("monthly_usd_approx")) is not None:
            m = r["monthly_usd"] = r["monthly_usd_approx"]  # approximate rate (fresh clone, offline): see _too_close
            r = dict(r, approximate=True)
        if finite_number(m) is None:
            r = dict(r, monthly_usd=None)
        elif hourly:
            r = dict(r, monthly_usd=float(m), hourly_usd=float(m) / fxmod.monthly_local(1, "hour"))
        return r

    def value(r):
        return r["hourly_usd"] if hourly else r["monthly_usd"]

    def too_close(r, floor_value):
        """An approximate rate decides only a clear pass or a clear miss: near the floor the job waits for a verified rate."""
        return bool(r.get("approximate") or floor.get("approximate")) and abs(value(r) / floor_value - 1.0) <= APPROX_BAND
    if floor["monthly_usd"] is None:
        return unv, ["cannot verify the salary floor %s (%s)" % (floor["label"], floor["error"])], info
    fl = floor["hourly_usd"] if hourly else floor["monthly_usd"]
    fl_txt = "%.2f %s" % (fl, unit) + ("" if floor["label"] in ("%g %s" % (fl, unit),) else " (%s)" % floor["label"])
    if "requires_accepting_amount" in amounts:
        r = monthly(amounts["requires_accepting_amount"])
        info["requires_accepting_monthly_usd"] = r.get("monthly_usd")
        if r.get("monthly_usd") is None:
            return unv, ["cannot verify the amount the candidate must accept (%s)" % r.get("error", "fx unavailable")], info
        if too_close(r, fl):
            return unv, ["no verified exchange rate for %s and the amount to be accepted is within %d%% of the floor" % (cur, APPROX_BAND * 100)], info
        if value(r) < fl:
            return "SKIPPED_BELOW_MIN_COMPENSATION", ["amount to be accepted is %.2f %s, below the floor of %s" % (value(r), unit, fl_txt)], info
    basis_key = "min_amount"
    if "min_amount" not in amounts:
        if not lenient:
            return unv, ["no minimum amount stated (a maximum/'up to' figure is not a guarantee)"], info
        if "max_amount" not in amounts:
            return None, ["amount to be accepted meets the floor of %s" % fl_txt], info
        basis_key = "max_amount"
    word = "minimum" if basis_key == "min_amount" else "maximum"
    r = monthly(amounts[basis_key])
    info.update({"monthly_usd": r.get("monthly_usd"), "rate": r.get("rate"), "rate_source": r.get("rate_source"), "fx_verified": r.get("verified"),
                 "hours_per_week": hpw if per == "hour" else None})
    if r.get("monthly_usd") is None:
        return unv, ["cannot verify FX conversion (%s)" % r.get("error", "unknown")], info
    info["floor_monthly_usd"] = floor["monthly_usd"]
    if hourly:
        info.update({"hourly_usd": r["hourly_usd"], "floor_hourly_usd": fl, "compared": "hourly"})
    if too_close(r, fl):
        return unv, ["no verified exchange rate for %s and the %s (about %.0f %s) is within %d%% of the floor %s: cannot decide offline"
                     % (cur, word, value(r), unit, APPROX_BAND * 100, fl_txt)], info
    if value(r) < fl:
        return "SKIPPED_BELOW_MIN_COMPENSATION", ["%s %.2f %s is below the floor of %s" % (word, value(r), unit, fl_txt)], info
    return None, ["%s %.2f %s meets the floor of %s" % (word, value(r), unit, fl_txt)], info


DEFAULT_MIN_TECHNICAL_FIT = 0.5


def min_technical_fit(profile):
    """``work_preferences.min_technical_fit`` (a number from 0 to 1, default 0.5): the lowest fit score that still applies."""
    wp = (profile or {}).get("work_preferences")
    v = finite_number(wp.get("min_technical_fit")) if isinstance(wp, dict) else None
    return v if v is not None and 0.0 <= v <= 1.0 else DEFAULT_MIN_TECHNICAL_FIT


def check_technical(tf, minimum=DEFAULT_MIN_TECHNICAL_FIT):
    if tf is None:
        return "na", None, ["no technical fit score supplied"]
    if not isinstance(tf, dict):
        return "fail", "SKIPPED_TECHNICAL_MISMATCH", ["technical_fit is malformed (expected {score})"]
    if tf.get("score") is None:
        return "na", None, ["no technical fit score supplied"]
    sc = finite_number(tf.get("score"))
    if sc is None or not 0.0 <= sc <= 1.0:
        return "fail", "SKIPPED_TECHNICAL_MISMATCH", ["technical fit score %r is not a number in [0, 1]" % (tf.get("score"),)]
    if sc < minimum:
        return "fail", "SKIPPED_TECHNICAL_MISMATCH", ["technical fit score %.2f < %g" % (sc, minimum)]
    return "pass", None, ["technical fit %.2f" % sc]


# ---------------------------------------------------------------- form (BUILD-SPEC 4 + 8F)
@lru_cache(maxsize=4096)
def _rx(p):
    return re.compile(p, re.I)


DECLINE_RX = re.compile(r"decline|prefer not|prefer to not|don.?t wish|do not wish|wish not|rather not|choose not to|"
                        r"(don.?t|do not) want to (say|answer|disclose|specify|share|state|provide|identify)|"
                        r"not to (say|disclose|answer|specify|state|declare|share|identify)|\bno answer\b|not specified|undisclosed|"
                        r"\bopt[- ]?out\b|withhold", re.I)
QUESTION_RX = re.compile(r"^(are|am|do|does|did|is|was|were|can|could|will|would|have|has|had|should|may|might|shall)\b", re.I)
NUM_TYPES = (int, float)
YES_NO = {"yes", "no", "y", "n", "true", "false"}
CHOICE_KINDS = ("select", "radio", "checkbox", "multiselect", "dropdown")


def norm_label(label):
    """Lower-case label without decoration: leading "Your", trailing "*", "(required)", "(optional)" and punctuation."""
    s = re.sub(r"\s+", " ", str(label or "")).strip().lower()
    s = re.sub(r"\s*\?\s*(?=\()", " ", s)  # "where are you located? (city and country)" -> "... located (city and country)"
    for _ in range(6):
        prev = s
        s = re.sub(r"^[\s*:\-]+", "", s)
        s = re.sub(r"(\s*\((required|optional|mandatory)\)|\s*\brequired\b|[\s*:?.!•]+)$", "", s)
        s = re.sub(r"[\s,;]*\(?\b(if\s+(available|applicable|any|you\s+have\s+(one|any|it)|you\s+have\s+a\s+\w+)|optional)\b\)?$", "", s)
        s = re.sub(r"^please\s+(enter|provide|share|leave|include|add|give|submit|paste)\s+(us\s+)?(a\s+|an\s+|the\s+)?(?=link\b|url\b|your\b)", "", s)
        s = re.sub(r"^(please\s+(enter|provide|share)\s+|enter\s+)?your\s+", "", s)
        if s == prev:
            break
    return s.strip()


_FIRST_CATEGORIES = ("applied_role", "current_role", "third_party")  # checked first, in this order ("Current employer" is not a third party)


# Only the bare "what is your current employer / job title" question is a current_role fact; "Current employer's address",
# "Current role start date", "Why are you leaving your current role?" etc. are something else and must not be answered from it.
_CR_PREFIX = r"(?:current|most\s+recent|latest|present)(?:\s*(?:/|or)\s*(?:current|most\s+recent|latest|present))?"
_CURRENT_ROLE_WHOLE_RX = re.compile(
    r"(?:(?:please\s+)?(?:list|state|name|enter|provide|specify|indicate)\s+|(?:what|who)\s+(?:is|was)\s+)?"  # "Please list your most recent employer here"
    r"(?:name\s+of\s+)?(?:the\s+|your\s+)?" + _CR_PREFIX + r"\s+(?:job\s+)?(?:employer|company|organi[sz]ation|title|position|role)(?:\s+(?:name|title))?"
    r"(?:\s+here)?")
_PRIVACY_NOTICE_RX = re.compile(r"\bprivacy\s+(notice|policy|statement)\b|\bdata\s+(protection|privacy)\s+(notice|policy)\b|\bgdpr\b|\bterms\s+(and|&)\s+conditions\b|\bterms\s+of\s+(use|service)\b")
_THIRD_PARTY_DETAIL_RX = re.compile(r"\b(e-?mail|phone|linkedin|address)\b")


_ACK_LABEL_RX = re.compile(r"\bi\s+(?:have\s+)?(?:read|acknowledge|agree|accept|consent)\b|\bi\s+understand\b")
_AGREE_OPTION_RX = re.compile(r"\b(yes|agree|accept|consent|acknowledge)", re.I)


def _is_acknowledgement_field(nlabel, kind, options):
    """A privacy-notice label is a consent field only when it is an acknowledgement ("I have read...") on a checkbox/declaration, or on a
    radio/select that offers a yes/agree option. A text field or a question about someone else's reading keeps its own category."""
    if not _ACK_LABEL_RX.search(nlabel):
        return False
    if kind in ("checkbox", "declaration"):
        return True
    return kind in ("radio", "select", "dropdown") and any(_AGREE_OPTION_RX.search(str(o)) for o in (options or []))


def _match_unknown(nlabel, entries, kind=None, options=None):
    ordered = [e for c in _FIRST_CATEGORIES for e in entries if e.get("category") == c] + [e for e in entries if e.get("category") not in _FIRST_CATEGORIES]
    loose_third_party = None
    for e in ordered:
        for p in e.get("patterns", []):
            if _rx(p).search(nlabel):
                if (e.get("category") == "third_party" and _PRIVACY_NOTICE_RX.search(nlabel) and not _THIRD_PARTY_DETAIL_RX.search(nlabel)
                        and not _NARRATIVE_PERSON_RX.search(nlabel)
                        and _is_acknowledgement_field(nlabel, kind, options)):
                    consent = next((n for n in entries if n.get("category") == "consent_declaration"), None)
                    if consent:
                        return consent  # "I acknowledge the Candidate Privacy Notice" is a consent field, not a request for a third party's details
                if e.get("category") == "third_party" and (not _THIRD_PARTY_PERSON_RX.search(nlabel) or _SELF_QUESTION_RX.search(nlabel)):
                    # A third_party pattern is broad on purpose ("company", "previous", "office", "applying for"), but only a
                    # request for ANOTHER PERSON's details is one the candidate can never answer. Any other hit ("Will you
                    # require employer sponsorship?", "Where is your home office?", "What did you achieve in your previous
                    # role?") and any yes/no question put to the candidate ("Are you willing to meet colleagues in person?")
                    # is the candidate's own question: let every other category claim it, in the normal order.
                    loose_third_party = loose_third_party or e
                    break
                if (e.get("category") == "consent_declaration" and _PRIVACY_NOTICE_RX.search(nlabel) and _THIRD_PARTY_PERSON_RX.search(nlabel)
                        and not _is_acknowledgement_field(nlabel, kind, options)):
                    tp = next((n for n in entries if n.get("category") == "third_party"), None)
                    if tp:
                        return tp  # "Reference contact (privacy notice applies)": a referee's details, not a consent
                if e.get("category") == "current_role" and not _CURRENT_ROLE_WHOLE_RX.fullmatch(nlabel):
                    break  # not the bare current-employer/title question: let the normal category order decide
                if e.get("category") == "narrative" and _NARRATIVE_PERSON_RX.search(nlabel):
                    tp = next((n for n in entries if n.get("category") == "third_party"), None)
                    if tp:
                        return tp
                return e
    if loose_third_party is not None and _THIRD_PARTY_DETAIL_RX.search(nlabel):
        # no other category claimed it and it asks for contact details of the entity the pattern named ("Company address",
        # "Previous employer phone"): never the candidate's own details, so it must not reach the known answers
        return loose_third_party
    # Otherwise it is an ordinary question: the known answers get a chance and, unanswered, it is `unmapped`, which parks the
    # job for /job-search-answers instead of skipping it for good.
    return None


# a yes/no question put to the candidate, at the start of the label or of a later sentence
_SELF_QUESTION_RX = re.compile(r"(?:^|[.!?:;]\s+)(?:are|do|did|have|can|could|will|would)\s+you\b", re.I)
# Labels about another person's details stay third_party even when phrased as an essay prompt ("Tell us about your referrer").
_THIRD_PARTY_PERSON_RX = re.compile(
    r"\b(referr|referee|recruiter|manager|supervisor|emergency|next\s+of\s+kin|spouse|guardian|parents?|relative|colleague|"
    r"contact\s+person|reference|boss|(team|tech|line|project)\s+lead|lead\s*$|mentor|employee|co-?worker|peer|direct\s+reports?|reports?\s+to)", re.I)
# "Tell us about your team lead" is a narrative-shaped prompt about a person, not an essay about the candidate
_NARRATIVE_PERSON_RX = re.compile(
    r"\b(describe|tell\s+us\s+about|about)\s+(your|the|any)\s+((former|previous|current|direct|immediate|last|old)\s+)*"
    r"(boss|manager|supervisor|(team|tech|line|project)\s+lead|lead|mentor|employees?|co-?workers?|colleagues?|peers?|direct\s+reports?|referrer|referee|recruiter)\b", re.I)
# declarations about the candidate's sensitive/legal circumstances are never generated, whatever the "describe" prompt says
_NARRATIVE_SENSITIVE_RX = re.compile(
    r"disciplin|litigation|lawsuit|legal\s+action|conflicts?\s+of\s+interest|non-?compete|non-?solicit|medical|\bhealth\b|disabilit|accommodat|"
    r"religio|politic|\bfamil(y|ies)\b|marital|pregnan|\baddress\b|criminal|convict|arrest|salary|compensation|\bvisa\b|sponsor|authori[sz]|"
    r"nationalit|citizen|gender|ethnic|\brace\b|\bage\b|birth|"
    r"\blegal(ly)?\b|lawful|right\s+to\s+work|work\s+permit|\bpermit\b|immigra|passport|clearance|background\s+check|drug\s+test|\bunion\b|"
    r"\b(leav(e|ing)|left|quit(ting)?|resign(ed|ing)?|terminated|fired|laid\s+off|redundan\w*)\b|employment\s+gap|gap\s+in\s+your|"
    r"veteran|militar|sexual|orientation|pronouns?|married|"
    r"remunerat|\bwages?\b|\bpay\b|\bpaid\b|\b(day|daily|hourly|monthly|annual)\s+rate\b|\brate\s+expect|\bctc\b|\bbudget\b|\bequity\b|"
    r"notice\s+period|\byour\s+availab|available\s+to\s+(start|join|work)|start\s+date|(when|how\s+soon)\s+(can|could|would)\s+you\s+(start|join)|"
    r"relocat|\breferences?\b|referee|referr|\bbank\b|\btax\b|social\s+security|\bssn\b|national\s+id|\bnin\b|password|"
    r"e-?mail|phone\s+number|agree(ments?)?\b|consent|certif(y|ied\s+that)|acknowledge|"
    r"\bearn|\bote\b|\bpackage\b|\bbonus|currently\s+make|dismiss|\bgaps?\b|obligation|restrict|work\s+status|\baccurate\b|\bbegin\b|"
    r"new\s+(opportunit|role|job|position|challenge)|next\s+(role|job|position|opportunit)|(move|moving)\s+on\b|last\s+(role|job|position)\s+end|"
    r"two\s+people|who\s+can\s+(speak|vouch)|(former|previous|current|past)\s+(employer|company|boss)|live\s+with|\bpersonal\s+(life|situation|circumstance)|"
    r"why\b.*\b(changing|switching|looking|searching|seeking)\b", re.I)
# Generation is an allowlist: only questions about the candidate's work, or about their interest in this employer, are ever
# written. Any other wording waits for the user: a list of forbidden subjects always misses one.
_GENERATE_TOPIC_RX = re.compile(
    r"\b(experienc\w*|projects?|buil[dt]|building|systems?|architect\w*|technical(ly)?|technolog\w*|challeng\w*|problems?|bugs?|incidents?|features?|products?|"
    r"code(base)?|coding|programming|engineer(ing|ed)?|design\w*|stack|tools?|tooling|frameworks?|librar(y|ies)|ship(ped|ping)?|proud\w*|achiev\w*|accomplish\w*|"
    r"approach|process|workflows?|performance|test(s|ing)?|debug\w*|deploy\w*|monitor\w*|optimi[sz]\w*|automat\w*|applications?\s+you|apps?|skills?|strengths?|"
    r"llms?|ai|agents?|models?|data|apis?|databases?|infrastructure|cloud|front-?\s?end|back-?\s?end|full-?\s?stack|background|yourself|"
    r"user\s+(experience|interface)s?|learn(ed|ing)?|impact|contribut\w*|collaborat\w*)\b|"
    r"\bwhy\b.*\b(us|join\w*|interest\w*|appl(y|ied|ying)|(this|the|our)\s+(role|position|company|team|opportunity|job|mission)|good\s+fit|fit\s+for|work\s+(at|with|for)|excite\w*|choose|want)\b|"
    r"\bwhat\b.*\b(interests?|excites?|attracts?|motivates?|draws?|drew|appeals?|inspires?)\b|\b(interest\w*|excite\w*)\s+(in|about|you)\b|"
    r"\b(good|great|right|strong)\s+(fit|candidate|match)\b|\breasons?\s+(for|to)\s+(apply\w*|join\w*)\b|\banything\s+(else|you)\b|"
    r"\babout\s+(you|me)\s*$|\b(message|summary|comments?|additional\s+(information|details|notes)|introduc\w*|bio(graphy)?|cover\s+(note|letter)|pitch|motivation\w*|headline)\b", re.I)
# a one-line text field is a question only when it reads like one ("Discord handle" and "Employee ID" do not)
_FREE_TEXT_PROMPT_RX = re.compile(r"\?\s*$|^(what|why|how|which|where|describe|tell|explain|share|discuss|give|list|walk|outline|summari[sz]e|briefly|please|in\s+\w+)\b", re.I)
_COUNT_QUESTION_RX = re.compile(r"\bhow\s+(many|much|long|often|soon)\b|\bnumber\s+of\b|\byears?\s+of\b|\bscale\s+(of|from)\b|\brate\s+your\b|\b(link|url|username|handle)\b", re.I)


def free_text_question(label, nl, kind, options):
    """True for a required free-text question the agent may answer from the CV and profile (user's rule, 2026-12-12). Salary,
    legal, visa, reference and personal questions are never generated, nor is a number or a link: those stay for the user."""
    if kind not in ("text", "textarea") or options or not nl:
        return False
    if _NARRATIVE_SENSITIVE_RX.search(nl) or _THIRD_PARTY_PERSON_RX.search(nl) or _COUNT_QUESTION_RX.search(nl):
        return False
    if not _GENERATE_TOPIC_RX.search(nl):
        return False
    return kind == "textarea" and len(nl.split()) >= 2 or bool(len(nl.split()) >= 4 and _FREE_TEXT_PROMPT_RX.search(label))


_REGEX_META_RX = re.compile(r"[.^$*+?{}\[\]\\|()]")
_FUZZY_TOKEN_RX = re.compile(r"[a-z0-9]+")
_FUZZY_STOPWORDS = {"a", "an", "and", "are", "for", "in", "of", "on", "or", "the", "to", "you", "your"}
_FUZZY_CONTAINMENT_MIN_CHARS = 8
_FUZZY_CONTAINMENT_MIN_WORDS = 2
_FUZZY_RATIO_MIN = 0.86
_FUZZY_JACCARD_MIN = 0.7


def _fuzzy_tokens(s):
    return {w for w in _FUZZY_TOKEN_RX.findall(s) if w not in _FUZZY_STOPWORDS}


def _label_similarity(nlabel, pattern):
    """Conservative similarity between a normalised label and a stored known_answers pattern, treated as
    plain text (regex metacharacters stripped: most patterns are literal copies of the label they were
    written for, not hand-built regexes). A wrong reused answer is worse than asking the user again, so
    this only fires for (a) one of the two strings being a long, multi-word, literal substring of the
    other (e.g. a form's label was shortened or lengthened but kept the same core phrase), or (b) the two
    strings being near-identical in both character sequence and word content (a trivial rewording).
    Returns 0.0 for no match, else a confidence in (0, 1]."""
    ptext = re.sub(r"\s+", " ", _REGEX_META_RX.sub(" ", pattern)).strip().lower()
    if not ptext or not nlabel:
        return 0.0
    shorter, longer = sorted((nlabel, ptext), key=len)
    if (len(shorter) >= _FUZZY_CONTAINMENT_MIN_CHARS and len(shorter.split()) >= _FUZZY_CONTAINMENT_MIN_WORDS
            and shorter in longer):
        return 0.9
    ratio = difflib.SequenceMatcher(None, nlabel, ptext).ratio()
    ta, tb = _fuzzy_tokens(nlabel), _fuzzy_tokens(ptext)
    jaccard = (len(ta & tb) / len(ta | tb)) if (ta or tb) else 0.0
    if ratio >= _FUZZY_RATIO_MIN and jaccard >= _FUZZY_JACCARD_MIN:
        return min(ratio, jaccard)
    return 0.0


def _match_known(nlabel, entries, kind, yes_no):
    candidates = []
    for e in entries:
        kinds = e.get("kinds")
        if kind == "file":
            if not kinds or "file" not in kinds:
                continue
        elif kinds and kind not in kinds:
            continue
        if yes_no and not e.get("boolean"):
            continue
        candidates.append(e)
        for p in e.get("patterns", []):
            if _rx(p).fullmatch(nlabel):
                return e
    # No exact (regex, whole-label) match: a conservative normalised-label similarity fallback, so a
    # reworded repeat of a question already answered isn't re-asked of the user (never for legal/boolean
    # fields beyond what the candidate filter above already allows).
    best, best_score = None, 0.0
    for e in candidates:
        if e.get("derived"):
            continue  # derived answers (identity, location, ...) are exact-match only
        for p in e.get("patterns", []):
            score = _label_similarity(nlabel, p)
            if score > best_score:
                best, best_score = e, score
    if best is not None:
        fuzzy = dict(best)
        fuzzy["matched_via"] = "fuzzy"
        fuzzy["match_confidence"] = round(best_score, 2)
        return fuzzy
    return None


# "Applications must reflect your own ideas ... LLM use is strongly discouraged. Please indicate Yes if you agree": agreeing is
# the user's decision, and an agent must not write that form's answers.
_AI_TOOL = r"\b(ai|a\.i\.|llms?|chat\s?gpt|generative\s+ai|artificial\s+intelligence|ai[- ](tools?|generated|assisted|assistance))\b"
_AI_DECLARATION_RX = re.compile(
    r"\b(without|no|not|never|did\s?n.?t|do\s?n.?t)\b[^.?!]{0,40}(use|using|used|help|assist\w*|generat\w*|writ\w*|rely)?[^.?!]{0,25}%s[^.?!]{0,40}\b(appl|answer|respons|writ|interview|complet)|"
    r"%s[^.?!]{0,60}\b(discouraged|prohibited|forbidden|not\s+(permitted|allowed|accepted)|disqualif)|"
    r"\bai\s+(policy|usage\s+policy)\b[^?]{0,40}\b(application|candidate|interview|hiring)|"
    r"\b(answers?|responses?|application|work)\b[^.?!]{0,40}\b(are|is|were|was|be)\s+(entirely\s+|solely\s+)?(my|your)\s+own\b" % (_AI_TOOL, _AI_TOOL), re.I)


def ai_declaration(label):
    return bool(_AI_DECLARATION_RX.search(label or ""))


_LINK_WORDS = (("github", r"\bgit\s?hub\b"), ("linkedin", r"\blinked\s?in\b"), ("portfolio", r"\bportfolio\b|\b(personal\s+)?website\b"))
_NOT_MY_LINK_RX = re.compile(r"pass\s?word|passcode|\b(employers?|compan(y|ies)|clients?|our|team|business|agency)\b", re.I)
_LINK_REQUEST_RX = re.compile(r"\b(links?|urls?|address(es)?|profiles?|supply|provide|share)\b", re.I)


def _link_answer(nl, kind, options, profile):
    """Answer to "Link to your GitHub, portfolio, or something you built": the stored links the label names (the first one
    in a one-line field, all of them in a text box). None for anything else, including yes/no and third-party questions."""
    links = profile.get("links") if isinstance(profile.get("links"), dict) else {}
    if kind not in ("text", "textarea", "url") or options or not _LINK_REQUEST_RX.search(nl) or QUESTION_RX.match(nl) or _THIRD_PARTY_PERSON_RX.search(nl) or _NOT_MY_LINK_RX.search(nl):
        return None
    named = sorted((m.start(), k) for k, rx in _LINK_WORDS for m in [re.search(rx, nl)] if m)
    found = [links[k].strip() for _i, k in named if isinstance(links.get(k), str) and links[k].strip()]
    if not found:
        return None
    return "\n".join(dict.fromkeys(found)) if kind == "textarea" else found[0]


_HEAR_BOARD_RXS = tuple(re.compile(p, re.I) for p in (
    r"(an?\s+)?(online\s+|external\s+|other\s+|third[\s-]party\s+)?job\s*(board|site|portal|website|platform)s?(\s*[/(,-].*)?",
    r"(online\s+)?job\s+(post(ing)?|ad|advert(isement)?|listing)s?(\s*[/(,-].*)?",
    r"(online|internet|web)(\s+(search|job\s+search|posting))?"))
_HEAR_COMPANY_RXS = tuple(re.compile(p, re.I) for p in (
    r"(your\s+|our\s+|the\s+)?(company\s+|corporate\s+)?(careers?\s+(page|site|website)|website|web\s+site)(\s*[/(,-].*)?",
    r"(your\s+|our\s+|the\s+)?company\s+(careers?|page|site)(\s*[/(,-].*)?"))


def _pick_hear_option(options, source_name="", source_kind=""):
    """Option for "How did you hear about us?": the source by name, else its type (a job board, or the employer's own site),
    else a plain "Other". Never a named site the job was not found on."""
    name = _loc_norm(source_name)
    opts = [(o, str(o).strip()) for o in options]
    if name:
        hits = [o for o, t in opts if _loc_norm(t) == name] or [o for o, t in opts if len(_loc_norm(t)) >= 4 and
                                                               re.search(r"\b%s\b" % re.escape(_loc_norm(t)), name)
                                                               and not re.fullmatch(r"(job|jobs|board|remote|work|online|site|other|careers?)", _loc_norm(t))]
        if len(hits) == 1:
            return hits[0]
    first = _HEAR_COMPANY_RXS if str(source_kind or "") in ("employer", "ats") else _HEAR_BOARD_RXS
    for rx in first + (re.compile(r"others?(\s*[/(,:-]?\s*(please\s+specify)?\)?)?", re.I),):
        for o, t in opts:
            if rx.fullmatch(t):
                return o
    return None


def _pick_yes_no_option(value, options):
    """"Yes"/"No" -> the single option that starts with that word ("Yes, I am", "No - I am not"); several candidates -> None."""
    v = str(value).strip().lower()
    if v not in ("yes", "no"):
        return None
    hits = [o for o in options if re.match(r"%s\b(?!\s*\()" % v, str(o).strip().lower()) and not (v == "yes" and re.match(r"yes\b.*\b(but|except|only)\b", str(o).strip().lower()))]
    return hits[0] if len(hits) == 1 else None


def _loc_norm(x):
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", str(x).lower())).strip()


def _pick_location_option(profile, options, key="location"):
    """The option naming the candidate's location: "City, Country", "City, State, Country", then City or Country alone. For a country
    field (key "country") also the one option whose last part is the country ("Lagos, Lagos, Nigeria")."""
    loc = (profile or {}).get("location")
    if not isinstance(loc, dict):
        return None
    city, state, country, display = (_nonempty(loc.get(k)) for k in ("city", "state", "country", "display"))
    iso = _nonempty(loc.get("country_iso2"))
    wants = [x for x in (display, "%s, %s" % (city, country) if city and country else None,
                         "%s, %s, %s" % (city, state, country) if city and state and country else None,
                         "%s, %s" % (city, iso) if city and iso else None) if x]
    for want in wants:
        hits = [o for o in options if _loc_norm(o) == _loc_norm(want)]
        if len(hits) == 1:
            return hits[0]
    # a bare city is ambiguous (Lagos, Portugal vs Lagos, Nigeria) as soon as the option list names any country: then only a country match counts
    city_ok = key != "country" and not any(_countries_in_label(str(o)) for o in options)
    for want in (city if city_ok else None, country):
        hits = [o for o in options if want and _loc_norm(o) == _loc_norm(want)]
        if len(hits) == 1:
            return hits[0]
    if key == "country" and country:
        hits = [o for o in options if _loc_norm(o).endswith(" " + _loc_norm(country))]
        if len(hits) == 1:
            return hits[0]
        # phone-country pickers: "Nigeria +234", "+234 Nigeria", "🇳🇬 Nigeria (+234)"
        hits = [o for o in options if re.sub(r"\s+", " ", re.sub(r"\b\d+\b", " ", _loc_norm(o))).strip() == _loc_norm(country)]
        if len(hits) == 1:
            return hits[0]
    if key == "location" and city and country:  # "Lagos, Lagos State, Nigeria", "Lagos (Nigeria)"
        hits = [o for o in options if re.search(r"\b%s\b" % re.escape(_loc_norm(city)), _loc_norm(o)) and re.search(r"\b%s\b" % re.escape(_loc_norm(country)), _loc_norm(o))]
        if len(hits) == 1:
            return hits[0]
    return None


def _pick_option(value, options):
    v = str(value).strip().lower()
    for o in options:
        if str(o).strip().lower() == v:
            return o
    return None


_BUCKET_RANGE_RX = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:-|–|—|to|through)\s*(\d+(?:\.\d+)?)$")
_BUCKET_PLUS_RX = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:\+|or\s+(?:more|above|over|greater)|and\s+(?:above|over)|plus)$")
_BUCKET_ATLEAST_RX = re.compile(r"^(?:at least|minimum(?: of)?|min\.?)\s*(\d+(?:\.\d+)?)$")
_BUCKET_UNDER_RX = re.compile(r"^(?:less than|fewer than|under|below|<)\s*(\d+(?:\.\d+)?)$")
_BUCKET_OVER_RX = re.compile(r"^(?:more than|over|above|greater than|>)\s*(\d+(?:\.\d+)?)$")
_BUCKET_UNIT_RX = re.compile(r"\s*(?:years?|yrs?)\b\.?")


def _parse_bucket(option):
    s = re.sub(r"\s+", " ", str(option)).strip().lower()
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)  # "50,000-70,000" -> "50000-70000"
    s = _BUCKET_UNIT_RX.sub("", s).strip()  # "3-5 years", "5 or more years", "> 10 years"
    m = _BUCKET_RANGE_RX.match(s)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = _BUCKET_PLUS_RX.match(s)
    if m:
        return float(m.group(1)), math.inf
    m = _BUCKET_ATLEAST_RX.match(s)
    if m:
        return float(m.group(1)), math.inf
    m = _BUCKET_UNDER_RX.match(s)
    if m:
        return 0.0, float(m.group(1)) - 1e-9
    m = _BUCKET_OVER_RX.match(s)
    if m:
        return float(m.group(1)) + 1e-9, math.inf
    return None


def _pick_job_title_option(title, options):
    """Option whose normalised text equals the vacancy title (case/punctuation-insensitive); anything else is None.
    No containment matching: seniority and word-prefix differences ("Intern" vs "Internal Tools Engineer") change the role."""
    def norm(x):
        return re.sub(r"\s+", " ", re.sub(r"[^\w()+#.]+", " ", str(x).lower())).strip()
    t = norm(title)
    if not t:
        return None
    exact = [o for o in options if norm(o) == t]
    return exact[0] if exact else None


def _pick_numeric_bucket(value, options):
    """Pick the one option whose numeric range (e.g. "5-10", "20+") contains value. No match or an
    ambiguous (multiple-range) match returns None rather than guess."""
    try:
        v = float(str(value).strip())
    except ValueError:
        return None
    matches = [o for o in options if (rng := _parse_bucket(o)) and rng[0] <= v <= rng[1]]
    return matches[0] if len(matches) == 1 else None


_CONSENT_AFFIRM_RX = re.compile(
    r"\b(agree|accept|consent|acknowledg|confirm|certif|understood|i have read|i've read)\b", re.I
)


def _pick_consent_option(options):
    """For a consent/privacy/terms field, pick the option that means 'yes, I agree'. A single option on a
    standalone checkbox is that checkbox's own label, so it is always the one to pick. With several options,
    only an unambiguous affirmative or yes/no match is chosen; anything else is left unanswered."""
    if not options:
        return None
    if len(options) == 1:
        return options[0]
    hits = [o for o in options if _CONSENT_AFFIRM_RX.search(str(o))]
    if len(hits) == 1:
        return hits[0]
    for o in options:
        if str(o).strip().lower() in ("yes", "y", "true"):
            return o
    return None


# ---- fact-based answers (profile "facts"); every helper returns ("value", text) | ("unknown", question_key, why) | None
_CCY = "usd|eur|gbp|ngn|cad|aud|inr|zar|kes|ghs|jpy|cny|chf|sek|nok|dkk|pln|brl|mxn|aed|sgd|nzd"
_CCY_RX = re.compile(r"\b(%s)\b" % _CCY, re.I)
_CCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₦": "NGN"}
_PERIOD_RXS = (
    ("year", re.compile(r"\b(annual(ly)?|yearly|per\s+year|per\s+annum)\b|/\s*(yr|year)\b|\bp\.a\b", re.I)),
    ("month", re.compile(r"\b(monthly|per\s+month)\b|/\s*(mo|month)\b", re.I)),
    ("hour", re.compile(r"\b(hourly|per\s+hour)\b|/\s*(hr|hour)\b", re.I)),
)
_OTHER_PERIOD_RX = re.compile(r"\b(daily|weekly|bi-?weekly|fortnight(ly)?|semi-?monthly|per\s+\d+\s+weeks?|per\s+(day|week)|day\s+rate|(a|per)\s+day|/\s*(day|wk|week))\b", re.I)
_MAGNITUDE_RX = re.compile(r"\bthousands?\b|\bk\b|\d\s*k\b|\blakhs?\b|\blacs?\b|\bcrores?\b|\bmillions?\b", re.I)
_PREFIXED_DOLLAR_RX = re.compile(r"\b([A-Z]{1,2})\$")
_PREFIXED_DOLLAR = {"US": "USD", "A": "AUD", "AU": "AUD", "C": "CAD", "CA": "CAD", "NZ": "NZD"}
_CCY_WORDS = (
    (re.compile(r"\beuros?\b", re.I), "EUR"), (re.compile(r"\b(pounds?|sterling)\b", re.I), "GBP"), (re.compile(r"\brupees?\b", re.I), "INR"),
    (re.compile(r"\bnaira\b", re.I), "NGN"), (re.compile(r"\bcedis?\b", re.I), "GHS"), (re.compile(r"\brands?\b", re.I), "ZAR"),
    (re.compile(r"\bkenyan\s+shillings?\b", re.I), "KES"), (re.compile(r"\bshillings?\b", re.I), "other_currency"),
    (re.compile(r"\b(yen|yuan|renminbi|francs?|krona|kronor|krone|kroner|zlotys?|pesos?|dirhams?|ringgit|baht|lira|dinars?|riyals?)\b", re.I), "other_currency"),
)
_DOLLAR_RX = re.compile(r"(?:\b([a-z.]+)\s+)?\bdollars?\b", re.I)
_DOLLAR_ADJ = {"canadian": "CAD", "australian": "AUD", "us": "USD", "u.s.": "USD", "american": "USD", "usd": "USD"}
_DOLLAR_PLAIN_PRECEDERS = {"in", "of", "the", "your", "per", "a", "and", "or", "annual", "monthly", "yearly", "salary", "pay", "is", "as"}


def _currencies_in(text):
    """Currencies named in a salary label/options: ISO codes, symbols, words. 'other_currency' = a currency we cannot name."""
    seen = {c.upper() for c in _CCY_RX.findall(text)}
    for m in _PREFIXED_DOLLAR_RX.finditer(text):
        seen.add(_PREFIXED_DOLLAR.get(m.group(1), "other_currency"))
    plain = _PREFIXED_DOLLAR_RX.sub(" ", text)
    seen |= {v for k, v in _CCY_SYMBOLS.items() if k in plain}
    for rx, code in _CCY_WORDS:
        if rx.search(text):
            seen.add(code)
    for m in _DOLLAR_RX.finditer(text):
        pre = (m.group(1) or "").lower()
        if not pre or pre in _DOLLAR_PLAIN_PRECEDERS:
            seen.add("USD")
        else:
            seen.add(_DOLLAR_ADJ.get(pre, "other_currency"))
    return seen
_TECH_ALIASES = {"node": "node.js", "nodejs": "node.js", "node js": "node.js", "react.js": "react", "reactjs": "react", "react js": "react",
                 "ts": "typescript", "js": "javascript", "next": "next.js", "nextjs": "next.js", "next js": "next.js",
                 "full stack": "fullstack", "full-stack": "fullstack", "front end": "frontend", "front-end": "frontend",
                 "back end": "backend", "back-end": "backend",
                 "amazon web services": "aws", "mongo": "mongodb", "postgres": "postgresql", "expressjs": "express", "express.js": "express",
                 "tailwind": "tailwind css", "tailwindcss": "tailwind css", "rxjs": "rxjs", "web sockets": "websockets", "web socket": "websockets",
                 "rest": "rest api", "restful api": "rest api", "restful apis": "rest api", "rest apis": "rest api"}
_TECH_TRAIL_RX = re.compile(r"\s+(development|developer|engineering|programming|framework|library|language|experience|professionally|commercially|"
                            r"in production|production|environments?|projects?|applications?|apps?|stack|ecosystem|products?|services|technologies|tools|software|focused)$")
_TECH_GENERIC_RX = re.compile(r"^(professional|software|total|overall|relevant|work|working|commercial|industry|engineering|development|web|hands|active|relevant|practical|real-world|industry|commercial)\b")
_SPONSOR_RX = re.compile(r"\b(sponsor\w*|visa|immigration|require|need|permit)\b", re.I)
_WA_COUNTRY = r"(?:the\s+)?(?P<c>[a-z.,' -]+?)"
_WA_TEMPLATE_RXS = tuple(re.compile(t) for t in (
    r"(?:are|do)\s+you\s+(?:currently\s+)?(?:legally\s+)?(?:authori[sz]ed|eligible|permitted|entitled)\s+to\s+work\s+in\s+" + _WA_COUNTRY + r"(?:\s+without\s+(?:any\s+)?restrictions)?",
    r"do\s+you\s+have\s+(?:the\s+)?(?:legal\s+)?right\s+to\s+work\s+in\s+" + _WA_COUNTRY,
    r"(?:are\s+you\s+)?(?:legally\s+)?(?:authori[sz]ed|eligible)\s+to\s+work\s+in\s+" + _WA_COUNTRY,
))
_WA_REFUSE_RX = re.compile(r"\b(not|never|ever|denied|revoked|other\s+than|outside|except|anyone|household|previously|were|require[sd]?|need|sponsor\w*|visa|permit|another)\b|n't", re.I)


def _num_text(n):
    n = round(float(n), 2)
    return str(int(n)) if n == int(n) else ("%.2f" % n).rstrip("0").rstrip(".")


_DOMAIN_WORD_RX = re.compile(r"\b(full|front|back)[\s-]+(stack|end)\b", re.I)


def _norm_tech(t):
    t = re.sub(r"\s+", " ", str(t).strip().lower()).strip(" .,;:!?*")
    return _TECH_ALIASES.get(t, t)


def _label_techs(nl):
    """Technologies named by a years-of-experience label: [] when none, several when the label lists more than one."""
    m = re.search(r"\byears?\s+of\s+(?!experience\b)(.+?)\s+experience\b", nl)
    if m and not _TECH_GENERIC_RX.match(m.group(1)):
        raw = m.group(1)
        # "years of frontend experience using Vue": a technology named after a domain word takes precedence over the domain
        if re.fullmatch(r"(?:full|front|back)[\s-]*(?:stack|end)(?:\s+(?:web\s+)?(?:development|developer|engineering))?", raw.strip()):
            tm = re.match(r"\s*(?:[,(-]\s*)?(?:working\s+with|with|using|in|on)\s+(.+)$", nl[m.end():])
            if tm:
                raw = tm.group(1)
    else:
        m = re.search(r"\bexperience\b.*?\b(?:working\s+with|with|using|in|on)\s+(.+)$", nl)
        raw = m.group(1) if m else ""
    raw = re.sub(r"\s+(do|did|have|has|you|would|can|could)\b.*$", "", raw)  # "frontend development do you have" -> "frontend development"
    raw = re.sub(r"[\s-]+focused\b", "", raw)  # "frontend-focused development" -> "frontend development"
    raw = _DOMAIN_WORD_RX.sub(lambda mm: mm.group(1).lower() + mm.group(2).lower(), raw)  # "full stack" -> "fullstack" (before "stack" is trimmed)
    extra = [x for x in re.findall(r"\(([^)]*)\)", raw) if not re.fullmatch(r"\s*(required|optional|preferred|mandatory|in\s+years|years?|number|numeric)?\s*", x, re.I)]
    raw = re.sub(r"\([^)]*\)", " ", raw)
    raw = re.sub(r"^(the|a|an)\s+", "", re.sub(r"\s+", " ", raw).strip(" .,;:!?*"))
    while True:
        cut = _TECH_TRAIL_RX.sub("", raw).strip(" .,;:!?*")
        if cut == raw:
            break
        raw = cut
    parts = re.split(r"\s*(?:/|,|&|\band\b|\bor\b)\s*", raw) + [y for x in extra for y in re.split(r"\s*(?:/|,|&|\band\b|\bor\b)\s*", x)]
    return [x for x in (_norm_tech(t) for t in parts) if x]


def _is_yes_no(nl, options):
    if options:
        return len(options) >= 2 and all(str(o).strip().lower() in YES_NO or DECLINE_RX.search(str(o)) for o in options)
    return bool(QUESTION_RX.match(nl))


def _fact_expected_salary(label, options, facts, form, kind="text"):
    ec = facts.get("expected_compensation")
    if not isinstance(ec, dict):
        return None
    comp = ec
    et = re.sub(r"[\s-]+", "_", str((form or {}).get("employment_type") or "").strip().lower())
    by = ec.get("by_employment_type")
    if et and isinstance(by, dict):
        for k, v in by.items():
            if re.sub(r"[\s-]+", "_", str(k).strip().lower()) == et and isinstance(v, dict):
                comp = v
                break
    text = " ".join([label] + [str(o) for o in options])
    ccy = str(comp.get("currency") or "").upper()
    seen = _currencies_in(text)
    for c in sorted(seen):
        if c != ccy:
            return ("unknown", "expected_salary:%s" % c, "the field is in %s but the profile amount is in %s" % (c, ccy))
    if _MAGNITUDE_RX.search(label):
        return ("unknown", "expected_salary:units", "the field expects the amount in thousands/lakhs/millions, not a plain figure")
    periods = [name for name, rx in _PERIOD_RXS if rx.search(text)]
    if len(periods) > 1 or _OTHER_PERIOD_RX.search(text):
        return ("unknown", "expected_salary", "ambiguous or unsupported pay period")
    try:
        amount, have = float(comp["amount"]), comp.get("period")
    except (KeyError, TypeError, ValueError):
        return None
    if periods and periods[0] != have:
        want = periods[0]
        if {want, have} == {"month", "year"}:
            amount = amount * 12 if want == "year" else amount / 12
        else:
            return ("unknown", "expected_salary", "no conversion from per-%s to per-%s" % (have, want))
    if not periods:
        # No period on the form: a bare "4000" is read as annual on many forms. Free text states currency and period explicitly;
        # numeric or choice fields cannot, so they stay unknown.
        if kind in ("text", "textarea") and not options and have in ("month", "year", "hour"):
            return ("value", "%s %s per %s" % (_num_text(amount), ccy, have))
        return ("unknown", "expected_salary:period", "the field does not say whether it wants a monthly or annual amount")
    return ("value", _num_text(amount))


def _fact_availability(nl, facts):
    av = facts.get("availability")
    if not isinstance(av, dict):
        return None
    why = "the label is not about starting the new job"
    if re.search(r"\b(previous|former|past|last)\b", nl) or (("notice" not in nl) and re.search(r"\b(current|present|employment|hire)\b", nl)):
        return ("unknown", "availability_notice", why)
    if re.search(r"\((in\s+)?(days?|weeks?|months?)\)|\bin\s+(days|weeks|months)\b|\b(days|weeks|months)\)", nl):
        return ("unknown", "availability_notice", "the field states a unit; the stored value is free text")
    sub = "notice_period" if "notice" in nl else "earliest_start"
    v = av.get(sub)
    if not isinstance(v, str) or not v.strip():
        return ("unknown", "availability_notice", "profile facts.availability has no %s" % sub)
    return ("value", v.strip())


_DOMAIN_SKILLS = ("frontend", "fullstack", "backend", "devops", "mobile")
_TOTAL_YEARS_RX = re.compile(
    r"(?:how\s+many\s+)?years(?:\s+of)?\s+(?:(?:active|hands-?on|relevant|total|overall|professional|work(?:ing)?|commercial|industry|practical|real-world|"
    r"software(?:\s+(?:engineering|development))?)\s+)*experience(?:\s+do\s+you\s+have)?(?:\s+in\s+total|\s+overall)?")


def _skill_map(facts):
    """{normalised technology or domain: years or None}: facts.skills ([{name, years?}]) over facts.skill_years (stated or CV-derived)."""
    out = {}
    sy = facts.get("skill_years")
    if isinstance(sy, dict):
        for k, v in sy.items():
            if isinstance(v, NUM_TYPES) and not isinstance(v, bool):
                out[_norm_tech(k)] = v
    sk = facts.get("skills")
    if isinstance(sk, list):
        for e in sk:
            name = e.get("name") if isinstance(e, dict) else e
            if not isinstance(name, str) or not name.strip():
                continue
            key = _norm_tech(name)
            yrs = e.get("years") if isinstance(e, dict) else None
            if isinstance(yrs, NUM_TYPES) and not isinstance(yrs, bool):
                out[key] = yrs
            else:
                out.setdefault(key, None)
    return out


def _fact_skill_years(nl, facts):
    sy = facts.get("skill_years")
    if not isinstance(sy, dict):
        sy = {}  # still key the question per technology, so the user is asked "years of React?" rather than a generic question
    skills = {k: v for k, v in _skill_map(facts).items() if v is not None}
    techs = _label_techs(nl)
    if not techs and _TOTAL_YEARS_RX.fullmatch(nl):
        ty = finite_number(facts.get("_total_years"))
        if ty is not None:
            return ("value", _num_text(ty))
    if not techs:
        return ("unknown", "years_experience_technology", "technology not recognised in the label")
    if len(techs) > 1:
        return ("unknown", "skill_years:" + "+".join(techs), "several technologies in one field")
    v = skills.get(techs[0])
    if isinstance(v, bool) or not isinstance(v, NUM_TYPES):
        return ("unknown", "skill_years:" + techs[0], "no years recorded for %s in facts.skill_years" % techs[0])
    return ("value", _num_text(v))


_THRESH_RX = re.compile(r"(?:at\s+least|a\s+minimum\s+of|minimum(?:\s+of)?|more\s+than|over)?\s*(\d+(?:\.\d+)?)\s*(\+)?\s*(?:or\s+more\s+)?(?:years?|yrs?)\b")
_THRESH_GENERIC_RX = re.compile(
    r"(?:do\s+you\s+(?:have|possess)|have\s+you\s+(?:got\s+|had\s+)?)\s*(?:at\s+least\s+|a\s+minimum\s+of\s+|more\s+than\s+|over\s+)?\d+(?:\.\d+)?\s*\+?\s*(?:or\s+more\s+)?(?:years?|yrs?)"
    r"(?:\s+of)?\s+(?:(?:professional|relevant|total|overall|work(?:ing)?|commercial|industry|software(?:\s+(?:engineering|development))?)\s+)*experience"
    r"(?:\s+(?:in|as)\s+(?:a\s+)?(?:software\s+(?:engineer(?:ing)?|developer|development)|the\s+industry))?")


def _fact_skill_threshold(nl, facts):
    """Yes/no "do you have N+ years of experience in X": Yes iff the derived years reach N; anything else stays unknown (never No)."""
    if not re.match(r"(?:do|have)\s+you\b", nl):
        return None
    m = _THRESH_RX.search(nl)
    if not m:
        return None
    need = float(m.group(1))
    if re.search(r"\b(manag|lead|led|supervis|mentor)\w*", nl):
        return None
    techs = _label_techs(nl)
    skills = _skill_map(facts)
    if not techs:
        ty = finite_number(facts.get("_total_years"))
        if ty is not None and _THRESH_GENERIC_RX.fullmatch(nl):
            return ("value", "Yes") if ty >= need else None
        return None
    has_or = bool(re.search(r"\bor\b|/", nl))
    has_and = bool(re.search(r"\band\b|&|,", nl))
    if has_or and has_and:
        return None
    ys = [skills.get(t) for t in techs]
    ys = [y for y in ys]
    if has_or or len(techs) == 1:
        return ("value", "Yes") if any(y is not None and y >= need for y in ys) else None
    return ("value", "Yes") if all(y is not None and y >= need for y in ys) else None


def _skill_names(facts):
    return {k for k in _skill_map(facts) if k not in _DOMAIN_SKILLS}


def _skill_mention_rx(name):
    forms = {re.escape(name)}
    for alias, target in _TECH_ALIASES.items():
        if target == name and alias not in ("ts", "js", "rest"):
            forms.add(re.escape(alias))
    return r"(?<![a-z0-9.+#])(?:%s)(?![a-z0-9+#])(?!\.[a-z0-9])(?!-[a-z])" % "|".join(sorted(forms, key=len, reverse=True))


_CAP_HEAD = (r"(?:do you have|have you (?:got|had)|have you (?:used|worked with|built with)|"
             r"are you (?:experienced|proficient|familiar) with)")
_CAP_MID = r"(?: (?:any|professional|hands-on|solid|strong))*(?: (?:experience|expertise))?(?: (?:with|using|in|building with))?"
_CAP_TAIL = r"(?: (?:applications|apps|development|projects))?"
_CAP_WHOLE_RX = re.compile(_CAP_HEAD + _CAP_MID + r" (?P<list>.+?)" + _CAP_TAIL)
_CAP_NEGATION_RX = re.compile(r"\b(no|not|never|lack\w*|without|don't|dont|employed|worked\s+(?:for|at))\b|n't|[()]", re.I)
_CAP_SEP_RX = re.compile(r"\s*(and/or|,|/|&|\band\b|\bor\b)\s*")
_CAP_GENERIC_PREFIX = ("modern ", "web ")


def _fact_skill_capability(label, nl, facts):
    """Yes/no "do you have experience with A and B": Yes only for a whole-label match of the shape
    "<have you / do you have / are you familiar with> [experience] [with] <skill list> [applications]" where every item of the list is a
    recorded skill ("and"/comma/"/" lists need all of them, an "or" list at least one). Negations, past employment, parentheses, trailing
    follow-up questions, unlisted technologies and any other shape stay unknown. This never answers No."""
    text = re.sub(r"\s+", " ", str(label)).strip()
    if text.endswith("?"):
        text = text[:-1].rstrip()
    if "?" in text or _CAP_NEGATION_RX.search(text):
        return None
    m = _CAP_WHOLE_RX.fullmatch(text.lower())
    if not m:
        return None
    known = _skill_names(facts)
    parts = _CAP_SEP_RX.split(m.group("list"))
    items = [i.strip() for i in parts[0::2] if i.strip()]  # ", and" leaves an empty item between the comma and the word
    seps = {sp.strip() for sp in parts[1::2]}
    is_or = bool(seps & {"or", "and/or"})
    if not items or (is_or and seps & {"and", "&", "/"}):
        return None  # a mixed and/or list is ambiguous
    cleaned = items
    resolved = []
    for it in cleaned:
        for g in _CAP_GENERIC_PREFIX:
            if it.startswith(g):
                it = it[len(g):]
        resolved.append(_norm_tech(it) in known)
    if is_or:
        return ("value", "Yes") if any(resolved) else None
    return ("value", "Yes") if all(resolved) else None


def _countries_in_label(label):
    toks = re.findall(r"[A-Za-z0-9']+", re.sub(r"\bU\.S\.(A\.)?", "US", label))
    found, i = set(), 0
    while i < len(toks):
        for n in (4, 3, 2, 1):
            chunk = toks[i:i + n]
            if len(chunk) < n:
                continue
            if n == 1 and chunk[0].lower() == "us" and chunk[0] != "US":
                continue  # the pronoun, not the country
            iso = country_by_name(" ".join(chunk))
            if iso:
                found.add(iso)
                i += n
                break
        else:
            i += 1
    return found


_HOME_COUNTRY_RX = re.compile(
    r"(your |the )?(current |home )?country( of (current |legal )?residence| (where|in which) you (currently )?(live|reside|are based)"
    r"| you (currently )?(live|reside) in)( \([^)]*\))?")


def _home_iso(profile):
    loc = (profile or {}).get("location")
    if not isinstance(loc, dict):
        return None
    iso = str(loc.get("country_iso2") or "").strip().upper()
    if iso:
        return iso
    if loc.get("country"):
        n = norm_country(loc["country"])
        return n if not n.startswith("?") else None
    return None


def _captured_countries(ctext, label):
    """Countries named in the captured (lower-cased) country text; the label's upper-case "US"/"U.S." is read as the country
    (the lower-cased text cannot tell it from the pronoun)."""
    found = _countries_in_label(ctext)
    if not found and re.search(r"\bU\.?S\.?(A\.?)?(?![a-z])", label) and re.search(r"\bu\.?s\.?(a\.?)?$", ctext):
        found = {"US"}
    return found


_CAPTURE_LIST_RX = re.compile(r"[,/&+;]|\b(?:or|and|and/or|nor|plus|either|both)\b")


def _single_country(ctext, label):
    """ISO2 only when the whole captured phrase is exactly one resolvable country; any alternative/list or leftover term
    (EU, Europe, EEA, "the country in which you reside or the US") gives None."""
    text = re.sub(r"\s+", " ", ctext).strip()
    if not text or _CAPTURE_LIST_RX.search(text):
        return None
    text = re.sub(r"^the\s+(?=\S)", "", text)
    iso = country_by_name(text)
    if iso:
        return iso
    if re.fullmatch(r"u\.?s\.?(a\.?)?", text) and re.search(r"\bU\.?S\.?(A\.?)?(?![a-z])", label):
        return "US"
    return None


def _fact_work_authorization(label, nl, yes_no, facts, profile=None):
    wa = facts.get("work_authorization")
    if not isinstance(wa, dict) or not isinstance(wa.get("countries"), list):
        return None
    m = None
    if yes_no and not _SPONSOR_RX.search(nl) and not _WA_REFUSE_RX.search(nl):
        for rx in _WA_TEMPLATE_RXS:
            m = rx.fullmatch(nl)
            if m:
                break
    if not m:
        return ("unknown", "work_authorization", "only a plain yes/no 'authorised to work in <country>' question is answered")
    listed = {str(c).upper() for c in wa["countries"]}
    ctext = m.group("c").strip()
    if _HOME_COUNTRY_RX.fullmatch(ctext):
        home = _home_iso(profile)
        found = {home} if home else set()
    else:
        iso = _single_country(ctext, label)
        found = {iso} if iso else set()
    if len(found) == 1 and next(iter(found)) in listed:
        return ("value", "Yes")
    if len(found) == 1 and wa.get("complete") is True:
        return ("value", "No")
    return ("unknown", "work_authorization", "the question does not name exactly one country listed in facts.work_authorization.countries")


def _real_country_iso(value):
    """ISO2 of a real country (a name or ISO code); None for "Remote", "Worldwide", regions, "EU", free text."""
    from .countries import ISO3, _names
    if not isinstance(value, str) or not value.strip():
        return None
    iso = country_iso2(value.strip())
    return iso if iso and iso in (set(_names().values()) | set(ISO3.values())) else None


def _job_country_iso(form):
    """ISO2 of the vacancy's country when check_form was given one (form.country / form.job_country, a name or an ISO code).
    None when it is missing or not a real country ("Remote", "Worldwide", a region)."""
    for k in ("country", "job_country"):
        iso = _real_country_iso((form or {}).get(k))
        if iso:
            return iso
    return None


_CITIZEN_OR_AUTH_RX = re.compile(
    r"(?:are|do)\s+you\s+(?:a\s+|an\s+)?(?:citizen|national)\s+of\s+(?:the\s+)?(?P<c1>[a-z.' -]+?),?\s+or\s+(?:are\s+you\s+)?(?:otherwise\s+)?(?:legally\s+)?"
    r"(?:authori[sz]ed|eligible|permitted|entitled)\s+to\s+work\s+(?:in|within)\s+(?:the\s+)?(?P<c2>[a-z.' -]+?)"
    r"(?:\s+without\s+(?:any\s+)?(?:restrictions?|limitations?))?")


def _fact_citizen_or_authorized(label, nl, yes_no, facts):
    """"Are you a citizen of X, or otherwise authorised to work in X?": Yes iff X is in facts.work_authorization.countries. Never No."""
    m = _CITIZEN_OR_AUTH_RX.fullmatch(nl) if yes_no else None
    wa = facts.get("work_authorization")
    if not m or not isinstance(wa, dict) or not isinstance(wa.get("countries"), list):
        return None
    c1, c2 = _single_country(m.group("c1"), label), _single_country(m.group("c2"), label)
    if c1 and c1 == c2 and c1 in {str(c).upper() for c in wa["countries"]}:
        return ("value", "Yes")
    return ("unknown", "work_authorization", "citizenship is only answered when the named country is in facts.work_authorization.countries")


_OVER18_RX = re.compile(
    r"(?:(?:do\s+you\s+)?confirm\s+(?:that\s+)?you\s+are|(?:are|am)\s+you|you\s+are)\s+(?:currently\s+)?"
    r"(?:(?:at\s+least|over|above|older\s+than|more\s+than)\s+(?:the\s+age\s+of\s+)?(?:18|eighteen)(?:\s+years?(?:\s+(?:old|of\s+age))?)?"
    r"|(?:18|eighteen)(?:\+|\s+(?:years?\s+(?:old|of\s+age)\s+)?or\s+(?:older|over|above))(?:\s+years?(?:\s+(?:old|of\s+age))?)?"
    r"|(?:of\s+)?legal\s+(?:working\s+)?age)")

_SP_COUNTRY = r"(?:\s+(?:in\s+(?:the\s+)?|(?=where\s+you\s))(?P<c>[a-z0-9.,' -]+?))?"
_SP_VISA = r"(?:\s+(?:a\s+|an\s+)?(?:work\s+|employment\s+)?(?:h-?1b\s+)?(?:visa|permit|green\s+card))"
_SP_TEMPLATE_RXS = tuple(re.compile(t) for t in (
    r"(?:do|will)\s+you\s+(?:currently\s+|now\s+|now\s+or\s+in\s+the\s+future\s+)?(?:require|need)\s+(?:visa\s+|work\s+visa\s+|employment\s+visa\s+|immigration\s+|h-?1b\s+(?:visa\s+)?)?"
    r"sponsorship(?:\s+to\s+work|\s+for\s+employment|\s+to\s+be\s+employed|\s+for" + _SP_VISA + r"(?:\s+status)?)?" + _SP_COUNTRY + r"(?:\s+\([^)]*\))?",
    r"(?:are\s+you|will\s+you\s+be)\s+(?:currently\s+|now\s+)?(?:requiring|in\s+need\s+of)\s+(?:visa\s+)?sponsorship(?:\s+to\s+work)?" + _SP_COUNTRY
    + r"(?:\s+\([^)]*\))?",
))
_SP_HOME_RX = re.compile(r"(?:(?:your|the)\s+)?(?:current\s+|home\s+)?(?:location|country|region|country\s+of\s+(?:current\s+|legal\s+)?residence|"
                         r"country\s+(?:where|in\s+which)\s+you\s+(?:currently\s+)?(?:live|reside|are\s+(?:based|located))|"
                         r"country\s+you\s+(?:currently\s+)?(?:live|reside)\s+in|where\s+you\s+(?:currently\s+)?(?:live|reside|are\s+(?:based|located)))")
_SP_REFUSE_RX = re.compile(r"\b(not|never|ever|other\s+than|outside|except|anyone|household|previously|another|spouse|partner|family)\b|n't", re.I)
_US_HINT_RX = re.compile(r"\bh-?1b\b|\bgreen\s+card\b", re.I)


def _fact_visa_sponsorship(label, nl, yes_no, facts, form=None, profile=None):
    """Yes/No 'do you require sponsorship (in <country>)?', only when facts.work_authorization.complete is true (the countries
    list is then exhaustive). None = no fact applies (the field stays unknown, as without ``complete``)."""
    wa = facts.get("work_authorization")
    if not yes_no or not isinstance(wa, dict) or wa.get("complete") is not True or not isinstance(wa.get("countries"), list):
        return None
    if _SP_REFUSE_RX.search(nl):
        return None
    m = next((mm for mm in (rx.fullmatch(nl) for rx in _SP_TEMPLATE_RXS) if mm), None)
    if not m:
        return None
    found = set()
    listed = {str(c).upper() for c in wa["countries"]}
    if m.group("c") and _SP_HOME_RX.fullmatch(m.group("c").strip()):
        home = _home_iso(profile)  # "sponsorship to work in your country of residence": the candidate's own country
        if not home:
            return None
        found = {home}
    elif m.group("c"):
        iso = _single_country(m.group("c"), label)
        if not iso:
            return None
        found = {iso}
    if not found and _US_HINT_RX.search(nl):
        found = {"US"}
    if not found:
        # No country in the question ("now or in the future require sponsorship"): the role's country decides. No sponsorship is
        # needed only where the candidate is authorised; anywhere else, or when the role's country is unknown, it is needed.
        jc = _job_country_iso(form)
        if not jc:
            return None  # no real job country (missing, "Remote", "Worldwide", a region): the field goes to the user
        return ("value", "No" if jc in listed else "Yes")
    if len(found) != 1:
        return None
    return ("value", "No" if next(iter(found)) in listed else "Yes")


def _fact_current_role(nl, yes_no, facts):
    cr = facts.get("current_role")
    if not isinstance(cr, dict):
        return None
    sub = "title" if re.search(r"\b(title|position|role)\b", nl) else "employer"
    v = cr.get(sub)
    if yes_no or not isinstance(v, str) or not v.strip():
        return ("unknown", "current_role", "no usable facts.current_role.%s" % sub)
    return ("value", v.strip())


_NYSC_WORDS = {"completed": "Completed", "exempted": "Exempted", "not_completed": "Not completed"}
_NYSC_OPTION_RXS = {
    "completed": re.compile(r"complet|discharg|served", re.I),
    "exempted": re.compile(r"exempt", re.I),
    "not_completed": re.compile(r"not\s+(yet\s+)?(complet|served)|incomplete|yet\s+to|not\s+done", re.I),
}


def _fact_local_eligibility(label, nl, kind, options, yes_no, facts):
    le = facts.get("local_eligibility")
    if not isinstance(le, dict):
        return None
    nysc = bool(re.search(r"\bnysc\b|national\s+youth\s+service", nl))
    nimc = bool(re.search(r"\bnimc\b|national\s+identi", nl))
    miss = ("unknown", "local_eligibility", "no usable facts.local_eligibility for this question")
    if nysc == nimc or kind == "file":
        return miss
    if nimc:
        if (yes_no and isinstance(le.get("nimc_slip"), bool) and re.search(r"\b(slip|nin|national\s+identification\s+number|regist\w*|enrol\w*)\b", nl)
                and not re.search(r"\b(card|cards|expired|expiry|not|no|lost|pending|yet)\b", nl)):
            return ("value", "Yes" if le["nimc_slip"] else "No")
        return miss
    status = le.get("nysc_status")
    if status not in _NYSC_WORDS:
        return miss
    if yes_no:  # never answer No automatically
        if re.search(r"\b(not|yet|ongoing|serving|incomplete|currently|still|pending|never|haven|hasn|n't)\b", nl):
            return miss
        if re.search(r"exempt", nl):
            return ("value", "Yes") if status == "exempted" else miss
        if re.search(r"complet|discharg|certificate|served|done", nl):
            return ("value", "Yes") if status == "completed" else miss
        return miss
    if not re.fullmatch(r"(nysc|national\s+youth\s+service(\s+corps)?(\s*\(nysc\))?)(\s+completion)?\s+status(\s*\([^)]*\))?", nl):
        return miss  # only a status question; "NYSC certificate number", "Year of NYSC completion" are other facts
    if not options:
        return ("value", _NYSC_WORDS[status])
    picked = _pick_option(_NYSC_WORDS[status], options)
    if picked is None:
        hits = [o for o in options if _NYSC_OPTION_RXS[status].search(str(o))]
        if status == "completed":
            hits = [o for o in hits if not _NYSC_OPTION_RXS["not_completed"].search(str(o))]
        picked = hits[0] if len(hits) == 1 else None
    return ("value", picked) if picked is not None else miss


_TZ_ASK_RXS = tuple(re.compile(t) for t in (
    r"(what|which) time ?zone (are you|do you) (currently |primarily |mainly |usually )?(in|based in|located in|work(ing)? from|work(ing)? in|operate (in|from))( \([^)]*\))?",
    r"(your |current |primary )?time ?zone( you (work|are) (in|from))?",
))
_UTC_OFFSET_RX = re.compile(r"(?:utc|gmt)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?(?!\d)", re.I)


def profile_timezone(profile):
    """(text, iana_name, utc_offset) from profile.timezone; text is "<name> (<label>)", e.g. "Africa/Lagos (UTC+1)"."""
    tz = (profile or {}).get("timezone")
    if not isinstance(tz, dict):
        return None, None, None
    name, label = _s_str(tz.get("name")), _s_str(tz.get("label"))
    off = tz_offset(tz.get("utc_offset_hours")) if tz.get("utc_offset_hours") is not None else None
    if off is None and label:
        off = tz_offset(label)
    text = "%s (%s)" % (name, label) if name and label else (name or label or None)
    return text, name or None, off


def _pick_timezone_option(tz_name, utc_offset, options):
    """The single option naming the IANA zone (case-insensitive) or, failing that, the same UTC offset written as UTC+1, UTC+01:00,
    GMT+1, GMT+01:00 (negative and half-hour offsets included). Zero or several candidates -> None."""
    opts = [o for o in as_list(options)]
    if tz_name:
        low = str(tz_name).strip().lower()
        hits = [o for o in opts if low and low in str(o).lower()]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None
    off = finite_number(utc_offset)
    if off is None:
        return None
    hits = []
    for o in opts:
        found = {(-1 if sg == "-" else 1) * (int(h) + int(mi or 0) / 60.0) for sg, h, mi in _UTC_OFFSET_RX.findall(str(o))}
        if found and all(abs(f - off) < 1e-9 for f in found):
            hits.append(o)
    return hits[0] if len(hits) == 1 else None


# "Do you currently have authorization to work in the country where you are located without employer sponsorship?"
_OWN_COUNTRY_AUTH_RX = re.compile(
    r"(do|are) you (currently )?(have )?(legally )?(the )?(legal )?(authori[sz]ation|authori[sz]ed|right|permission|eligible|permitted) to work in "
    r"(your (current |home )?country( of residence)?|the country (where|in which) you (currently )?(are |live|reside)(currently )?(located|based|living|residing)?( in)?)"
    r"( without (the need for |needing |requiring )?(any )?(employer |visa )?(visa )?sponsorship)?")


def _fact_answer(cat, label, nl, kind, options, facts, form, profile=None):
    """Answer an unknown_patterns category from the profile's facts. None = no fact applies (the field stays unknown)."""
    if kind == "declaration" or kind == "file":
        return None
    yes_no = _is_yes_no(nl, options)
    if cat == "timezone_commitment":
        text = profile_timezone(profile)[0]
        # only "which time zone are you in / work from"; any overlap, hours or commitment wording stays unknown
        return ("value", text) if text and not yes_no and any(rx.fullmatch(nl) for rx in _TZ_ASK_RXS) else None
    if cat == "years_experience_technology" and not yes_no:
        return _fact_skill_years(nl, facts or {})
    if not facts:
        return None
    if cat == "date_of_birth_age":
        return ("value", "Yes") if yes_no and facts.get("over_18") is True and _OVER18_RX.fullmatch(nl) else None
    if cat == "expected_salary":
        return None if yes_no else _fact_expected_salary(label, options, facts, form, kind)
    if cat == "availability_notice":
        return None if yes_no else _fact_availability(nl, facts)
    if cat == "years_experience_technology":
        if yes_no:
            return _fact_skill_threshold(nl, facts) or _fact_skill_capability(label, nl, facts)
        return _fact_skill_years(nl, facts)
    if cat in ("work_authorization", "visa_sponsorship") and yes_no and _OWN_COUNTRY_AUTH_RX.fullmatch(nl):
        wa = facts.get("work_authorization") if isinstance(facts.get("work_authorization"), dict) else {}
        home = _home_iso(profile)
        if home and home in [str(c).strip().upper() for c in as_list(wa.get("countries"))]:
            return ("value", "Yes")
    if cat == "work_authorization":
        return _fact_citizen_or_authorized(label, nl, yes_no, facts) or _fact_work_authorization(label, nl, yes_no, facts, profile)
    if cat == "visa_sponsorship":
        return _fact_visa_sponsorship(label, nl, yes_no, facts, form, profile)
    if cat == "nationality_citizenship":
        cz = _fact_citizen_or_authorized(label, nl, yes_no, facts)
        if cz:
            return cz if cz[0] == "value" else None
        n = facts.get("nationality")
        whole = re.fullmatch(r"(what\s+is\s+)?(your\s+)?(nationality|citizenship|country\s+of\s+(citizenship|nationality)|citizenship\s+country)", nl)
        return ("value", n.strip()) if isinstance(n, str) and n.strip() and not yes_no and whole else None
    if cat == "current_role":
        return _fact_current_role(nl, yes_no, facts)
    if cat == "local_eligibility":
        return _fact_local_eligibility(label, nl, kind, options, yes_no, facts)
    return None


_YM_RX = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
CV_ROLE_KINDS = ("employment", "contract")


def _today_ym():
    """Current month as (year, month). JOBSEARCH_TODAY=YYYY-MM pins it (tests)."""
    m = _YM_RX.match(os.environ.get("JOBSEARCH_TODAY", ""))
    if m:
        return int(m.group(1)), int(m.group(2))
    t = datetime.date.today()
    return t.year, t.month


def _month_index(v, today):
    if isinstance(v, str) and v.strip().lower() == "present":
        return today[0] * 12 + today[1] - 1
    m = _YM_RX.match(str(v or "").strip())
    return int(m.group(1)) * 12 + int(m.group(2)) - 1 if m else None


_DOMAIN_TITLE_RXS = (
    ("frontend", re.compile(r"front[\s-]?end")), ("fullstack", re.compile(r"full[\s-]?stack")), ("backend", re.compile(r"back[\s-]?end")),
    ("devops", re.compile(r"dev[\s-]?ops")), ("mobile", re.compile(r"\bmobile\b")),
)


def cv_facts(profile, today=None):
    """Facts derived from the CV-extracted `experience` entries (dated employment/contract roles only; undated work and
    projects never add years). current_role: the single employment entry whose end is "present". skill_years: whole years
    (rounded down) of the merged month spans of the roles that name the technology; overlapping roles are not double counted."""
    today = today or _today_ym()
    spans, domain_spans, current = {}, {}, []
    for e in profile.get("experience") or []:
        if not isinstance(e, dict) or e.get("kind") not in CV_ROLE_KINDS:
            continue
        a, b = _month_index(e.get("start"), today), _month_index(e.get("end"), today)
        if a is None or b is None or b < a:
            continue
        if e.get("kind") == "employment" and str(e.get("end")).strip().lower() == "present":
            current.append(e)
        for t in e.get("technologies") or []:
            if isinstance(t, str) and t.strip():
                spans.setdefault(_norm_tech(t.strip().lower()), []).append((a, b))
        # "Frontend Developer, later Full Stack Developer": only the first title is dated by the entry's whole span
        title = re.split(r"[,;(]?\s*\b(?:later|then|promoted\s+to|now)\b", _s_str(e.get("title")).lower())[0]
        for dom, rx in _DOMAIN_TITLE_RXS:
            if rx.search(title):
                domain_spans.setdefault(dom, []).append((a, b))
    for dom, ivs in domain_spans.items():
        spans.setdefault(dom, ivs)  # a technology of the same key named in the CV is never overridden
    out = {}
    if len(current) == 1:
        e = current[0]
        cr = {"employer": _s_str(e.get("name")), "title": _s_str(e.get("title"))}
        cr = {k: v for k, v in cr.items() if v}
        if cr:
            out["current_role"] = cr
    years = {}
    for tech, ivs in spans.items():
        months, end = 0, None
        for a, b in sorted(ivs):
            if end is None or a > end:
                months += b - a
                end = b
            elif b > end:
                months += b - end
                end = b
        if months >= 12:
            years[tech] = months // 12
    cap = finite_number(profile.get("years_experience"))
    if cap is not None:
        years = {k: min(v, cap) for k, v in years.items()}
    if years:
        out["skill_years"] = years
    return out


def _s_str(v):
    return v.strip() if isinstance(v, str) else ""


def merged_facts(profile):
    """CV-derived facts, overridden by what the user stated in profile.facts (a user's current_role replaces the derived one;
    skill_years merge per technology, the user's figure winning)."""
    stated = profile.get("facts") if isinstance(profile.get("facts"), dict) else {}
    derived = cv_facts(profile)
    out = dict(derived)
    for k, v in stated.items():
        if k == "skill_years" and isinstance(v, dict) and isinstance(derived.get("skill_years"), dict):
            out[k] = dict(derived["skill_years"], **{_norm_tech(str(t).strip().lower()): y for t, y in v.items()})
        else:
            out[k] = v
    # facts.skills: [{name, years?}]. A stated years figure beats the CV-derived one; a name without years keeps the derived figure.
    sk = stated.get("skills")
    if isinstance(sk, list):
        merged = dict(out.get("skill_years") or {})
        for e in sk:
            if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"].strip():
                y = e.get("years")
                if isinstance(y, NUM_TYPES) and not isinstance(y, bool) and y >= 0:
                    merged[_norm_tech(e["name"])] = y
        if merged:
            out["skill_years"] = merged
    ty = finite_number(profile.get("years_experience"))
    if ty is not None:
        out["_total_years"] = ty
    return out


NARRATIVE_GROUNDING = {"sources": ["cv_text", "profile.experience", "listing_text"], "max_words": 150}
UNRESOLVABLE_CATEGORIES = ("third_party", "external_task", "eeo", "unlabelled", "options_unverified")


# ---------------------------------------------------------------- self-identification and referees: answered only from what the user stated
# A required self-identification question with no way to decline used to end the application. It is the user's choice, so it
# is parked under `eeo:<topic>` and answered from facts.self_identification.<topic>. Whenever the form offers a decline
# option that option is used and the stated value is never disclosed. The stated value is a statement about the person, so
# it only ever answers a label that IS the bare question ("Gender", "What is your gender identity?", "Veteran status"),
# matched whole. A label that merely contains the word ("Describe your experience building tools for users with
# disabilities", "Do you require accommodations due to a disability?", "Are you the spouse of a military service member?")
# or a yes/no question is a different question: it is never answered from it and stays as it was (not parked).
_EEO_ASK = (r"(?:please\s+(?:indicate|select|specify|state|choose|provide)\s+|what\s+(?:is|are)\s+|which\s+|"
            r"how\s+do\s+you\s+(?:identify|describe)\s+)?(?:your\s+|my\s+)?")
EEO_TOPICS = (
    ("gender", r"(?:gender|sex)(?:\s+identity)?|gender\s+do\s+you\s+identify\s+(?:as|with)"),
    ("pronouns", r"(?:preferred\s+|personal\s+|gender\s+)?pronouns?"),
    ("ethnicity", r"(?:race|ethnicity|ethnic\s+(?:origin|background|group))(?:\s*(?:/|or|and|&)\s*(?:race|ethnicity|ethnic\s+origin))?"),
    ("disability", r"disability(?:\s+status)?"),
    ("veteran", r"(?:protected\s+)?veteran(?:\s+status)?"),
    ("orientation", r"sexual\s+orientation"))
_EEO_TOPIC_RXS = tuple((name, re.compile(_EEO_ASK + "(?:%s)" % rx)) for name, rx in EEO_TOPICS)


def eeo_topic(nlabel):
    """The self-identification topic a label asks for when the whole label is that bare question, else None."""
    return next((name for name, rx in _EEO_TOPIC_RXS if rx.fullmatch(nlabel or "")), None)


def self_identification(facts, topic):
    """The user's stated answers for a topic, in order of preference (a string or a list of acceptable spellings)."""
    si = facts.get("self_identification") if isinstance(facts, dict) else None
    v = si.get(topic) if isinstance(si, dict) else None
    return [x.strip() for x in ([v] if isinstance(v, str) else v if isinstance(v, list) else []) if isinstance(x, str) and x.strip()]


# "Referee Name 1", "Reference 2 email", "First referee's phone number", "Email of referee 1": one detail of one referee.
# Anything looser ("Please list two references", an upload, "Referral code", "Reference number") is not parsed and stays a
# third-party field nobody answers ahead of time.
REFEREE_DETAILS = (
    ("email", r"e-?mail(?:\s+address)?"),
    ("phone", r"mobile\s+number|mobile\s+phone(?:\s+number)?|cell(?:\s+phone)?(?:\s+number)?|phone(?:\s+number)?|telephone(?:\s+number)?|contact\s+number|mobile"),
    ("name", r"(?:full\s+)?name"),
    ("address", r"(?:postal\s+|mailing\s+|contact\s+|home\s+|work\s+)?address"),
    ("relationship", r"relationship(?:\s+(?:to|with)\s+(?:you|the\s+(?:candidate|applicant)))?"),
    ("company", r"company(?:\s+name)?|organi[sz]ation|employer"),
    ("title", r"job\s+title|position"))  # a bare "title" may be an honorific (Mr/Ms/Dr)
_REF_DET = "(?:%s)" % "|".join("(?P<%s>%s)" % (name, rx) for name, rx in REFEREE_DETAILS)
_REF_WORD = r"(?:(?:professional|work|employment|character|personal|academic|business)\s+)?(?:referee|reference)(?:'s|’s)?"
_REF_ORD = r"(?P<ord>first|1st|second|2nd|third|3rd)"
_REF_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3}
_REF_IDX = r"(?:#\s*|no\.?\s*)?(?P<i%d>[1-9])"
_REFEREE_RXS = (
    re.compile(r"(?:%s\s+)?%s(?:\s+%s)?[\s:,–-]*%s(?:\s+%s)?" % (_REF_ORD, _REF_WORD, _REF_IDX % 1, _REF_DET, _REF_IDX % 2)),
    re.compile(r"%s\s+(?:of|for)\s+(?:the\s+|your\s+)?(?:%s\s+)?%s(?:\s+%s)?" % (_REF_DET, _REF_ORD, _REF_WORD, _REF_IDX % 1)))


def referee_field(nlabel):
    """(1-based referee number, detail) when the whole label asks for one detail of one referee, else None."""
    for rx in _REFEREE_RXS:
        m = rx.fullmatch(nlabel or "")
        if not m:
            continue
        g = m.groupdict()
        idx = [int(g[k]) for k in ("i1", "i2") if g.get(k)] + ([_REF_ORDINALS[g["ord"]]] if g.get("ord") else [])
        if len(idx) > 1:
            return None  # "Second referee 1 name": which one is meant is unclear
        detail = next(name for name, _rx in REFEREE_DETAILS if g.get(name))
        return (idx[0] if idx else 1), detail
    return None


def referees(facts):
    r = facts.get("referees") if isinstance(facts, dict) else None
    return [x for x in r if isinstance(x, dict)] if isinstance(r, list) else []


# ---------------------------------------------------------------- answers derived from the profile (no per-user copy needed)
_DEGREE_PREFIX_RX = re.compile(r"^(?:b\.?\s?sc\.?|b\.?\s?a\.?|b\.?\s?b\.?\s?a\.?|b\.?\s?eng\.?|b\.?\s?tech\.?|m\.?\s?sc\.?|m\.?\s?a\.?|m\.?\s?b\.?\s?a\.?|"
                               r"m\.?\s?eng\.?|m\.?\s?tech\.?|h\.?n\.?d\.?|n\.?d\.?|ph\.?\s?d\.?)(?:\s+(?:in|of))?\s+", re.I)
_BACHELOR_PREFIX_RX = re.compile(r"^(?:b\.?\s?sc|b\.?\s?a|b\.?\s?b\.?\s?a|b\.?\s?eng|b\.?\s?tech|bachelor)\b", re.I)

_P_FIRST = [r"(legal |given )?first name( \(legal\))?", r"given name", r"forename"]
_P_LAST = [r"(legal )?(last|family) name( \(legal\))?", r"surname"]
_P_PREFERRED = [r"preferred (first )?name"]
_P_FULL = [r"(full |legal |full legal |complete )?name", r"(candidate|applicant) name", r"(first and last|first & last) name", r"name \(first and last\)",
           r"(first|given) name ?(&|and|\+|/) ?(last name|surname|family name)", r"name ?(&|and) ?surname"]
_P_EMAIL = [r"(personal |contact |primary )?e-?mail( address)?", r"(confirm|re-?enter|repeat|verify) (your )?e-?mail( address)?"]
_P_PHONE_CC = [r"(phone |mobile |telephone )?(number )?country (calling )?code", r"(phone )?dial(l)?ing code", r"phone prefix"]
_P_PHONE_NATIONAL = [r"(mobile |cell |contact )?(phone|mobile|telephone|cell ?phone|cell)( number| no\.?)?( \((mobile|cell)\))?\W*"
                     r"(without|excluding|no|do not include|don'?t include|omit|exclude)( the)? (country|international|dial(l)?ing) ?(code|prefix)\)?( please)?"]
_P_PHONE = [r"((mobile|cell|contact|primary|personal) )?(phone|mobile|telephone|cell ?phone|cell)( number| no\.?)?( \((mobile|cell|with country code|including country code)\))?",
            r"contact (phone )?number", r"whatsapp( number)?", r"mobile phone( number)?", r"phone number (with|including) (the )?country code"]
_P_CITY = [r"(current |home )?city", r"city of residence", r"city \(current\)",
           r"(which|what) city (do you (currently )?(live|reside) in|are you (currently )?(based|located) in)"]
_P_STATE = [r"(current )?(state|province)( ?/ ?(province|region|state))?"]
_P_COUNTRY = [r"(current )?country( of residence)?", r"country \(current\)", r"residence country",
              r"(which|what) country (do you (currently )?(live|reside) in|are you (currently )?(based|located) in)",
              r"in which country do you (currently )?(live|reside)", r"country (where )?you (currently )?(live|reside)( in)?",
              r"country of (current |legal )?residence",
              r"(which |what |in which )?country (do you|are you|will you|would you) (currently )?(be )?(live|living|reside|residing|based|located|work|working) (in|from)",
              r"home country",
              r"(considering[^,]*, ?|since[^,]*, ?)?(from |in )?(which|what) country (will|would|do|are|can) you (currently )?(be )?"
              r"(work|working|live|living|reside|residing|based|located|working from|work from)( (in|from))?"]
_P_LOCATION = [r"(current |home )?location", r"location \(city(,| and) country\)", r"location \(city ?/ ?country\)", r"location \(city\)",
               r"city(,| and) country", r"(current )?city(,| and|/)? ?country", r"current city and country",
               r"where are you (currently )?(based|located)", r"where do you (currently )?(live|reside)",
               r"where (are you|do you) (currently )?(based|located|live|living|reside|residing)( currently)?( \([^)]*\))?"]
_P_ADDRESS = [r"(current |home |residential |street |mailing )?address( line 1)?", r"street address"]
_P_POSTAL = [r"(postal|zip|post) ?code", r"zip ?/ ?postal code", r"postal ?/ ?zip code", r"zip"]
_P_TIMEZONE = [r"(current |primary |preferred |home )?time ?zone( \([^)]*\))?", r"(what|which) time ?zone are you (currently )?(in|based in|located in)",
               r"(what|which) time ?zone are you (currently |primarily |mainly )?(in|based in|located in|working from|working in)"]
_P_LINKEDIN = [r"(link to (your )?)?linked ?in( profile)?( url| link| address)?", r"linked ?in profile url"]
_P_GITHUB = [r"(link to (your )?)?git ?hub( profile| account)?( url| link| address)?"]
_P_GITHUB_USER = [r"(your )?git ?hub (username|user ?name|handle)", r"git ?hub (username|handle)( \([^)]*\))?"]
_P_GITHUB_OR_PORTFOLIO = [r"(link to (your )?)?git ?hub ?(/|or|&|and/or) ?(a |your |personal )?(portfolio|website|personal site|personal website)( url| link| address)?",
                          r"(link to (your )?)?(portfolio|personal website|website) ?(/|or|&|and/or) ?git ?hub( profile)?( url| link| address)?"]
_P_PORTFOLIO = [r"(personal )?(website|web site|homepage|portfolio)( url| link| address)?", r"personal (site|url)",
                r"(link to (your )?)?portfolio( website)?( url| link)?", r"portfolio ?(/|or|&) ?(personal )?website( url| link)?",
                r"(personal )?website ?(/|or|&) ?portfolio( url| link)?"]
_P_YEARS = [r"(total )?(number of )?years of (total |overall )?(professional )?(software (engineering |development )?)?(work(ing)? )?experience",
            r"how many years of (total |overall )?(professional )?(software (engineering |development )?)?(work(ing)? )?experience do you have( in total| overall)?",
            r"(total )?(professional )?experience \((in )?years\)", r"total (professional )?experience in years",
            r"how many years( of)? (total |overall |relevant |professional |work |working )*(software (engineering |development )?)?experience do you have( in total| overall)?",
            r"(total |overall |relevant |professional )?years of (total |overall |relevant |professional |work |working )*(software (engineering |development )?)?experience",
            r"experience \((in )?years\)",
            r"(how many )?years of (active|hands-on|commercial|industry|practical) (professional )?(software )?experience( do you have)?( in total| overall)?"]
_P_RELOCATE = [r"(are you |would you be )?(willing|open) to relocat(e|ion)", r"willingness to relocate"]
_P_REMOTE = [r"(are you )?(open|comfortable|willing|happy|able) (to work(ing)?|working|with working) (fully |100% )?remote(ly)?",
             r"(are you )?(open|comfortable) (to|with) remote work",
             r"(are you )?(open|willing|comfortable|happy) (to|with) (work(ing)? )?(a |in a |on a )?(fully |100% )?remote( role| work| working| position| setup| arrangement| basis)?"]
_P_HYBRID = [r"(are you )?(open|comfortable|willing|happy|able) (to work(ing)?|working|with working) (in a |on a )?hybrid( (model|setup|basis|arrangement|schedule))?",
             r"(are you )?(open|comfortable) (to|with) (a )?hybrid (work|working|model|setup|arrangement)",
             r"(are you )?(open|willing|comfortable|happy) (to|with) (work(ing)? )?(a |in a |on a )?hybrid( role| work| working| arrangement| schedule| setup| model| basis)?"]
_P_EDUCATION = [r"(highest|current) (level of )?(education|degree|qualification)( level| attained| obtained| completed)?", r"education( level)?",
                r"level of education", r"what is (your )?highest (level of education|degree|qualification)( attained| obtained| completed)?"]
_P_SCHOOL = [r"(school|university|college|institution|educational institution|school ?/ ?university|university ?/ ?college|college ?/ ?university|school or university)( name)?",
             r"name of (your )?(school|university|college|institution)"]
_P_DEGREE = [r"degree( name| title)?"]
_P_FIELD = [r"field of study", r"major", r"discipline", r"area of study", r"major ?/ ?field of study", r"field of study ?/ ?major"]
_P_HEAR = [r"how did you (hear|find out|learn) about (us|this (job|role|position|opportunity|vacancy|opening)|the (job|role|position|opportunity))",
           r"where did you (hear|find out|learn) about (us|this (job|role|position|opportunity|vacancy|opening))",
           r"(how|where) did you (first )?(hear|find out|learn) (about|of) [^?]{2,80}", r"how did you (first )?(discover|find|come across) [^?]{2,60}", r"(referral|application|candidate) source", r"source"]
_P_RESUME = [r"((upload|attach) )?(your )?(resume|résumé|cv|curriculum vitae)( ?(/|or) ?(resume|résumé|cv))?( (file|upload|document))?( \([^)]*\))?"]


_P_HEADLINE = [r"(professional |linkedin |profile )?headline", r"(professional )?tagline"]
_P_EMPLOYED = [r"are you (currently |presently )?(employed|working)( full[- ]time| (at|in) (the|this) moment| right now)?",
               r"are you (currently |presently )?(employed|working) (at|with) (a|any) (company|employer|organi[sz]ation)"]
_P_TRAVEL = [r"(if (hired|selected|offered( the (job|role|position))?|successful)[, ]+)?(are you|would you be|will you be) "
             r"(willing|able|open|prepared|happy|available)( and able)? to travel( (for work|for business|as (needed|required|necessary)|occasionally|when (needed|required|necessary)))?"]
_STD_HOURS_RANGE = r"\d{1,2}(?::\d\d)? ?(?:am|pm|a\.m\.|p\.m\.)? ?(?:to|-|\u2013|until) ?\d{1,2}(?::\d\d)? ?(?:am|pm|a\.m\.|p\.m\.)?"
_P_STD_HOURS = [r"^(?!.*\b(pst|pdt|est|edt|cst|cdt|mst|mdt|cet|cest|gmt|utc|bst|pacific|eastern|central|mountain|time ?zone|on-?call|overtime|rotation|night|holidays?|"
                r"on-?site|office|remote|hybrid)\b)"
                r"(are you|would you be|do you) (comfortable|okay|ok|fine|happy|able|willing|available|open)( with| to|ing)?( working| work)? (a |an |the )?"
                r"(standard |regular |normal |typical )?(monday|mon)\.?\s*(to|-|\u2013|through|thru|until)\s*(friday|fri)\.?"
                r"( schedule| work ?week| workweek| week)?"
                r"(,? ?\(?with (weekends|saturday and sunday|saturdays? and sundays?) off\)?)?"
                r"(,? ?(from |between )?" + _STD_HOURS_RANGE + r")?$"]


def _nonempty(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def _ws_rx(text):
    """Regex-escaped lower-case text where any whitespace run matches any whitespace run."""
    return r"\s+".join(re.escape(w) for w in str(text).lower().split())


def _name_alternation(profile):
    loc = (profile or {}).get("location")
    loc = loc if isinstance(loc, dict) else {}
    country, city = _nonempty(loc.get("country")), _nonempty(loc.get("city"))
    return country, city


def derived_known_answers(profile):
    """known_answers-shaped entries derived from the profile itself (identity, links, location, timezone, years, work preferences,
    first education entry). Patterns fullmatch the normalised label (see norm_label). Entries with an empty/missing value are skipped.
    The user's own ``known_answers`` are merged over these (see merge_known_answers)."""
    profile = profile if isinstance(profile, dict) else {}
    out = []

    def add(key, patterns, value, source, boolean=False, kinds=None):
        value = _nonempty(value) if isinstance(value, str) else value
        if value is None or value == "":
            return
        e = {"key": key, "patterns": list(patterns), "value": value, "source": source, "derived": True}
        if boolean:
            e["boolean"] = True
        if kinds:
            e["kinds"] = list(kinds)
        out.append(e)

    ident = profile.get("identity") if isinstance(profile.get("identity"), dict) else {}
    add("first_name", _P_FIRST, ident.get("first_name"), "identity")
    add("last_name", _P_LAST, ident.get("last_name"), "identity")
    add("preferred_name", _P_PREFERRED, ident.get("first_name"), "identity")
    add("full_name", _P_FULL, ident.get("full_name"), "identity")
    add("email", _P_EMAIL, ident.get("email"), "identity.email")
    add("phone_country_code", _P_PHONE_CC, ident.get("phone_country_code"), "identity.phone")
    add("phone_national", _P_PHONE_NATIONAL, ident.get("phone_national"), "identity.phone (national format)")
    add("phone", _P_PHONE, ident.get("phone"), "identity.phone")

    loc = profile.get("location") if isinstance(profile.get("location"), dict) else {}
    country, city = _name_alternation(profile)
    add("city", _P_CITY, loc.get("city"), "location.city")
    add("state", _P_STATE, loc.get("state"), "location.state")
    add("country", _P_COUNTRY, loc.get("country"), "location.country")
    display = _nonempty(loc.get("display")) or ", ".join(x for x in (city, country) if x)
    add("location", _P_LOCATION, display, "location.display")
    add("address", _P_ADDRESS, loc.get("address"), "location.address")
    add("postal_code", _P_POSTAL, loc.get("postal_code"), "location.postal_code")
    if country:
        names = "|".join(_ws_rx(n) for n in (country, city) if n)
        add("resides_in_home_country",
            [r"(do you|are you) (currently )?(reside|live|living|based|located|resident) (in|within) (%s)(, %s)?" % (names, _ws_rx(country)),
             r"(are you )?(currently )?(a )?resident (of|in) %s" % _ws_rx(country)],
            "Yes", "location", boolean=True)

    text, _tzname, _off = profile_timezone(profile)
    add("timezone", _P_TIMEZONE, text, "timezone")

    links = profile.get("links") if isinstance(profile.get("links"), dict) else {}
    add("linkedin", _P_LINKEDIN, links.get("linkedin"), "links.linkedin")
    gh = _nonempty(links.get("github"))
    add("github", _P_GITHUB, gh, "links.github")
    if gh:
        segs = [x for x in re.split(r"[/?#]", re.sub(r"^[a-z]+://", "", gh, flags=re.I)) if x]
        add("github_username", _P_GITHUB_USER, segs[1] if len(segs) > 1 else None, "links.github (account name)")
    add("portfolio", _P_PORTFOLIO, links.get("portfolio"), "links.portfolio")
    add("github_or_portfolio", _P_GITHUB_OR_PORTFOLIO, _nonempty(links.get("portfolio")) or gh, "links.portfolio (else links.github)")

    yrs = profile.get("years_experience")
    if finite_number(yrs) is not None:
        add("years_experience_total", _P_YEARS, _num_text(yrs), "profile: years of professional experience (generic total-years questions only)")

    wp = profile.get("work_preferences") if isinstance(profile.get("work_preferences"), dict) else {}
    for key, pk, pats, src in (("willing_to_relocate", "relocation", _P_RELOCATE, "work_preferences.relocation"),
                               ("open_to_remote", "fully_remote", _P_REMOTE, "work_preferences.fully_remote"),
                               ("open_to_hybrid", "hybrid", _P_HYBRID, "work_preferences.hybrid")):
        if isinstance(wp.get(pk), bool):
            add(key, pats, "Yes" if wp[pk] else "No", src, boolean=True)

    edu_list = profile.get("education")
    edu = edu_list[0] if isinstance(edu_list, list) and edu_list and isinstance(edu_list[0], dict) else {}
    qual, inst = _nonempty(edu.get("qualification")), _nonempty(edu.get("institution"))
    if qual:
        add("highest_education", _P_EDUCATION, "%s, %s" % (qual, inst) if inst else qual, "education")
        add("degree", _P_DEGREE, qual, "education")
        field = _DEGREE_PREFIX_RX.sub("", qual, count=1).strip()
        if field and field != qual:
            add("field_of_study", _P_FIELD, field, "education")
    add("school", _P_SCHOOL, inst, "education")
    year = edu.get("year")
    if isinstance(year, int) and not isinstance(year, bool):
        who = ["highest (level of )?(education|degree|qualification)"]
        if inst:
            who.insert(0, _ws_rx(inst))
        if qual and _BACHELOR_PREFIX_RX.match(qual):
            who.insert(0, r"bachelor'?s?( degree)?|bsc")
        w = "(%s)" % "|".join(who)
        add("graduation_year_bachelor",
            [w + r" (graduation|completion) year", w + r" year of (graduation|completion)",
             r"(graduation|completion) year \(%s\)" % w, r"year of (graduation|completion) \(%s\)" % w],
            str(year), "education (only labels that name the institution, the bachelor/BSc or the highest degree)")

    stated_facts = profile.get("facts") if isinstance(profile.get("facts"), dict) else {}
    cr = merged_facts(profile).get("current_role")
    cr = cr if isinstance(cr, dict) else {}
    if _nonempty(cr.get("title")):
        add("headline", _P_HEADLINE, cr["title"], "current role title (facts.current_role / dated CV role ending present)", kinds=["text", "textarea"])
    if _nonempty(cr.get("employer")) or _nonempty(cr.get("title")):
        add("currently_employed", _P_EMPLOYED, "Yes", "a dated CV role ends 'present' (or facts.current_role)", boolean=True)
    for key, fk, pats in (("willing_to_travel", "willing_to_travel", _P_TRAVEL), ("standard_hours_ok", "standard_hours_ok", _P_STD_HOURS)):
        if isinstance(stated_facts.get(fk), bool):
            add(key, pats, "Yes" if stated_facts[fk] else "No", "facts.%s" % fk, boolean=True)
    add("how_did_you_hear", _P_HEAR, "<SOURCE>", "placeholder: replace with the name of the job source")
    add("resume_cv", _P_RESUME, "<CV>", "placeholder: replace with the selected CV file", kinds=["file"])
    return out


def merge_known_answers(user, derived):
    """User entries first. A derived entry with the same key as a user entry is dropped when the values differ (the user wins), and
    contributes its patterns to the user entry when the values agree. Derived entries with new keys follow."""
    user = [e for e in (user or []) if isinstance(e, dict)]
    by_key = {}
    for e in user:
        if e.get("key") is not None:
            by_key.setdefault(e["key"], e)
    merged = []
    for e in user:
        d = next((x for x in derived if e.get("key") is not None and x.get("key") == e.get("key")), None)
        if d is not None and str(d.get("value")) == str(e.get("value")):
            extra = [p for p in d.get("patterns", []) if p not in (e.get("patterns") or [])]
            e = dict(e, patterns=list(e.get("patterns") or []) + extra)  # stays user-authored: fuzzy allowed
        merged.append(e)
    return merged + [d for d in derived if d.get("key") not in by_key]


def builtin_unknown_patterns(profile):
    """unknown_patterns-shaped categories built into the engine: applied_role, residence_outside_home and extra narrative prompts."""
    out = [{"category": "applied_role", "legal": False, "patterns": [
        r"^(which |what )?(role|position|job|vacancy|opening)( are you)? (applying|interested) (for|to|in)$",
        r"^(position|role|job|vacancy) (you are |you're )?applying (for|to)$",
        r"^(position|role|job|vacancy) applied for$",
        r"^(position|role|job) of interest$",
        r"^desired (position|role|job)$",
        r"^which (role|position)$",
        r"^(role|position) applying for$",
        r"^job title applying for$",
        r"^applying for$"]}]
    country, city = _name_alternation(profile)
    if country:
        names = "|".join(_ws_rx(n) for n in (country, city) if n)
        out.append({"category": "residence_outside_home", "legal": False, "patterns": [
            r"\b(currently\s+)?(reside|live|living|based|located)\s+(in|within)\s+(the\s+)?(?!(%s)\b)[a-z]" % names,
            r"\bresident\s+of\s+(the\s+)?(?!(%s)\b)[a-z]" % names,
            r"\bcurrent(ly)?\s+resident\s+in\b(?!\s+(%s))" % _ws_rx(country)]})
    out.append({"category": "years_experience_technology", "legal": False, "patterns": [
        r"\byears?\s+of\s+(full|front|back)[\s-]?(stack|end)\s+(\w+\s+)?experience\b",
        r"\byears?\b.{0,40}\bexperience\b.{0,30}\b(with|using|in|on)\s+(full[\s-]?stack|front[\s-]?end|back[\s-]?end)\b",
        r"^(do|have)\s+you\b.{0,25}\b\d+\s*\+?\s*(or\s+more\s+)?years?\b.{0,40}\bexperience\b"]})
    out.append({"category": "date_of_birth_age", "legal": False, "patterns": [
        r"\b(at\s+least|over|above|older\s+than)\s+(the\s+age\s+of\s+)?(18|eighteen)\b", r"\b(18|eighteen)\s*(\+|years?\s+(old|of\s+age)|or\s+(older|over|above))"]})
    out.append({"category": "expected_salary", "legal": False, "patterns": [
        r"\b(expected|desired|target|required|preferred)\s+((gross|net|base|annual|monthly|yearly|total|take-home)\s+)*(salary|compensation|pay|remuneration)\b",
        r"\b(gross|annual|monthly|yearly)\s+(salary|compensation)\s+expectations?\b"]})
    out.append({"category": "narrative", "legal": False, "builtin": True, "patterns": [
        r"\babout\s+(you|yourself)\b", r"\bintroduce\s+yourself\b", r"\b(short |brief |personal |professional )?(bio|biography|summary|introduction)\b",
        r"^(a\s+)?(personal\s+|short\s+)?(message|cover\s+note|note)(\s+(to|for)\s+(us|the\s+(hiring\s+)?team))?$",
        r"^(any\s+)?(additional|other|further)\s+(information|comments?|details|notes?)(\s+you.*)?$",
        r"^(a\s+)?(short\s+)?(pitch|headline\s+pitch)$",
        # essay prompts the broad third_party words ("applying for", "previous", "company") used to swallow
        r"\b(reasons?|motivations?)\s+for\s+(applying|(your\s+)?application|joining|wanting\s+to\s+join)\b",
        r"\bwhy\s+(did|do|are|would|have)\s+you\b.{0,40}\b(appl(y|ied|ying)|interested|join|want)\b",
        r"\bmeasurable\s+(results?|impact|outcomes?)\b",
        r"\b(biggest|greatest|proudest|most\s+significant)\s+(professional\s+|technical\s+|career\s+)?(achievement|accomplishment)s?\b"]})
    return out


def merged_unknown_patterns(profile):
    """User unknown_patterns, then the built-ins; a built-in applied_role goes first. Narrative stays last."""
    user = [e for e in (profile.get("unknown_patterns") or []) if isinstance(e, dict)]
    built = builtin_unknown_patterns(profile)
    first = [e for e in built if e["category"] == "applied_role"]
    return first + user + [e for e in built if e["category"] != "applied_role"]


_OBLIGATION_RX = re.compile(r"non-?\s?(compete|solicit)|\b(former|previous|current|prior|past|another|other)\s+(employer|company)|"
                            r"^\s*(do|did)\s+you\s+(currently\s+)?have\b|\bhave\s+you\s+(ever\s+)?(signed|entered|been|had)\b|"
                            r"\b(subject\s+to|bound\s+by|party\s+to)\b.*\b(agreement|restrict|contract|covenant|obligation)", re.I)
_OFFICE_RXS = tuple(re.compile(p) for p in (
    r"\b(come|commute|report|travel)\s+(in\s*)?to\s+(the|our|an?)\s+office\b",
    r"\b(work|working|be|based)\s+(on[\s-]?site|in[\s-]?office|in[\s-]?person|from\s+(the|our)\s+office|at\s+(the|our)\s+office)\b",
    r"\b(attend|be\s+(in|at)|present\s+(in|at))\s+(the|our)\s+office\b",
    r"\b(on[\s-]?site|in[\s-]?office|in[\s-]?person)\s+(role|position|work|requirement|days?|attendance)\b",
    r"\bdays?\s+(a|per)\s+week\s+(in|at)\s+(the|our)\s+office\b",
    r"\b(come|coming|commut(e|ing)|report(ing)?|travel(l?ing)?|get(ting)?|go(ing)?)\s+(in\s*)?(to|into)\s+(the|our|an?)\s+([\w-]+\s+){0,3}offices?\b",
    r"\b(work|working|be|based)\s+(from|at|in|out\s+of)\s+(the|our|an?)\s+([\w-]+\s+){0,3}offices?\b(?!\s+(hours|suite|software))",
    r"\brelocat(e|ing|ion)\s+to\b",
    r"\bhybrid\s+(in|from|out\s+of|at)\b",
    r"\b(is|are)\s+(a\s+)?(hybrid|on-?site|in-?office)\b",
) + tuple(re.compile(p) for p in _P_RELOCATE + _P_HYBRID))
_AUTH_CATS = ("work_authorization", "visa_sponsorship")


def _about_home_country(nl, profile):
    """True when an authorization/sponsorship question is about where the candidate already lives ("your current location",
    "your country of residence", or the home country by name): unanswered, it stays a question for the user, not a block."""
    if re.search(r"\b(your|my)\s+(current\s+|home\s+)?(location|country|region)\b|country\s+of\s+(current\s+|legal\s+)?residence"
                 r"|where\s+you\s+(currently\s+)?(live|reside|are\s+(based|located))", nl):
        return True
    home = _home_iso(profile)
    return bool(home) and any(country_iso2(w) == home for w in re.findall(r"[a-z][a-z .'-]+?(?=\?|$|,|\s+(?:without|or|and)\b)", nl)
                              if len(w.strip()) > 3 and country_by_name(w.strip()))


def _location_bound_form(detail, form, profile):
    """The user's rule (2026-12-11): a country on a post is information; the APPLICATION tying the job to a place is not.
    Skip when the form (a) asks about work authorization / visa sponsorship anywhere other than the candidate's own country
    (answered "not authorised" / "needs sponsorship", or not answerable as being about the home country), or (b) asks whether
    the candidate will come to / work from an office, work hybrid or on site, or relocate. Questions about the candidate's own
    location ("sponsorship to work in your country of residence") do not count."""
    for e in detail:
        nl = norm_label(e.get("label") or "")
        cat, val = e.get("category"), str(e.get("value") or "").strip().lower()
        if _OWN_COUNTRY_AUTH_RX.fullmatch(nl):
            continue  # about where the candidate already lives
        if cat in _AUTH_CATS:
            home_ok = e.get("status") == "answered" and ((cat == "work_authorization" and val.startswith("yes"))
                                                         or (cat == "visa_sponsorship" and val.startswith("no")))
            foreign = True
            if e.get("status") != "answered":
                # unanswerable: location-bound only when it names a foreign country, or the role itself sits in one
                # ("Will you require visa sponsorship?" on a global remote role ties the job to no country)
                home = _home_iso(profile)
                named = _countries_in_label(str(e.get("label") or ""))
                jc = _job_country_iso(form)
                foreign = (not _about_home_country(nl, profile)) and (bool(named - {home}) or (not named and bool(jc) and jc != home))
            if not home_ok and foreign:
                return "SKIPPED_WORK_AUTH_REQUIRED", ["the application asks about work authorization/visa status outside %s: %r"
                                                      % (_home_iso(profile) or "the candidate's country", e.get("label"))]
        office_q = any(rx.search(nl) for rx in _OFFICE_RXS) or e.get("key") in ("willing_to_relocate", "open_to_hybrid")
        if office_q and _job_country_iso(form) != _home_iso(profile):  # an office in the candidate's own country binds nothing
            return "SKIPPED_GEO_RESTRICTED", ["the application asks about office attendance / on-site, hybrid or relocation: %r" % e.get("label")]
    return None, []


def check_form(form, profile):
    if form is None:
        form = {}
    if not isinstance(form, dict) or not isinstance(form.get("fields") or [], list):
        raise UsageError("form must be an object with a list of fields")
    fields = form.get("fields") or []
    known = merge_known_answers(profile.get("known_answers", []), derived_known_answers(profile))
    unknown = merged_unknown_patterns(profile)
    facts = merged_facts(profile)
    job_title = _s_str(form.get("job_title"))
    _tz_text, tz_name, tz_off = profile_timezone(profile)
    ap = profile.get("answers_policy")
    generate_narratives = isinstance(ap, dict) and ap.get("generate_narratives") is True
    no_ai = any(isinstance(f, dict) and ai_declaration(str(f.get("label") or "")) for f in fields)
    generate_narratives = generate_narratives and not no_ai  # the employer asks for the candidate's own words: park, never write them
    # questions the agent found the CV does not cover: no longer generated, so they park until the user answers them
    uncovered = {norm_label(re.sub(r"\s+", " ", str(x)).strip().rstrip("*").strip()) for x in as_list(form.get("uncovered")) if x}
    answers, blank, unknown_fields, generate, detail = {}, [], [], [], []
    legal_hit = False

    # a form that repeats one referee label ("Reference name" twice, one per referee block) does not say which referee each
    # copy is, and answers are keyed by label: such a label is never filled
    seen_labels = {}
    for f in fields:
        if isinstance(f, dict):
            k = norm_label(re.sub(r"\s+", " ", str(f.get("label") or "")).strip().rstrip("*").strip())
            seen_labels[k] = seen_labels.get(k, 0) + 1

    def mark_unknown(entry, label, required, cat, is_legal, why=None, qkey=None, resolvable=None):
        if not required:
            blank.append(label)
            entry.update(status="blank_optional", category=cat)
            return False
        qk = qkey or ("label:" + nl if cat in ("unmapped", "unlabelled", "answer_not_in_options", "options_unverified") else cat)
        resolvable = cat not in UNRESOLVABLE_CATEGORIES if resolvable is None else bool(resolvable)
        unknown_fields.append({"label": label, "category": cat, "legal": is_legal, "question_key": qk, "resolvable": resolvable})
        entry.update(status="unknown", category=cat, legal=is_legal, question_key=qk, resolvable=resolvable)
        if why:
            entry["why"] = why
        return is_legal

    def mark_generate(entry, label, kind, required, cat):
        entry.update(status="generate", category=cat, question_key="narrative", grounding=dict(NARRATIVE_GROUNDING, sources=list(NARRATIVE_GROUNDING["sources"])))
        generate.append({"label": label, "kind": kind, "required": required})

    for f in fields:
        if not isinstance(f, dict):
            raise UsageError("each form field must be an object")
        label = re.sub(r"\s+", " ", str(f.get("label") or "")).strip().rstrip("*").strip()
        nl = norm_label(label)
        required = is_restrictive(f, "required")  # anything but absent / exactly false counts as required
        kind = str(f.get("kind") or "text").strip().lower()
        options = [o for o in as_list(f.get("options"))]
        choice = kind in CHOICE_KINDS or bool(options)
        yes_no = bool(QUESTION_RX.match(nl)) or (len(options) >= 2 and all(str(o).strip().lower() in YES_NO or DECLINE_RX.search(str(o)) for o in options))
        entry = {"label": label, "required": required, "kind": kind}
        if not nl:
            legal_hit = mark_unknown(entry, label, required, "unlabelled", kind == "declaration") or legal_hit
            detail.append(entry)
            continue
        if no_ai and required and ai_declaration(label):
            mine = _match_known(nl, [e for e in known if not e.get("derived")], kind, yes_no)
            picked = _pick_option(mine["value"], options) if mine and options else mine["value"] if mine else None
            if picked is None:
                legal_hit = mark_unknown(entry, label, required, "ai_declaration", True,
                                         "the employer asks for a statement about AI use in this application: only you can make it") or legal_hit
                detail.append(entry)
                continue
        if choice and not options and kind in ("select", "dropdown"):
            # A type-ahead country/location picker lists nothing until something is typed: the stored answer is what to type.
            k = _match_known(nl, known, kind, False)
            if k and k.get("key") in ("country", "location") and not _match_unknown(nl, unknown, kind, options):
                answers[label] = k["value"]
                entry.update(status="answered", value=k["value"], source=k.get("source"), key=k.get("key"), typeahead=True)
                detail.append(entry)
                continue
        if choice and not options and bool(f.get("options_unverified")):
            # the agent read this choice field's options as empty even after its bounded hydration retry
            # (BUILD-SPEC 8F): a technical extraction failure, not a request the user can answer, so it is
            # never matched, never parked for /job-search-answers, and never a permanent rejection.
            mark_unknown(entry, label, required, "options_unverified", False,
                         "field kind %r read with no options after a bounded retry: not yet verified" % kind)
            detail.append(entry)
            continue
        ref = None if kind in ("file", "declaration") or choice else referee_field(nl)
        if ref:
            # one detail of one referee: answered only from facts.referees, never from the candidate's own details; a
            # missing referee or detail parks the job under `references` (the key free-form "list your references"
            # questions already park under) so the user can add one, instead of ending the application
            num, what = ref
            people = referees(facts)
            value = people[num - 1].get(what) if num <= len(people) else None
            if not required:
                blank.append(label)  # a referee's details are disclosed only where the form demands them
                entry.update(status="blank_optional", category="referee")
            elif seen_labels.get(nl, 0) > 1:
                mark_unknown(entry, label, required, "referee", False, "the form repeats this label, so which referee each copy "
                             "means is unclear: apply manually or dismiss", "references", resolvable=True)
            elif isinstance(value, str) and value.strip():
                answers[label] = value.strip()
                entry.update(status="answered", value=value.strip(), category="referee", source="profile facts (facts.referees[%d].%s)" % (num - 1, what))
            else:
                mark_unknown(entry, label, required, "referee", False,
                             "facts.referees has no %s for referee %d: add it with /job-search-answers" % (what, num), "references", resolvable=True)
            detail.append(entry)
            continue
        u = _match_unknown(nl, unknown, kind, options)
        if nl in uncovered and required and kind in ("text", "textarea") and not choice:
            mine = _match_known(nl, [e for e in known if not e.get("derived")], kind, yes_no)
            if mine:
                answers[label] = mine["value"]
                entry.update(status="answered", value=mine["value"], source="known answer", key=mine.get("key"))
            else:
                mark_unknown(entry, label, required, "uncovered", False, "the CV and profile do not cover this question", "label:" + nl)
            detail.append(entry)
            continue
        if u and u.get("category") == "consent_declaration" and _OBLIGATION_RX.search(nl):
            u = None  # "Do you have a non-compete agreement?" asks for a fact about the candidate: it is never consented to
        if u and u.get("builtin") and kind != "declaration" and _match_known(nl, known, kind, yes_no):
            u = None  # the built-in "about you"-style prompts never hide an answer the user already stored
        if u and u.get("category") == "cover_letter" and kind != "file" and not required:
            entry.update(status="blank_optional", category=u["category"])
            blank.append(label)
        elif u:
            cat = u["category"]
            if cat == "eeo" and required:
                dec = [o for o in options if DECLINE_RX.search(str(o))]
                if dec:
                    answers[label] = dec[0]
                    entry.update(status="answered", value=dec[0], category="eeo", source="decline-to-answer option")
                    detail.append(entry)
                    continue
                topic = None if yes_no or kind not in ("text",) + CHOICE_KINDS else eeo_topic(nl)
                if topic:
                    # no way to decline: the user's own stated answer, or the question is parked for them to answer or dismiss
                    stated = self_identification(facts, topic)
                    picked = None
                    if stated and choice:
                        picked = next((o for o in (_pick_option(v, options) for v in stated) if o is not None), None) if options else None
                    elif stated:
                        picked = stated[0]
                    if picked is not None:
                        answers[label] = picked
                        entry.update(status="answered", value=picked, category="eeo",
                                     source="profile facts (facts.self_identification.%s); the form offers no decline option" % topic)
                    elif stated:
                        mark_unknown(entry, label, required, "eeo", False, "your stated %s (%s) is not one of the field's options: add the option's "
                                     "exact wording to facts.self_identification.%s" % (topic, ", ".join(stated), topic), "eeo:%s:options" % topic, resolvable=True)
                    else:
                        mark_unknown(entry, label, required, "eeo", False, "required %s question with no decline option: state it in "
                                     "facts.self_identification.%s or dismiss the question" % (topic, topic), "eeo:%s" % topic, resolvable=True)
                    detail.append(entry)
                    continue
            if cat == "applied_role" and job_title and kind not in ("file", "declaration"):
                value = job_title
                if choice:
                    value = _pick_job_title_option(job_title, options)
                if value is None:
                    legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                             "vacancy title %r is not one of the field's options" % job_title, "applied_role:options") or legal_hit
                else:
                    answers[label] = value
                    entry.update(status="answered", value=value, category=cat, source="vacancy title")
                detail.append(entry)
                continue
            if cat == "consent_declaration":
                picked = _pick_consent_option(options) if options else "Yes"
                if picked is not None:
                    answers[label] = picked
                    entry.update(status="answered", value=picked, category=cat, source="auto-consent: privacy/terms declaration")
                    detail.append(entry)
                    continue
            if (generate_narratives and kind in ("text", "textarea") and not choice
                    and ((cat == "narrative" and _GENERATE_TOPIC_RX.search(nl) and not _NARRATIVE_SENSITIVE_RX.search(nl)) or (cat == "cover_letter" and required))):
                mark_generate(entry, label, kind, required, cat)
                detail.append(entry)
                continue
            fa = _fact_answer(cat, label, nl, kind, options, facts, form, profile)
            if fa and fa[0] == "value":
                value = fa[1]
                if choice:
                    picked = _pick_option(value, options) if options else None
                    if picked is None and options and cat == "timezone_commitment":
                        picked = _pick_timezone_option(tz_name, tz_off, options)
                    if picked is None and options:
                        picked = _pick_yes_no_option(value, options) or _pick_numeric_bucket(value, options)
                    if picked is None:
                        legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                                 "profile fact answer %r is not one of the field's options" % value, cat + ":options") or legal_hit
                        detail.append(entry)
                        continue
                    value = picked
                answers[label] = value
                entry.update(status="answered", value=value, category=cat, source="profile facts")
                detail.append(entry)
                continue
            legal_hit = mark_unknown(entry, label, required, cat, bool(u.get("legal")) or kind == "declaration",
                                     fa[2] if fa else None, fa[1] if fa else None) or legal_hit
        else:
            k = None if kind == "declaration" else _match_known(nl, known, kind, yes_no)
            fa = None
            if not k and kind not in ("declaration", "file") and yes_no and facts:
                # yes/no capability question ("Do you write tests using Jest alongside Playwright or Cypress?") answered from facts.skills
                fa = _fact_skill_capability(label, nl, facts)
            if fa and fa[0] == "value":
                value = fa[1]
                if choice:
                    picked = (_pick_option(value, options) or _pick_yes_no_option(value, options)) if options else None
                    if picked is None:
                        legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                                 "profile fact answer %r is not one of the field's options" % value, "skill_capability:options") or legal_hit
                        detail.append(entry)
                        continue
                    value = picked
                answers[label] = value
                entry.update(status="answered", value=value, category="skill_capability", source="profile facts (facts.skills)")
            elif not k and _link_answer(nl, kind, options, profile):
                answers[label] = _link_answer(nl, kind, options, profile)
                entry.update(status="answered", value=answers[label], category="links", source="profile links")
            elif not k and generate_narratives and required and free_text_question(label, nl, kind, options):
                mark_generate(entry, label, kind, required, "free_text")
            elif not k:
                legal_hit = mark_unknown(entry, label, required, "unmapped", kind == "declaration") or legal_hit
            else:
                value = k["value"]
                if choice:
                    picked = _pick_option(value, options) if options else None
                    if picked is None and options and k.get("key") == "timezone":
                        picked = _pick_timezone_option(tz_name, tz_off, options)
                    if picked is None and options and k.get("key") in ("location", "country"):
                        picked = _pick_location_option(profile, options, k["key"])
                    if picked is None and options and str(k.get("key") or "").startswith("how_did_you_hear"):
                        picked = _pick_hear_option(options, form.get("source_name"), form.get("source_kind"))
                    if picked is None and options and k.get("boolean"):
                        picked = _pick_yes_no_option(value, options)
                    if picked is None and options:
                        picked = _pick_numeric_bucket(value, options)
                    if picked is None:
                        legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                                 "profile answer %r is not one of the field's options" % value, (k.get("key") or "answer") + ":options") or legal_hit
                        detail.append(entry)
                        continue
                    value = picked
                if value == "<SOURCE>" and _s_str(form.get("source_name")):
                    value = _s_str(form.get("source_name"))
                answers[label] = value
                source = k.get("source")
                if k.get("matched_via") == "fuzzy":
                    source = "%s (reworded match, confidence %.2f)" % (source or "known answer", k["match_confidence"])
                entry.update(status="answered", value=value, source=source, key=k.get("key"))
        detail.append(entry)
    code, reasons = None, []
    if unknown_fields:
        unverified = any(x["category"] == "options_unverified" for x in unknown_fields)
        terminal = any(x["category"] != "options_unverified" and not x["resolvable"] for x in unknown_fields)
        if unverified and not terminal:
            # a choice field whose options could not be read is a technical extraction failure, not a real question: the
            # form is retried on a later run (transient), never rejected for good and never parked half-read. That holds
            # when the other unknowns are ones the user can answer too: a complete read may answer or park them. Only a
            # truly unanswerable field (third party, external task, EEO, unlabelled) still makes it a permanent skip.
            code = "SKIPPED_FORM_EXTRACTION_UNVERIFIED"
        elif legal_hit:
            code = "SKIPPED_UNKNOWN_LEGAL_DECLARATION"
        else:
            code = "SKIPPED_UNKNOWN_MANDATORY_FIELD"
        reasons = ["required field without a known truthful answer: %s [%s]" % (x["label"], x["category"]) for x in unknown_fields]
    return code, reasons, {"answers": answers, "blank_optional": blank, "unknown_fields": unknown_fields, "generate": generate, "fields": detail,
                           "all_resolvable": bool(unknown_fields) and all(x["resolvable"] for x in unknown_fields)}


# ---------------------------------------------------------------- orchestration
def norm_checks(checks):
    if checks is None:
        return list(CHECK_ORDER)
    if isinstance(checks, str):
        checks = [checks]
    if not isinstance(checks, (list, tuple)) or not checks:
        raise UsageError("checks must be a non-empty list drawn from %s" % ",".join(CHECK_ORDER))
    out = []
    for c in checks:
        if c not in CHECK_ORDER:
            raise UsageError("unknown check %r (allowed: %s)" % (c, ",".join(CHECK_ORDER)))
        if c not in out:
            out.append(c)
    return out


def evaluate(payload, profile, excluded, fx_fn, country_regions=None, country_subregions=None):
    """Run the requested checks. ``form.job_title`` (optional string) is the vacancy title: it answers "which role are you applying
    for?" fields (category ``applied_role``, source "vacancy title"). Without it such a required field is unknown with
    ``question_key`` ``applied_role`` (resolvable). ``checks.geography.unverified_allowed`` is true when a remote role that neither
    confirms nor excludes the candidate's country proceeds under ``work_preferences.apply_if_geo_unverified``."""
    p = payload or {}
    wanted = norm_checks(p.get("checks"))
    explicit = p.get("checks") is not None
    checks = {}
    skipped = {"status": "not_checked", "code": None, "reasons": ["not requested in checks"]}

    if "platform" in wanted:
        urls = norm_urls(p.get("urls"))
        pm = check_platform(urls, excluded)
        if pm:
            checks["platform"] = {"status": "fail", "code": "SKIPPED_EXCLUDED_PLATFORM",
                                  "reasons": ["excluded platform host %s (%s)" % (m["host"], m["platform"]) for m in pm], "matches": pm}
        elif not urls:
            checks["platform"] = {"status": "fail", "code": "SKIPPED_SITE_INACCESSIBLE", "matches": [],
                                  "reasons": ["no URL supplied: the platform cannot be verified, so the vacancy cannot proceed"]}
        else:
            checks["platform"] = {"status": "pass", "code": None, "reasons": [], "matches": [], "urls": urls}
    else:
        checks["platform"] = dict(skipped)
    if "access" in wanted:
        code, rs = check_access(p.get("access"))
        checks["access"] = {"status": "fail" if code else "pass", "code": code, "reasons": rs}
    else:
        checks["access"] = dict(skipped)
    if "geography" in wanted:
        region_of = country_regions if country_regions is not None else localitymod.country_regions()
        sub_of = country_subregions if country_subregions is not None else localitymod.country_subregions()
        code, rs = check_geography(p.get("geo"), home_from_profile(profile, sub_of, region_of), localitymod.resolve(profile, region_of), p.get("country"),
                                   lenient=geo_lenient(profile), relocate=accepts_relocation(profile))
        checks["geography"] = {"status": "fail" if code else "pass", "code": code, "reasons": rs,
                               "unverified_allowed": bool(code is None and LENIENT_GEO_REASON in rs)}
    else:
        checks["geography"] = dict(skipped)
    if "compensation" in wanted:
        code, rs, info = check_compensation(p.get("compensation"), resolve_floor(profile, fx_fn), fx_fn)
        checks["compensation"] = {"status": "fail" if code else "pass", "code": code, "reasons": rs, "info": info}
    else:
        checks["compensation"] = dict(skipped)
    if "technical" in wanted:
        st, code, rs = check_technical(p.get("technical_fit"), min_technical_fit(profile))
        checks["technical"] = {"status": st, "code": code, "reasons": rs}
    else:
        checks["technical"] = dict(skipped)
    finfo = {"answers": {}, "blank_optional": [], "unknown_fields": [], "generate": [], "fields": [], "all_resolvable": False}
    if "form" in wanted:
        if explicit and p.get("form") is None:
            raise UsageError("checks includes 'form' but no form.fields were supplied")
        form_in = p.get("form")
        if isinstance(form_in, dict) and not (form_in.get("country") or form_in.get("job_country")) and p.get("country"):
            form_in = dict(form_in, country=p.get("country"))  # the vacancy's country decides country-less sponsorship questions
        code, rs, finfo = check_form(form_in, profile)
        lb_code, lb_rs = _location_bound_form(finfo["fields"], form_in, profile)
        if lb_code:  # the application itself ties the job to a place: a skip, never parked for the user to answer
            code, rs = lb_code, lb_rs
            finfo = dict(finfo, all_resolvable=False)
        checks["form"] = {"status": "fail" if code else ("pass" if p.get("form") else "na"), "code": code, "reasons": rs,
                          "location_bound": bool(lb_code)}
    else:
        checks["form"] = dict(skipped)

    first = None
    reasons = []
    for name in CHECK_ORDER:
        if checks[name]["status"] == "fail":
            first = first or checks[name]["code"]
            reasons.extend(checks[name]["reasons"])
    out = {"decision": "skip" if first else "proceed", "code": first, "reasons": reasons or ["all requested checks passed"],
           "checks_run": wanted, "checks": checks}
    out.update({"answers": finfo["answers"], "blank_optional": finfo["blank_optional"], "unknown_fields": finfo["unknown_fields"],
                "generate": finfo["generate"], "all_resolvable": finfo["all_resolvable"], "form_fields": finfo["fields"]})
    return out
