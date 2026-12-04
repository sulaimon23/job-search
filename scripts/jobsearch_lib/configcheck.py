"""Static validation of the two workspace config files against the bundled example schemas."""
import json
import re

from . import cv as cvmod
from . import locality as localitymod
from .paths import REPO_ROOT, load_json_file, user_config_dir

PROFILE = "candidate-profile.json"
SELECTION = "cv-selection.json"

# Substrings (lower case) that only occur in the bundled example data.
PLACEHOLDERS = [
    "jane@example.com", "jane doe", "janedoe", "jane-doe", "jane_doe", "+254 700 000000", "700 000000",
    "example university", "example\\\\s+university", "example corp", "sample contract work", "example cloud practitioner",
    "example issuer",
]
# Example patterns tied to the example candidate's home country.
HOME_TOKENS = ("kenya", "nairobi")

NUM = (int, float)
PERIODS = ("hour", "day", "week", "month", "year")
DEFAULT_PARALLEL_AGENTS = 5
DEFAULT_EMAILS_AS_DRAFTS = True
MIN_PARALLEL_AGENTS, MAX_PARALLEL_AGENTS = 1, 10


def _kind(v):
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, NUM):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "null" if v is None else type(v).__name__


def _is(v, kind):
    return _kind(v) == kind


def _example(name):
    return load_json_file(REPO_ROOT / "config" / (name[:-5] + ".example.json"))


def _check_shape(errors, where, obj, example, optional=()):
    """Require every key of ``example`` (except ``optional``/underscore keys) with the example's JSON type."""
    if not isinstance(obj, dict):
        errors.append("%s: expected an object, got %s" % (where, _kind(obj)))
        return False
    for key, ex in example.items():
        if key.startswith("_") or key in ("form_matching_note", "notes"):
            continue
        if key not in obj:
            if key not in optional:
                errors.append("%s: missing required key %r" % (where, key))
            continue
        want = _kind(ex)
        if _kind(obj[key]) != want:
            errors.append("%s.%s: expected %s, got %s" % (where, key, want, _kind(obj[key])))
    return True


def _regex(errors, where, pattern):
    if not isinstance(pattern, str):
        errors.append("%s: pattern must be a string" % where)
        return
    try:
        re.compile(pattern)
    except re.error as exc:
        errors.append("%s: invalid regex %r (%s)" % (where, pattern, exc))


def _load(workspace, name, errors):
    path = user_config_dir(workspace) / name
    if not path.is_file():
        errors.append("%s: file not found at %s" % (name, path))
        return None
    try:
        return load_json_file(path)
    except (OSError, ValueError) as exc:
        errors.append("%s: cannot parse JSON (%s)" % (name, exc))
        return None


def _check_minimum_compensation(errors, mc):
    if not isinstance(mc, dict):
        return
    amount = mc.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, NUM) or not amount > 0 or amount == float("inf"):
        errors.append("minimum_compensation.amount: expected a positive number, got %r" % (amount,))
    cur = mc.get("currency")
    if not isinstance(cur, str) or not re.match(r"^[A-Za-z]{3}$", cur):
        errors.append("minimum_compensation.currency: expected a 3-letter ISO 4217 code, got %r" % (cur,))
    if mc.get("period") not in PERIODS:
        errors.append("minimum_compensation.period: expected one of %s, got %r" % ("/".join(PERIODS), mc.get("period")))
    basis = mc.get("basis", "gross")
    if basis is not None and (not isinstance(basis, str) or basis.strip().lower() != "gross"):
        errors.append("minimum_compensation.basis: only \"gross\" is supported, got %r (enter the gross amount)" % (basis,))
    if "apply_if_unstated" in mc and not isinstance(mc["apply_if_unstated"], bool):
        errors.append("minimum_compensation.apply_if_unstated: expected true or false, got %r" % (mc["apply_if_unstated"],))


def _check_locality(errors, warnings, loc):
    """Optional ``locality``: {scope, regions, countries, include_home_country}."""
    if loc is None:
        return
    if not isinstance(loc, dict):
        errors.append("locality: expected an object, got %s" % _kind(loc))
        return
    scope = loc.get("scope")
    if scope not in localitymod.SCOPES:
        errors.append("locality.scope: expected one of %s, got %r" % ("/".join(localitymod.SCOPES), scope))
    regions, countries = loc.get("regions", []), loc.get("countries", [])
    if not isinstance(regions, list) or any(not isinstance(r, str) for r in regions):
        errors.append("locality.regions: expected an array of strings")
        regions = []
    if not isinstance(countries, list) or any(not isinstance(c, str) for c in countries):
        errors.append("locality.countries: expected an array of strings")
        countries = []
    bad = [r for r in regions if r not in localitymod.REGIONS]
    if bad:
        errors.append("locality.regions: %s not allowed (use %s)" % (bad, ", ".join(localitymod.REGIONS)))
    known = localitymod.country_regions()
    bad = [c for c in countries if not re.match(r"^[A-Z]{2}$", c) or (known and c not in known)]
    if bad:
        errors.append("locality.countries: %s are not ISO 3166 alpha-2 codes listed in registry/countries.json" % bad)
    if "include_home_country" in loc and not isinstance(loc["include_home_country"], bool):
        errors.append("locality.include_home_country: expected boolean, got %s" % _kind(loc["include_home_country"]))
    if scope == "regions" and not regions:
        warnings.append("locality: scope is 'regions' but regions is empty; only the home country will be in scope")
    if scope == "countries" and not countries:
        warnings.append("locality: scope is 'countries' but countries is empty; only the home country will be in scope")


def _parallel_agents_error(rs):
    """Error text for an invalid ``run_settings`` block, else None (absent block/key is valid: default applies)."""
    if rs is None:
        return None
    if not isinstance(rs, dict):
        return "run_settings: expected an object, got %s" % _kind(rs)
    if "max_parallel_browser_agents" not in rs:
        return None
    v = rs["max_parallel_browser_agents"]
    if isinstance(v, bool) or not isinstance(v, int):
        return "run_settings.max_parallel_browser_agents: expected an integer between %d and %d, got %s %r" % (
            MIN_PARALLEL_AGENTS, MAX_PARALLEL_AGENTS, _kind(v), v)
    if not MIN_PARALLEL_AGENTS <= v <= MAX_PARALLEL_AGENTS:
        return "run_settings.max_parallel_browser_agents: must be between %d and %d, got %d" % (MIN_PARALLEL_AGENTS, MAX_PARALLEL_AGENTS, v)
    return None


def parallel_browser_agents(prof):
    """Resolved ``run_settings.max_parallel_browser_agents`` -> (value, warning or None). Invalid values fall back to the default."""
    rs = prof.get("run_settings") if isinstance(prof, dict) else None
    err = _parallel_agents_error(rs)
    if err:
        return DEFAULT_PARALLEL_AGENTS, "%s; using default %d" % (err, DEFAULT_PARALLEL_AGENTS)
    if isinstance(rs, dict) and "max_parallel_browser_agents" in rs:
        return rs["max_parallel_browser_agents"], None
    return DEFAULT_PARALLEL_AGENTS, None


def _emails_as_drafts_error(rs):
    """Error text for an invalid ``run_settings.emails_as_drafts``, else None (absent is valid: default True)."""
    if not isinstance(rs, dict) or "emails_as_drafts" not in rs:
        return None
    v = rs["emails_as_drafts"]
    if not isinstance(v, bool):
        return "run_settings.emails_as_drafts: expected a boolean (true or false), got %s %r" % (_kind(v), v)
    return None


def emails_as_drafts(prof):
    """Resolved ``run_settings.emails_as_drafts`` -> (value, warning or None). Invalid values fall back to True (safe default)."""
    rs = prof.get("run_settings") if isinstance(prof, dict) else None
    err = _emails_as_drafts_error(rs)
    if err:
        return DEFAULT_EMAILS_AS_DRAFTS, "%s; using default true" % err
    if isinstance(rs, dict) and "emails_as_drafts" in rs:
        return rs["emails_as_drafts"], None
    return DEFAULT_EMAILS_AS_DRAFTS, None


def _check_profile(workspace, prof, errors, warnings):
    ex = _example(PROFILE)
    if not _check_shape(errors, PROFILE, prof, ex, optional=("locality", "run_settings")):
        return
    if isinstance(prof.get("run_settings"), dict):  # a non-object is already reported by the shape check
        for err in (_parallel_agents_error(prof["run_settings"]), _emails_as_drafts_error(prof["run_settings"])):
            if err:
                errors.append(err)
    _check_shape(errors, "identity", prof.get("identity"), ex["identity"])
    _check_shape(errors, "location", prof.get("location"), ex["location"])
    _check_shape(errors, "work_preferences", prof.get("work_preferences"), ex["work_preferences"])
    _check_shape(errors, "minimum_compensation", prof.get("minimum_compensation"), ex["minimum_compensation"], optional=("basis", "apply_if_unstated"))
    _check_minimum_compensation(errors, prof.get("minimum_compensation"))
    _check_locality(errors, warnings, prof.get("locality"))
    if isinstance(prof.get("links"), dict):
        for k, v in prof["links"].items():
            if v is not None and not isinstance(v, str):
                errors.append("links.%s: expected string or null, got %s" % (k, _kind(v)))
    tz = prof.get("timezone")
    if _check_shape(errors, "timezone", tz, ex["timezone"]) and isinstance(tz.get("name"), str):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(tz["name"])
        except ImportError:
            warnings.append("timezone: zoneinfo unavailable, %r not verified" % tz["name"])
        except Exception:  # ZoneInfoNotFoundError, ValueError (bad key)
            errors.append("timezone.name: %r is not a valid IANA timezone" % tz["name"])
    loc = prof.get("location")
    if isinstance(loc, dict) and isinstance(loc.get("country_iso2"), str) and not re.match(r"^[A-Z]{2}$", loc["country_iso2"]):
        errors.append("location.country_iso2: expected two upper-case letters")

    cvs = prof.get("cvs")
    keys = set()
    if not isinstance(cvs, dict) or not cvs:
        errors.append("cvs: expected a non-empty object of CV entries")
    else:
        keys = set(cvs)
        for k, entry in cvs.items():
            if _check_shape(errors, "cvs.%s" % k, entry, ex["cvs"]["ai"]) and isinstance(entry.get("file"), str):
                info = cvmod.check_cv_file(workspace, entry["file"])
                if not info["exists"]:
                    errors.append("cvs.%s: PDF %s not found (%s)" % (k, entry["file"], info.get("error")))
                elif not info["valid_pdf"]:
                    errors.append("cvs.%s: %s is not a valid PDF (%s)" % (k, entry["file"], info.get("error")))
    tie = prof.get("cv_tie_breaker")
    if keys and tie not in keys:
        errors.append("cv_tie_breaker: %r is not a key of cvs" % (tie,))
    for i, e in enumerate(prof.get("experience") or []):
        if isinstance(e, dict):
            bad = [c for c in e.get("cvs", []) if c not in keys]
            if bad and keys:
                errors.append("experience[%d].cvs: unknown cv keys %s" % (i, bad))
    for name in ("experience", "education", "certifications", "cv_warnings"):
        if name in prof and not isinstance(prof[name], list):
            errors.append("%s: expected array, got %s" % (name, _kind(prof[name])))

    ka = prof.get("known_answers")
    if isinstance(ka, list):
        seen = set()
        for i, e in enumerate(ka):
            where = "known_answers[%d]" % i
            if not _check_shape(errors, where, e, ex["known_answers"][0]):
                continue
            if e["key"] in seen:
                errors.append("%s: duplicate key %r" % (where, e["key"]))
            seen.add(e["key"])
            for p in e["patterns"]:
                _regex(errors, "%s(%s)" % (where, e["key"]), p)
        if not ka:
            errors.append("known_answers: empty")
    ua = prof.get("unknown_patterns")
    if isinstance(ua, list):
        for i, e in enumerate(ua):
            where = "unknown_patterns[%d]" % i
            if _check_shape(errors, where, e, ex["unknown_patterns"][0]):
                for p in e["patterns"]:
                    _regex(errors, where, p)

    dumped = json.dumps(prof, ensure_ascii=False).lower()
    left = [t for t in PLACEHOLDERS if t in dumped]
    if left:
        errors.append("placeholder values from the example profile remain: %s" % ", ".join(sorted(set(left))))
    country = (loc or {}).get("country", "") if isinstance(loc, dict) else ""
    if isinstance(country, str) and country.strip().lower() != "kenya":
        stale = [e["key"] for e in (ka or []) if isinstance(e, dict) and isinstance(e.get("patterns"), list)
                 and any(t in json.dumps(e["patterns"]).lower() for t in HOME_TOKENS)]
        stale += [e.get("category") for e in (ua or []) if isinstance(e, dict) and isinstance(e.get("patterns"), list)
                  and any(t in json.dumps(e["patterns"]).lower() for t in HOME_TOKENS)]
        if stale:
            warnings.append("patterns still mention the example home country (Kenya/Nairobi): %s" % ", ".join(map(str, stale)))
    return


def _check_selection(sel, prof, errors):
    ex = _example(SELECTION)
    if not _check_shape(errors, SELECTION, sel, ex):
        return
    cvs = sel.get("cvs")
    if not isinstance(cvs, dict) or not cvs:
        errors.append("%s: cvs must be a non-empty object" % SELECTION)
        return
    for k, entry in cvs.items():
        where = "%s cvs.%s" % (SELECTION, k)
        if not _check_shape(errors, where, entry, ex["cvs"]["ai"]):
            continue
        for p in entry["category_titles"]:
            _regex(errors, where + ".category_titles", p)
        for kw, w in entry["evidence_keywords"].items():
            _regex(errors, where + ".evidence_keywords", kw)
            if not _is(w, "number"):
                errors.append("%s.evidence_keywords[%r]: weight must be a number" % (where, kw))
    if isinstance(prof, dict) and isinstance(prof.get("cvs"), dict):
        a, b = set(prof["cvs"]), set(cvs)
        if a != b:
            errors.append("cv key mismatch: only in profile %s; only in cv-selection %s" % (sorted(a - b), sorted(b - a)))
    if sel.get("tie_breaker") not in cvs:
        errors.append("%s tie_breaker %r is not a key of cvs" % (SELECTION, sel.get("tie_breaker")))


def validate(workspace):
    errors, warnings = [], []
    prof = _load(workspace, PROFILE, errors)
    sel = _load(workspace, SELECTION, errors)
    if prof is not None:
        _check_profile(workspace, prof, errors, warnings)
    if sel is not None:
        _check_selection(sel, prof, errors)
    return {"ok": not errors, "errors": errors, "warnings": warnings, "workspace": str(workspace),
            "config_dir": str(user_config_dir(workspace))}
