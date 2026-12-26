"""Deterministic skip-rule engine (BUILD-SPEC section 4)."""
import datetime
import difflib
import math
import os
import re
import unicodedata
from functools import lru_cache
from urllib.parse import urlsplit, parse_qsl, unquote

from . import fx as fxmod
from . import locality as localitymod
from . import roles as rolesmod
from . import tz as tzmod
from .countries import as_list, country_by_name, country_iso2, known_country_code, norm_country
from .paths import REPO_ROOT, UsageError, load_json_file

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
    st = str(loc.get("state") or "").strip()
    st = (_US_STATES.get(st.lower()) or (st.upper() if st.upper() in _US_STATES.values() else None)) if iso2 == "US" else None
    return {"iso2": iso2, "state": st, "country": loc.get("country") or iso2 or "the candidate's country", "region": region or None,
            "regions": accept, "exclusion_regions": excl, "utc_offset": offset, "authorized": authorized, "authorization_listed": listed,
            "authorization_status": status, "apply_if_sponsorship_needed": wp.get("apply_if_sponsorship_needed") is True}


def zone_offset(name, now=None):
    """Current UTC offset in hours of an IANA zone ("America/New_York" is -5 in winter, -4 in summer), None when it cannot be
    resolved. Never raises."""
    if not name or not isinstance(name, str):
        return None
    try:
        when = now if now is not None else datetime.datetime.now(datetime.timezone.utc)
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        return when.astimezone(tzmod.zone(name.strip())).utcoffset().total_seconds() / 3600.0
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
    values = as_list(values)
    if home["iso2"] == "US" and any(str(v).strip().lower() in _US_STATES or (str(v).strip() in _US_STATES.values() and not known_country_code(v)) for v in values):
        # the list names US states ("California, CA", "NY"): the resident of another state is not covered. "CA" alone stays Canada.
        states = {_US_STATES.get(str(v).strip().lower()) or str(v).strip().upper() for v in values} & set(_US_STATES.values())
        if home.get("state") in states or (not home.get("state") and key != "regions"):
            return True
        values = [v for v in values if (_US_STATES.get(str(v).strip().lower()) or str(v).strip().upper()) not in states]
    for v in values:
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
    candidate's country is applied to instead of skipped as SKIPPED_GEO_UNVERIFIED, and a timezone window is no reason to
    skip. Explicit exclusions, residence and work-authorization requirements still skip; hybrid/onsite roles abroad proceed only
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
_CITIZEN_RX = re.compile(r"\bcitizen|\bnational\b|\bpassport", re.I)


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
            if auth & members and (not status or _CITIZEN_RX.search(status)):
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
    relocates). A listing's location or working hours alone never block; only an explicit residence/work-authorization
    requirement, exclusion or the candidate's own locality setting does (those return other codes first)."""
    code, rs = _check_geography(geo, home, locality_res, role_country, lenient)
    if code == "SKIPPED_GEO_UNVERIFIED" and lenient:
        g = geo if isinstance(geo, dict) else {}
        # A post that states no location at all restricts nobody: it proceeds like plain remote.
        if relocate or norm_work_mode(g.get("work_mode")) not in ("hybrid", "onsite"):
            return None, rs + [LENIENT_GEO_REASON]
    return code, rs


def _check_geography(geo, home=None, locality_res=None, role_country=None, lenient=False):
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
    if not lenient and off is not None and ((tmin is not None and off < tmin) or (tmax is not None and off > tmax)):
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
_CR_PREFIX = r"(?:current|most\s+recent|latest|present)(?:\s*(?:/|or)\s*(?:current|most\s+recent|latest|present|previous|last))?"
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
    r"e-?mail|phone\s+number|\bagree(ments?)?\b|consent|certif(y|ied\s+that)|acknowledge|"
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
    r"\b(what|which)\s+(specifically\s+|exactly\s+)?(about|in)\s+(this|the|our)\s+(role|position|company|opportunity|job|team|mission)\b.{0,80}\b(fit|aligns?|appeal\w*|attract\w*|excit\w*|interest\w*)\b|"
    r"\bdisagree\s+with\b|"
    r"\b(good|great|right|strong)\s+(fit|candidate|match)\b|\breasons?\s+(for|to)\s+(apply\w*|join\w*)\b|\banything\s+(else|you)\b|"
    r"\babout\s+(you|me)\s*$|\b(message|summary|comments?|additional\s+(information|details|notes)|introduc\w*|bio(graphy)?|cover\s+(note|letter)|pitch|motivation\w*|headline)\b", re.I)
# a one-line text field is a question only when it reads like one ("Discord handle" and "Employee ID" do not)
_FREE_TEXT_PROMPT_RX = re.compile(r"\?\s*$|^(what|why|how|which|where|describe|tell|explain|share|discuss|give|list|walk|outline|summari[sz]e|briefly|please|in\s+\w+)\b", re.I)
_COUNT_QUESTION_RX = re.compile(r"\bhow\s+(many|much|long|often|soon)\b|\bnumber\s+of\b|\byears?\s+of\b|\bscale\s+(of|from)\b|\brate\s+your\b|\b(link|url|username|handle)\b", re.I)


_WHY_EMPLOYER_RX = re.compile(r"Why\s+[A-Z][\w.&'\u2019-]*(?:\s+[A-Z][\w.&'\u2019-]*){0,2}\s*\??")


def free_text_question(label, nl, kind, options):
    """True for a required free-text question the agent may answer from the CV and profile (user's rule, 2026-12-12). Salary,
    legal, visa, reference and personal questions are never generated, nor is a number or a link: those stay for the user."""
    if kind not in ("text", "textarea") or options or not nl:
        return False
    if _NARRATIVE_SENSITIVE_RX.search(nl) or _THIRD_PARTY_PERSON_RX.search(nl) or _COUNT_QUESTION_RX.search(nl):
        return False
    if not (_GENERATE_TOPIC_RX.search(nl) or _WHY_EMPLOYER_RX.fullmatch(re.sub(r"\s+", " ", str(label)).strip())):
        return False
    if _WHY_EMPLOYER_RX.fullmatch(re.sub(r"\s+", " ", str(label)).strip()):
        return True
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


def _match_known_choice(nl, entries, kind, yes_no, options):
    """_match_known, plus: a question that opens like a yes/no one ("Do you have ...?") but offers descriptive options
    ("Yes — PostgreSQL is my primary database", "Some production experience ...") is a choice question. The user's own
    non-boolean answer to exactly this label counts there when it is word for word one of the options (never a reworded
    match, never a bare Yes/No), so the question is not asked again on every run."""
    k = _match_known(nl, entries, kind, yes_no)
    if k or not (yes_no and options):
        return k
    k = _match_known(nl, entries, kind, False)
    if not k or k.get("matched_via") == "fuzzy" or k.get("boolean"):
        return None
    v = str(k.get("value") or "").strip().lower()
    if not v or v in YES_NO or not any(str(o).strip().lower() == v for o in options):
        return None
    return k


# "Applications must reflect your own ideas ... LLM use is strongly discouraged. Please indicate Yes if you agree": agreeing is
# the user's decision, and an agent must not write that form's answers.
_AI_TOOL = r"\b(ai|a\.i\.|llms?|chat\s?gpt|generative\s+ai|artificial\s+intelligence|ai[- ](tools?|generated|assisted|assistance))\b"
_AI_DECLARATION_RX = re.compile(
    r"\b(without|no|not|never|did\s?n.?t|do\s?n.?t)\b[^.?!]{0,40}(use|using|used|help|assist\w*|generat\w*|writ\w*|rely)?[^.?!]{0,25}%s[^.?!]{0,40}\b(appl|answer|respons|writ|interview|complet)|"
    r"%s[^.?!]{0,60}\b(discouraged|prohibited|forbidden|not\s+(permitted|allowed|accepted)|disqualif)|"
    r"\bai\s+(policy|usage\s+policy)\b[^?]{0,40}\b(application|candidate|interview|hiring)|"
    r"\b(answers?|responses?|application|work)\b[^.?!]{0,40}\b(are|is|were|was|be)\s+(entirely\s+|solely\s+)?(my|your)\s+own\b" % (_AI_TOOL, _AI_TOOL), re.I)


_DO_NOT_USE_AI_RX = re.compile(r"\b(?:do\s+not|don.?t|never|please\s+(?:do\s+not|don.?t)|no)\s+(?:use|using|rely\s+on)\s+(?:of\s+)?" + _AI_TOOL, re.I)


def ai_declaration(label):
    return bool(_AI_DECLARATION_RX.search(label or "") or _DO_NOT_USE_AI_RX.search(label or ""))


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


# An option may say more than yes or no ("Yes, with sponsorship", "Yes, 10+ years"). It is picked only when what follows adds nothing to the
# question: filler, or words the question itself uses ("Yes - I can relocate", "No, I am not authorized to work in this location").
_YN_FILLER = frozenset("""i i'm i've im am do does did have has had can could will would be been the a an in of for to and or my me it its this that these those is are was you
your at on any currently now please thanks thank of course absolutely definitely certainly both none never agree accept consent confirm acknowledge understand""".split())
_YN_REFUSE_RX = re.compile(r"\b(but|except|only|unless|if|although|though|however|partly|partially|limited|some|somewhat)\b")
_YN_SAME = {"willing": "open", "able": "open", "happy": "open", "comfortable": "open", "legally": "", "lawfully": "", "currently": "", "not": "", "don't": "", "no": ""}


def _yn_word(w):
    w = _YN_SAME.get(w, w)
    return w if len(w) < 6 else w[:6]


def _yn_adds_nothing(v, option, label):
    t = str(option).strip().lower().replace("\u2019", "'")
    m = re.match(r"%s\b" % v, t)
    if not m:
        return False
    tail = t[m.end():].strip(" .,;:!-\u2013\u2014")
    if not tail:
        return True
    if "(" in tail or _YN_REFUSE_RX.search(tail):
        return False
    words = re.findall(r"[a-z0-9+#.']+", tail)
    negated = bool(re.search(r"\b(not|never|none|don't|didn't|can't|cannot|haven't|won't)\b", tail))
    asked = {_yn_word(w.strip(".")) for w in re.findall(r"[a-z0-9+#.']+", str(label).lower())}
    extra = [w for w in (x.strip(".") for x in words) if w and w not in _YN_FILLER and _yn_word(w) and _yn_word(w) not in asked]
    if extra or (v == "yes" and negated) or (not re.match(r"(?:i|i'm|i've|we)\b", tail) and any(w.strip(".") not in _YN_FILLER for w in words)):
        return False  # "Yes - payments" picks one of several things the question names
    return v == "yes" or negated or all(w.strip(".") in _YN_FILLER for w in words)  # "No, I am authorized" contradicts itself


def _pick_yes_no_option(value, options, label=""):
    """"Yes"/"No" -> the single option that means exactly that for this question. Every option with a qualifier the question does not
    contain is left alone; several candidates, or none, -> None."""
    v = str(value).strip().lower()
    if v not in ("yes", "no"):
        return None
    hits = [o for o in options if _yn_adds_nothing(v, o, label)]
    bare = [o for o in hits if str(o).strip(" .!").lower() == v]
    if len(bare) == 1:
        return bare[0]
    return hits[0] if len(hits) == 1 and sum(1 for o in options if re.match(r"%s\b" % v, str(o).strip().lower())) == 1 else None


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


# level name, rank, qualification wording, option wording. "Master Electrician" is a trade and "Diploma in Nursing" is not a high school diploma.
_DEGREE_LEVELS = (
    ("doctorate", 5, r"ph\.?\s?d|d\.?\s?phil|doctor(?:ate|al)?|ed\.?\s?d", r"ph\.?\s?d|doctor"),
    ("master", 4, r"m\.?\s?(?:sc|a|eng|ba|tech|phil|res|ed|s)|ll\.?\s?m|masters|master'?s|master(?=\s+(?:of|in|degree)\b)|master(?=\s*$)", r"master|\bmba\b"),
    ("school", 1, r"high\s*school(?:\s+diploma)?|secondary(?:\s+school)?|g\.?c\.?s\.?e|ged|waec|ssce|neco|a[\s-]?levels?|abitur|matric", r"high\s*school|secondary|\bged\b|gcse"),
    ("bachelor", 3, r"b\.?\s?(?:sc|a|eng|ba|tech|ed|com|s|arch|pharm|n)|ll\.?\s?b|mbbs|bachelor'?s?", r"bachelor"),
    ("associate", 2, r"associate'?s?", r"associate"),
    ("diploma", 2, r"h\.?n\.?d|o\.?n\.?d|n\.?d|diploma", r"diploma"),
)
_UNFINISHED_RX = re.compile(r"\b(incomplete|unfinished|in\s+progress|on-?going|expected|anticipated|not\s+completed|did\s+not\s+(?:complete|finish|graduate)|"
                            r"dropped\s+out|withdrawn|discontinued|current(?:ly)?|pursuing|student|some)\b", re.I)


def _degree_level(text):
    """(name, rank) of a qualification ("BSc Computer Science"), None when its level is not recognised."""
    v = str(text).lower().split(",")[0].strip()
    if re.search(r"post-?\s?graduate\s+(?:diploma|certificate)", v):
        return None  # above a first degree, below a master's: forms differ
    return next(((name, rank) for name, rank, rx, _o in _DEGREE_LEVELS if re.search(r"\b(?:%s)(?![a-z])" % rx, v)), None)


def _finished(entry):
    """False for an education entry that its text or a future year says is not completed."""
    y = entry.get("year")
    if isinstance(y, int) and not isinstance(y, bool) and y > _today().year:
        return False
    return not _UNFINISHED_RX.search(" ".join(str(entry.get(k) or "") for k in ("qualification", "status", "note")))


def _pick_degree_option(value, options):
    """Option naming the level of the stated qualification ("BSc Computer Science" -> "Bachelor's Degree"); one candidate only."""
    level = _degree_level(value)
    if not level:
        return None
    rx = next(o for name, _r, _q, o in _DEGREE_LEVELS if name == level[0])
    school = next(o for name, _r, _q, o in _DEGREE_LEVELS if name == "school")
    hits = [o for o in options if re.search(rx, str(o).lower()) and not _UNFINISHED_RX.search(str(o)) and (level[0] == "school" or not re.search(school, str(o).lower()))]
    return hits[0] if len(hits) == 1 else None


_US_STATES = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
              "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY",
              "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
              "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC",
              "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
              "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
              "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC"}


def _pick_state_option(value, options):
    """The option for a state written in full or by its two-letter code (US states)."""
    v = _loc_norm(value)
    abbr = _US_STATES.get(v) or (v.upper() if v.upper() in _US_STATES.values() else None)
    if not abbr:
        return None
    full = next(k for k, a in _US_STATES.items() if a == abbr)
    hits = [o for o in options if _loc_norm(o) in (full, abbr.lower())]
    return hits[0] if len(hits) == 1 else None


_OTHER_OPTION_RX = re.compile(r"^(?:none of the above|other|my country is not listed|not listed|other country)$", re.I)


def _other_country_option(profile, options):
    """"Other" / "None of the above" for a country question whose list names countries but not the candidate's."""
    loc = (profile or {}).get("location")
    country = _nonempty(loc.get("country")) if isinstance(loc, dict) else None
    named = [o for o in options if not _OTHER_OPTION_RX.match(str(o).strip())]
    if not country or not named or not all(_cbn(str(o)) for o in named) or any(_loc_norm(o) == _loc_norm(country) or _cbn(str(o)) == _home_iso(profile) for o in named):
        return None
    others = [o for o in options if _OTHER_OPTION_RX.match(str(o).strip())]
    return others[0] if len(others) == 1 else None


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
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s), float(s)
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
    if any(_parse_bucket(o) is None and re.search(r"\d", str(o)) for o in options):
        return None  # a numeric option that cannot be read ("5+ years (including ...)") may hold the value too: never a guess
    matches = [o for o in options if (rng := _parse_bucket(o)) and rng[0] <= v <= rng[1]]
    return matches[0] if len(matches) == 1 else None


_CONSENT_AFFIRM_RX = re.compile(
    r"\b(agree|accept|consent|acknowledg|confirm|certif|understood|i have read|i've read)\b", re.I
)


# What may be agreed to without asking: how the application's data is handled, the terms of the application or site, and that what was entered is true.
_CONSENT_VERB_RX = re.compile(r"\b(agree\w*|accept\w*|consent\w*|acknowledg\w*|confirm\w*|certif\w*|attest\w*|declar\w*|understand|understood|reviewed|(?:have|i've)\s+(?:you\s+)?read)\b", re.I)
_CONSENT_SCOPE_RX = re.compile(
    r"\bprivacy\b|\bgdpr\b|\bcookies?\b|\bterms\b|\bdata\s+(?:processing|protection|retention)\b|\b(?:my|your|personal|candidate|applicant)\s+(?:personal\s+)?(?:data|information|details)\b|"
    r"\b(?:recruitment|application)[\s-]related\b.{0,40}\bcommunications?\b|\bai\b.{0,30}\b(?:evaluat|screen|assess|review)\w*\b.{0,30}\b(?:application|candidacy|resume|cv)\b|"
    r"\b(?:information|answers?|details|above|foregoing|application|statements?|responses?|submission|everything|resume|cv)\b.{0,80}\b(?:true|truthful|accura\w+|correct|complete\w*)\b|"
    r"\b(?:accura\w+|truth\w*|complete\w*|true|correct)\b.{0,40}\b(?:information|answers?|details|application|statements?|responses?|submission|resume|cv)\b", re.I)
# A fact about the candidate or a working condition inside the same sentence: agreeing to it is the candidate's own decision.
_CONSENT_FACT_RX = re.compile(
    r"\b(?:i|you)\s+(?:currently\s+)?(?:hold|possess|own)\b|\bpassport\b|\bregistration\b|\bregistered\b|\blicen[cs]e\w*|\bcertificat(?:e|ion)s?\b|\bcitizen|\bnational(?:ity)?\b|\bright\s+to\s+work\b|\b(?:authori[sz]ed|eligible|entitled|permitted)\s+to\s+work\b|\bwork\s+(?:authori[sz]ation|permit)\b|"
    r"\bsponsor|\bvisa\b|\bconvict|\bfelony|\bcriminal\b|\barrest|\bexperience\b|\byears\s+of\b|\bdegree\b|\bdiploma\b|\brelocat|\btravel\b|\bsalar|\bpay\b|\bpaid\b|\bwages?\b|\bcompensation\b|\bhourly\b|"
    r"\bper\s+hour\b|\bhours\b|\bweekends?\b|\bshifts?\b|\bovertime\b|\bholidays?\b|\bon-?call\b|\bdrug|\bmedical|\bvaccin|\bcredit\s+(?:check|report|history)|\barbitrat|\bat-?will\b|"
    r"\bnon-?\s?(?:compete|solicit\w*|disclosure)\b|\brelatives?\b|\bfamily\b|\bclearance\b|\brecord(?:ed|ing|ings)?\b|\bsms\b|\btext\s+messages?\b|\bwhatsapp\b|\bmarketing\b|\bnewsletters?\b|\bpromotion\w*|"
    r"\b(?:terms|conditions|contract|offer)\s+(?:and\s+conditions\s+)?of\s+(?:employment|engagement|the\s+offer)\b|\b(?:month|week|year)s?\s+(?:minimum|term|contract|commitment|probation)\b|\bminimum\s+term\b|\bprobation|\bemployment\s+(?:terms|contract|agreement)\b|\boffice\b|\bon-?site\b|"
    r"\b(?:do|does|did|am|is|are|will|have|has)\s+not\b|\bnever\b|\bwithout\b|\bn't\b|^(?:how|what|why|which|who|when|where|describe|tell)\b", re.I)
_BACKGROUND_CHECK_RX = re.compile(r"\bbackground\s+(?:checks?|screening|verification|investigation)s?\b", re.I)
_ADULT_RX = re.compile(r"\b(?:18|eighteen)\b|\b(?:legal|working)\s+age\b|\byears\s+(?:old|of\s+age)\b", re.I)


def _consent_answer(label, nl, kind, options, facts):
    """The answer to a consent / declaration field that may be given without asking, else None: privacy, data processing, terms and the accuracy of
    the application. A background check follows facts.background_check_ok. Anything that also certifies a fact or accepts pay, hours or
    another condition is left to the candidate."""
    text = " ".join([label] + ([str(options[0])] if len(options) == 1 else []))
    if ai_declaration(text) or not (kind in ("checkbox", "declaration") or _CONSENT_VERB_RX.search(" ".join([label] + [str(o) for o in options]))):
        return None
    # the usual warning of an accuracy statement ("false statements may lead to ...") certifies nothing further
    body = re.sub(r"\b(?:i\s+)?understand\s+that\s+(?:any\s+)?(?:false|misleading|incorrect|untrue)\b.*$", " ", text, flags=re.I)
    checks = bool(_BACKGROUND_CHECK_RX.search(body))
    if _CONSENT_FACT_RX.search(norm_label(_BACKGROUND_CHECK_RX.sub(" ", body))) or (_ADULT_RX.search(body) and facts.get("over_18") is not True):
        return None
    if checks:
        ok = _bool_fact(facts, "background_check_ok")
        if ok is None or re.search(r"\bpass(?:ed)?\b", body, re.I):
            return None
        if not ok:
            return _pick_yes_no_option("No", options, nl) if options else None
    elif not _CONSENT_SCOPE_RX.search(text):
        return None
    return _pick_consent_option(options) if options else "Yes"


# categories whose wording is too varied for the facts alone: the user's own answer to exactly this question counts
_OWN_ANSWER_CATS = ("consent_declaration", "criminal_record", "security_clearance")
# never answered from the user's known_answers, although their patterns are not flagged legal: identity facts,
# and other people's details or work the user has to do themselves
_NO_OWN_FALLBACK_CATS = ("nationality_citizenship", "passport_identity", "third_party", "external_task", "eeo", "references")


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
_CCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₦": "NGN", "₹": "INR", "₱": "PHP", "₩": "KRW", "₫": "VND", "฿": "THB", "₺": "TRY", "₴": "UAH", "₽": "RUB",
                "₪": "ILS", "₵": "GHS", "₡": "CRC", "₲": "PYG", "₸": "KZT", "₾": "GEL", "₼": "AZN", "₮": "MNT", "₭": "LAK", "৳": "BDT", "¥": "¥", "￥": "¥", "₨": "Rs"}
# a sign or word several currencies share: it fits any of them
_CCY_SHARED = {"¥": ("JPY", "CNY"), "Rs": ("INR", "PKR", "LKR", "NPR", "MUR", "SCR"), "kr": ("SEK", "NOK", "DKK", "ISK")}
# upper-case ISO 4217 codes beyond _CCY ("THB", "HUF"); codes that are also ordinary words are left out
_CCY_CODES_RX = re.compile(r"\b(AFN|AMD|ANG|AOA|ARS|AWG|AZN|BDT|BGN|BHD|BIF|BMD|BND|BOB|BRL|BSD|BTN|BWP|BYN|BZD|CDF|CLP|COP|CRC|CVE|CZK|DJF|DOP|DZD|EGP|ETB|FJD|"
                           r"GEL|GMD|GNF|GTQ|GYD|HKD|HNL|HTG|HUF|IDR|ILS|IQD|IRR|ISK|JMD|JOD|KGS|KHR|KMF|KRW|KWD|KYD|KZT|LAK|LBP|LKR|LRD|LSL|LYD|MAD|MDL|MGA|MKD|"
                           r"MMK|MNT|MOP|MRU|MUR|MVR|MWK|MYR|MZN|NAD|NIO|NPR|OMR|PEN|PGK|PHP|PKR|PYG|QAR|RSD|RUB|RWF|SAR|SBD|SCR|SDG|SLE|SLL|SRD|SSP|STN|SYP|SZL|"
                           r"THB|TJS|TMT|TND|TRY|TTD|TWD|TZS|UAH|UGX|UYU|UZS|VES|VND|VUV|WST|XAF|XCD|XOF|XPF|YER|ZMW|ZWL)\b")
_CCY_MARK_RXS = ((re.compile(r"z\u0142|\bPLN\b"), "PLN"), (re.compile(r"\bRM\b"), "MYR"), (re.compile(r"\bRp\b"), "IDR"), (re.compile(r"\bK\u010d"), "CZK"), (re.compile(r"\bFt\b"), "HUF"),
                 (re.compile(r"\bK[Ss]h\b"), "KES"), (re.compile(r"\b[TU][Ss]h\b|\b[CF]FA\b"), "other_currency"), (re.compile(r"\bkr\b"), "kr"), (re.compile(r"\bRs\b"), "Rs"))
_LOCAL_CCY_RX = re.compile(r"\b(?:local|home|national)\s+currency\b", re.I)
_NET_PAY_RX = re.compile(r"\bnet\b|\bafter[\s-]tax|\btake[\s-]?home\b|\bin[\s-]hand\b", re.I)
_GROSS_PAY_RX = re.compile(r"\bgross\b|\b(?:before|pre)[\s-]?tax\b", re.I)
_PERIOD_RXS = (
    ("year", re.compile(r"\b(annual(ly)?|yearly|per\s+year|per\s+annum)\b|/\s*(yr|year)\b|\bp\.a\b", re.I)),
    ("month", re.compile(r"\b(monthly|per\s+month)\b|/\s*(mo|month)\b", re.I)),
    ("hour", re.compile(r"\b(hourly|per\s+hour)\b|/\s*(hr|hour)\b", re.I)),
)
_OTHER_PERIOD_RX = re.compile(r"\b(daily|weekly|bi-?weekly|fortnight(ly)?|semi-?monthly|per\s+\d+\s+weeks?|per\s+(day|week)|day\s+rate|(a|per)\s+day|/\s*(day|wk|week))\b", re.I)
_MAGNITUDE_RX = re.compile(r"\bthousands?\b|\bk\b|\d\s*k\b|\blakhs?\b|\blacs?\b|\bcrores?\b|\bmillions?\b", re.I)
_PREFIXED_DOLLAR_RX = re.compile(r"\b([A-Z]{1,2})\$")
_PREFIXED_DOLLAR = {"US": "USD", "A": "AUD", "AU": "AUD", "C": "CAD", "CA": "CAD", "NZ": "NZD", "R": "BRL", "HK": "HKD", "S": "SGD", "MX": "MXN", "NT": "TWD"}
_CCY_WORDS = (
    (re.compile(r"\beuros?\b", re.I), "EUR"), (re.compile(r"\b(pounds?|sterling)\b", re.I), "GBP"), (re.compile(r"\bindian\s+rupees?\b", re.I), "INR"), (re.compile(r"\bpakistani\s+rupees?\b", re.I), "PKR"),
    (re.compile(r"(?<!indian )(?<!pakistani )\brupees?\b", re.I), "Rs"),
    (re.compile(r"\bnaira\b", re.I), "NGN"), (re.compile(r"\bcedis?\b", re.I), "GHS"), (re.compile(r"\brands?\b", re.I), "ZAR"),
    (re.compile(r"\bkenyan\s+shillings?\b", re.I), "KES"), (re.compile(r"\bshillings?\b", re.I), "other_currency"),
    (re.compile(r"\b(yen|yuan|renminbi|francs?|krona|kronor|krone|kroner|zlotys?|pesos?|dirhams?|ringgit|baht|lira|dinars?|riyals?|rials?|won|rub(?:le|el|l)s?|hryvnias?|forints?|korunas?|lei|leva?|shekels?|rupiahs?|dong|taka|tenge|kwachas?|kwanzas?|meticais|metical|birr|dalasis?|pulas?|leones?|cfa|tugrik|kyats?|riels?|quetzals?|guaran[i\u00ed]s?|lempiras?|colones|col[o\u00f3]n|soles|reais|bolivianos?)\b", re.I), "other_currency"),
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
    seen |= set(_CCY_CODES_RX.findall(text))
    seen |= {code for rx, code in _CCY_MARK_RXS if rx.search(text)}
    for rx, code in _CCY_WORDS:
        if rx.search(text):
            seen.add(code)
    for m in _DOLLAR_RX.finditer(text):
        pre = (m.group(1) or "").lower()
        if not pre or pre in _DOLLAR_PLAIN_PRECEDERS:
            seen.add("USD")
        else:
            seen.add(_DOLLAR_ADJ.get(pre, "other_currency"))
    if len(seen) > 1 and "other_currency" in seen and any(c in seen for c in ("AED", "SAR", "KWD", "QAR", "PHP", "MXN", "PLN", "JPY", "CNY")) and not _DOLLAR_RX.search(text):
        seen.discard("other_currency")  # "AED (dirhams)": the code names the word
    return seen
_TECH_ALIASES = {"node": "node.js", "nodejs": "node.js", "node js": "node.js", "react.js": "react", "reactjs": "react", "react js": "react",
                 "ts": "typescript", "js": "javascript", "next": "next.js", "nextjs": "next.js", "next js": "next.js",
                 "full stack": "fullstack", "full-stack": "fullstack", "front end": "frontend", "front-end": "frontend",
                 "back end": "backend", "back-end": "backend",
                 "amazon web services": "aws", "mongo": "mongodb", "postgres": "postgresql", "expressjs": "express", "express.js": "express",
                 "tailwind": "tailwind css", "tailwindcss": "tailwind css", "rxjs": "rxjs", "web sockets": "websockets", "web socket": "websockets",
                 "rest": "rest api", "golang": "go", "k8s": "kubernetes", "google cloud": "gcp", "google cloud platform": "gcp", "microsoft azure": "azure",
                 "vue.js": "vue", "vuejs": "vue", "rails": "ruby on rails", "csharp": "c#", "c sharp": "c#", "dotnet": ".net", "dot net": ".net", "net": ".net", ".net core": ".net", "net core": ".net", "restful api": "rest api", "restful apis": "rest api", "rest apis": "rest api"}
_TECH_TRAIL_RX = re.compile(r"\s+(development|developer|engineering|programming|framework|library|language|experience|professionally|commercially|"
                            r"in production|production|environments?|projects?|applications?|apps?|stack|ecosystem|products?|services|technologies|tools|software|focused)$")
_TECH_GENERIC_RX = re.compile(r"^(professional|software|total|overall|relevant|work|working|commercial|industry|engineering|development|web|hands|active|relevant|practical|real-world|industry|commercial)\b")
_SPONSOR_RX = re.compile(r"\b(sponsor\w*|visa|immigration|require|need|permit)\b", re.I)
_WA_COUNTRY = r"(?:the\s+)?(?P<c>[a-z.,' -]+?)"
_WA_TEMPLATE_RXS = tuple(re.compile(t) for t in (
    r"(?:are|do)\s+you\s+(?:currently\s+)?(?:legally\s+)?(?:authori[sz]ed|eligible|permitted|entitled)\s+to\s+(?:work|be\s+employed)\s+in\s+" + _WA_COUNTRY + r"(?:\s+without\s+(?:any\s+)?restrictions)?",
    r"do\s+you\s+(?:(?:currently|currenlty)\s+)?have\s+(?:the\s+)?(?:legal\s+)?(?:work\s+)?authori[sz]ation\s+to\s+work\s+in\s+" + _WA_COUNTRY,
    r"do\s+you\s+have\s+(?:the\s+)?(?:legal\s+)?right\s+to\s+work\s+in\s+" + _WA_COUNTRY,
    r"(?:are\s+you\s+)?(?:legally\s+)?(?:authori[sz]ed|eligible)\s+to\s+(?:work|be\s+employed)\s+in\s+" + _WA_COUNTRY,
))
_WA_REFUSE_RX = re.compile(r"\b(not|never|ever|denied|revoked|other\s+than|outside|except|anyone|household|previously|were|require[sd]?|need|sponsor\w*|visa|permit|another)\b|n't", re.I)


def _num_text(n):
    n = round(float(n), 2)
    return str(int(n)) if n == int(n) else ("%.2f" % n).rstrip("0").rstrip(".")


_DOMAIN_WORD_RX = re.compile(r"\b(full|front|back)[\s-]+(stack|end)\b", re.I)


def _norm_tech(t):
    t = re.sub(r"\s+", " ", str(t).strip().lower()).rstrip(" .,;:!?*").lstrip(" ,;:!?*")
    if not t.startswith(".net"):
        t = t.lstrip(" .,;:!?*")
    return _TECH_ALIASES.get(t, t)


_SWIFT_NETWORK_RX = re.compile(r"\bSWIFT\b")


def _facts_for_wording(label, options, facts):
    """"SWIFT" in capitals (in a text that is not all capitals) is the bank payments network, not the programming language: for such a field
    the language is taken out of the facts and nothing is denied."""
    text = " ".join([str(label)] + [str(o) for o in options])
    if not _SWIFT_NETWORK_RX.search(text) or text.isupper() or not facts:
        return facts
    out = dict(facts, skills_complete=False)
    if isinstance(facts.get("skill_years"), dict):
        out["skill_years"] = {k: v for k, v in facts["skill_years"].items() if _norm_tech(k) != "swift"}
    if isinstance(facts.get("skills"), list):
        out["skills"] = [e for e in facts["skills"] if _norm_tech(e.get("name") if isinstance(e, dict) else e) != "swift"]
    out["_cv_techs"] = [t for t in facts.get("_cv_techs") or [] if t != "swift"]
    return out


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


_UNSURE_RX = re.compile(r"^(not\s+sure|unsure|maybe|n/?a|not\s+applicable|i\s+(do\s?n.?t|don.?t)\s+know)$", re.I)


def _yn_option(o):
    t = str(o).strip().lower()
    return t in YES_NO or bool(DECLINE_RX.search(t)) or bool(_UNSURE_RX.match(t))


def _is_yes_no(nl, options):
    if options:
        return len(options) >= 2 and all(_yn_option(o) for o in options)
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
        if c != ccy and ccy not in _CCY_SHARED.get(c, ()):
            return ("unknown", "expected_salary:%s" % c, "the field is in %s but the profile amount is in %s" % (c, ccy))
    if _LOCAL_CCY_RX.search(label):
        return ("unknown", "expected_salary:local_currency", "the field asks for another currency than the profile amount (%s) without naming it" % ccy)
    basis = str(comp.get("basis") or "").lower()
    if (_NET_PAY_RX.search(text) and basis != "net") or (_GROSS_PAY_RX.search(text) and basis == "net"):
        return ("unknown", "expected_salary:net", "the field asks for pay %s tax, which the profile amount does not say" % ("before" if basis == "net" else "after"))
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


_NOW_WORDS_RX = re.compile(r"(?:immediately|immediate|now|asap|right\s+away|none|no\s+notice|n/a|available\s+now|available\s+immediately)\.?")
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y")


def _availability_date(v):
    """ISO date for a stated availability: 'immediately/now/none/asap' is today, a parsable date is itself (never in the past); else None."""
    v = str(v).strip()
    if _NOW_WORDS_RX.fullmatch(v.lower()):
        return _today().isoformat()
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.datetime.strptime(v, fmt).date()
        except ValueError:
            continue
        return max(d, _today()).isoformat()
    m = _YM_RX.match(v)
    if m:
        return max(datetime.date(int(m.group(1)), int(m.group(2)), 1), _today()).isoformat()
    return None


_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}


def _notice_days(v):
    """Stated notice as a number of days: none/immediately = 0, '2 weeks', '1 month', '30 days'; else None."""
    v = str(v).strip().lower()
    if _NOW_WORDS_RX.fullmatch(v):
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(day|week|month)s?", v)
    return int(float(m.group(1)) * _UNIT_DAYS[m.group(2)]) if m else None


def _notice_range(opt):
    """(low, high) days an option covers: 'Immediately', 'Less than 2 weeks', 'Up to 4 weeks', '5-8 weeks', '1 month', '3+ months'; else None."""
    o = re.sub(r"\s+", " ", str(opt).strip().lower()).rstrip(".")
    # "Immediately (0 days)", "Immediately / 0 days": both halves must say the same
    m = re.fullmatch(r"(.+?)\s*(?:\((.+)\)|/\s*(.+))", o)
    if m and "(" not in m.group(1) and "/" not in m.group(1):
        a, b = _notice_range(m.group(1)), _notice_range(m.group(2) or m.group(3))
        return a if a is not None and a == b else None
    if re.fullmatch(r"(immediate(ly)?|now|asap|none|no notice( period)?|immediate start|immediately available|"
                    r"(i am |i'm |i can start |can start )?available (now|immediately|to start immediately)|(i can )?start immediately)", o):
        return (0, 0)
    u = r"(day|week|month)s?"
    m = re.fullmatch(r"(\d+)\s*" + u + r" or (?:less|fewer)", o)
    if m:
        return (0, int(m.group(1)) * _UNIT_DAYS[m.group(2)])
    m = re.fullmatch(r"(?:less than|under|fewer than|<)\s*(\d+)\s*" + u, o)
    if m:
        return (0, int(m.group(1)) * _UNIT_DAYS[m.group(2)] - 1)
    m = re.fullmatch(r"(?:up to|within|max(?:imum)?(?: of)?|<=)\s*(\d+)\s*" + u, o)
    if m:
        return (0, int(m.group(1)) * _UNIT_DAYS[m.group(2)])
    m = re.fullmatch(r"(\d+)\s*(?:-|to|\u2013)\s*(\d+)\s*" + u, o)
    if m:
        k = _UNIT_DAYS[m.group(3)]
        return (int(m.group(1)) * k, int(m.group(2)) * k)
    m = re.fullmatch(r"(?:(?:more than|over|at least|>)\s*(\d+)|(\d+)\s*\+)\s*" + u, o)
    if m:
        return (int(m.group(1) or m.group(2)) * _UNIT_DAYS[m.group(3)] + (1 if m.group(1) and o.startswith(("more", "over", ">")) else 0), 10 ** 6)
    m = re.fullmatch(r"(\d+)\s*" + u, o)
    if m:
        d = int(m.group(1)) * _UNIT_DAYS[m.group(2)]
        return (d, d)
    return None


def _pick_notice_bucket(value, options):
    """The one option whose range contains the stated notice (the narrowest when several do; a tie stays unknown)."""
    d = _notice_days(value)
    if d is None:
        return None
    hits = []
    for o in options or []:
        r = _notice_range(o)
        if r and r[0] <= d <= r[1]:
            hits.append((r[1] - r[0], o))
    if not hits:
        return None
    hits.sort(key=lambda t: t[0])
    return hits[0][1] if len(hits) == 1 or hits[0][0] < hits[1][0] else None


def _fact_availability(nl, facts, kind=None):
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
    if kind == "date":
        iso = _availability_date(v)
        return ("value", iso) if iso else ("unknown", "availability_notice", "the stated availability is not a date")
    return ("value", v.strip())


_DOMAIN_SKILLS = ("frontend", "fullstack", "backend", "devops", "mobile")
_SOFTWARE_YEARS_RX = re.compile(r"\b(software|programm\w*|development|developers?|coding|engineer(?:s|ing)?|web)\b")


def _software_candidate(profile):
    """Whether the profile's years of experience are software years: a software role is searched for, or a software job title is on the CV."""
    named, _src = rolesmod.profile_roles(profile)
    if named:
        return any(rolesmod.SOFTWARE_RX.search(r) for r in named)
    facts = profile.get("facts") if isinstance(profile.get("facts"), dict) else {}
    cr = facts.get("current_role") if isinstance(facts.get("current_role"), dict) else {}
    titles = [_s_str(e.get("title")) for e in profile.get("experience") or [] if isinstance(e, dict)] + [_s_str(cr.get("title"))]
    titles = [t for t in titles if t]
    return not titles or any(rolesmod.SOFTWARE_RX.search(t) for t in titles)


def _total_years(nl, facts):
    """The candidate's total years when they answer this wording: "years of software development" only for a software candidate."""
    if facts.get("_software") is False and _SOFTWARE_YEARS_RX.search(nl):
        return None
    return finite_number(facts.get("_total_years"))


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


# "How many years of professional backend engineering experience do you have?": a domain (not a technology) as the whole question
_DOMAIN_ALT = r"(?P<d>back[\s-]?end|front[\s-]?end|full[\s-]?stack|dev[\s-]?ops)"
_DOMAIN_YEARS_RX = re.compile(r"(?:how\s+many\s+)?years\s+of\s+(?:professional\s+)?" + _DOMAIN_ALT
                              + r"(?:\s+(?:software\s+)?(?:engineering|development))?\s+experience(?:\s+do\s+you\s+have)?")
# "Do you have 2+ years of experience as a Full-Stack Developer?" / "... 3+ years of professional backend engineering experience?"
_DOMAIN_THRESH_RXS = (
    re.compile(r"do\s+you\s+have\s+(?:at\s+least\s+)?(?P<n>\d+(?:\.\d+)?)\s*\+?\s*(?:or\s+more\s+)?years?\s+of\s+(?:professional\s+)?experience\s+as\s+an?\s+"
               + _DOMAIN_ALT + r"\s+(?:software\s+)?(?:developer|engineer)"),
    re.compile(r"do\s+you\s+have\s+(?:at\s+least\s+)?(?P<n>\d+(?:\.\d+)?)\s*\+?\s*(?:or\s+more\s+)?years?\s+of\s+(?:professional\s+)?" + _DOMAIN_ALT
               + r"(?:\s+(?:software\s+)?(?:engineering|development))?\s+experience"),
)


def _domain_key(d):
    return re.sub(r"[\s-]", "", d)


def _fact_domain_years(nl, facts):
    """The stated years for a domain question whose whole wording is understood, else None."""
    m = _DOMAIN_YEARS_RX.fullmatch(nl)
    if not m:
        return None
    key = _domain_key(m.group("d"))
    v = _skill_map(facts).get(key)
    if isinstance(v, bool) or not isinstance(v, NUM_TYPES):
        return ("unknown", "skill_years:" + key, "no years recorded for %s in facts.skill_years" % key)
    return ("value", _num_text(v))


def _fact_domain_threshold(nl, facts):
    """Yes when the stated domain years reach the asked number; anything else None (never No)."""
    for rx in _DOMAIN_THRESH_RXS:
        m = rx.fullmatch(nl)
        if m:
            v = _skill_map(facts).get(_domain_key(m.group("d")))
            if isinstance(v, NUM_TYPES) and not isinstance(v, bool) and v >= float(m.group("n")):
                return ("value", "Yes")
            return None
    return None


def _fact_skill_years(nl, facts):
    dom = _fact_domain_years(nl, facts)
    if dom:
        return dom
    sy = facts.get("skill_years")
    if not isinstance(sy, dict):
        sy = {}  # still key the question per technology, so the user is asked "years of React?" rather than a generic question
    skills = {k: v for k, v in _skill_map(facts).items() if v is not None}
    techs = _label_techs(nl)
    if not techs and _TOTAL_YEARS_RX.fullmatch(nl):
        ty = _total_years(nl, facts)
        if ty is not None:
            return ("value", _num_text(ty))
    if not techs:
        return ("unknown", "years_experience_technology", "technology not recognised in the label")
    if len(techs) > 1:
        ys = [skills.get(t) for t in techs]
        if (not re.search(r"\bor\b|/|\b(including|such\s+as|e\.?g|especially|particularly|and/or|each)\b", nl) and re.search(r"\b(and|&)\b|,", nl)
                and all(isinstance(y, NUM_TYPES) and not isinstance(y, bool) for y in ys)):
            return ("value", _num_text(min(ys)))  # "years with React and Next.js": the smaller figure holds for both
        return ("unknown", "skill_years:" + "+".join(techs), "several technologies in one field")
    v = skills.get(techs[0])
    if isinstance(v, bool) or not isinstance(v, NUM_TYPES):
        return ("unknown", "skill_years:" + techs[0], "no years recorded for %s in facts.skill_years" % techs[0])
    return ("value", _num_text(v))


_THRESH_RX = re.compile(r"(?P<q>at\s+least|a\s+minimum\s+of|minimum(?:\s+of)?|more\s+than|over)?\s*(\d+(?:\.\d+)?)\s*(\+)?\s*(?:or\s+more\s+)?(?:years?|yrs?)\b")
_THRESH_GENERIC_RX = re.compile(
    r"(?:do\s+you\s+(?:have|possess)|have\s+you\s+(?:got\s+|had\s+)?)\s*(?:at\s+least\s+|a\s+minimum\s+of\s+|more\s+than\s+|over\s+)?\d+(?:\.\d+)?\s*\+?\s*(?:or\s+more\s+)?(?:years?|yrs?)"
    r"(?:\s+of)?\s+(?:(?:professional|relevant|total|overall|work(?:ing)?|commercial|industry|software(?:\s+(?:engineering|development))?)\s+)*experience"
    r"(?:\s+(?:in|as)\s+(?:a\s+)?(?:software\s+(?:engineer(?:ing)?|developer|development)|the\s+industry))?")


def _fact_skill_threshold(nl, facts):
    """Yes/no "do you have N+ years of experience in X": Yes iff the derived years reach N; anything else stays unknown (never No)."""
    if not re.match(r"(?:do|have)\s+you\b", nl):
        return None
    dom = _fact_domain_threshold(nl, facts)
    if dom:
        return dom
    m = _THRESH_RX.search(nl)
    if not m:
        return None
    need = float(m.group(2))
    strict = bool(m.group("q")) and m.group("q").split()[0] in ("more", "over") and not m.group(3)
    ge = (lambda y: y > need) if strict else (lambda y: y >= need)
    if re.search(r"\b(manag|lead|led|supervis|mentor)\w*", nl):
        return None
    techs = _label_techs(nl)
    skills = _skill_map(facts)
    if not techs:
        ty = _total_years(nl, facts)
        if ty is not None and _THRESH_GENERIC_RX.fullmatch(nl):
            return ("value", "Yes") if ge(ty) else None
        return None
    has_or = bool(re.search(r"\bor\b|/", nl))
    has_and = bool(re.search(r"\band\b|&|,", nl))
    if has_or and has_and:
        return None
    ys = [skills.get(t) for t in techs]
    ys = [y for y in ys]
    if has_or or len(techs) == 1:
        return ("value", "Yes") if any(y is not None and ge(y) for y in ys) else None
    return ("value", "Yes") if all(y is not None and ge(y) for y in ys) else None


def _skill_names(facts):
    return {k for k, y in _skill_map(facts).items() if k not in _DOMAIN_SKILLS and y != 0}  # "0 years" says the candidate does not know it


def _skill_mention_rx(name):
    forms = {re.escape(name)}
    for alias, target in _TECH_ALIASES.items():
        if target == name and alias not in ("ts", "js", "rest"):
            forms.add(re.escape(alias))
    return r"(?<![a-z0-9.+#])(?:%s)(?![a-z0-9+#])(?!\.[a-z0-9])(?!-[a-z])" % "|".join(sorted(forms, key=len, reverse=True))


_CAP_HEAD = (r"(?:do you have|have you (?:got|had)|have you (?:used|worked with|built with)|"
             r"are you (?:experienced|proficient|familiar) with)")
_CAP_MID = r"(?: (?:any|professional|hands-on|solid|strong))*(?: (?:experience|expertise))?(?: (?:with|using|in|building with))?"
_CAP_TAIL = r"(?: (?:applications|apps|development|projects))?(?: in production)?"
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


# Names a candidate meets on a form that registry/countries.json does not carry (native spellings, short forms).
_NATIVE_COUNTRY_NAMES = {"usa": "US", "deutschland": "DE", "brasil": "BR", "nippon": "JP", "nihon": "JP", "bharat": "IN", "espana": "ES", "italia": "IT",
                         "osterreich": "AT", "schweiz": "CH", "suisse": "CH", "nederland": "NL", "belgie": "BE", "belgique": "BE", "polska": "PL",
                         "sverige": "SE", "norge": "NO", "danmark": "DK", "suomi": "FI", "hellas": "GR", "eire": "IE", "mexico": "MX", "republica dominicana": "DO"}


def _cbn(raw):
    """country_by_name plus the native spellings above ("Deutschland", "Brasil", "USA")."""
    iso = country_by_name(raw)
    if iso:
        return iso
    k = re.sub(r"[^a-z ]+", "", unicodedata.normalize("NFKD", str(raw).strip().lower()).encode("ascii", "ignore").decode("ascii")).strip()
    return _NATIVE_COUNTRY_NAMES.get(re.sub(r"^the ", "", k), "")


def _listed_countries(wa):
    """ISO2 set of facts.work_authorization.countries: codes or names in any case ("uk", "U.S.", "Germany"); "EU"/"EEA" cover their members."""
    out = set()
    for c in as_list((wa or {}).get("countries") if isinstance(wa, dict) else None):
        u = str(c).strip().upper()
        if u in ("EU", "EUROPEAN UNION"):
            out |= EU27
        elif u in ("EEA", "EUROPEAN ECONOMIC AREA"):
            out |= EEA
        elif u:
            out.add(country_iso2(c) or _cbn(c) or u)
    return out


def _is_state_and_country(text):
    """"Georgia": a US state and a country. Which one a form means is not decided from the name."""
    k = re.sub(r"^the\s+", "", re.sub(r"\s+", " ", str(text)).strip().lower())
    return k in _US_STATES and bool(_cbn(k))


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
            iso = _cbn(" ".join(chunk))
            if iso:
                found.add(iso)
            if iso or (n > 1 and " ".join(chunk).lower() in _US_STATES):  # "New Mexico" is not Mexico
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
    if _is_state_and_country(text):
        return None
    iso = _cbn(text)
    if iso:
        return iso
    if re.fullmatch(r"u\.?s\.?(a\.?)?", text) and re.search(r"\bU\.?S\.?(A\.?)?(?![a-z])", label):
        return "US"
    return None


# "Any employer" / "without restrictions" / "now or in the future require sponsorship" is certain for a citizen or a permanent resident. A dated or
# employer-bound permit says something else about the future, whatever it allows today.
_SETTLED_RX = re.compile(r"\b(?:citizen(?:ship)?|national|permanent\s+(?:residen\w*|right)|green\s+card|indefinite\s+leave|ilr|settled|settlement)\b", re.I)
_NOT_SETTLED_RX = re.compile(r"\b(?:not|non|pre|until|expir\w*|pending|appl(?:y|ied|ying|ication)|awaiting|temporary|limited)\b", re.I)
_UNRESTRICTED_RX = re.compile(r"\b(?:any|every|all)\s+(?:[a-z]+\s+)?employers?\b|\b(?:restrictions?|limitations?|conditions?)\b|\bunrestricted\b")
_FUTURE_RX = re.compile(r"\bfuture\b|\bsomeday\b|\bever\b|\bat\s+any\s+(?:point|time)\b|\blater\b|\beventually\b")


_PERMIT_WHY = ("your stated status is a permit, not citizenship or permanent residence: answer work_auth_sponsorship_later (will you ever need an employer "
               "to sponsor you there?)")


def _settled(facts, iso):
    """True when the candidate is a citizen or permanent resident of ``iso``, or stated no status at all (the list of countries then stands alone)."""
    wa = facts.get("work_authorization") or {}
    st = wa.get("status") if isinstance(wa.get("status"), str) else ""
    if iso and iso == _nationality_iso(facts.get("nationality")):
        return True
    if not st.strip():
        return wa.get("sponsorship_later") is not True
    return bool(_SETTLED_RX.search(st)) and not _NOT_SETTLED_RX.search(st)


def _needs_sponsorship(nl, facts, iso):
    """("value", "Yes"/"No") for "do you (now or in the future) need sponsorship in ``iso``", a country the candidate is authorised in; None = ask."""
    wa = facts.get("work_authorization") or {}
    later = wa.get("sponsorship_later")
    if iso == _nationality_iso(facts.get("nationality")) or later is False or (later is None and _settled(facts, iso)):
        return ("value", "No")
    others = _listed_countries(wa) - {_nationality_iso(facts.get("nationality"))}
    return ("value", "Yes") if later is True and len(others) == 1 and _FUTURE_RX.search(nl) else None  # several permits: which one ends is not stated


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
    listed = _listed_countries(wa)
    ctext = m.group("c").strip()
    if _HOME_COUNTRY_RX.fullmatch(ctext):
        home = _home_iso(profile)
        found = {home} if home else set()
    else:
        iso = _single_country(ctext, label)
        found = {iso} if iso else set()
    if len(found) == 1 and next(iter(found)) in listed:
        if _UNRESTRICTED_RX.search(nl) and not _settled(facts, next(iter(found))):
            return ("unknown", "work_authorization", _PERMIT_WHY)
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


_WORLDWIDE_RX = re.compile(r"(?:fully\s+|100%\s+)?(?:remote|worldwide|anywhere|global(?:ly)?|international)(?:\s*\(?(?:worldwide|anywhere|global)\)?)?", re.I)


def _worldwide_or_missing_country(form):
    """True when the vacancy states no location at all, or only "Remote" / "Worldwide" / "Anywhere" (no country, no region)."""
    vals = [str((form or {}).get(k) or "").strip() for k in ("country", "job_country")]
    return all(not v or _WORLDWIDE_RX.fullmatch(v) for v in vals)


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
    if c1 and c1 == c2 and c1 in _listed_countries(wa) and (_settled(facts, c1) or not _UNRESTRICTED_RX.search(nl)):
        return ("value", "Yes")
    return ("unknown", "work_authorization", "citizenship is only answered when the named country is in facts.work_authorization.countries")


_OVER18_RX = re.compile(
    r"(?:(?:do\s+you\s+)?confirm\s+(?:that\s+)?you\s+are|(?:are|am)\s+you|you\s+are)\s+(?:currently\s+)?"
    r"(?:(?:at\s+least|over|above|older\s+than|more\s+than)\s+(?:the\s+age\s+of\s+)?(?:18|eighteen)(?:\s+years?(?:\s+(?:old|of\s+age))?)?"
    r"|(?:18|eighteen)(?:\+|\s+(?:years?\s+(?:old|of\s+age)\s+)?or\s+(?:older|over|above))(?:\s+years?(?:\s+(?:old|of\s+age))?)?"
    r"|(?:of\s+)?legal\s+(?:working\s+)?age)")

_SP_COUNTRY = r"(?:\s+(?:(?:to\s+(?:remain|continue\s+working|work)\s+)?in\s+(?:the\s+)?|(?=where\s+you\s))(?P<c>[a-z0-9.,' -]+?))?"
_SP_WHEN = (r"(?:\s*,?\s*(?:either\s+)?now\s*,?\s+or\s+(?:at\s+any\s*(?:point|time)\s+|any\s*time\s+)?in\s+the\s+futur(?:e)?"
            r"|\s+to\s+obtain\s+or\s+extend\s+(?:your\s+)?work\s+authori[sz]ation)?")
_SP_VISA = r"(?:\s+(?:a\s+|an\s+)?(?:work\s+|employment\s+)?(?:h-?1b\s+)?(?:visa|permit|green\s+card))"
_SP_TEMPLATE_RXS = tuple(re.compile(t) for t in (
    r"(?:if\s+hired,?\s+)?(?:(?:do|will)\s+you\s+(?:currently\s+|now\s+|now\s+or\s+(?:at\s+any\s+(?:point|time)\s+)?in\s+the\s+future\s+)?|do\s+you\s+now,?\s+or\s+will\s+you\s+(?:at\s+any\s+(?:point|time)\s+)?in\s+the\s+future,?\s+)"
    r"(?:require|need)\s+(?:visa\s+|work\s+visa\s+|employment\s+visa\s+|immigration\s+|h-?1b\s+(?:visa\s+)?)?"
    r"sponsorship(?:\s+to\s+work|\s+for\s+employment(?:\s+authori[sz]ation)?|\s+to\s+be\s+employed|\s+for" + _SP_VISA + r"(?:\s+status)?)?" + _SP_COUNTRY + r"(?:\s+\([^)]*\))?" + _SP_WHEN,
    r"(?:are\s+you|will\s+you\s+be)\s+(?:currently\s+|now\s+)?(?:requiring|in\s+need\s+of)\s+(?:visa\s+)?sponsorship(?:\s+to\s+work)?" + _SP_COUNTRY
    + r"(?:\s+\([^)]*\))?",
))
_SP_HOME_RX = re.compile(r"your\s+(?:own\s+)?(?:current\s+|home\s+)?(?:location|country|region)|(?:the\s+)?(?:current|home)\s+(?:location|country|region)|"
                         r"(?:(?:your|the)\s+)?country\s+of\s+(?:current\s+|legal\s+)?residence|"
                         r"(?:(?:your|the)\s+)?country\s+(?:where|in\s+which)\s+you\s+(?:currently\s+)?(?:live|reside|are\s+(?:based|located))|"
                         r"(?:(?:your|the)\s+)?country\s+you\s+(?:currently\s+)?(?:live|reside)\s+in|where\s+you\s+(?:currently\s+)?(?:live|reside|are\s+(?:based|located))")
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
    listed = _listed_countries(wa)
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
        # needed only where the candidate is authorised; anywhere else it is needed.
        jc = _job_country_iso(form)
        if not jc:
            # No job country, or only "Remote" / "Worldwide" (policy 2026-12-18): the role is done from where the candidate lives, so the
            # answer is the one for the home country, and only for the bare template wording (a parenthetical such as "(US roles only)"
            # is a qualifier the template cannot read, so it stays with the user).
            # A named region ("Europe", "EU", "Americas") may require living there, so it stays with the user too.
            home = _home_iso(profile)
            if "(" in nl or not home or home not in listed or not _worldwide_or_missing_country(form):
                return None
            return _needs_sponsorship(nl, facts, home)
        found = {jc}
    iso = next(iter(found))
    return _needs_sponsorship(nl, facts, iso) if iso in listed else ("value", "Yes")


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
    if not re.fullmatch(r"(?:(?:what|which)\s+(?:is|was)\s+)?(?:(?:your|the|my)\s+)?(?:current\s+)?(nysc|national\s+youth\s+service(\s+corps)?(\s*\(nysc\))?)(\s+completion)?\s+status(\s*\([^)]*\))?", _lead(nl)):
        return miss  # only a status question; "NYSC certificate number", "Year of NYSC completion" are other facts
    if not options:
        return ("value", _NYSC_WORDS[status])
    picked = _pick_option(_NYSC_WORDS[status], options)
    if picked is None:
        hits = [o for o in options if _NYSC_OPTION_RXS[status].search(str(o))]
        if status == "completed":
            hits = [o for o in hits if not _NYSC_OPTION_RXS["not_completed"].search(str(o))]
        picked = hits[0] if len(hits) == 1 else None
        if status == "not_completed" and any(re.search(r"ongoing|serving|in\s+progress|current", str(o), re.I) for o in options):
            picked = None  # "not completed" cannot tell serving from yet-to-serve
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
    r"(do|are) you (currently )?(have )?(legally )?(the )?(legal )?(authori[sz]ation|authori[sz]ed|right|permission|eligible|permitted) to (work|be employed) in "
    r"(your (current |home )?country( of residence)?|the country (where|in which) you (currently )?(are |live|reside)(currently )?(located|based|living|residing)?( in)?"
    r"|the (location|place|city) (where )?you (currently )?(live|reside)( in)?)"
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
        return None if yes_no else (_salary_unit_answer(nl, options, facts) or _fact_expected_salary(label, options, facts, form, kind))
    if cat == "availability_notice":
        return None if yes_no else _fact_availability(nl, facts, kind)
    if cat == "years_experience_technology":
        if yes_no:
            return _fact_skill_threshold(nl, facts) or _fact_skill_capability(label, nl, facts)
        return _fact_skill_years(nl, facts)
    if cat in ("work_authorization", "visa_sponsorship") and yes_no and _OWN_COUNTRY_AUTH_RX.fullmatch(nl):
        wa = facts.get("work_authorization") if isinstance(facts.get("work_authorization"), dict) else {}
        home = _home_iso(profile)
        if home and home in _listed_countries(wa):
            if "without" in nl and (_needs_sponsorship(nl, facts, home) or ("", ""))[1] != "No":
                return ("unknown", "work_authorization", _PERMIT_WHY)
            return ("value", "Yes")
    if cat == "work_authorization":
        r = _fact_citizen_or_authorized(label, nl, yes_no, facts) or _fact_work_authorization(label, nl, yes_no, facts, profile)
        if (r is None or r[0] != "value") and re.search(r"\bsponsor", nl):
            # "...sponsorship for employment authorization in <country>": a sponsorship question that the category patterns read as authorization
            r = _fact_visa_sponsorship(label, nl, yes_no, facts, form, profile) or r
        return r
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
    own = {_norm_tech(t) for t, y in (stated.get("skill_years") or {}).items() if isinstance(y, NUM_TYPES)} if isinstance(stated.get("skill_years"), dict) else set()
    if isinstance(sk, list):
        merged = dict(out.get("skill_years") or {})
        for e in sk:
            if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"].strip():
                y = e.get("years")
                if isinstance(y, NUM_TYPES) and not isinstance(y, bool) and y >= 0:
                    merged[_norm_tech(e["name"])] = y
                    own.add(_norm_tech(e["name"]))
        if merged:
            out["skill_years"] = merged
    ty = finite_number(profile.get("years_experience"))
    if ty is not None:
        out["_total_years"] = ty
    out["_software"] = _software_candidate(profile)
    out["_stated_years"] = sorted(own)  # years the user stated; the others come from CV dates and are only a lower bound
    exp = [e for e in profile.get("experience") or [] if isinstance(e, dict)]
    out["_cv_techs"] = sorted({_norm_tech(t.strip().lower()) for e in exp for t in e.get("technologies") or [] if isinstance(t, str) and t.strip()})
    out["_employers"] = [e["name"] for e in exp if isinstance(e.get("name"), str) and e["name"].strip()]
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

_P_FIRST = [r"(legal |given )?first name( \(legal\))?", r"given names?( ?\(s\))?", r"forename", r"given names?( ?\(s\))? ?- ?western script"]
_P_LAST = [r"(legal )?(last|family) name( \(legal\))?", r"surname", r"(last|family) name ?- ?western script"]
_P_PREFERRED = [r"preferred (first )?name"]
_P_FULL = [r"preferred (first ?(&|and) ?last|full) name", r"(full |legal |full legal |complete )?name", r"(candidate|applicant) name", r"(first and last|first & last) name", r"(please )?(state|enter|type|provide) (your )?(full )?(legal )?name", r"full (legal )?name \((legal|first name ?- ?last name|first and last)\)", r"(preferred )?first ?(&|and) ?(last name|surname)" r"name \(first and last\)",
           r"(first|given) name ?(&|and|\+|/) ?(last name|surname|family name)", r"name ?(&|and) ?surname"]
_P_EMAIL = [r"(personal |contact |primary )?e-?mail( address| id)?", r"(confirm|re-?enter|repeat|verify) (your )?e-?mail( address)?"]
_P_PHONE_CC = [r"(phone |mobile |telephone )?(number )?country (calling )?code", r"(phone )?dial(l)?ing code", r"phone prefix"]
_P_PHONE_NATIONAL = [r"(mobile |cell |contact )?(phone|mobile|telephone|cell ?phone|cell)( number| no\.?)?( \((mobile|cell)\))?\W*"
                     r"(without|excluding|no|do not include|don'?t include|omit|exclude)( the)? (country|international|dial(l)?ing) ?(code|prefix)\)?( please)?"]
_P_PHONE = [r"((mobile|cell|contact|primary|personal) )?(phone|mobile|telephone|cell ?phone|cell)( number| no\.?)?( \((mobile|cell|with country code|including country code)\))?",
            r"contact (phone )?(number|no\.?)", r"telephone phone", r"whatsapp( number)?", r"mobile phone( number)?", r"phone number (with|including) (the )?country code"]
_P_CITY = [r"(current |home )?city", r"city of residence", r"city \(current\)",
           r"(which|what) city (do you (currently )?(live|reside) in|are you (currently )?(based|located) in)"]
_P_STATE = [r"(current )?(state|province)( ?/ ?(province|region|state))?( of residence)?", r"(which|what) (state|province) (do you|will you be)( currently)? (working|residing|living|reside|live)(/(working|residing|living))?( in)?"]
_P_COUNTRY = [r"(current )?country( of residence)?", r"country \(current\)", r"residence country",
              r"(which|what) country (do you (currently )?(live|reside) in|are you (currently )?(based|located) in)",
              r"in which country do you (currently )?(live|reside)", r"country (where )?you (currently )?(live|reside)( in)?",
              r"(what is )?(your )?(current )?country of (current |legal )?residence", r"(what )?country (are you|do you) (currently )?(based|located|live|reside)( in)?", r"(select |please choose )?the country (in which|where) you (currently )?(live|reside|are (located|based))( in)?",
              r"please choose the country in which you (are|will be) (located|based)( if hired( by [^?]{1,40})?)?", r"what country are you based in",
              r"(which |what |in which )?country (do you|are you|will you|would you) (currently )?(be )?(live|living|reside|residing|based|located|work|working) (in|from)",
              r"home country",
              r"(considering[^,]*, ?|since[^,]*, ?)?(from |in )?(which|what) country (will|would|do|are|can) you (currently )?(be )?"
              r"(work|working|live|living|reside|residing|based|located|working from|work from)( (in|from))?"]
_P_LOCATION = [r"(what is )?(your )?current (working )?location", r"(please enter )?current working location", r"(current |home )?location", r"location \(city(,| and) country\)", r"location \(city ?/ ?country\)", r"location \(city\)",
               r"city(,| and) country", r"(current )?city(,| and|/)? ?country", r"current city and country",
               r"where are you (currently )?(based|located)", r"where do you (currently )?(live|reside)",
               r"where (are you|do you) (currently )?(based|located|live|living|reside|residing)( currently)?( \([^)]*\))?"]
_P_CITY_STATE = [r"city,? ?(and|&)? ?state( ?/ ?region)?", r"location \((current )?city,? ?(and|&)? ?state\)", r"(current )?location \((current )?city,? ?(and|&)? ?state\)", r"where are you located \(city ?(&|and) ?state\)",
                 r"(what )?city and state (do you (currently )?(reside|live)( in)?|that you are based out of)", r"if remote, what city ?/ ?state will you be working from", r"location \(city, state\)"]
_P_WORK_FROM = [r"(what )?(location|country) (do you|will you) (intend|plan) to work (from|in)", r"from where do you (intend|plan) to work", r"anticipated work location( \(city, country\))?",
                r"(what is )?the country which you would be working from( if offered the role)?", r"considering this is a remote role, from which country will you be working"]
_P_LOC_MODE = [r"where are you based\?? are you interested in (remote|hybrid)( or (hybrid|remote|on-?site))? work"]
_HAS_LINK_RX = {"github": "git ?hub", "linkedin": "linked ?in"}


def _has_link_patterns(have):
    """"Do you have a GitHub and LinkedIn profile?": yes only when every link it asks for is stored; one is enough for "or"."""
    tail = r" (address|profile|url|account)( to share)?"
    mine, every = "|".join(_HAS_LINK_RX[k] for k in have), "|".join(_HAS_LINK_RX.values())
    out = [r"do you have an? (%s)%s" % (mine, tail), r"do you have an? (%s) (and/or|or) (%s)%s" % (every, every, tail)]
    return out + ([r"do you have an? (%s) (and|&) (%s)%s" % (every, every, tail)] if len(have) == 2 else [])


_P_GRAD_YEAR = [r"(expected |anticipated )?(graduation|completion) year", r"year of (graduation|completion)", r"year (you )?graduated"]
_P_ADDRESS = [r"address line 1", r"(current |home |residential |street |mailing )?address( line 1)?", r"street address"]
_P_POSTAL = [r"(what is )?(your )?(current )?(postal|zip|post) ?code", r"zip ?/ ?postal code", r"postal ?/ ?zip code", r"zip"]
_P_TIMEZONE = [r"(current |primary |preferred |home )?time ?zone( \([^)]*\))?", r"(what|which) time ?zone are you (currently )?(in|based in|located in)",
               r"(what|which) time ?zone are you (currently |primarily |mainly )?(in|based in|located in|working from|working in)"]
_P_LINKEDIN = [r"(link to (your )?)?linked ?in( profile)?( url| link| address)?( ?- ?link)?( \([^)]*\))?", r"linked ?in profile url"]
_P_GITHUB = [r"(link to (your )?)?git ?hub( profile| account)?( url| link| address)?( ?- ?link)?", r"(link to (your )?)?git ?hub profile url", r"(please )?(provide|share) (a )?link to (your )?git ?lab or git ?hub( profile)?"]
_P_GITHUB_USER = [r"(your )?git ?hub (username|user ?name|handle)", r"git ?hub (username|handle)( \([^)]*\))?"]
_P_GITHUB_OR_PORTFOLIO = [r"(personal )?(website|web site|link|url|online presence)s? ?\((e\.?g\.?,? ?)?(git ?hub|git ?lab|stack ?overflow|linked ?in|portfolio|blog|personal)[^)]*\)",
                          r"(link to (your )?)?git ?hub ?(/|or|&|and/or) ?(a |your |personal )?(portfolio|website|personal site|personal website)( url| link| address)?",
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
_RELOCATE_PLAIN = r"(?!.*\b(expenses?|costs?|paid|within|without|immediately|days?|weeks?|months?|permanently)\b)"  # a condition is the candidate's call
# "If you are not based in A, B or C, are you willing to relocate to one of them?" asks about moving, not about where the candidate lives
_IF_NOT_THERE_RELOCATE = r"if you are not (currently )?(based |located |living )?in [^?]{2,80}, are you (open|willing) to relocat(e|ion)( to [^?]{2,80})?"
_P_RELOCATE = [r"(are you |would you be )?(willing|open) to relocat(e|ion)", r"willingness to relocate", _RELOCATE_PLAIN + r"(are you )?(open|willing) to relocat(e|ing|ion) to [^?]{2,80}", r"are you local to or willing to relocate",
               _RELOCATE_PLAIN + _IF_NOT_THERE_RELOCATE,
               _RELOCATE_PLAIN + r"if you [^,?]{3,80}, (are you |would you be )?(open|willing) to relocat(e|ion)( to [^?]{2,80})?"]
# lives there OR would move: true for anyone who relocates; somebody who does not may still live there, so it is never answered No
_P_LIVE_OR_RELOCATE = [r"do you (currently )?live( (there|in|at|near) [^?,]{2,60})?,? or are you (willing|open) to relocat(e|ing) to (the|this) (job|role|position)([\u2019']?s)? location"]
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
_P_DEGREE = [r"degree( name| title)?", r"(university )?major ?/ ?degree( attained)?"]
_P_FIELD = [r"field of study", r"discipline ?/ ?field of study", r"major", r"discipline", r"area of study", r"major ?/ ?field of study", r"field of study ?/ ?major"]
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
        # "Are you located in Georgia?" may mean the US state: only "Tbilisi, Georgia" is certain
        state_too = country.strip().lower() in _US_STATES
        names = "|".join(_ws_rx(n) for n in ((city,) if state_too else (country, city)) if n) or "(?!)"
        add("resides_in_home_country",
            [r"(do you|are you) (currently )?(reside|live|living|based|located|resident) (in|within) (%s)(, %s)?" % (names, _ws_rx(country))]
            + ([] if state_too else [r"(are you )?(currently )?(a )?resident (of|in) %s" % _ws_rx(country)]),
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
        pats = _P_YEARS if _software_candidate(profile) else [r"(?!.*\b(software|development|engineering)\b)(%s)" % p for p in _P_YEARS]
        add("years_experience_total", pats, _num_text(yrs), "profile: years of professional experience (generic total-years questions only)")

    wp = profile.get("work_preferences") if isinstance(profile.get("work_preferences"), dict) else {}
    for key, pk, pats, src in (("willing_to_relocate", "relocation", _P_RELOCATE, "work_preferences.relocation"),
                               ("open_to_remote", "fully_remote", _P_REMOTE, "work_preferences.fully_remote"),
                               ("open_to_hybrid", "hybrid", _P_HYBRID, "work_preferences.hybrid")):
        if isinstance(wp.get(pk), bool):
            add(key, pats + (_P_LIVE_OR_RELOCATE if pk == "relocation" and wp[pk] else []), "Yes" if wp[pk] else "No", src, boolean=True)

    edu_list = profile.get("education")
    edu_list = [e for e in edu_list if isinstance(e, dict)] if isinstance(edu_list, list) else []
    done = [e for e in edu_list if _finished(e)]
    ranked = sorted((e for e in done if _degree_level(e.get("qualification") or "")), key=lambda e: -_degree_level(e["qualification"])[1])
    edu = (ranked or done or edu_list or [{}])[0]
    qual, inst = _nonempty(edu.get("qualification")), _nonempty(edu.get("institution"))
    if qual:
        other = [e for e in done if e not in ranked and not re.search(r"certifi|boot\s?camp|course|nanodegree|training", str(e.get("qualification") or ""), re.I)]
        unranked = bool(ranked) and _degree_level(qual)[1] < 4 and bool(other)  # a qualification of unknown level could be the higher one
        if done and not unranked:  # a degree still being studied for is not the highest one obtained
            add("highest_education", _P_EDUCATION, "%s, %s" % (qual, inst) if inst else qual, "education")
        if done:
            add("degree", _P_DEGREE, qual, "education")
        field = _DEGREE_PREFIX_RX.sub("", qual, count=1).strip()
        if field and field != qual:
            add("field_of_study", _P_FIELD, field, "education")
    add("school", _P_SCHOOL, inst, "education")
    bachelors = [e for e in edu_list if _BACHELOR_PREFIX_RX.match(_nonempty(e.get("qualification")) or "")]
    for e in ([edu] if edu in bachelors or not bachelors else [edu, bachelors[0]]):
        year = e.get("year")
        if not isinstance(year, int) or isinstance(year, bool):
            continue
        who = []
        if e in bachelors and len(bachelors) == 1:
            who.append(r"bachelor'?s?( degree)?|bsc")
        here = _nonempty(e.get("institution"))
        if here and sum(1 for x in edu_list if _nonempty(x.get("institution")) == here) == 1:
            who.append(_ws_rx(here))
        if e is edu and done:
            who.append("highest (level of )?(education|degree|qualification)")
        if not who:
            continue
        w = "(%s)" % "|".join(who)
        add("graduation_year_bachelor" if e in bachelors or not bachelors else "graduation_year_highest",
            [w + r" (graduation|completion) year", w + r" year of (graduation|completion)",
             r"(graduation|completion) year \(%s\)" % w, r"year of (graduation|completion) \(%s\)" % w],
            str(year), "education (only labels that name the institution, the bachelor/BSc or the highest degree)")

    st = _nonempty(loc.get("state"))
    if city and st:
        add("city_state", _P_CITY_STATE, "%s, %s" % (city, st), "location.city + location.state")
    if display:
        add("work_from_location", _P_WORK_FROM, display, "location.display (a remote role is worked from home)")
        modes = [m for m, k in (("remote", "fully_remote"), ("hybrid", "hybrid")) if wp.get(k) is True]
        if len(modes) == 2:
            add("location_and_work_mode", _P_LOC_MODE, "Based in %s. Open to both remote and hybrid work." % display, "location + work_preferences")
    have = [k for k in _HAS_LINK_RX if _nonempty(links.get(k))]
    if have:
        add("has_profile_link", _has_link_patterns(have), "Yes", "links", boolean=True)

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
            r"^(?!%s$).*" % _IF_NOT_THERE_RELOCATE + r"\b(currently\s+)?(reside|live|living|based|located)\s+(in|within)\s+(the\s+)?(?!(%s)\b)[a-z]" % names,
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


@lru_cache(maxsize=1)
def _load_form_patterns():
    try:
        d = load_json_file(REPO_ROOT / "registry" / "form-patterns.json")
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    return {"version": d.get("version", 1),
            "unknown_patterns": [e for e in d.get("unknown_patterns") or [] if isinstance(e, dict)],
            "known_answers": [e for e in d.get("known_answers") or [] if isinstance(e, dict)]}


def default_form_patterns():
    """The generic form patterns shipped in registry/form-patterns.json: {"version", "unknown_patterns", "known_answers"}. Cached: never
    mutate the result. A profile's own unknown_patterns/known_answers are optional additions (see merged_unknown_patterns)."""
    return _load_form_patterns()


def merged_unknown_patterns(profile):
    """Shipped patterns in their shipped order, with the profile's own entries of the same category in front of them (so an old profile
    that still carries a full copy keeps its answers), profile-only categories before the shipped narrative entry, then the built-ins.
    A built-in applied_role goes first. Narrative stays last."""
    shipped = default_form_patterns()["unknown_patterns"]
    user = [e for e in (profile.get("unknown_patterns") or []) if isinstance(e, dict)]
    built = builtin_unknown_patterns(profile)
    first = [e for e in built if e["category"] == "applied_role"]
    shipped_cats = {e.get("category") for e in shipped}
    mine = {}
    for e in user:
        mine.setdefault(e.get("category"), []).append(e)
    own_only = [e for e in user if e.get("category") not in shipped_cats]
    out = []
    for d in shipped:
        cat = d.get("category")
        if cat == "narrative":
            out.extend(own_only)
        have = {p for e in mine.get(cat, []) for p in e.get("patterns") or []}
        out.extend(mine.get(cat, []))
        extra = [p for p in d.get("patterns") or [] if p not in have]
        if extra:
            out.append(dict(d, patterns=extra))
    if "narrative" not in shipped_cats:
        out.extend(own_only)
    return first + out + [e for e in built if e["category"] != "applied_role"]


def effective_known_answers(profile):
    """The profile's known_answers (optional) merged with the answers derived from the profile and the shipped defaults."""
    derived = derived_known_answers(profile)
    keys = {e.get("key") for e in derived}
    shipped = [dict(e, derived=True) for e in default_form_patterns()["known_answers"] if e.get("key") not in keys]
    return merge_known_answers(profile.get("known_answers", []), derived + shipped)


# ---------------------------------------------------------------- topic answers: whole-question templates over the stated facts
# Every helper returns ("value", text_or_list) | ("unknown", question_key, why) | None (= no fact applies, the field stays as it was).
# A template must match the WHOLE normalised question; negations, third parties and compound wording match nothing.
_LEAD_RX = re.compile(r"^(?:(?:please|kindly)\s+|(?:just\s+)?to\s+confirm\s*,?\s*|at\s+the\s+time\s+of\s+(?:application|applying)\s*,?\s*|"
                      r"if\s+(?:you\s+are\s+)?(?:hired|selected|offered(?:\s+the\s+(?:job|role|position))?|successful)\s*,?\s*)+")


def _lead(nl):
    return _LEAD_RX.sub("", nl).strip()


def _bool_fact(facts, key):
    v = (facts or {}).get(key)
    return v if isinstance(v, bool) else None


def _yn(v):
    return ("value", "Yes" if v else "No") if isinstance(v, bool) else None


def _today():
    m = _YM_RX.match(os.environ.get("JOBSEARCH_TODAY", ""))
    return datetime.date(int(m.group(1)), int(m.group(2)), 15) if m else datetime.date.today()


# ---- languages
_LANGS = ("english", "french", "german", "spanish", "portuguese", "italian", "dutch", "russian", "chinese", "mandarin", "cantonese", "japanese", "korean",
          "arabic", "hindi", "urdu", "bengali", "yoruba", "igbo", "hausa", "swahili", "turkish", "polish", "ukrainian", "greek", "hebrew", "thai",
          "vietnamese", "indonesian", "malay", "tagalog", "swedish", "norwegian", "danish", "finnish", "czech", "romanian", "hungarian", "afrikaans",
          "tamil", "telugu", "marathi", "punjabi", "persian", "farsi", "amharic", "zulu")
_LANG_ALIASES = {"farsi": "persian", "deutsch": "german", "francais": "french", "espanol": "spanish", "castilian": "spanish", "portugues": "portuguese", "italiano": "italian",
                 "nederlands": "dutch", "flemish": "dutch", "filipino": "tagalog", "bahasa": "indonesian", "polski": "polish", "svenska": "swedish", "norsk": "norwegian",
                 "dansk": "danish", "suomi": "finnish", "turkce": "turkish", "putonghua": "mandarin", "kiswahili": "swahili", "ivrit": "hebrew", "bangla": "bengali"}
# words that only narrow a language down ("Brazilian Portuguese", "English (British)"); any other extra word ("Swiss German") leaves it open
_LANG_QUALIFIERS = frozenset("""language brazilian european british american us uk canadian australian mexican latin castilian simplified traditional modern standard
international nigerian indian irish scottish native fluent indonesia egyptian levantine gulf msa and""".split())
# a listed language -> others its speaker may or may not mean
_LANG_NEAR = {"chinese": {"mandarin", "cantonese"}, "cantonese": {"chinese"}, "malay": {"indonesian"}, "indonesian": {"malay"}, "hindi": {"urdu"}, "urdu": {"hindi"}}
_LANG_ALT = "(?:%s)" % "|".join(sorted(_LANGS, key=len, reverse=True))
_LEVEL_WORDS = {"native": 6, "fluent": 5, "professional": 4, "intermediate": 3, "basic": 2}
_CEFR = {"a1": 1, "a2": 2, "b1": 3, "b2": 4, "c1": 5, "c2": 6}
_LEVEL_MODS = r"(?:(?:conversational|spoken|written|professional|current|business|overall|verbal)\s+)*"


def _lang_names(name):
    """(languages the listed name certainly means, languages it may mean): "Mandarin Chinese" -> both words, "Swiss German" -> maybe German."""
    t = unicodedata.normalize("NFKD", str(name).lower()).encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[a-z]+", t)
    found = {_LANG_ALIASES.get(w, w) for w in words if w in _LANGS or w in _LANG_ALIASES}
    extra = [w for w in words if w not in _LANGS and w not in _LANG_ALIASES and w not in _LANG_QUALIFIERS]
    if not found:
        return set(), {_LANG_ALIASES.get(l, l) for w in words for l in difflib.get_close_matches(w, _LANGS, n=2, cutoff=0.8)}  # "Portugese"
    if extra or (len(found) > 1 and found != {"mandarin", "chinese"}):
        return set(), found
    sure = found | ({"chinese"} if "mandarin" in found else set())
    return sure, set().union(*[_LANG_NEAR.get(f, set()) for f in found]) - sure


def _lang_state(langs, lang):
    """("known", entry) | ("maybe", None) | ("absent", None) for one language of a form over the listed ones."""
    lang = _LANG_ALIASES.get(lang, lang)
    names = [(e, _lang_names(e["name"])) for e in langs.values()]
    hit = next((e for e, (sure, _m) in names if lang in sure), None)
    if hit:
        return "known", hit
    return ("maybe", None) if any(lang in maybe for _e, (_s, maybe) in names) else ("absent", None)


def _languages(facts):
    out = {}
    for e in as_list((facts or {}).get("languages")):
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not e["name"].strip():
            continue
        rank = _CEFR.get(str(e.get("cefr") or "").strip().lower()) or _LEVEL_WORDS.get(str(e.get("level") or "").strip().lower())
        rating = e.get("rating_10")
        out[e["name"].strip().lower()] = {"name": e["name"].strip(), "rank": rank, "level": str(e.get("level") or "").strip().lower(),
                                          "cefr": str(e.get("cefr") or "").strip().upper(),
                                          "rating": rating if isinstance(rating, NUM_TYPES) and not isinstance(rating, bool) else None}
    return out


def _option_level(text):
    t = str(text).lower()
    m = re.search(r"\b([abc][12])\b", t)
    if m:
        return _CEFR[m.group(1)]
    if re.search(r"\b(none|no knowledge|do not speak|don.?t speak|not at all)\b", t):
        return 0
    if re.search(r"\b(?:not|non|isn.?t|less\s+than|below|never|cannot|can.?t)\b", t):
        return None  # "Not fluent", "Non-native"
    if re.search(r"native|bilingual|mother[- ]tongue|first language|mastery", t):
        return 6
    if re.search(r"upper[- ]intermediate", t):
        return 4
    if re.search(r"pre[- ]intermediate|elementary|beginner|basic|limited", t):
        return 2
    if re.search(r"fluen|advanced|proficient|full professional", t):
        return 5
    if re.search(r"professional|working proficiency", t):
        return 4
    if re.search(r"intermediate|conversational", t):
        return 3
    return None


def _pick_level_option(rank, options):
    scored = [(o, _option_level(o)) for o in options]
    ok = [(o, r) for o, r in scored if r is not None and 0 < r <= rank and rank - r <= 1]  # "Conversational" understates a native speaker
    if not ok:
        return None
    best = max(r for _o, r in ok)
    hits = [o for o, r in ok if r == best]
    return hits[0] if len(hits) == 1 else None


def _lang_in(text):
    found = [l for l in _LANGS if re.search(r"\b%s\b" % l, text)]
    return found[0] if len(found) == 1 else None


_FLUENT_RX = re.compile(r"(?P<v>are\s+you\s+(?:fluent|proficient|conversational)|do\s+you\s+speak|can\s+you\s+(?:speak|communicate|work|converse)|"
                        r"are\s+you\s+able\s+to\s+(?:speak|communicate|work))(?:\s*\([^)]*\))?(?:\s+(?:in|with))?\s+(?:the\s+)?(?P<l>%s)(?:\s+language)?(?:\s*\([^)]*\))?" % _LANG_ALT)
_LEVEL_Q_RXS = tuple(re.compile(t % (_LEVEL_MODS, _LANG_ALT)) for t in (
    r"(?:what\s+is\s+|how\s+would\s+you\s+(?:rate|describe)\s+)?(?:the\s+)?(?:(?:your|my)\s+)?%s(?P<l>%s)(?:\s+language)?(?:\s+(?:conversation|communication))?\s+(?:level|proficiency|fluency|skills?|ability)(?:\s+level)?(?:\s*\([^)]*\))?",
    r"(?:what\s+is\s+|how\s+would\s+you\s+rate\s+|please\s+rate\s+)(?:(?:your|my)\s+)?(?:level\s+of\s+|proficiency\s+(?:in|with)\s+)%s(?P<l>%s)(?:\s+language)?",
    r"(?:how\s+would\s+you\s+(?:rate|describe)\s+)(?:(?:your|my)\s+)?%s(?P<l>%s)(?:\s+language)?(?:\s+(?:fluency|proficiency|level))?",
))
# "Do you have advanced English proficiency (C1 or higher) in both written and spoken forms?": a stated CEFR minimum. The level word maps to CEFR
# as in the Cambridge / Council of Europe naming (C1 Advanced, B2 Upper Intermediate); the stricter of the two is the requirement.
_CEFR_WORD_RANK = {"advanced": 5, "upper intermediate": 4, "upper-intermediate": 4, "intermediate": 3}
_CEFR_Q_RX = re.compile(r"do\s+you\s+have\s+(?:an?\s+)?(?:(?P<w>advanced|upper[- ]intermediate|intermediate)\s+)?(?:level\s+of\s+)?(?P<l>%s)(?:\s+language)?"
                        r"(?:\s+(?:proficiency|level|skills?))?\s*\((?:cefr\s+)?(?:level\s+)?(?P<c>[abc][12])(?:\s+level)?\s+or\s+(?:higher|above|better)\)"
                        r"(?:\s+in\s+both\s+(?:written\s+and\s+spoken|spoken\s+and\s+written)(?:\s+forms?)?)?" % _LANG_ALT)
_SCALE_RX = re.compile(r"on\s+a\s+scale\s+(?:of|from)\s+(\d+)\s*(?:to|-|–)\s*(\d+)\b.*?\b(?:rate|rating)\b.*?\b(?P<l>%s)\b" % _LANG_ALT)
_WHICH_LANG_RX = re.compile(r"(?:which|what)\s+(?:other\s+|additional\s+|foreign\s+)?languages?\s*(?:\(s\))?\s+(?:do\s+you|can\s+you|are\s+you)\s+"
                            r"(?P<how>speak|work\s+in|fluent\s+in|know|communicate\s+in|proficient\s+in)(?:\s+(?:professionally|fluently|natively|currently))?"
                            r"(?:\s+at\s+a\s+(?:professional|fluent|native)\s+level)?")


def _lang_answer(label, nl, kind, options, yes_no, facts):
    langs = _languages(facts)
    if not langs and not (facts or {}).get("languages_complete"):
        return None
    complete = (facts or {}).get("languages_complete") is True
    core = re.sub(r"\s*\((?:select|check|choose)[^)]*\)", "", _lead(nl)).strip()
    # compound "English fluency is required, are you fluent in English? Which languages can you work in?"
    parts = [x.strip(" ?!.⚑⚐:") for x in re.split(r"\?", core) if x.strip(" ?!.⚑⚐:")]
    if len(parts) == 2 and not options:
        head = re.sub(r"^[^,?]*\b(?:required|essential|a\s+must)\b[^,?]*,\s*", "", parts[0])
        a, b = _lang_answer(head, head, "text", [], True, facts), _lang_answer(parts[1], parts[1], "text", [], False, facts)
        if a and b and a[0] == b[0] == "value" and a[1] == "Yes":
            return ("value", "Yes. Languages I can work in: %s" % b[1])
        return None
    m = _CEFR_Q_RX.fullmatch(core)
    if m:
        # Yes only from a stated CEFR level (facts.languages[].cefr) that meets the asked one; anything else is the candidate's call
        e = _lang_state(langs, m.group("l"))[1]
        have = _CEFR.get(e["cefr"].lower()) if e and e["cefr"] else None
        need = max(_CEFR[m.group("c")], _CEFR_WORD_RANK.get(m.group("w") or "", 0))
        return ("value", "Yes") if yes_no and have is not None and have >= need else None
    m = _FLUENT_RX.fullmatch(core)
    if m and yes_no:
        lang = m.group("l")
        need = 5 if "fluent" in m.group("v") else 4 if re.search(r"proficient|work", m.group("v")) else 3
        st, e = _lang_state(langs, lang)
        if e is None:
            return ("value", "No") if complete and st == "absent" else None
        if e["rank"] is None:
            return None
        if e["rank"] >= need:
            return ("value", "Yes")
        # one level short ("professional" for "fluent", "basic" for "do you speak") is the candidate's call
        return ("value", "No") if e["rank"] <= 3 and need >= 4 else None
    for rx in _LEVEL_Q_RXS:
        m = rx.fullmatch(core)
        if m:
            st, e = _lang_state(langs, m.group("l"))
            if e is None:
                if complete and st == "absent" and options and any(_option_level(o) == 0 for o in options):
                    return ("value", next(o for o in options if _option_level(o) == 0))
                return None
            if e["rank"] is None:
                return None
            if options:
                o = _pick_level_option(e["rank"], options)
                return ("value", o) if o is not None else None
            return ("value", "%s%s" % (e["level"].capitalize() or "Fluent", " (%s)" % e["cefr"] if e["cefr"] else ""))
    m = _SCALE_RX.search(core)
    if m and not yes_no:
        e = _lang_state(langs, m.group("l"))[1]
        if e and e["rating"] is not None and int(m.group(1)) in (0, 1) and int(m.group(2)) == 10 and 0 <= e["rating"] <= 10:
            return ("value", _num_text(e["rating"]))
        return None
    mw = _WHICH_LANG_RX.fullmatch(core)
    if mw and not yes_no:
        if "foreign" in core:
            return None  # depends on which language counts as the candidate's own
        thr = 6 if re.search(r"\bnative", core) else 5 if re.search(r"\bfluent", core) else 4 if re.search(r"professional|proficient|work", core) else 0
        asked = [e for e in langs.values() if not (re.search(r"\b(?:other|additional)\b", core) and "english" in _lang_names(e["name"])[0])]
        if thr and any(e["rank"] is None for e in asked):
            return None
        have = [e for e in asked if not thr or e["rank"] >= thr]
        if not options:  # a basic level is named as such, never dropped and never passed off as more
            return ("value", ", ".join(e["name"] + (" (basic)" if e["rank"] is not None and e["rank"] <= 2 else "") for e in have)) if have else None
        if any(e["rank"] is not None and e["rank"] <= 2 and any(re.search(r"\b%s\b" % re.escape(e["name"].lower()), str(o).lower()) for o in options) for e in have):
            return None
        picked = []
        for e in have:
            hit = [o for o in options if re.search(r"\b%s\b" % re.escape(e["name"].lower()), str(o).lower())]
            ok = [(o, _option_level(o)) for o in hit]
            ok = [(o, r) for o, r in ok if r is None or r <= e["rank"]]
            if ok:
                best = max((r or 0) for _o, r in ok)
                picked += [o for o, r in ok if (r or 0) == best][:1]
        if picked:
            return ("value", picked)
        if complete:
            none = [o for o in options if re.search(r"\b(neither|none|no\s+other|n/a)\b", str(o).lower())]
            if len(none) == 1:
                return ("value", [none[0]])
        return None
    if yes_no is False and options and re.fullmatch(r"(?:are\s+you\s+)?(?:fluent|proficient)\s+in", core):
        names = {o: _lang_in(str(o).lower()) for o in options}
        if any(n and (_lang_state(langs, n)[0] == "maybe" or (_lang_state(langs, n)[1] or {"rank": 0})["rank"] in (None, 4)) for n in names.values()):
            return None
        fl = [o for o, n in names.items() if n and (_lang_state(langs, n)[1] or {"rank": 0})["rank"] >= 5]
        named = [o for o, n in names.items() if n]
        if len(fl) == 1 and len(named) == 2 and complete:
            return ("value", fl[0])
        if len(fl) == len(named) and len(named) == 2:
            both = [o for o in options if re.fullmatch(r"both", str(o).strip(), re.I)]
            return ("value", both[0]) if both else None
        if not fl and complete:
            none = [o for o in options if re.fullmatch(r"none|neither", str(o).strip(), re.I)]
            return ("value", none[0]) if len(none) == 1 else None
    return None


# ---- skills (skills_complete)
_TECH_VOCAB = frozenset(w.replace("_", " ") for w in (
    "go rust java kotlin swift ruby php c++ c# scala elixir haskell perl dart julia lua cobol matlab angular vue svelte django flask fastapi ruby_on_rails laravel spring "
    "spring_boot nestjs .net flutter react_native symfony kubernetes terraform ansible puppet chef jenkins azure_devops gcp azure helm bazel pulumi openshift kafka flink "
    "spark airflow snowflake bigquery elasticsearch opensearch solr mongodb redis cassandra dynamodb mysql oracle graphql grpc tensorflow pytorch").split())
# Frameworks that are only ever used for one side. A plain language (JavaScript, Python, Java) says nothing about frontend or backend, and no
# single tool says "full stack".
_DOMAIN_TECHS = {"frontend": {"react", "vue", "angular", "angularjs", "svelte", "next.js", "nuxt"},
                 "backend": {"node.js", "django", "flask", "fastapi", "express", "ruby on rails", "spring", "spring boot", "laravel", "nestjs"}, "fullstack": set()}
_TECH_IMPLIED = {"typescript": {"javascript"}, "react": {"javascript", "frontend", "html", "css"}, "next.js": {"react", "javascript", "frontend"},
                 "node.js": {"javascript", "backend"}, "postgresql": {"sql"}, "mysql": {"sql"}, "aws": {"cloud"}}


# technology -> other names in a skill list that mean the candidate has probably met it: then it is asked, never denied
_TECH_EVIDENCE = {k: tuple(v.split("|")) for k, v in {
    "php": "laravel|symfony|wordpress|drupal|magento|codeigniter|yii|zend|woocommerce", "java": "spring|hibernate|j2ee|jee|jakarta|jvm|quarkus|micronaut|struts|android|hadoop|maven|gradle",
    "kotlin": "android|jetpack compose|ktor", "swift": "ios|swiftui|uikit|xcode", "kubernetes": "eks|gke|aks|k3s|openshift|helm|rancher|argocd|argo cd|istio|k8s",
    "gcp": "bigquery|gke|firebase|firestore|cloud run|vertex ai|google cloud|dataflow|pub/sub|pubsub", "azure": "cosmosdb|cosmos db|aks|microsoft cloud|entra|synapse",
    "angular": "angularjs|rxjs|ngrx", "vue": "nuxt|nuxt.js|nuxtjs|vuex|pinia|vuetify|quasar", "svelte": "sveltekit", "spark": "pyspark|hadoop|databricks|emr",
    "dart": "flutter", "flutter": "dart", "c#": ".net|asp.net|dotnet|unity|blazor|xamarin|maui|entity framework|wpf|winforms",
    ".net": "c#|f#|asp.net|vb.net|blazor|entity framework|xamarin|maui|wpf|winforms", "tensorflow": "keras|tfx", "pytorch": "torch|lightning|hugging face|transformers",
    "mysql": "mariadb|percona|aurora|planetscale", "graphql": "apollo|hasura|relay", "c++": "c|qt|unreal|unreal engine|arduino|stl", "ruby": "rails|sinatra",
    "elasticsearch": "elk|elastic|elastic stack|opensearch|kibana|logstash", "opensearch": "elasticsearch|elastic|elk", "solr": "lucene", "mongodb": "mongoose|documentdb",
    "redis": "valkey|elasticache", "scala": "spark|akka|play framework", "kafka": "confluent|msk|redpanda", "terraform": "opentofu|terragrunt|hcl",
    "airflow": "astronomer|mwaa|cloud composer", "cassandra": "scylladb|datastax", "oracle": "pl/sql|plsql|oci|peoplesoft", "matlab": "simulink|octave", "elixir": "phoenix|erlang",
    "ansible": "awx", "react native": "expo", "nestjs": "nest.js|nest", "fastapi": "starlette", "grpc": "protobuf|protocol buffers", "lua": "luau|roblox", "snowflake": "snowpark",
    "spring": "spring boot", "spring boot": "spring", "jenkins": "cloudbees", "azure devops": "tfs|vsts", "perl": "cgi", "dynamodb": "amazon dynamodb", "django": "drf"}.items()}


def _hints_at(known, tech):
    """True when the listed name ``known`` is evidence for ``tech`` ("Laravel" for PHP, "Amazon EKS" for Kubernetes)."""
    return any(re.search(r"(?<![a-z0-9.+#])%s(?![a-z0-9+#])" % re.escape(x), known) for x in _TECH_EVIDENCE.get(tech, ()))


def _tokens_of(t):
    return set(re.findall(r"[a-z0-9#+.]+", t.lower()))


def _tech_state(tech, facts):
    """("known", years|None) | ("absent", None) | ("maybe", None). "absent" needs facts.skills_complete and a specific tool nothing stated implies,
    or a stated figure of 0 years."""
    sm = _skill_map(facts)
    if sm.get(tech) == 0:
        return "absent", None
    if tech in sm:
        return "known", sm[tech]
    if tech in set(facts.get("_cv_techs") or []):
        return "known", None
    if tech in _DOMAIN_TECHS:  # evidence for a domain, never against it
        ys = [y for k, y in sm.items() if k in _DOMAIN_TECHS[tech] and y is not None]
        return ("known", max(ys)) if ys else ("maybe", None)
    if facts.get("skills_complete") is not True or tech not in _TECH_VOCAB:
        return "maybe", None
    known = {k for k, y in sm.items() if y != 0} | set(facts.get("_cv_techs") or [])
    tt = _tokens_of(tech)
    for k in known:
        if tt & _tokens_of(k) or tech in _TECH_IMPLIED.get(k, ()) or k in _TECH_IMPLIED.get(tech, ()) or _hints_at(k, tech):
            return "maybe", None
    return "absent", None


def _split_tech_list(raw):
    """(items, mode) of a technology list: mode "any" (or/slash/"or similar"), "all" (and/commas) or None (mixed)."""
    raw = re.sub(r"\s+", " ", raw).strip(" .,;:!?*")
    or_tail = bool(re.search(r"[,\s]+(?:or|and)\s+(?:similar|equivalent|comparable|other\b)[^,]*$|[,\s]+etc\.?$", raw))
    raw = re.sub(r"[,\s]+(?:or|and)\s+(?:similar|equivalent|comparable|other\b)[^,]*$|[,\s]+etc\.?$", "", raw)
    raw = re.sub(r"\([^)]*\)", " ", raw)
    parts = re.split(r"\s*(and/or|/|,|&|\band\b|\bor\b)\s*", raw)
    items = [_norm_tech(i) for i in parts[0::2] if i.strip()]
    seps = {x.strip() for x in parts[1::2]}
    anyish = bool(seps & {"or", "and/or", "/"}) or or_tail
    allish = bool(seps & {"and", "&"})
    if anyish and allish:
        return items, None
    return items, ("any" if anyish else "all")


_THRESH_STMT_RX = re.compile(
    r"(?:(?:do|did)\s+you\s+have\s+|have\s+you\s+(?:got\s+|had\s+)?)?(?P<q>at\s+least\s+|a\s+minimum\s+of\s+|minimum\s+(?:of\s+)?|more\s+than\s+|over\s+)?"
    r"(?P<n>\d+(?:\.\d+)?)\s*(?P<plus>\+)?\s*(?:or\s+more\s+)?(?:years?|yrs?)\s+(?:of\s+|over\s+)?(?:(?:professional|relevant|total|overall|work(?:ing)?|commercial|industry|full-time|hands-on|practical)\s+)*"
    r"(?P<rest>.*)")
_GENERIC_REST_RX = re.compile(r"(?:(?:software\s+(?:engineering|development)|programming|development|engineering|web\s+development)\s+)?experience"
                              r"(?:\s+(?:in|as|with)\s+(?:(?:a|an|the)\s+)?(?:software\s+(?:engineer(?:ing)?|developer|development)|programming(?:\s+languages?)?|"
                              r"one\s+or\s+more\s+programming\s+languages|industry|web\s+development))?(?:\s*\((?:e\.?g\.?|for\s+example)[^)]*\))?")
_BUILD_REST_RX = re.compile(r"experience\s+(?:building|developing|working\s+with|using|with|in|writing|shipping)\s+(?P<l>.+)")


def _fact_skill_threshold_v2(nl, facts):
    """"N years of experience in <skills>" (a question or a bare requirement): Yes when the stated skills with years meet it under the wording's
    own and/or logic; No only when skills_complete says the skill is absent or a stated figure is below N; otherwise None."""
    core = _lead(nl)
    m = _THRESH_STMT_RX.fullmatch(core)
    if not m or re.search(r"\b(manag|lead|led|supervis|mentor)\w*", core):
        return None
    need, rest = float(m.group("n")), m.group("rest").strip()
    strict = bool(m.group("q")) and m.group("q").split()[0] in ("more", "over") and not m.group("plus")
    if _GENERIC_REST_RX.fullmatch(rest):
        ty = _total_years(nl, facts)
        if ty is None:
            return None
        if strict:
            return ("value", "Yes") if ty > need else ("value", "No") if ty < need else None  # exactly N: "more than N" cannot be told apart
        return ("value", "Yes") if ty >= need else ("value", "No") if ty < need else None
    b = _BUILD_REST_RX.fullmatch(rest)
    if not b:
        return None
    lst = b.group("l")
    lst = re.sub(r"^(?:(?:production|professional|modern|web|complex|commercial|interactive)\s+)*(?:web\s+)?(?:applications?|apps?|software|systems?|websites?|services?)\s+(?:using|with|in|on)\s+", "", lst)
    items, mode = _split_tech_list(lst)
    items = [_TECH_TRAIL_RX.sub("", i).strip() for i in items]
    if not items or mode is None or any(len(i.split()) > 3 for i in items):
        return None
    states = [_tech_state(i, facts) for i in items]

    def meets(s):
        return s[0] == "known" and s[1] is not None and (s[1] > need if strict else s[1] >= need)

    own = set(facts.get("_stated_years") or [])

    def below(i, s):  # years taken from CV dates are a lower bound: only a figure the user stated can say "fewer than N"
        return s[0] == "absent" or (i in own and s[0] == "known" and s[1] is not None and s[1] < need)
    low = [below(i, s) for i, s in zip(items, states)]
    if mode == "any":
        return ("value", "Yes") if any(meets(s) for s in states) else ("value", "No") if all(low) else None
    return ("value", "Yes") if all(meets(s) for s in states) else ("value", "No") if any(low) else None


_COMPOUND_EXP_RX = re.compile(
    r"(?:(?:do|did)\s+you\s+have\s+|have\s+you\s+(?:got\s+|had\s+)?)?(?P<q>at\s+least\s+|a\s+minimum\s+of\s+|minimum\s+(?:of\s+)?|more\s+than\s+|over\s+)?"
    r"(?P<n>\d+(?:\.\d+)?)\s*(?P<plus>\+)?\s*(?:or\s+more\s+)?(?:years?|yrs?)\s+(?:of\s+)?(?:(?:professional|relevant|commercial|industry|full-time|hands-on|practical|total)\s+)*"
    r"(?:(?:software\s+(?:engineering|development)|programming|engineering|development)\s+)?experience\s*,?\s*(?:including|with|that\s+includes|incl\.?)\s+"
    r"(?:(?:substantial|significant|strong|solid|proven|hands-on|extensive|real|professional|commercial|demonstrable)\s+)*(?:experience\s+(?:in|with)\s+)?(?P<d>.+)")
_COMPOUND_DOMAIN_RXS = (
    (re.compile(r"(?:building\s+|developing\s+|shipping\s+|working\s+on\s+)?(?:(?:production|modern|complex|large-scale|web)\s+)*(?:front[\s-]?end|ui)(?:\s+(?:web\s+)?(?:development|engineering|applications?|apps?))?"), ("frontend",)),
    (re.compile(r"(?:building\s+|developing\s+|shipping\s+|working\s+on\s+)?(?:(?:production|modern|complex|large-scale|web)\s+)*back[\s-]?end(?:\s+(?:development|engineering|services?|systems?))?"), ("backend",)),
    (re.compile(r"(?:building\s+|developing\s+|shipping\s+|working\s+on\s+)?(?:(?:production|modern|complex|large-scale)\s+)*full[\s-]?stack(?:\s+(?:development|engineering|applications?|apps?))?"), ("fullstack",)),
    (re.compile(r"(?:building\s+|developing\s+|shipping\s+|working\s+on\s+|delivering\s+)?(?:(?:production|modern|complex|large-scale|commercial)\s+)*web\s+(?:applications?|apps?|development|products?)"),
     ("frontend", "fullstack", "backend")),
)


def _fact_compound_experience(nl, facts):
    """"N years of professional software engineering experience, including substantial frontend development": Yes only when the total reaches N and
    the named domain is stated or CV-derived with at least N years; web applications count frontend, fullstack or backend. Never No."""
    core = _lead(nl)
    m = _COMPOUND_EXP_RX.fullmatch(core)
    if not m or re.search(r"\b(manag|lead|led|supervis|mentor)\w*", core):
        return None
    need = float(m.group("n"))
    strict = bool(m.group("q")) and m.group("q").split()[0] in ("more", "over") and not m.group("plus")
    ok = (lambda y: y > need) if strict else (lambda y: y >= need)
    ty = _total_years(nl, facts)
    if ty is None or not ok(ty):
        return None
    d = m.group("d").strip()
    for rx, domains in _COMPOUND_DOMAIN_RXS:
        if rx.fullmatch(d):
            for dom in domains:
                st = _tech_state(dom, facts)
                if st[0] == "known" and st[1] is not None and ok(st[1]):
                    return ("value", "Yes")
            return None
    return None


_SELF_RATING_RX = re.compile(r"(?:on\s+a\s+scale\s+(?:of|from)\s+[\d\w\s\u2013-]+?,?\s*)?(?:how\s+would\s+you\s+rate\s+(?:your|yourself)|please\s+rate\s+(?:your|yourself)|rate\s+(?:your|yourself))\b.*")
_NO_EXPERIENCE_OPTION_RX = re.compile(r"(?:\d\)\s*|0\s*\(\s*)?no\s+(?:practical|prior|direct|hands-on|formal|professional)?\s*experience\)?", re.I)


def _self_rating_none(nl, options, facts, yes_no):
    """A self-rating select ("rate yourself in Go") that has a literal "no experience" option: that option only when skills_complete says the
    technology is absent from everything the candidate listed. Any other rating stays the user's call."""
    if yes_no or not options or facts.get("skills_complete") is not True or not _SELF_RATING_RX.fullmatch(_lead(nl)):
        return None
    techs = [t for t in _TECH_VOCAB if re.search(_skill_mention_rx(t), nl)]
    techs = [t for t in techs if not any(t != u and t in u for u in techs)]  # "ruby on rails" covers "ruby"
    if len(techs) != 1 or _tech_state(techs[0], facts)[0] != "absent":
        return None
    hits = [o for o in options if _NO_EXPERIENCE_OPTION_RX.match(str(o).strip())]
    return ("value", hits[0]) if len(hits) == 1 else None


def _fact_skill_years_complete(nl, facts):
    techs = _label_techs(nl)
    if len(techs) == 1 and _tech_state(techs[0], facts)[0] == "absent":
        return ("value", "0")
    return None


def _fact_capability_complete(label, nl, facts):
    """With skills_complete: "do you have experience with A and B" is No when a listed item is a specific tool nothing stated covers."""
    text = re.sub(r"\s+", " ", str(label)).strip().rstrip("?").rstrip()
    if "?" in text or _CAP_NEGATION_RX.search(text):
        return None
    m = _CAP_WHOLE_RX.fullmatch(text.lower())
    if not m:
        return None
    items, mode = _split_tech_list(m.group("list"))
    items = [i[len(g):] if i.startswith(g) else i for i in items for g in [next((g for g in _CAP_GENERIC_PREFIX if i.startswith(g)), "")]]
    if not items or mode is None:
        return None
    st = [_tech_state(i, facts)[0] for i in items]
    if mode == "all":
        return ("value", "Yes") if all(s == "known" for s in st) else ("value", "No") if "absent" in st else None
    return ("value", "Yes") if "known" in st else ("value", "No") if all(s == "absent" for s in st) else None


_MULTI_Q_RX = re.compile(r"(?:which|what)\s+(?:of\s+)?(?:the\s+|these\s+)?(?:following\s+)?(?:[\w/ -]{0,50}?\s)?(?:have\s+you|do\s+you)\s+"
                         r"(?:used|built\s+with|worked\s+with|used\s+professionally|used\s+in\s+production|deployed\s+to|have\s+(?:hands[- ]on\s+)?experience\s+with)"
                         r"(?:\s+(?:professionally|in\s+production|hands[- ]on))?"
                         r"|(?:please\s+)?select\s+all\s+(?:of\s+)?the\s+[\w/ -]{0,40}\s+you\s+have\s+(?:hands[- ]on\s+)?(?:used|experience\s+with)(?:\s+professionally)?")


_MULTI_TAIL_FILLER = _YN_FILLER | {"select", "check", "choose", "tick", "mark", "all", "apply", "applies", "must", "be", "only", "one", "or", "more", "following", "options"}
_OPTION_LEVEL_RX = re.compile(r"\d\s*\+?\s*(?:years?|yrs?|months?)\b|\b(?:certif\w*|expert|advanced|beginner|proficient|senior|basic|intermediate|familiar|learning|interested|never)\b", re.I)


def _option_claims(option, facts):
    """Technologies an option of a "which have you used" list claims: True (the candidate has it), False (not) or None (it says more than that)."""
    t = str(option)
    if _OPTION_LEVEL_RX.search(t):
        return None
    inner = [c for x in re.findall(r"\(([^)]*)\)", t) for c in re.split(r"\s*[/,]\s*|\s+or\s+", x) if c.strip()]
    outer = [c for c in re.split(r"\s*[/,]\s*|\s+or\s+", re.sub(r"\([^)]*\)", " ", t)) if c.strip()]
    known = [_tech_state(_norm_tech(c), facts)[0] == "known" for c in outer]
    inside = [_tech_state(_norm_tech(c), facts)[0] == "known" for c in inner]
    if any(known):
        return True if not inner or any(inside) else None  # "Python (Django)" claims Django as well
    return any(inside)


def _multi_skill_answer(nl, kind, options, facts):
    lead = _lead(nl)
    cut = re.search(r"\?|\.\s|\s*\((?:select|check|choose)", lead)
    if cut:  # "... Only select those with 10+ years": a tail that adds a condition is not the plain question
        asked = set(re.findall(r"[a-z0-9+#]+", lead[:cut.start()]))
        if any(w not in _MULTI_TAIL_FILLER and w not in asked for w in re.findall(r"[a-z0-9+#]+", lead[cut.start():])):
            return None
    core = re.sub(r"\s*\((?:select|check|choose)[^)]*\)|\?.*$|\.\s.*$", "", _lead(nl)).strip()
    if kind not in ("checkbox", "multiselect") or not options or "most" in core or not _MULTI_Q_RX.fullmatch(core) or _CAP_NEGATION_RX.search(core):
        return None
    picked = []
    for o in options:
        if re.match(r"(?:none|other|neither)\b", str(o).strip(), re.I):
            continue
        has = _option_claims(o, facts)
        if has is None:
            return None
        if has:
            picked.append(o)
    if picked:
        return ("value", picked)
    others = [o for o in options if not re.match(r"(?:none|other|neither)\b", str(o).strip(), re.I)]
    if facts.get("skills_complete") is True and all(any(_tech_state(_norm_tech(c), facts)[0] != "maybe" for c in re.split(r"\s*[/,]\s*|\s+or\s+|\s*[()]\s*", str(o)) if c.strip()) for o in others):
        none = [o for o in options if re.match(r"none\b", str(o).strip(), re.I)]
        if len(none) == 1:
            return ("value", [none[0]])
    return None


# ---- employment history
_EMP_SUFFIX_RX = re.compile(r"\b(inc|ltd|llc|limited|corp|corporation|gmbh|ag|plc|co|company|sa|pty|bv|holdings)\b\.?")
_WORKED_RX = re.compile(r"(?:have\s+you|did\s+you)\s+(?:ever\s+|previously\s+|before\s+)*(?:worked|work|been\s+employed|consulted|interned|freelanced|contracted)"
                        r"\s+(?:at|for|by)(?:\s+or\s+(?:consulted|worked|been\s+employed|interned)\s+(?:at|for|by))?\s+(?:the\s+)?(?P<e>[a-z0-9 &.'-]+?)"
                        r"(?:\s+(?:in\s+the\s+past|before|previously))?"
                        r"(?:\s+in\s+an?\s+(?:full[- ]time|part[- ]time|contractor|intern|contract)(?:,?\s*(?:or\s+)?(?:full[- ]time|part[- ]time|contractor|intern))*\s+capacity)?"
                        r"(?:\s+or\s+any\s+of\s+its\s+(?:entities|subsidiaries|affiliates))?(?:;?\s*or\s+by\s+an\s+agency\s+representing\s+(?P<e2>[a-z0-9 &.'-]+))?")
# a kind of employer, not one employer
_EMP_CLASS_RX = re.compile(r"\b(us|our|this|any|a|an|companies|firms|start-?ups?|agencies|organi[sz]ations|employers|clients|customers|brands|enterprises|competitors?|industry|"
                           r"fortune\s+\d+|big\s+(?:four|4|tech|three|3|five|5)|faang|maang|manga|series\s+[a-e])\b", re.I)


def _emp_key(x):
    return re.sub(r"\s+", " ", _EMP_SUFFIX_RX.sub(" ", re.sub(r"[^a-z0-9 ]+", " ", str(x).lower()))).strip()


def _is_proper_name(name, label):
    """True when ``name`` (lower-cased) is written as a name in the label: every word capitalised or with a digit, in a label that is not itself
    in capitals or title case."""
    m = re.search(re.escape(name), re.sub(r"\s+", " ", str(label)), re.I)
    if not m or str(label).isupper() or re.search(r"\b(?:Worked|Employed|Consulted|Interned|Work)\b", str(label)):
        return False
    return all(re.search(r"[A-Z0-9]", w) or w.lower() in ("of", "the", "and", "&", "de", "for") for w in m.group(0).split())


def _may_be_same_employer(a, b):
    """Two employer keys that could name one employer: a shared word, one inside the other, or a short form of it ("pwc")."""
    if set(a.split()) & set(b.split()):
        return True
    short, full = sorted((a.replace(" ", ""), b.replace(" ", "")), key=len)
    if not short or short in full:
        return True
    letters = iter(full)
    return len(short) <= 5 and len(full) >= 2 * len(short) and short[0] == full[0] and all(c in letters for c in short)


def _employment_answer(label, nl, facts):
    """"Have you (ever) worked at/for <Employer>?" from the CV's employers. Only a named employer after at/for/by is answered: "worked with React",
    "worked in healthcare", "worked for a competitor" ask something else."""
    core = _lead(nl)
    m = _WORKED_RX.fullmatch(core)
    if not m or _EMP_CLASS_RX.search(m.group("e")) or _cbn(m.group("e")):
        return None
    if m.group("e2") and _emp_key(m.group("e2")) != _emp_key(m.group("e")):
        return None
    asked = _emp_key(m.group("e"))
    names = [_emp_key(n) for n in facts.get("_employers") or []]
    if not asked:
        return None
    if asked.replace(" ", "") in [n.replace(" ", "") for n in names]:
        return ("value", "Yes")
    if (facts.get("employment_history_complete") is True and _is_proper_name(m.group("e"), label) and not any(_may_be_same_employer(asked, n) for n in names)):
        return ("value", "No")
    return None


# ---- salary (current)
_CUR_SAL_RX = re.compile(r"(?:what\s+(?:is|are)\s+)?(?:(?:your|my)\s+)?(?:current|present|latest|most\s+recent)\s+(?:(?:gross|net|annual|monthly|yearly|base|total|take-home)\s+)*"
                         r"(?:salary|pay|compensation|remuneration|earnings)(?:\s+in\s+[a-z]{3})?(?:\s*(?:per|/)\s*(?:month|year|annum))?(?:\s*\([^)]*\))?")


_SALARY_UNIT_RX = re.compile(r"(?:(?:your|my)\s+)?(?P<w>(?:(?:expected|desired|target|current|present|base|annual|monthly|gross|net|total)\s+)*(?:salary|compensation|pay|remuneration|ctc))"
                             r"(?:\s+expectations?)?\s*[?:\-\u2013(]*\s*(?P<u>currency|period|frequency|pay\s+period|payment\s+period|time\s*frame|basis|unit)\)?")
_PERIOD_WORD_RXS = (("year", re.compile(r"\b(?:year|yearly|annual|annually|annum|yr|p\.?a\.?)\b", re.I)), ("month", re.compile(r"\b(?:month|monthly|mo)\b", re.I)),
                    ("hour", re.compile(r"\b(?:hour|hourly|hr)\b", re.I)))


def _salary_unit_answer(nl, options, facts):
    """The currency / pay-period sibling select of a salary question ("Expected salary? currency"), from the stated amount's own unit."""
    m = _SALARY_UNIT_RX.fullmatch(_lead(nl))
    if not m:
        return None
    cur = bool(re.match(r"(?:current|present)\b", m.group("w")))
    comp = facts.get("current_compensation" if cur else "expected_compensation")
    if not isinstance(comp, dict):
        return None
    if re.search(r"\b(?:net|gross)\b", m.group("w")) and str(comp.get("basis") or "") not in ("net", "gross") :
        return None
    if re.match(r"currency", m.group("u")):
        ccy = str(comp.get("currency") or "").upper()
        if not re.fullmatch(r"[A-Z]{3}", ccy):
            return None
        if not options:
            return ("value", ccy)
        hits = [o for o in options if _currencies_in(str(o)) == {ccy}] or [o for o in options if any(ccy in _CCY_SHARED.get(c, ()) for c in _currencies_in(str(o)))]
        if len(hits) != 1:
            hits = [o for o in options if re.match(r"%s\b" % ccy, str(o).strip(), re.I)]
        return ("value", hits[0]) if len(hits) == 1 else None
    per = comp.get("period")
    if per not in ("month", "year", "hour"):
        return None
    if not options:
        return ("value", {"month": "Monthly", "year": "Yearly", "hour": "Hourly"}[per])
    hits = [o for o in options if {n for n, rx in _PERIOD_WORD_RXS if rx.search(str(o))} == {per}]
    return ("value", hits[0]) if len(hits) == 1 else None


def _current_salary_answer(label, nl, kind, options, facts, form):
    comp = facts.get("current_compensation")
    if not isinstance(comp, dict) or yes_no_like(nl, options) or not _CUR_SAL_RX.fullmatch(nl):
        return None
    if re.search(r"\bnet\b|take-home", nl) and str(comp.get("basis") or "") != "net":
        return None
    return _fact_expected_salary(label, options, {"expected_compensation": comp}, form, kind)


def yes_no_like(nl, options):
    return _is_yes_no(nl, options)


# ---- education and results
_FTE_RX = re.compile(r"(?:are\s+you\s+)?(?:currently\s+)?(?:in|enrolled\s+in|attending|pursuing)\s+(?:a\s+|any\s+)?(?P<ft>full[- ]time\s+)?(?:education|school|university|college|studies|a\s+degree|degree\s+programme|course)"
                     r"|(?:are\s+you\s+)?currently\s+(?:a\s+)?(?P<ft2>full[- ]time\s+)?students?")
_SUBJ = {"maths": "mathematics", "math": "mathematics"}


def _education_answer(nl, kind, options, facts, yes_no):
    core = _lead(nl)
    m = _FTE_RX.fullmatch(core)
    v = _bool_fact(facts, "in_full_time_education")
    if m and yes_no and v is not None:
        full = bool(m.group("ft") or m.group("ft2"))
        return _yn(v) if (full or v is True) else None
    if re.fullmatch(r"(?:what\s+(?:was|is)\s+)?(?:(?:your|my)\s+)?(?:bachelor'?s?|undergraduate|first|university|degree|highest\s+degree)(?:\s+(?:university|degree))*\s+(?:result|classification|grade|class|gpa|cgpa|honou?rs)"
                    r"(?:,?\s+or\s+expected\s+(?:result|grade|classification)(?:\s+if\s+you\s+have\s+not\s+yet\s+graduated)?)?", core) and not yes_no:
        dr = facts.get("degree_result")
        if isinstance(dr, str) and dr.strip():
            if re.search(r"gpa", core) and not re.match(r"gpa", dr, re.I):
                return None
            return ("value", re.sub(r"^gpa\s*", "", dr.strip(), flags=re.I) if re.search(r"gpa", core) else dr.strip())
        return None
    m = (re.fullmatch(r"how\s+did\s+you\s+perform\s+in\s+(?P<s>[\w ]+?)\s+at\s+(?:high\s+)?school", core) or
         re.fullmatch(r"(?P<s>[\w ]+?)\s+(?:performance|grade|result)s?(?:\s+at\s+(?:high\s+)?school)?", core))
    sr = facts.get("school_results")
    if m and isinstance(sr, dict) and not yes_no:
        subj = _SUBJ.get(m.group("s").strip(), m.group("s").strip())
        for k, v in sr.items():
            if _SUBJ.get(str(k).strip().lower(), str(k).strip().lower()) == subj and isinstance(v, str) and v.strip():
                return ("value", v.strip())
    return None


# ---- date of birth and age
def _age(facts):
    dob = facts.get("date_of_birth")
    if not isinstance(dob, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dob):
        return None, None
    try:
        d = datetime.date(int(dob[:4]), int(dob[5:7]), int(dob[8:]))
    except ValueError:
        return None, None
    t = _today()
    return t.year - d.year - ((t.month, t.day) < (d.month, d.day)), d


_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
_AGE_OVER_RX = re.compile(r"(?:are|am)\s+you\s+(?:currently\s+)?(?:(?:at\s+least|over|above|older\s+than|more\s+than)\s+(?:the\s+age\s+of\s+)?(?P<a>\d{2})(?:\s+years?(?:\s+(?:old|of\s+age))?)?|(?P<b>\d{2})\+(?:\s+years?(?:\s+(?:old|of\s+age))?)?)")


def _dob_answer(nl, kind, options, facts, yes_no):
    core = _lead(nl)
    age, d = _age(facts)
    over18 = _bool_fact(facts, "over_18")
    m = _AGE_OVER_RX.fullmatch(core)
    if m and yes_no:
        n = int(m.group("a") or m.group("b"))
        if age is not None:
            return _yn(age >= n)
        return ("value", "Yes") if over18 is True and n <= 18 else None
    if re.fullmatch(r"are\s+you\s+at\s+least\s+the\s+minimum\s+legal\s+age\s+required\s+to\s+(?:perform|do|work)\s+this\s+job(?:\s+in\s+the\s+location\s+where\s+the\s+position\s+is\s+based)?", core):
        return ("value", "Yes") if (age is not None and age >= 18) or over18 is True else None
    if d is None:
        return None
    m = re.fullmatch(r"(?:date\s+of\s+birth|dob|birth\s?date|birthday)(?:\s*[-–:]\s*(?P<p>day|month|year))?(?:\s*\((?P<f>dd/mm/yyyy|mm/dd/yyyy|yyyy-mm-dd|dd-mm-yyyy|dd\.mm\.yyyy)\))?", core)
    if m:
        part, fmt = m.group("p"), m.group("f")
        if part == "day":
            return ("value", str(d.day))
        if part == "month":
            return ("value", _MONTHS[d.month - 1].capitalize())
        if part == "year":
            return ("value", str(d.year))
        if fmt:
            return ("value", fmt.replace("dd", "%02d" % d.day).replace("mm", "%02d" % d.month).replace("yyyy", "%04d" % d.year))
        return ("value", d.isoformat())
    if re.fullmatch(r"(?:what\s+is\s+)?(?:your\s+)?age(?:\s+(?:range|group|bracket))?|how\s+old\s+are\s+you", core) and age is not None:
        if options:
            for o in options:
                t = str(o).lower()
                mm = re.fullmatch(r"(\d+)\s*(?:-|–|to)\s*(\d+)", t.strip())
                lo = re.fullmatch(r"(\d+)\s*(?:or\s+(?:younger|under|less)|and\s+under|-)", t.strip()) or re.fullmatch(r"(?:under|below|less\s+than)\s+(\d+)", t.strip())
                hi = re.fullmatch(r"(\d+)\s*(?:\+|or\s+(?:older|over|above|more))", t.strip())
                if (mm and int(mm.group(1)) <= age <= int(mm.group(2))) or (hi and age >= int(hi.group(1))) or (lo and "or" in t and age <= int(lo.group(1))):
                    return ("value", o)
            return None
        return ("value", str(age))
    return None


# ---- small legal / personal facts
_OFFENCE = r"(?:crimes?|criminal\s+offen[cs]es?|offen[cs]es?)"
_CONV_RX = re.compile(r"(?:have\s+you\s+(?:ever\s+)?been|were\s+you)\s+(?:ever\s+)?(?:convicted|found\s+guilty)(?:\s+of\s+(?:an?\s+|any\s+)?" + _OFFENCE + r")?"
                      r"|do\s+you\s+have\s+(?:an?|any)\s+(?:criminal\s+(?:record|convictions?|history)|convictions?)")
# narrower than a criminal record: "no record" rules it out, "a record" does not say which
_CONV_NARROW_RX = re.compile(r"(?:have\s+you\s+(?:ever\s+)?been|were\s+you)\s+(?:ever\s+)?(?:convicted|found\s+guilty)\s+of\s+(?:an?\s+|any\s+)?"
                             r"(?:felony|felonies|misdemeanou?rs?|" + _OFFENCE + r")(?:\s+(?:or|and)\s+(?:an?\s+)?(?:felony|misdemeanou?r|crime))?")
_CLEAR_RX = re.compile(r"do\s+you\s+(?:currently\s+)?(?:hold|have|possess)\s+(?:an?\s+|any\s+)?(?:(?:active|current|valid)\s+)*(?P<l>(?:[a-z./]+\s+){0,3}?)(?:security\s+)?clearance")
_NO_CLEARANCE_RX = re.compile(r"(?:no|none|nil|never|n/?a|not\s+applicable|not\s+held|nothing|not\s+cleared|-+|no,?\s+never(?:\s+held(?:\s+(?:one|any))?)?|"
                              r"(?:no|none|without)\s+(?:(?:active|current|security|any)\s+)*clearance(?:\s+held)?|"
                              r"(?:no,?\s+)?i\s+(?:do\s+not|don'?t)\s+(?:currently\s+)?(?:hold|have|possess)\s+(?:one|any|it|(?:(?:an?|any|active|current|security)\s+)*clearance)|"
                              r"(?:no,?\s+)?i\s+(?:do\s+not|don'?t))")
_CLEARANCE_UNSURE_RX = re.compile(r"\b(?:expired?|expires|lapsed|inactive|previous(?:ly)?|former(?:ly)?|eligible|pending|in\s+process|applied|was|until|no|not|never|can)\b|\b(?:19|20)\d\d\b")
_CLEARANCE_FILLER = {"security", "clearance", "active", "current", "currently", "valid", "level", "cleared", "yes", "government", "the", "a", "an", "holder"}


def _clearance_answer(core, stated):
    """"Do you hold an active (SC) security clearance?" from the stated text. A stated "none" in any of its spellings is No; an expired or undecided one,
    and a level that is not the one asked for, stay the candidate's call."""
    t = re.sub(r"\s+", " ", stated.replace("\u2019", "'")).strip().lower().strip(" .!")
    if _NO_CLEARANCE_RX.fullmatch(t) or not t:
        return ("value", "No")
    if _CLEARANCE_UNSURE_RX.search(t):
        return None
    level = [w for w in re.findall(r"[a-z]+", _CLEAR_RX.fullmatch(core).group("l")) if w not in _CLEARANCE_FILLER]
    have = [w for w in re.findall(r"[a-z]+", t) if w not in _CLEARANCE_FILLER]
    return ("value", "Yes") if not level or level == have else None


_DRIVE_RX = re.compile(r"do\s+you\s+(?:currently\s+)?(?:have|hold|possess)\s+(?:an?\s+)?(?:valid\s+|full\s+)?driv(?:er|ing)(?:'?s)?\s+licen[cs]e")
_BGCHK_RX = re.compile(r"(?:.*\bbackground\s+checks?\b.*?)(?:are\s+you\s+(?:okay|ok|comfortable|willing|fine|able)\s+(?:with\s+(?:this|that)|to\s+(?:undergo|complete|submit\s+to)\s+(?:a\s+|this\s+)?(?:background\s+check)?)|by\s+selecting\s+.?yes.?\s*,?\s*you\s+(?:acknowledge|consent|agree).*)")
_NONCOMP_RX = re.compile(r"(?:are\s+you|have\s+you\s+ever\s+been)\s+(?:currently\s+)?(?:subject\s+to|bound\s+by|party\s+to)(?:\s+any)?\s+(?:non-?\s?compete|non-?competition|non-?solicit\w*|restrictive\s+covenants?|post-?\s?employment\s+restrictions?)"
                         r"(?:\s+(?:or|and)\s+(?:non-?\s?compete|non-?competition|non-?solicit\w*|restrictive\s+covenants?))*(?:\s+(?:agreements?|clauses?|restrictions?|obligations?|covenants?))?"
                         r"(?:\s+with\s+(?:your\s+|any\s+)?(?:current|former|previous|prior|past)(?:\s+or\s+(?:former|past|previous))?\s+employers?)?")
_HONORIFICS = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sir", "madam", "mister"}


def _pick_by_prefix(word, options):
    hits = [o for o in options if re.sub(r"[^a-z]", "", str(o).lower()) == word]
    return hits[0] if len(hits) == 1 else None


def _personal_answer(label, nl, kind, options, facts, profile, yes_no):
    core = _lead(nl)
    if _CONV_RX.fullmatch(core) and yes_no:
        return _yn(_bool_fact(facts, "criminal_record"))
    if _CONV_NARROW_RX.fullmatch(core) and yes_no:
        return ("value", "No") if _bool_fact(facts, "criminal_record") is False else None
    if _CLEAR_RX.fullmatch(core) and yes_no:
        sc = facts.get("security_clearance")
        return _clearance_answer(core, sc) if isinstance(sc, str) and sc.strip() else None
    if _DRIVE_RX.fullmatch(core) and yes_no:
        return _yn(_bool_fact(facts, "drivers_license"))
    if _NONCOMP_RX.fullmatch(core) and yes_no:
        v = _bool_fact(facts, "restrictive_agreements")  # a Yes does not say which kind: it holds for the general terms or for a question naming both kinds
        general = re.search(r"covenant|employment\s+restriction|compet\w+.*solicit|solicit\w*.*compet", core)
        return _yn(v) if general or v is False else None
    if "background check" in core and yes_no and not re.search(r"\b(convicted|ever|record)\b", core) and re.search(
            r"are\s+you\s+(?:okay|ok|comfortable|willing|fine|able)\s+(?:with\s+(?:this|that|an?|the)\b|to\s+(?:undergo|complete|submit))|by\s+selecting\s+.?yes.?\s*,?\s*you\s+(?:acknowledge|consent|agree)", core):
        return _yn(_bool_fact(facts, "background_check_ok"))
    ident = (profile or {}).get("identity") if isinstance((profile or {}).get("identity"), dict) else {}
    if options and not yes_no and re.fullmatch(r"(?:personal\s+|courtesy\s+)?(?:title|salutation|prefix)", core):
        opts = [o for o in options if not re.match(r"(?:please\s+)?select|choose|--", str(o).strip(), re.I)]
        if opts and all(re.sub(r"[^a-z]", "", str(o).lower()) in _HONORIFICS | {"other", "none", "prefernottosay"} for o in opts):
            h = _nonempty(ident.get("honorific"))
            return ("value", _pick_by_prefix(re.sub(r"[^a-z]", "", h.lower()), options) or "") if h and _pick_by_prefix(re.sub(r"[^a-z]", "", h.lower()), options) else None
        return None
    if options and not yes_no and re.fullmatch(r"(?:phone\s+|telephone\s+|device\s+|phone\s+device\s+)type|type\s+of\s+(?:phone|number)|(?:phone|number)\s+type", core) and _nonempty(ident.get("phone")):
        want = (_nonempty(ident.get("phone_type")) or "Mobile").lower()
        rx = re.compile(r"mobile|cell" if want in ("mobile", "cell") else re.escape(want))
        hits = [o for o in options if rx.search(str(o).lower())]
        return ("value", hits[0]) if len(hits) == 1 else None
    tools = facts.get("ai_tools")
    if isinstance(tools, list) and not ai_declaration(label):
        names = [t.strip() for t in tools if isinstance(t, str) and t.strip()]
        if re.fullmatch(r"(?:which|what)\s+ai\s+(?:coding\s+)?(?:tools?|assistants?)\s+do\s+you\s+(?:use|currently\s+use)(?:\s+(?:regularly|daily|most|day[- ]to[- ]day))?", core) and not yes_no and not options and names:
            return ("value", ", ".join(names))
        if re.fullmatch(r"do\s+you\s+(?:currently\s+)?use\s+ai\s+(?:coding\s+)?(?:tools?|assistants?)(?:\s*\([^)]*\))?(?:\s+(?:regularly|daily|as\s+a\s+regular\s+part\s+of\s+your\s+(?:engineering\s+)?workflow))?", core):
            if yes_no:
                return _yn(bool(names))
    return None


# ---- experience topics
_TOPIC_RXS = (
    ("startup", r"(?:have\s+you|do\s+you)\s+(?:ever\s+)?(?:worked|work|experience)\s+(?:at|in|for|with)\s+(?:an?\s+)?(?:early[- ]stage\s+)?(?:startups?|start-ups?|early[- ]stage\s+compan(?:y|ies))"),
    ("distributed_team", r"(?:have\s+you|do\s+you)\s+(?:ever\s+)?(?:worked|work)\s+(?:on|in|with)\s+(?:an?\s+)?(?:globally\s+|geographically\s+|fully\s+)?distributed\s+(?:engineering\s+)?teams?"),
    ("on_call_rotation", r"have\s+you\s+(?:ever\s+)?been\s+(?:part\s+of|on)\s+an?\s+on-?\s?call\s+rotation"),
    ("people_management", r"do\s+you\s+have\s+(?:any\s+)?(?:previous|prior)?\s*(?:people\s+)?management\s+experience|have\s+you\s+(?:ever\s+)?managed\s+(?:a\s+team|people)"),
    ("technical_leadership", r"do\s+you\s+have\s+(?:any\s+)?(?:experience\s+(?:in|as)\s+)?(?:a\s+)?(?:technical|tech)\s+leadership(?:\s+(?:role|experience))?"),
    ("llm_in_production", r"have\s+you\s+(?:ever\s+)?shipped\s+an?\s+(?:llm|generative\s+ai|ai)(?:\s+or\s+(?:llm|generative\s+ai|ai))?(?:\s+system)?\s+to\s+production(?:,?\s+used\s+by\s+real\s+users(?:\s+and\s+not\s+just\s+a\s+prototype)?)?"),
    ("open_source", r"have\s+you\s+(?:ever\s+)?contributed\s+to\s+(?:any\s+)?open[- ]source(?:\s+projects?)?|do\s+you\s+have\s+(?:any\s+)?open[- ]source\s+contributions"),
    ("customer_facing", r"do\s+you\s+have\s+(?:any\s+)?(?:professional\s+)?experience\s+in\s+customer[- ]facing(?:\s+roles?)?"),
    ("compliance_environments", r"have\s+you\s+supported\s+compliance[- ]driven\s+environments(?:\s*\([^)]*\))?"),
    ("fintech", r"do\s+you\s+have\s+(?:any\s+)?(?:professional\s+)?experience\s+in\s+fintech|have\s+you\s+(?:ever\s+)?worked\s+in\s+fintech"),
    ("remote_work", r"do\s+you\s+have\s+(?:any\s+)?(?:prior\s+|previous\s+)?experience\s+(?:working\s+remotely|in\s+a\s+remote\s+(?:environment|setting|role))"),
)
# the question is wider than the stated topic (a Yes still holds) or narrower (a No still holds); the other answer is the candidate's
_TOPIC_WIDER_RXS = (
    ("startup", r"have\s+you\s+(?:ever\s+)?worked\s+(?:at|in|for)\s+(?:an?\s+)?start-?up\s+or\s+high[- ]growth\s+company"),
    ("fintech", r"do\s+you\s+have\s+(?:any\s+)?(?:professional\s+)?experience\s+in\s+fintech(?:,\s*payments)?,?\s*or\s+(?:payments|financial\s+services)(?:\s+engineering)?"),
)
_TOPIC_NARROWER_RXS = (
    ("people_management", r"have\s+you\s+(?:ever\s+)?managed\s+(?:a\s+team\s+of\s+)?(?:software\s+)?engineers"),
    ("customer_facing", r"do\s+you\s+have\s+(?:any\s+)?(?:professional\s+)?experience\s+in\s+customer[- ]facing\s+technical\s+roles?"),
)
_TOPIC_COMPILED = tuple((k, re.compile(rx), only) for rxs, only in ((_TOPIC_RXS, None), (_TOPIC_WIDER_RXS, True), (_TOPIC_NARROWER_RXS, False)) for k, rx in rxs)


def _topic_experience(nl, facts, yes_no):
    et = facts.get("experience_topics")
    if not isinstance(et, dict) or not yes_no:
        return None
    core = _lead(nl)
    for key, rx, only in _TOPIC_COMPILED:
        if rx.fullmatch(core):
            v = et.get(key)
            return _yn(v) if isinstance(v, bool) and only in (None, v) else None
    return None


# ---- availability, working arrangements
_EMP_TYPE_Q = re.compile(r"(?:are\s+you|would\s+you\s+be)\s+(?:okay|ok|comfortable|open|willing|happy|fine)\s+(?:with|to)(?:\s+(?:working|work))?(?:\s+(?:on|as))?\s+(?:an?\s+|the\s+)?"
                         r"(?:(?:\d+(?:\s*-\s*\d+)?[- ]months?|fixed[- ]term|temporary|short[- ]term)\s+)?(?P<t>contract|contractor|freelance|part[- ]time|permanent|full[- ]time|internship)"
                         r"(?:\s+(?:role|position|basis|engagement|arrangement|work))?(?:\s+with\s+(?:high\s+potential\s+to\s+be\s+extended|possible\s+extension))?")
_EMP_TYPE_MAP = {"contract": "contract", "contractor": "contract", "freelance": "freelance", "part-time": "part_time", "part time": "part_time",
                 "permanent": "permanent", "internship": "internship"}
_EVENTS_RX = re.compile(r"we\s+require\s+all\s+(?:colleagues|employees|team\s+members)\s+to\s+meet\s+in\s+person\s+[\w -]{1,40}\s+times\s+a\s+year,?\s+at\s+(?:internal\s+)?(?:company|team)\s+events?[\w ,.-]{0,60}\.\s*"
                        r"(?:would|will|are)\s+you\s+(?:be\s+)?(?:able|willing)(?:\s+to\s+(?:meet|attend|travel))?(?:\s+this\s+requirement)?")
_ONCALL_RX = re.compile(r"(?:this\s+role\s+requires\s+participation\s+in\s+an?\s+on-?\s?call\s+rotation[\w ,.-]{0,80}\.\s*(?:are\s+you|would\s+you\s+be)\s+(?:willing\s+and\s+able|willing|able)\s+to\s+meet\s+this\s+requirement)"
                        r"|(?:are\s+you|would\s+you\s+be)\s+(?:willing|able|open)(?:\s+and\s+(?:willing|able))?\s+to\s+(?:participate\s+in|join|take\s+part\s+in)\s+(?:an?\s+|the\s+)?(?:[\w ]{0,30})?on-?\s?call(?:\s+rotation)?(?:\s+as\s+part\s+of\s+this\s+role)?"
                        r"|(?:are\s+you|would\s+you\s+be)\s+(?:comfortable|happy|ok(?:ay)?|open\s+to)\s+(?:with\s+)?(?:being|going)\s+on-?\s?call")
_REGION_WORDS = (("europe", r"european|europe|emea"), ("us", r"u\.s\.a?\.?|usa?|united\s+states|american"), ("americas", r"americas|north\s+america(?:n)?|latam|america"),
                 ("africa", r"african?|africa"), ("asia", r"asian?|asia|apac"), ("oceania", r"oceania|australian?"),
                 ("z_cet", r"cest|cet|central\s+european"), ("z_uk", r"gmt|bst|uk|british"), ("z_et", r"est|edt|et|(?:us\s+)?eastern"), ("z_ct", r"cst|cdt|ct|(?:us\s+)?central"),
                 ("z_mt", r"mst|mdt|mt|(?:us\s+)?mountain"), ("z_pt", r"pst|pdt|pt|(?:us\s+)?pacific"), ("z_aet", r"aest|aedt|aet"))
_REGION_ALT = "|".join("(?P<%s>%s)" % (k, v) for k, v in _REGION_WORDS)
# a named zone: the region it belongs to, its IANA name and standard offset
_NAMED_ZONES = {"z_cet": ("europe", "Europe/Paris", 1), "z_uk": ("europe", "Europe/London", 0), "z_et": ("americas", "America/New_York", -5), "z_ct": ("americas", "America/Chicago", -6),
                "z_mt": ("americas", "America/Denver", -7), "z_pt": ("americas", "America/Los_Angeles", -8), "z_aet": ("oceania", "Australia/Sydney", 10)}
_HOURS_SUFFIX = r"\s+(?:time\s?zone|time|business\s+hours|working\s+hours|hours)"
_TZ_REGION_RXS = (
    re.compile(r"are\s+you\s+in\s+(?:an?\s+|the\s+)?(?:%s)\s+time\s?zone" % _REGION_ALT),
)
# "work with us", "work in Europe" are not about hours: only "overlap" may leave the hours out, and never for "us"
_OVERLAP_RXS = (
    re.compile(r"(?:are|would)\s+you\s+(?:be\s+)?(?:able|willing|comfortable|available|open)(?:\s+and\s+(?:able|willing))?\s+to\s+(?P<v>work|overlap)(?:\s+(?:with|in|during))?(?:\s+at\s+least\s+\d+\s+hours?(?:\s+(?:of\s+overlap\s+)?with)?)?(?:\s+the)?\s+(?:%s)(?P<h>%s)?" % (_REGION_ALT, _HOURS_SUFFIX)),
    re.compile(r"can\s+you\s+(?P<v>work|overlap)\s+(?:in|during|with)\s+(?:the\s+)?(?:%s)(?P<h>%s)?" % (_REGION_ALT, _HOURS_SUFFIX)),
    re.compile(r"are\s+you\s+able\s+to\s+(?P<v>overlap)\s+(?:at\s+least|for)\s+\d+\s+hours?\s+with\s+(?:the\s+)?(?:%s)(?P<h>%s)?" % (_REGION_ALT, _HOURS_SUFFIX)),
)
_REGION_OFFSETS = {"europe": (-1, 3), "us": (-10, -4), "americas": (-10, -3), "africa": (-1, 4), "asia": (4, 12), "oceania": (8, 13)}


def _region_of(m):
    return next(k for k, _ in _REGION_WORDS if m.group(k))


def _zone_gaps(profile, iana, std):
    """Hours between the candidate's clock and a named zone's, in January and in July; the stated offset stands in where the zone data is missing.
    [] when the candidate's own zone is unknown."""
    _text, name, off = profile_timezone(profile)
    year, utc, out = _today().year, datetime.timezone.utc, []
    for month in (1, 7):
        when = datetime.datetime(year, month, 15, 12, tzinfo=utc)
        mine, theirs = zone_offset(name, when), zone_offset(iana, when)
        if mine is not None and theirs is not None:
            out.append(mine - theirs)
    return out or ([off - std] if off is not None else [])


_COMMUTE_RX = re.compile(r"(?:this\s+position\s+may\s+be\s+based\s+out\s+of\s+our\s+[\w ,.-]{1,30}\s+office\.\s*)?(?:are\s+you|would\s+you\s+be)\s+(?:able|willing)\s+to\s+(?:commute|come|report)"
                         r"\s+(?:in(?:to)?\s+)?(?:to\s+)?(?:the\s+|our\s+)?[\w ,.-]{0,30}?\s*\d\s*-?\s*\d?\s+days\s+(?:a|per)\s+week")


def _arrangement_answer(nl, kind, options, facts, profile, yes_no, form):
    core = _lead(nl)
    wp = (profile or {}).get("work_preferences") if isinstance((profile or {}).get("work_preferences"), dict) else {}
    if _COMMUTE_RX.fullmatch(core) and yes_no:
        return ("value", "Yes") if wp.get("apply_if_office_abroad") is True and wp.get("relocation") is True else None
    ok = facts.get("employment_types_ok")
    m = _EMP_TYPE_Q.fullmatch(core)
    if m and yes_no and isinstance(ok, list) and ok:
        ok = [str(x).strip().lower().replace("-", "_") for x in ok]
        if m.group("t").startswith("full"):  # hours, not a contract type: certain only for somebody who takes permanent and no part-time work
            return ("value", "Yes") if "permanent" in ok and "part_time" not in ok else None
        t = _EMP_TYPE_MAP.get(m.group("t"))
        return _yn(t in ok) if t else None
    if _EVENTS_RX.fullmatch(core) and yes_no:
        return _yn(_bool_fact(facts, "attend_events_ok"))
    if _ONCALL_RX.fullmatch(core) and yes_no:
        return _yn(_bool_fact(facts, "on_call_ok"))
    for rx in _TZ_REGION_RXS:
        m = rx.fullmatch(core)
        if m and yes_no:
            off = profile_timezone(profile)[2]
            where = _region_of(m)
            if where in _NAMED_ZONES:  # the exact zone, all year round: Lagos shares CET's clock in winter only
                gaps = _zone_gaps(profile, *_NAMED_ZONES[where][1:])
                if len(gaps) == 2 and not any(gaps):
                    return ("value", "Yes")
                return ("value", "No") if gaps and all(abs(g) > (0.1 if len(gaps) == 2 else 1) for g in gaps) else None
            lo, hi = _REGION_OFFSETS[where]
            if off is None:
                return None
            return ("value", "Yes") if lo <= off <= hi else ("value", "No") if off < lo - 1 or off > hi + 1 else None
    for rx in _OVERLAP_RXS:
        m = rx.fullmatch(core)
        if m and yes_no and isinstance(facts.get("overlap_regions_ok"), list):
            where = _region_of(m)
            if not m.group("h") and (m.group("v") != "overlap" or where == "us"):
                return None
            region = _NAMED_ZONES[where][0] if where in _NAMED_ZONES else "americas" if where == "us" else where
            listed = region in [str(x).strip().lower() for x in facts["overlap_regions_ok"]]
            if where in _NAMED_ZONES:  # agreeing to overlap with a region is not agreeing to the full hours of its farthest zone
                gaps = _zone_gaps(profile, *_NAMED_ZONES[where][1:])
                near = bool(gaps) and all(abs(g) <= (6 if m.group("v") == "overlap" else 3) for g in gaps)
                return ("value", "Yes") if listed and near else None if listed or near else ("value", "No")
            return _yn(listed)
    if options and not yes_no and re.fullmatch(r"(?:preferred\s+|desired\s+)?(?:work(?:ing)?\s+(?:type|mode|model|arrangement|setup)|work\s+preference)", core):
        wp = (profile or {}).get("work_preferences") if isinstance((profile or {}).get("work_preferences"), dict) else {}
        acc = []
        for o in options:
            t = str(o).lower()
            if wp.get("fully_remote") is True:
                if re.search(r"remote", t) and not re.search(r"hybrid|office|on-?site", t):
                    acc.append(o)
            elif wp.get("hybrid") is True and re.search(r"hybrid", t):
                acc.append(o)
        return ("value", acc[0]) if len(acc) == 1 else None
    return None


# ---- work authorization / sponsorship grammar (country-aware)
_V_VOCAB = frozenset("""do does will would you your are am is have has need needs require requires required requiring sponsor sponsors sponsorship sponsored sponsoring sponsorded visa visas
immigration employment employer employ work working to for in within the a an and or of any at if hired selected offered case order status authorization authorisation
authorized authorised legally lawfully eligible permitted entitled allowed fully right permit permits without with be can upon hire proof provide e.g eg lawful
restrictions restriction limitations country location located based where reside live residence current home currently for-any-employer
""".split())
_V_HEDGES = (
    r"\b(?:either\s+)?now\s+or\s+at\s+a\s+later\s+(?:date|time|stage)\b",
    r"\b(?:now|currently)\s*,?\s*or\s+(?:will\s+you\s+)?(?:at\s+(?:any|some)\s+(?:point|time)\s+)?(?:in\s+the\s+)?future\b",
    r"\bcurrently\s+need\s*,?\s*or\s+will\s+you\s+someday\s+require\b",
    r"\bat\s+(?:any|some)\s+(?:point|time)(?:\s+in\s+the\s+future)?\b", r"\bin\s+the\s+future\b", r"\bnow\b",
)
# "the country" without more is the country of the job; only your / current / home makes it the candidate's own
_V_HOME_RX = re.compile(r"(?:in\s+)?(?:(?:your\s+(?:own\s+)?(?:current\s+|home\s+)?|(?:the\s+)?(?:current|home)\s+)(?:location|country(?:\s+of\s+(?:current\s+|legal\s+)?residence)?)"
                        r"|(?:the\s+)?country\s+of\s+(?:current\s+|legal\s+)?residence"
                        r"|(?:the\s+)?(?:country|location)\s+(?:(?:where|in\s+which)\s+)?you\s+(?:currently\s+)?(?:live|reside|are\s+(?:currently\s+)?(?:based|located))(?:\s+in)?"
                        r"|where\s+you\s+(?:currently\s+)?(?:live|reside|are\s+(?:based|located)))\b")
_V_JOB_RX = re.compile(r"(?:the\s+|this\s+)?(?:country|location)\s+(?:of\s+(?:employment|(?:the|this)\s+(?:role|position|job))"
                       r"|(?:where|in\s+which)\s+(?:this|the)\s+(?:role|position|job)\s+(?:is|will\s+be)\s+(?:based|located|worked|performed))"
                       r"|\b(?:the|this)\s+(?:country|location)\b")
# a second question or a second condition in the same label: no single yes/no is true of both halves
_V_SECOND_RX = re.compile(r"\b(?:or|and)\s+(?:(?:if\s+(?:so|not)\s+)?(?:do|does|will|would|are|is|have)\s+you|you\s+(?:will|would|do)|(?:will\s+|would\s+|do\s+|currently\s+|otherwise\s+)?(?:requir\w*|need\w*))\b")


def _visa_intent(label):
    """("sponsor"|"auth", countries:set of ISO2, markers:set of "job"/"home"/"ambiguous", without sponsorship:bool) for a plain sponsorship / work-authorization question, else None.
    Every word must be known grammar, a country, or an employer name (a capitalised word); anything else (negations, other people, visa classes) is refused."""
    t = re.sub(r"\((?:e\.?g\.?|i\.e\.|this\s+includes|including|for\s+example)[^)]*\)", " ", label, flags=re.I)
    t = re.sub(r"\([^)]*(?:h-?1b|opt|tn\b|e-3|o-1|visa)[^)]*\)", " ", t, flags=re.I)
    # the form's own "(required)" / "- required" / "*" marker is decoration, never the verb: "Do you have a visa for the US (required)?" asks nothing about needing one
    t = re.sub(r"[(\[]\s*(?:required|optional|mandatory)\s*[)\]]|\s*[-\u2013\u2014:*]\s*(?:required|mandatory)\s*$|\*", " ", t, flags=re.I)
    t = _lead(re.sub(r"\s+", " ", t.strip().rstrip("?.! ").lower()))
    t = re.sub(r"^(?:at\s+the\s+time\s+of\s+(?:application|hire),?\s*)", "", t)
    if re.search(r"\bwithout\s+(?:needing\s+|requiring\s+)?(?:(?:a\s+)?visa|(?:any\s+|visa\s+|employer\s+)?sponsorship)$", t):
        t = re.sub(r"^can\s+you\s+(?:legally\s+|lawfully\s+)?work\b", "are you authorized to work", t)
    for h in _V_HEDGES:
        t = re.sub(h, lambda m: " require " if "require" in m.group(0) else " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", re.sub(r"\s*,\s*", " ", t))
    if _V_SECOND_RX.search(t):
        return None
    markers = set()
    if _V_HOME_RX.search(t):
        markers.add("home")
        t = _V_HOME_RX.sub(" ", t)
    if _V_JOB_RX.search(t):
        markers.add("job")
        t = _V_JOB_RX.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not re.match(r"(?:do|does|will|would|are|am|is|have|has|if)\b", t) or not re.search(r"\b(?:you|your)\b", t):
        return None
    toks = re.findall(r"[a-z0-9.'&+-]+", t)
    countries, i, unknown, after = set(), 0, [], []
    orig = re.findall(r"[A-Za-z0-9.'&+-]+", re.sub(r"\([^)]*\)", " ", label))
    while i < len(toks):
        for n in (4, 3, 2, 1):
            chunk = toks[i:i + n]
            if len(chunk) < n:
                continue
            iso = _cbn(" ".join(chunk))
            if _is_state_and_country(" ".join(chunk)):
                markers.add("ambiguous")
            if iso and not (n == 1 and chunk[0] == "us" and not any(o in ("US", "U.S.") for o in orig)):
                countries.add(iso)
                i += n
                break
        else:
            w = toks[i]
            if w not in _V_VOCAB:
                unknown.append(w)
                after.append(toks[i - 1] if i else "")
            i += 1
    names = [w for w in unknown if any(o.lower() == w and o[:1].isupper() for o in orig[1:])]
    # an employer's name stands after for/at/with or is the one who sponsors; a capitalised word anywhere else ("in the EU", "in Jersey City") is a place
    if any(p not in ("for", "at", "with", "by", "require", "need") and p not in names for p in after) or any(w in KNOWN_AREA_NAMES or w in _US_STATES for w in unknown):
        return None
    if len(unknown) != len(names) or len(names) > 3 or (names and not re.search(r"\b(?:for|at|with)\b", t) and not re.search(r"require\s+" + re.escape(names[0]), t)):
        return None
    words = set(toks)
    spons = bool(words & {"sponsor", "sponsors", "sponsorship", "sponsored", "sponsoring", "sponsorded"})
    needs = bool(words & {"require", "requires", "required", "requiring", "need", "needs"})
    auth = bool(words & {"authorized", "authorised", "authorization", "authorisation", "eligible", "permitted", "entitled", "allowed", "right", "lawful", "lawfully", "legally"})
    first = toks[0] if toks else ""
    if first in ("do", "does", "will", "would") and needs:
        kind = "sponsor" if (spons or words & {"visa", "permit", "authorization", "authorisation", "immigration"}) else None
    elif first in ("are", "am", "is") and words & {"requiring"}:
        kind = "sponsor" if spons else None
    elif auth and not needs or (auth and "without" in words):
        kind = "auth"
    else:
        kind = None
    if kind is None:
        return None
    help_words = bool(words & {"sponsor", "sponsors", "sponsorship", "sponsored", "visa", "visas", "permit", "permits"})
    if kind == "auth" and "without" not in words and (help_words or words & {"restriction", "restrictions", "limitations"}):
        return None  # "eligible for sponsorship", "any restrictions on your right to work": not a question about being authorised
    return kind, countries, markers, ("without" in words and help_words)


def _visa_answer(label, yes_no, facts, form, profile):
    wa = facts.get("work_authorization")
    if not yes_no or not isinstance(wa, dict) or not isinstance(wa.get("countries"), list):
        return None
    it = _visa_intent(label)
    if not it:
        return None
    kind, countries, markers, combined = it
    listed, complete = _listed_countries(wa), wa.get("complete") is True
    cs = set(countries)
    if "job" in markers or (not cs and "home" not in markers):
        jc = _job_country_iso(form)
        if not jc:
            return None
        cs.add(jc)
    if "home" in markers:
        home = _home_iso(profile)
        if not home:
            return None
        cs.add(home)
    if not cs or ("ambiguous" in markers and cs != {_job_country_iso(form)}):
        return None
    inside = {c for c in cs if c in listed}
    nl = norm_label(label)
    need = {(_needs_sponsorship(nl, facts, c) or ("", None))[1] for c in inside}
    if kind == "auth" and not combined:
        if len(cs) != 1:
            return None
        if inside and re.search(r"\b(based|located|live|reside)\b", _V_HOME_RX.sub(" ", _V_JOB_RX.sub(" ", label.lower()))):
            return None  # "based in X and authorised in X": the location half is not a work-authorisation fact
        if inside and _UNRESTRICTED_RX.search(nl) and not _settled(facts, next(iter(inside))):
            return None
        return ("value", "Yes") if inside else ("value", "No") if complete else None
    if not complete:
        return None
    if kind == "auth":
        if len(cs) != 1 or (inside and need == {None}):
            return None
        return ("value", "Yes") if need == {"No"} and (not _UNRESTRICTED_RX.search(nl) or _settled(facts, next(iter(cs)))) else None if need == {"No"} else ("value", "No")
    if inside == cs:
        return ("value", next(iter(need))) if len(need) == 1 and None not in need else None
    return ("value", "Yes") if not inside else None


_DEMONYMS = {"american": "US", "canadian": "CA", "british": "GB", "english": "GB", "scottish": "GB", "welsh": "GB", "irish": "IE", "german": "DE", "french": "FR",
             "spanish": "ES", "italian": "IT", "dutch": "NL", "belgian": "BE", "swiss": "CH", "austrian": "AT", "swedish": "SE", "norwegian": "NO", "danish": "DK",
             "finnish": "FI", "polish": "PL", "portuguese": "PT", "greek": "GR", "romanian": "RO", "ukrainian": "UA", "russian": "RU", "turkish": "TR",
             "nigerian": "NG", "kenyan": "KE", "ghanaian": "GH", "south african": "ZA", "egyptian": "EG", "ethiopian": "ET", "ugandan": "UG", "tanzanian": "TZ",
             "moroccan": "MA", "indian": "IN", "pakistani": "PK", "bangladeshi": "BD", "sri lankan": "LK", "chinese": "CN", "japanese": "JP", "korean": "KR",
             "south korean": "KR", "vietnamese": "VN", "thai": "TH", "indonesian": "ID", "malaysian": "MY", "filipino": "PH", "singaporean": "SG",
             "australian": "AU", "new zealand": "NZ", "brazilian": "BR", "mexican": "MX", "argentine": "AR", "argentinian": "AR", "colombian": "CO", "chilean": "CL",
             "peruvian": "PE", "israeli": "IL", "emirati": "AE", "saudi": "SA"}
_CITIZEN_Q_RXS = (
    re.compile(r"(?:are|am)\s+you\s+(?:currently\s+)?(?:an?\s+)?(?:citizen|national)\s+of\s+(?:the\s+)?(?P<c>[a-z.' ]+?)"),
    re.compile(r"(?:are|am)\s+you\s+(?:currently\s+)?an?\s+(?P<c>[a-z.' ]+?)\s+(?:citizen|national)"),
)
_RESIDENCE_STATUS_RX = re.compile(r"(?:do\s+you\s+)?(?:currently\s+)?(?:hold|have|possess)\s+(?:an?\s+)?(?:valid\s+|current\s+)?(?:residence|residency|resident)\s+(?:status|permit|card|visa)\s+(?:in|for)\s+(?:the\s+)?(?P<c>[a-z.' ]+?)")


def _nationality_iso(v):
    t = re.sub(r"\s+", " ", str(v or "")).strip().lower()
    if not t or re.search(r"[/,&]|\band\b|\bor\b", t):
        return None
    return _DEMONYMS.get(t) or _cbn(t) or None


def _citizenship_no(label, nl, yes_no, facts, profile=None):
    """"Are you a US citizen?" / "Do you hold a valid residence status in Japan?": No only from a complete work-authorization list that omits the
    country (and, for citizenship, a stated nationality that is another country). Never Yes, otherwise unknown."""
    wa = facts.get("work_authorization")
    if not yes_no or not isinstance(wa, dict) or wa.get("complete") is not True or not isinstance(wa.get("countries"), list):
        return None
    core = _lead(nl)
    listed = _listed_countries(wa)
    for rx in _CITIZEN_Q_RXS:
        m = rx.fullmatch(core)
        if m:
            c = _single_country(m.group("c"), label) or _DEMONYMS.get(m.group("c").strip())
            n = _nationality_iso(facts.get("nationality"))
            return ("value", "No") if c and n and n != c and c not in listed else None
    m = _RESIDENCE_STATUS_RX.fullmatch(core)
    if m:
        c = _single_country(m.group("c"), label)  # living in a country without a right to work there (a student, say) still means a residence status
        return ("value", "No") if c and c not in listed and c != _home_iso(profile) else None
    return None


_VISA_STATUS_Q_RX = re.compile(r"(?:what\s+is\s+(?:your\s+)?)?(?:(?:current|your)\s+)*(?:visa|work\s+authori[sz]ation|immigration|work\s+permit|employment\s+eligibility)\s+status")


def _visa_status_answer(nl, facts, form):
    """"Visa status": the stated status, in a country where the candidate may work and that the status is clearly about: the only one listed,
    one the status names, or the country of nationality for a citizen."""
    wa = facts.get("work_authorization") if isinstance(facts.get("work_authorization"), dict) else {}
    st = wa.get("status")
    if not _VISA_STATUS_Q_RX.fullmatch(nl) or not isinstance(st, str) or not st.strip():
        return None
    jc, listed = _job_country_iso(form), _listed_countries(wa)
    if not jc or jc not in listed:
        return None
    named = _countries_in_label(st) | {iso for w, iso in _DEMONYMS.items() if re.search(r"\b%s\b" % w, st.lower())}
    if listed == {jc} or named == {jc} or (not named and re.search(r"\bcitizen|\bnational\b", st, re.I) and jc == _nationality_iso(facts.get("nationality"))):
        return ("value", st.strip())
    return None


_LOC_FILLER_WORDS = frozenset("either the of these this those location locations countries country in within or and a state states province provinces region area".split())
_LEAD_ROLE_RX = (
    r"(?:this\s+)?(?:role|position|job|opportunity|vacancy)\s+is\s+(?:only\s+)?(?:open|available)\s+(?:only\s+)?(?:to|for)\s+(?:candidates|applicants|residents|people)\s+"
    r"(?:currently\s+)?(?:in|based\s+in|located\s+in|living\s+in|residing\s+in)\s+(?P<l>[^.?]+?)",
    r"(?:candidates|applicants)\s+must\s+(?:currently\s+)?(?:live|reside|be\s+(?:based|located|resident))\s+(?:in|within)\s+(?P<l>[^.?]+?)",
    r"(?:we\s+)?(?:can\s+)?only\s+(?:hire|consider|accept)\s+(?:candidates|applicants|people)\s+(?:currently\s+)?(?:in|based\s+in|located\s+in|living\s+in)\s+(?P<l>[^.?]+?)",
)
_RESIDENCE_Q_RX = re.compile(r"(?:are|do)\s+you\s+(?:currently\s+)?(?:location|located|based|reside|live|living|resident)\s*(?:in|within)?\s*(?P<c>.*)", re.I)
_RESTRICTION_RX = re.compile(r"\b(?:open|available|restricted|limited)\s+(?:only\s+)?to\b|\bonly\s+(?:available|open)\b|\bmust\s+(?:currently\s+)?(?:live|reside|be\s+(?:based|located|resident))|"
                             r"\bif\s+(?:no|not)\b|\b(?:please\s+)?(?:stop|do\s+not\s+(?:continue|apply)|don'?t\s+apply)\b|\bonly\s+(?:hire|consider|accept)\b|\brequired\s+to\s+(?:live|reside)\b", re.I)


def _resolve_places(text):
    """Split a place list into ([("country", iso) | ("state", code) | ("area", name)], leftover words). Cities and anything else stay in leftover."""
    t = re.sub(r"\bU\.S\.(A\.)?", "US", text)
    t = re.sub(r"\bU\.K\.", "UK", t)
    toks = re.findall(r"[A-Za-z][A-Za-z'\u2019-]*", t)
    places, left, i = [], [], 0
    while i < len(toks):
        for n in (4, 3, 2, 1):
            if len(toks[i:i + n]) < n:
                continue
            chunk = " ".join(toks[i:i + n])
            low = chunk.lower()
            if n == 1 and low == "us" and chunk != "US":
                continue  # the pronoun
            iso, st = _cbn(chunk), _US_STATES.get(low)
            if iso and st:
                return [("ambiguous", low)], []
            if iso:
                places.append(("country", iso))
            elif st:
                places.append(("state", st))
            elif low in KNOWN_AREA_NAMES:
                places.append(("area", low))
            else:
                continue
            i += n
            break
        else:
            if toks[i].lower() not in _LOC_FILLER_WORDS:
                left.append(toks[i])
            i += 1
    return places, left


_TWO_CONTINENTS = frozenset("TR RU KZ GE AM AZ CY EG".split())
_AMERICAN_AREAS = {"south america", "latam", "latin america"}


def _area_unclear(area, home, region):
    """True when people disagree on whether ``home`` belongs to ``area``: countries on two continents, Central America and the Caribbean for
    "North America", and a named part of the home continent ("Western Europe" from the United Kingdom)."""
    if area in ISO_SET_ALIASES:
        return False
    subs = SUBREGION_ALIASES.get(area)
    here = {_default_regions().get(iso) for iso, sub in _default_subregions().items() if sub in subs} if subs else {area}
    if home in _TWO_CONTINENTS:
        return bool(here & {"europe", "asia", "africa"})
    if not subs or area in _AMERICAN_AREAS:
        return False
    return (region or _default_regions().get(home)) in here and not (area in ("north america", "namer") and _default_subregions().get(home) == "South America")


def _location_yesno(label, nl, yes_no, profile):
    """"Are you located in the UK or Poland?" / "This role is open to candidates in X. Do you currently live there?".
    Yes when the candidate's home country is one of the places (or inside a named region). No only when every place named resolves to a country,
    a US state or a known bloc/region and none is or contains the home country: plans, relocation, cities and negated wording stay unknown."""
    home = _home_iso(profile)
    if not yes_no or not home:
        return None
    flat = re.sub(r"\bU\.K\.", "UK", re.sub(r"\bU\.S\.(A\.)?", "US", re.sub(r"\s+", " ", label.strip())))  # "U.S. or" is not a sentence end
    sentences = [x for x in re.split(r"(?<=[.?!])\s+", flat) if x.strip(" .?!")]
    qs = [(i, x) for i, x in enumerate(sentences) if _RESIDENCE_Q_RX.fullmatch(x.strip().rstrip("?. "))]
    if len(qs) != 1:
        return None
    qi, q = qs[0]
    mq = _RESIDENCE_Q_RX.fullmatch(q.strip().rstrip("?. "))
    rest = mq.group("c").strip()
    lead_list = ""
    for x in sentences[:qi]:
        for rx in _LEAD_ROLE_RX:
            m = re.fullmatch(rx, x.strip().rstrip("."), re.I)
            if m:
                lead_list = m.group("l")
    if re.fullmatch(r"(?:this|that)\s+location|there|here|one\s+of\s+(?:these|the\s+following)(?:\s+\w+)?", rest, re.I):
        rest = lead_list
    if not rest:
        return None
    places, left = _resolve_places(rest)
    if not places or left or any(k == "ambiguous" for k, _v in places):
        return None
    # "Are you located in Germany? If not, are you willing to relocate?" asks two things
    if any("?" in x or re.search(r"\b(?:willing|relocat\w*|plan(?:ning)?|intend|prepared|moving|move)\b", x, re.I) for i, x in enumerate(sentences) if i != qi):
        return None
    try:
        hm = home_from_profile(profile)
    except Exception:  # noqa: BLE001  (a profile the geography helpers cannot read: stay unknown)
        return None
    inside = {n for k, n in places if k == "area"}
    if home in {v for k, v in places if k == "country"} or inside & set(hm["regions"]):
        return ("value", "Yes")
    if inside & set(hm["exclusion_regions"]) or any(_area_unclear(n, home, hm["region"]) for n in inside) or any(k == "state" for k, _v in places) and home == "US":
        return None
    return ("value", "No")


def restricted_residence_no(label, profile):
    """True when the label states a residence restriction ("open only to candidates in X", "must currently live in", "if no, stop here")
    and the truthful answer for this candidate is No: the job is closed to them."""
    if not _RESTRICTION_RX.search(str(label)):
        return False
    r = _location_yesno(str(label), norm_label(str(label)), True, profile)
    return bool(r and r[0] == "value" and r[1] == "No")


_HAS_DEGREE_RX = re.compile(r"(?:do\s+you\s+)?(?:currently\s+)?(?:have|hold|possess|completed)\s+(?:a|an|your)\s+(?:(?:completed|university)\s+)?"
                            r"(?P<l>bachelor'?s?|master'?s?|doctorate|doctoral|ph\.?\s?d|associate'?s?)(?:\s+degree)?(?P<up>\s+or\s+(?:higher|above))?")


def _has_degree_answer(nl, yes_no, profile):
    """"Do you have a Bachelor's degree (or higher)?": Yes when a finished one is listed. Never No, the list may leave one out; a named subject
    or "or equivalent experience" is left to the candidate."""
    m = _HAS_DEGREE_RX.fullmatch(_lead(nl)) if yes_no else None
    level = _degree_level("phd" if m.group("l").startswith("doctora") else m.group("l") + " degree") if m else None
    edu = (profile or {}).get("education")
    if not level or not isinstance(edu, list):
        return None
    ranks = [lv[1] for lv in (_degree_level(e.get("qualification") or "") for e in edu if isinstance(e, dict) and _finished(e)) if lv]
    return ("value", "Yes") if any(x == level[1] or (m.group("up") and x > level[1]) for x in ranks) else None


def _topic_answer(label, nl, kind, options, yes_no, facts, profile, form):
    """First matching topic template over the stated facts, or None."""
    facts = facts or {}
    fns = (lambda: _lang_answer(label, nl, kind, options, yes_no, facts),
           lambda: _multi_skill_answer(nl, kind, options, facts),
           lambda: _fact_skill_threshold_v2(nl, facts) if yes_no else None,
           lambda: _fact_compound_experience(nl, facts) if yes_no else None,
           lambda: _self_rating_none(nl, options, facts, yes_no),
           lambda: _fact_capability_complete(label, nl, facts) if yes_no and facts.get("skills_complete") is True else None,
           lambda: _fact_skill_years_complete(nl, facts) if not yes_no and facts.get("skills_complete") is True else None,
           lambda: _employment_answer(label, nl, facts) if yes_no else None,
           lambda: _salary_unit_answer(nl, options, facts),
           lambda: _current_salary_answer(label, nl, kind, options, facts, form),
           lambda: _education_answer(nl, kind, options, facts, yes_no),
           lambda: _has_degree_answer(nl, yes_no, profile),
           lambda: _dob_answer(nl, kind, options, facts, yes_no),
           lambda: _personal_answer(label, nl, kind, options, facts, profile, yes_no),
           lambda: _topic_experience(nl, facts, yes_no),
           lambda: _arrangement_answer(nl, kind, options, facts, profile, yes_no, form),
           lambda: _visa_answer(label, yes_no, facts, form, profile),
           lambda: _visa_status_answer(nl, facts, form),
           lambda: _citizenship_no(label, nl, yes_no, facts, profile),
           lambda: _location_yesno(label, nl, yes_no, profile))
    if kind in ("declaration", "file") or ai_declaration(label):
        return None
    for fn in fns:
        r = fn()
        if r is not None:
            return r
    return None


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
    r"\bhybrid\s+(in|from|out\s+of|at)\b",
    r"\b(is|are)\s+(a\s+)?(hybrid|on-?site|in-?office)\b",
) + tuple(re.compile(p) for p in _P_HYBRID))
_RELOCATE_RXS = tuple(re.compile(p) for p in [r"\brelocat(e|ing|ion)\s+to\b"] + _P_RELOCATE)
_AUTH_CATS = ("work_authorization", "visa_sponsorship")


def _about_home_country(nl, profile):
    """True when an authorization/sponsorship question is about where the candidate already lives ("your current location",
    "your country of residence", or the home country by name): unanswered, it stays a question for the user, not a block."""
    if re.search(r"\b(your|my)\s+(current\s+|home\s+)?(location|country|region)\b|country\s+of\s+(current\s+|legal\s+)?residence"
                 r"|where\s+you\s+(currently\s+)?(live|reside|are\s+(based|located))|\b(location|place|city|country)\s+you\s+(currently\s+)?(live|reside)\b", nl):
        return True
    home = _home_iso(profile)
    return bool(home) and any(country_iso2(w) == home for w in re.findall(r"[a-z][a-z .'-]+?(?=\?|$|,|\s+(?:without|or|and)\b)", nl)
                              if len(w.strip()) > 3 and _cbn(w.strip()))


def _asks_office(nl, key=None):
    return key == "open_to_hybrid" or any(rx.search(nl) for rx in _OFFICE_RXS)


def asks_relocation_only(label, key=None):
    """The question is about moving and says nothing about attending an office or working on site or hybrid."""
    nl = norm_label(label or "")
    return (key == "willing_to_relocate" or any(rx.search(nl) for rx in _RELOCATE_RXS)) and not _asks_office(nl, key)


def apply_if_relocation_asked(profile):
    """``work_preferences.apply_if_relocation_asked``; left out, relocation questions follow ``apply_if_office_abroad``."""
    wp = (profile or {}).get("work_preferences")
    wp = wp if isinstance(wp, dict) else {}
    own = wp.get("apply_if_relocation_asked")
    return (wp.get("apply_if_office_abroad") if own is None else own) is True


def _location_bound_form(detail, form, profile):
    """The user's rule (2026-12-11): a country on a post is information; the APPLICATION tying the job to a place is not.
    Skip when the form (a) asks about work authorization / visa sponsorship anywhere other than the candidate's own country
    (answered "not authorised" / "needs sponsorship", or not answerable as being about the home country), or (b) asks whether
    the candidate will come to / work from an office, work hybrid or on site, or relocate (each has its own apply_if_* setting,
    which lets the job through). Questions about the candidate's own
    location ("sponsorship to work in your country of residence") do not count."""
    wp = (profile or {}).get("work_preferences") if isinstance((profile or {}).get("work_preferences"), dict) else {}
    apply_sponsor, apply_office = wp.get("apply_if_sponsorship_needed") is True, wp.get("apply_if_office_abroad") is True
    for e in detail:
        nl = norm_label(e.get("label") or "")
        cat, val = e.get("category"), str(e.get("value") or "").strip().lower()
        if e.get("status") == "answered" and val == "no" and restricted_residence_no(e.get("label") or "", profile):
            return "SKIPPED_GEO_RESTRICTED", ["the application restricts the role to residents of places the candidate does not live in: %r" % e.get("label")]
        if _OWN_COUNTRY_AUTH_RX.fullmatch(nl):
            continue  # about where the candidate already lives
        if cat in _AUTH_CATS and not apply_sponsor:
            # what was asked decides which answer is the good one: "Will you require sponsorship for work authorization?" is fine with No
            it = _visa_intent(str(e.get("label") or ""))
            # a whole-label sponsorship template is a sponsorship question whichever category its words fell in ("sponsorship for employment authorization")
            asks = it[0] if it else "sponsor" if cat == "visa_sponsorship" or any(rx.fullmatch(nl) for rx in _SP_TEMPLATE_RXS) else "auth"
            home_ok = e.get("status") == "answered" and (val.startswith("yes" if asks == "auth" else "no") or _VISA_STATUS_Q_RX.fullmatch(nl))
            foreign = True
            if e.get("status") != "answered":
                # unanswerable: location-bound only when it names a foreign country, or the role itself sits in one
                # ("Will you require visa sponsorship?" on a global remote role ties the job to no country)
                home = _home_iso(profile)
                named = _countries_in_label(str(e.get("label") or ""))
                jc = _job_country_iso(form)
                if jc == "US" and re.search(r"\bgeorgia\b", nl):
                    named -= {"GE"}  # the US state
                wa = ((profile or {}).get("facts") or {}).get("work_authorization") if isinstance((profile or {}).get("facts"), dict) else None
                mine = {home} | _listed_countries(wa)  # a country the candidate may work in is not a foreign one: the question waits for an answer
                foreign = (not _about_home_country(nl, profile)) and (bool(named - mine) or (not named and bool(jc) and jc not in mine))
            if not home_ok and foreign:
                return "SKIPPED_WORK_AUTH_REQUIRED", ["the application asks about work authorization/visa status outside %s: %r"
                                                      % (_home_iso(profile) or "the candidate's country", e.get("label"))]
        blocked = ((_asks_office(nl, e.get("key")) and not apply_office)
                   or (asks_relocation_only(e.get("label"), e.get("key")) and not apply_if_relocation_asked(profile)))
        if blocked and _job_country_iso(form) != _home_iso(profile):  # an office in the candidate's own country binds nothing
            return "SKIPPED_GEO_RESTRICTED", ["the application asks about office attendance / on-site, hybrid or relocation: %r" % e.get("label")]
    return None, []


_TYPEAHEAD_PLACE_RX = re.compile(r"\b(locations?|located|residence|reside|live|based|country|city|work from)\b")


def check_form(form, profile):
    if form is None:
        form = {}
    if not isinstance(form, dict) or not isinstance(form.get("fields") or [], list):
        raise UsageError("form must be an object with a list of fields")
    fields = form.get("fields") or []
    known = effective_known_answers(profile)
    unknown = merged_unknown_patterns(profile)
    all_facts = merged_facts(profile)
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
        facts = _facts_for_wording(label, options, all_facts)
        choice = kind in CHOICE_KINDS or bool(options)
        yes_no = bool(QUESTION_RX.match(nl)) or (len(options) >= 2 and all(_yn_option(o) for o in options))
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
            # That holds for the derived country/location and for the user's own answer to exactly this place question
            # ("What location do you intend to work from?"), never a reworded match.
            k = _match_known(nl, known, kind, False)
            own_place = bool(k) and not k.get("derived") and k.get("matched_via") != "fuzzy" and bool(_TYPEAHEAD_PLACE_RX.search(nl))
            if k and (k.get("key") in ("country", "location") or own_place) and not _match_unknown(nl, unknown, kind, options):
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
                picked = _consent_answer(label, nl, kind, options, facts)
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
            if not (fa and fa[0] == "value") and cat not in ("third_party", "consent_declaration", "eeo", "external_task"):
                fa = _topic_answer(label, nl, kind, options, yes_no, facts, profile, form) or fa
            if cat == "graduation_year" and not (fa and fa[0] == "value"):
                kg = _match_known(nl, [dict(e, derived=True) for e in known if str(e.get("key", "")).startswith("graduation_year")], kind, yes_no)
                fa = ("value", kg["value"]) if kg else fa
            if fa and fa[0] == "value":
                value = fa[1]
                if choice and isinstance(value, list):
                    picked = value if options and all(v in options for v in value) else None
                elif choice:
                    picked = _pick_option(value, options) if options else None
                    if picked is None and options and cat == "timezone_commitment":
                        picked = _pick_timezone_option(tz_name, tz_off, options)
                    if picked is None and options and cat == "availability_notice":
                        picked = _pick_notice_bucket(value, options)
                    if picked is None and options:
                        picked = _pick_yes_no_option(value, options, nl) or _pick_numeric_bucket(value, options)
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
            # the facts gave nothing: the user's own answer to exactly this label counts (never a reworded match).
            # Legal categories are excluded, apart from the ones listed in _OWN_ANSWER_CATS.
            if cat in _OWN_ANSWER_CATS or (not u.get("legal") and cat not in _NO_OWN_FALLBACK_CATS
                                           and kind not in ("declaration", "file") and not (fa and fa[0] == "value")):
                mine = _match_known_choice(nl, [e for e in known if not e.get("derived")], kind, yes_no, options)
                mine = mine["value"] if mine and mine.get("matched_via") != "fuzzy" else None
                if mine is not None and options:
                    mine = _pick_option(mine, options) or _pick_yes_no_option(mine, options, nl)
                if mine is not None:
                    answers[label] = mine
                    entry.update(status="answered", value=mine, category=cat, source="known answer")
                    detail.append(entry)
                    continue
            legal_hit = mark_unknown(entry, label, required, cat, bool(u.get("legal")) or kind == "declaration", fa[2] if fa else None,
                                     fa[1] if fa else "label:" + nl if cat == "consent_declaration" else None) or legal_hit
        else:
            k = None if kind == "declaration" else _match_known_choice(nl, known, kind, yes_no, options)
            fa = None
            if not k and kind not in ("declaration", "file") and yes_no and facts:
                # yes/no capability question ("Do you write tests using Jest alongside Playwright or Cypress?") answered from facts.skills
                fa = _fact_skill_capability(label, nl, facts)
            if not k and not fa and kind not in ("declaration", "file"):
                fa = _topic_answer(label, nl, kind, options, yes_no, facts, profile, form)
            if fa and fa[0] == "value":
                value = fa[1]
                if choice and isinstance(value, list):
                    picked = value if options and all(v in options for v in value) else None
                    if picked is None:
                        legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                                 "profile fact answer %r is not among the field's options" % (value,)) or legal_hit
                        detail.append(entry)
                        continue
                    value = picked
                elif choice:
                    picked = (_pick_option(value, options) or _pick_yes_no_option(value, options, nl)) if options else None
                    if picked is None:
                        legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                                 "profile fact answer %r is not one of the field's options" % value) or legal_hit
                        detail.append(entry)
                        continue
                    value = picked
                answers[label] = value
                entry.update(status="answered", value=value, category="skill_capability", source="profile facts")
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
                    if picked is None and options and k.get("key") in ("degree", "highest_education"):
                        picked = _pick_degree_option(value, options)
                    if picked is None and options and k.get("key") == "state":
                        picked = _pick_state_option(value, options)
                    if picked is None and options and k.get("key") in ("country", "location", "work_from_location"):
                        picked = _other_country_option(profile, options)
                    if picked is None and options and k.get("boolean"):
                        picked = _pick_yes_no_option(value, options, nl)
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
