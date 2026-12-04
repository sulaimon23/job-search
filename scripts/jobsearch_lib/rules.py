"""Deterministic skip-rule engine (BUILD-SPEC section 4)."""
import math
import re
from functools import lru_cache
from urllib.parse import urlsplit, parse_qsl, unquote

from . import fx as fxmod
from . import locality as localitymod
from .countries import as_list, country_iso2, norm_country
from .paths import UsageError

SKIP_CODES = [
    "SKIPPED_EXCLUDED_PLATFORM", "SKIPPED_LOGIN_REQUIRED", "SKIPPED_ACCOUNT_CREATION_REQUIRED", "SKIPPED_CAPTCHA_OR_VERIFICATION",
    "SKIPPED_SITE_INACCESSIBLE", "SKIPPED_VACANCY_CLOSED", "SKIPPED_EMPLOYER_UNVERIFIED", "SKIPPED_UNKNOWN_MANDATORY_FIELD",
    "SKIPPED_UNKNOWN_LEGAL_DECLARATION", "SKIPPED_GEO_RESTRICTED", "SKIPPED_GEO_UNVERIFIED", "SKIPPED_WORK_AUTH_REQUIRED",
    "SKIPPED_BELOW_MIN_COMPENSATION", "SKIPPED_COMPENSATION_UNVERIFIED", "SKIPPED_TECHNICAL_MISMATCH", "SKIPPED_CV_UNAVAILABLE",
    "SKIPPED_DUPLICATE_APPLICATION", "SKIPPED_DUPLICATE_OUTREACH", "SKIPPED_DO_NOT_CONTACT", "SKIPPED_NO_VERIFIED_EMAIL",
    "SKIPPED_NO_CONTACT_FOUND", "SKIPPED_EMAIL_QUOTA_REACHED", "SKIPPED_GMAIL_UNAVAILABLE", "SKIPPED_ATTACHMENT_FAILED",
    "SKIPPED_BROWSER_UNAVAILABLE", "SKIPPED_MODE_FORBIDDEN", "SKIPPED_LOCALITY_OUT_OF_SCOPE",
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


def tz_offset(v):
    """UTC offset as float from a number or a numeric string ("-5", "UTC+1"); None when not numeric/finite/in range."""
    f = finite_number(v)
    if f is None and isinstance(v, str):
        m = _TZ_RX.match(v)
        f = float(m.group(1)) if m else None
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


def home_from_profile(profile, subregion_of=None, region_of=None):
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
    offset = tz_offset(tzc.get("utc_offset_hours")) if tzc.get("utc_offset_hours") is not None else None
    if offset is None and tzc.get("name"):
        try:
            import datetime
            from zoneinfo import ZoneInfo
            offset = datetime.datetime.now(ZoneInfo(str(tzc["name"]))).utcoffset().total_seconds() / 3600.0
        except Exception:
            offset = None
    accept, excl = _home_region_names(region, iso2, subregion_of if subregion_of is not None else _default_subregions())
    return {"iso2": iso2, "country": loc.get("country") or iso2 or "the candidate's country", "region": region or None,
            "regions": accept, "exclusion_regions": excl, "utc_offset": offset}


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
    m = re.sub(r"[\s_-]+", "", str(v or "").strip().lower())
    if m in ("onsite", "inoffice", "office", "inperson", "onpremise", "onpremises"):
        return "onsite"
    return m if m in ("remote", "hybrid") else str(v or "").strip().lower()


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


def check_geography(geo, home=None, locality_res=None, role_country=None):
    home = home or home_from_profile(None)
    name = home["country"]
    g = geo if isinstance(geo, dict) else {}
    if not g:
        return "SKIPPED_GEO_UNVERIFIED", ["no geography information recorded; plain remote is never sufficient"]
    mode = norm_work_mode(g.get("work_mode"))
    code, rs = check_locality(g, mode, locality_res, role_country)
    if code:
        return code, rs
    relocation = is_true(g, "relocation_support") or is_true(g, "visa_sponsorship")
    req = as_list(g.get("requires_residence_in"))
    if req and not _mentions_home(req, home) and not (relocation and mode in ("hybrid", "onsite")):
        return "SKIPPED_GEO_RESTRICTED", ["residence in %s required; candidate resides in %s" % (",".join(str(x) for x in req), home["iso2"] or name)]
    if is_restrictive(g, "requires_existing_work_authorization"):
        return "SKIPPED_WORK_AUTH_REQUIRED", ["existing work authorization in the hiring country is required"]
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
        return dict(out, monthly_usd=None, error=r.get("error", "fx unavailable"))
    out["monthly_usd"] = float(m)
    if per == "hour":
        out["hourly_usd"] = float(m) / fxmod.monthly_local(1, "hour")
    return out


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
        if finite_number(m) is None:
            r = dict(r, monthly_usd=None)
        elif hourly:
            r = dict(r, monthly_usd=float(m), hourly_usd=float(m) / fxmod.monthly_local(1, "hour"))
        return r

    def value(r):
        return r["hourly_usd"] if hourly else r["monthly_usd"]
    if floor["monthly_usd"] is None:
        return unv, ["cannot verify the salary floor %s (%s)" % (floor["label"], floor["error"])], info
    fl = floor["hourly_usd"] if hourly else floor["monthly_usd"]
    fl_txt = "%.2f %s" % (fl, unit) + ("" if floor["label"] in ("%g %s" % (fl, unit),) else " (%s)" % floor["label"])
    if "requires_accepting_amount" in amounts:
        r = monthly(amounts["requires_accepting_amount"])
        info["requires_accepting_monthly_usd"] = r.get("monthly_usd")
        if r.get("monthly_usd") is None:
            return unv, ["cannot verify the amount the candidate must accept (%s)" % r.get("error", "fx unavailable")], info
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
    if value(r) < fl:
        return "SKIPPED_BELOW_MIN_COMPENSATION", ["%s %.2f %s is below the floor of %s" % (word, value(r), unit, fl_txt)], info
    return None, ["%s %.2f %s meets the floor of %s" % (word, value(r), unit, fl_txt)], info


def check_technical(tf):
    if tf is None:
        return "na", None, ["no technical fit score supplied"]
    if not isinstance(tf, dict):
        return "fail", "SKIPPED_TECHNICAL_MISMATCH", ["technical_fit is malformed (expected {score})"]
    if tf.get("score") is None:
        return "na", None, ["no technical fit score supplied"]
    sc = finite_number(tf.get("score"))
    if sc is None or not 0.0 <= sc <= 1.0:
        return "fail", "SKIPPED_TECHNICAL_MISMATCH", ["technical fit score %r is not a number in [0, 1]" % (tf.get("score"),)]
    if sc < 0.5:
        return "fail", "SKIPPED_TECHNICAL_MISMATCH", ["technical fit score %.2f < 0.5" % sc]
    return "pass", None, ["technical fit %.2f" % sc]


# ---------------------------------------------------------------- form (BUILD-SPEC 4 + 8F)
@lru_cache(maxsize=4096)
def _rx(p):
    return re.compile(p, re.I)


DECLINE_RX = re.compile(r"decline|prefer not|don.?t wish|do not wish|rather not|not to (say|disclose|answer)", re.I)
QUESTION_RX = re.compile(r"^(are|am|do|does|did|is|was|were|can|could|will|would|have|has|had|should|may|might|shall)\b", re.I)
YES_NO = {"yes", "no", "y", "n", "true", "false"}
CHOICE_KINDS = ("select", "radio", "checkbox", "multiselect", "dropdown")


def norm_label(label):
    """Lower-case label without decoration: leading "Your", trailing "*", "(required)", "(optional)" and punctuation."""
    s = re.sub(r"\s+", " ", str(label or "")).strip().lower()
    for _ in range(6):
        prev = s
        s = re.sub(r"^[\s*:\-]+", "", s)
        s = re.sub(r"(\s*\((required|optional|mandatory)\)|\s*\brequired\b|[\s*:?.!•]+)$", "", s)
        s = re.sub(r"^(please\s+(enter|provide|share)\s+|enter\s+)?your\s+", "", s)
        if s == prev:
            break
    return s.strip()


def _match_unknown(nlabel, entries):
    ordered = [e for e in entries if e.get("category") == "third_party"] + [e for e in entries if e.get("category") != "third_party"]
    for e in ordered:
        for p in e.get("patterns", []):
            if _rx(p).search(nlabel):
                return e
    return None


def _match_known(nlabel, entries, kind, yes_no):
    for e in entries:
        kinds = e.get("kinds")
        if kind == "file":
            if not kinds or "file" not in kinds:
                continue
        elif kinds and kind not in kinds:
            continue
        if yes_no and not e.get("boolean"):
            continue
        for p in e.get("patterns", []):
            if _rx(p).fullmatch(nlabel):
                return e
    return None


def _pick_option(value, options):
    v = str(value).strip().lower()
    for o in options:
        if str(o).strip().lower() == v:
            return o
    return None


_BUCKET_RANGE_RX = re.compile(r"^(\d+(?:\.\d+)?)\s*[-–to]+\s*(\d+(?:\.\d+)?)$")
_BUCKET_PLUS_RX = re.compile(r"^(\d+(?:\.\d+)?)\s*\+$")
_BUCKET_UNDER_RX = re.compile(r"^(?:less than|under|<)\s*(\d+(?:\.\d+)?)$")
_BUCKET_OVER_RX = re.compile(r"^(?:more than|over|>)\s*(\d+(?:\.\d+)?)$")


def _parse_bucket(option):
    s = re.sub(r"\s+", " ", str(option)).strip().lower()
    m = _BUCKET_RANGE_RX.match(s)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = _BUCKET_PLUS_RX.match(s)
    if m:
        return float(m.group(1)), math.inf
    m = _BUCKET_UNDER_RX.match(s)
    if m:
        return 0.0, float(m.group(1)) - 1e-9
    m = _BUCKET_OVER_RX.match(s)
    if m:
        return float(m.group(1)) + 1e-9, math.inf
    return None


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


def check_form(form, profile):
    if form is None:
        form = {}
    if not isinstance(form, dict) or not isinstance(form.get("fields") or [], list):
        raise UsageError("form must be an object with a list of fields")
    fields = form.get("fields") or []
    known = profile.get("known_answers", [])
    unknown = profile.get("unknown_patterns", [])
    answers, blank, unknown_fields, detail = {}, [], [], []
    legal_hit = False

    def mark_unknown(entry, label, required, cat, is_legal, why=None):
        if not required:
            blank.append(label)
            entry.update(status="blank_optional", category=cat)
            return False
        unknown_fields.append({"label": label, "category": cat, "legal": is_legal})
        entry.update(status="unknown", category=cat, legal=is_legal)
        if why:
            entry["why"] = why
        return is_legal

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
        u = _match_unknown(nl, unknown)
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
            if cat == "consent_declaration":
                picked = _pick_consent_option(options) if options else "Yes"
                if picked is not None:
                    answers[label] = picked
                    entry.update(status="answered", value=picked, category=cat, source="auto-consent: privacy/terms declaration")
                    detail.append(entry)
                    continue
            legal_hit = mark_unknown(entry, label, required, cat, bool(u.get("legal")) or kind == "declaration") or legal_hit
        else:
            k = None if kind == "declaration" else _match_known(nl, known, kind, yes_no)
            if not k:
                legal_hit = mark_unknown(entry, label, required, "unmapped", kind == "declaration") or legal_hit
            else:
                value = k["value"]
                if choice:
                    picked = _pick_option(value, options) if options else None
                    if picked is None and options:
                        picked = _pick_numeric_bucket(value, options)
                    if picked is None:
                        legal_hit = mark_unknown(entry, label, required, "answer_not_in_options", False,
                                                 "profile answer %r is not one of the field's options" % value) or legal_hit
                        detail.append(entry)
                        continue
                    value = picked
                answers[label] = value
                entry.update(status="answered", value=value, source=k.get("source"), key=k.get("key"))
        detail.append(entry)
    code, reasons = None, []
    if unknown_fields:
        code = "SKIPPED_UNKNOWN_LEGAL_DECLARATION" if legal_hit else "SKIPPED_UNKNOWN_MANDATORY_FIELD"
        reasons = ["required field without a known truthful answer: %s [%s]" % (x["label"], x["category"]) for x in unknown_fields]
    return code, reasons, {"answers": answers, "blank_optional": blank, "unknown_fields": unknown_fields, "fields": detail}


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
        code, rs = check_geography(p.get("geo"), home_from_profile(profile, sub_of, region_of), localitymod.resolve(profile, region_of), p.get("country"))
        checks["geography"] = {"status": "fail" if code else "pass", "code": code, "reasons": rs}
    else:
        checks["geography"] = dict(skipped)
    if "compensation" in wanted:
        code, rs, info = check_compensation(p.get("compensation"), resolve_floor(profile, fx_fn), fx_fn)
        checks["compensation"] = {"status": "fail" if code else "pass", "code": code, "reasons": rs, "info": info}
    else:
        checks["compensation"] = dict(skipped)
    if "technical" in wanted:
        st, code, rs = check_technical(p.get("technical_fit"))
        checks["technical"] = {"status": st, "code": code, "reasons": rs}
    else:
        checks["technical"] = dict(skipped)
    finfo = {"answers": {}, "blank_optional": [], "unknown_fields": [], "fields": []}
    if "form" in wanted:
        if explicit and p.get("form") is None:
            raise UsageError("checks includes 'form' but no form.fields were supplied")
        code, rs, finfo = check_form(p.get("form"), profile)
        checks["form"] = {"status": "fail" if code else ("pass" if p.get("form") else "na"), "code": code, "reasons": rs}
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
                "form_fields": finfo["fields"]})
    return out
