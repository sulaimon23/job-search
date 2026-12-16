"""Static validation of the two workspace config files against the bundled example schemas."""
import datetime
import json
import re

from . import cv as cvmod
from . import locality as localitymod
from . import setupq
from . import tz as tzmod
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
# Top-level keys without which the engine cannot work. Everything else is optional: a missing key means "unknown".
PROFILE_REQUIRED = ("version", "identity", "location", "timezone", "years_experience", "minimum_compensation", "cvs", "cv_tie_breaker",
                    "experience", "education", "certifications", "cv_warnings")
KNOWN_ANSWER_SHAPE = {"key": "", "patterns": [], "value": ""}
UNKNOWN_PATTERN_SHAPE = {"category": "", "legal": False, "patterns": []}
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


def example_copy(workspace, include_missing=False):
    """Names of config files that are the bundled example rather than the user's own: missing (only with ``include_missing``) or an
    unchanged copy (same email, name and phone as the example person). Never raises."""
    out = []
    try:
        for name in (PROFILE, SELECTION):
            path = user_config_dir(workspace) / name
            if not path.is_file():
                if include_missing:
                    out.append(name + " (missing)")
                continue
            if name == PROFILE:  # the selection file only holds keywords, so the person in the profile decides
                data, ex = load_json_file(path), _example(name)
                a, b = (data.get("identity") or {}), (ex.get("identity") or {})
                if all(a.get(k) == b.get(k) for k in ("email", "full_name", "phone")):
                    out.append(name)
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return out


def _example(name):
    return load_json_file(REPO_ROOT / "config" / (name[:-5] + ".example.json"))


def _check_shape(errors, where, obj, example, optional=(), required=None):
    """Require every key of ``example`` (except ``optional``/underscore keys; with ``required`` only those) with the example's JSON type."""
    if not isinstance(obj, dict):
        errors.append("%s: expected an object, got %s" % (where, _kind(obj)))
        return False
    for key, ex in example.items():
        if key.startswith("_") or key in ("form_matching_note", "notes"):
            continue
        if key not in obj:
            if key not in optional and (required is None or key in required):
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
    for key in ("excluded_countries", "last_countries", "main_countries"):
        v = loc.get(key, [])
        if not isinstance(v, list) or any(not isinstance(c, str) or not re.match(r"^[A-Z]{2}$", c) for c in v):
            errors.append("locality.%s: expected an array of ISO 3166 alpha-2 codes" % key)
    v = loc.get("board_languages", [])
    if not isinstance(v, list) or any(not isinstance(c, str) or not re.match(r"^[a-z]{2}$", c) for c in v):
        errors.append("locality.board_languages: expected an array of two-letter language codes")
    pri = loc.get("priority_regions", [])
    if not isinstance(pri, list) or any(r not in localitymod.REGIONS for r in pri):
        errors.append("locality.priority_regions: expected an array of %s" % "/".join(localitymod.REGIONS))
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


FACT_KEYS = ("expected_compensation", "current_role", "skill_years", "availability", "work_authorization", "nationality", "local_eligibility",
             "over_18", "willing_to_travel", "standard_hours_ok", "skills", "self_identification", "referees",
             "languages", "languages_complete", "skills_complete", "employment_history_complete", "employment_types_ok", "attend_events_ok",
             "on_call_ok", "overlap_regions_ok", "restrictive_agreements", "current_compensation", "in_full_time_education", "degree_result",
             "school_results", "criminal_record", "background_check_ok", "security_clearance", "drivers_license", "date_of_birth", "ai_tools",
             "experience_topics")
SELF_ID_TOPICS = setupq.SELF_ID_TOPICS
REFEREE_KEYS = setupq.REFEREE_KEYS
FACT_BOOL_KEYS = ("over_18", "willing_to_travel", "standard_hours_ok", "languages_complete", "skills_complete", "employment_history_complete",
                  "attend_events_ok", "on_call_ok", "restrictive_agreements", "in_full_time_education", "criminal_record", "background_check_ok",
                  "drivers_license")
FACT_PERIODS = ("month", "year", "hour")
NYSC_STATUSES = ("completed", "exempted", "not_completed")


def _check_amount(errors, where, c):
    if not isinstance(c, dict):
        errors.append("%s: expected an object, got %s" % (where, _kind(c)))
        return
    a = c.get("amount")
    if isinstance(a, bool) or not isinstance(a, NUM) or not 0 < a < float("inf"):
        errors.append("%s.amount: expected a positive number, got %r" % (where, a))
    cur = c.get("currency")
    if not isinstance(cur, str) or not re.match(r"^[A-Za-z]{3}$", cur):
        errors.append("%s.currency: expected a 3-letter ISO 4217 code, got %r" % (where, cur))
    if c.get("period") not in FACT_PERIODS:
        errors.append("%s.period: expected one of %s, got %r" % (where, "/".join(FACT_PERIODS), c.get("period")))


def _check_facts(errors, warnings, facts):
    """Optional ``facts``: true statements used to answer form fields. Every sub-key is optional."""
    if facts is None:
        return
    if not isinstance(facts, dict):
        errors.append("facts: expected an object, got %s" % _kind(facts))
        return
    for k in facts:
        if k not in FACT_KEYS and not k.startswith("_"):
            warnings.append("facts.%s: unknown key (ignored); known keys: %s" % (k, ", ".join(FACT_KEYS)))

    def obj(key):
        v = facts.get(key)
        if key in facts and not isinstance(v, dict):
            errors.append("facts.%s: expected an object, got %s" % (key, _kind(v)))
            return None
        return v

    ec = obj("expected_compensation")
    if ec is not None:
        _check_amount(errors, "facts.expected_compensation", ec)
        bt = ec.get("by_employment_type")
        if "by_employment_type" in ec:
            if not isinstance(bt, dict):
                errors.append("facts.expected_compensation.by_employment_type: expected an object, got %s" % _kind(bt))
            else:
                for t, c in bt.items():
                    _check_amount(errors, "facts.expected_compensation.by_employment_type.%s" % t, c)
    cr = obj("current_role")
    if cr is not None:
        for k in ("employer", "title"):
            if k in cr and (not isinstance(cr[k], str) or not cr[k].strip()):
                errors.append("facts.current_role.%s: expected a non-empty string, got %r" % (k, cr[k]))
        if "since" in cr and (not isinstance(cr["since"], str) or not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", cr["since"])):
            errors.append("facts.current_role.since: expected YYYY-MM, got %r" % (cr["since"],))
    sy = obj("skill_years")
    if sy is not None:
        for k, v in sy.items():
            if isinstance(v, bool) or not isinstance(v, NUM) or not 0 <= v < float("inf"):
                errors.append("facts.skill_years.%s: expected a number >= 0, got %r" % (k, v))
    av = obj("availability")
    if av is not None:
        for k in ("notice_period", "earliest_start"):
            if k in av and (not isinstance(av[k], str) or not av[k].strip()):
                errors.append("facts.availability.%s: expected a non-empty string, got %r" % (k, av[k]))
    wa = obj("work_authorization")
    if wa is not None:
        cs = wa.get("countries")
        if not isinstance(cs, list) or not all(isinstance(c, str) and re.match(r"^[A-Z]{2}$", c) for c in cs):
            errors.append("facts.work_authorization.countries: expected an array of upper-case ISO 3166 alpha-2 codes, got %r" % (cs,))
        for k in ("complete", "sponsorship_later"):
            if k in wa and not isinstance(wa[k], bool):
                errors.append("facts.work_authorization.%s: expected true or false, got %r" % (k, wa[k]))
        if "status" in wa and (not isinstance(wa["status"], str) or not wa["status"].strip()):
            errors.append("facts.work_authorization.status: expected a non-empty string, got %r" % (wa["status"],))
    for k in FACT_BOOL_KEYS:
        if k in facts and not isinstance(facts[k], bool):
            errors.append("facts.%s: expected true or false, got %r" % (k, facts[k]))
    if "skills" in facts:
        sk = facts["skills"]
        if not isinstance(sk, list):
            errors.append("facts.skills: expected an array of {name, years?}, got %s" % _kind(sk))
        else:
            for i, e in enumerate(sk):
                if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not e["name"].strip():
                    errors.append("facts.skills[%d].name: expected a non-empty string" % i)
                    continue
                y = e.get("years")
                if "years" in e and (isinstance(y, bool) or not isinstance(y, NUM) or not 0 <= y < float("inf")):
                    errors.append("facts.skills[%d].years: expected a number >= 0, got %r" % (i, y))
    if "nationality" in facts and (not isinstance(facts["nationality"], str) or not facts["nationality"].strip()):
        errors.append("facts.nationality: expected a non-empty string, got %r" % (facts["nationality"],))
    le = obj("local_eligibility")
    if le is not None:
        if "nysc_status" in le and le["nysc_status"] not in NYSC_STATUSES:
            errors.append("facts.local_eligibility.nysc_status: expected one of %s, got %r" % ("/".join(NYSC_STATUSES), le["nysc_status"]))
        if "nimc_slip" in le and not isinstance(le["nimc_slip"], bool):
            errors.append("facts.local_eligibility.nimc_slip: expected true or false, got %r" % (le["nimc_slip"],))
    _check_new_facts(errors, facts, obj)
    si = obj("self_identification")
    if si is not None:
        for k, v in si.items():
            if k not in SELF_ID_TOPICS:
                errors.append("facts.self_identification.%s: unknown topic (expected one of %s)" % (k, ", ".join(SELF_ID_TOPICS)))
            elif not ((isinstance(v, str) and v.strip()) or (isinstance(v, list) and v and all(isinstance(x, str) and x.strip() for x in v))):
                errors.append("facts.self_identification.%s: expected a non-empty string or a list of non-empty strings, got %r" % (k, v))
    if "referees" in facts:
        rf = facts["referees"]
        if not isinstance(rf, list):
            errors.append("facts.referees: expected an array of {name, email?, phone?, address?, relationship?, company?, title?}, got %s" % _kind(rf))
        else:
            for i, e in enumerate(rf):
                if not isinstance(e, dict):
                    errors.append("facts.referees[%d]: expected an object, got %s" % (i, _kind(e)))
                    continue
                if not isinstance(e.get("name"), str) or not e["name"].strip():
                    errors.append("facts.referees[%d].name: expected a non-empty string" % i)
                for k, v in e.items():
                    if k not in REFEREE_KEYS:
                        errors.append("facts.referees[%d].%s: unknown key (expected %s)" % (i, k, ", ".join(REFEREE_KEYS)))
                    elif not isinstance(v, str) or not v.strip():
                        errors.append("facts.referees[%d].%s: expected a non-empty string, got %r" % (i, k, v))


def _check_new_facts(errors, facts, obj):
    """Facts added for form coverage (languages, completeness flags, employment terms, legal declarations, ...)."""
    if "languages" in facts:
        ls = facts["languages"]
        if not isinstance(ls, list):
            errors.append("facts.languages: expected an array of {name, level}, got %s" % _kind(ls))
        else:
            for i, e in enumerate(ls):
                w = "facts.languages[%d]" % i
                if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not e["name"].strip():
                    errors.append("%s.name: expected a non-empty string" % w)
                    continue
                if e.get("level") not in setupq.LANGUAGE_LEVELS:
                    errors.append("%s.level: expected one of %s, got %r" % (w, "/".join(setupq.LANGUAGE_LEVELS), e.get("level")))
                if "cefr" in e and e["cefr"] not in setupq.CEFR:
                    errors.append("%s.cefr: expected one of %s, got %r" % (w, "/".join(setupq.CEFR), e["cefr"]))
                r = e.get("rating_10")
                if "rating_10" in e and (isinstance(r, bool) or not isinstance(r, NUM) or not 0 <= r <= 10):
                    errors.append("%s.rating_10: expected a number from 0 to 10, got %r" % (w, r))
    for key, allowed in (("employment_types_ok", setupq.EMPLOYMENT_TYPES), ("overlap_regions_ok", setupq.OVERLAP_REGIONS)):
        if key in facts:
            v = facts[key]
            if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
                errors.append("facts.%s: expected a non-empty array of %s" % (key, "/".join(allowed)))
            else:
                bad = [x for x in v if x not in allowed]
                if bad:
                    errors.append("facts.%s: %s not allowed (use %s)" % (key, bad, ", ".join(allowed)))
    cc = obj("current_compensation")
    if cc is not None:
        _check_amount(errors, "facts.current_compensation", cc)
    for key in ("degree_result", "security_clearance"):
        if key in facts and (not isinstance(facts[key], str) or not facts[key].strip()):
            errors.append("facts.%s: expected a non-empty string, got %r" % (key, facts[key]))
    sr = obj("school_results")
    if sr is not None:
        for k, v in sr.items():
            if not isinstance(v, str) or not v.strip():
                errors.append("facts.school_results.%s: expected a non-empty string, got %r" % (k, v))
    if "date_of_birth" in facts:
        v = facts["date_of_birth"]
        try:
            if not isinstance(v, str):
                raise ValueError
            datetime.datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            errors.append("facts.date_of_birth: expected YYYY-MM-DD, got %r" % (v,))
    if "ai_tools" in facts:
        v = facts["ai_tools"]
        if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
            errors.append("facts.ai_tools: expected an array of non-empty strings, got %r" % (v,))
    et = obj("experience_topics")
    if et is not None:
        for k, v in et.items():
            if k not in setupq.EXPERIENCE_TOPICS:
                errors.append("facts.experience_topics.%s: unknown topic (expected one of %s)" % (k, ", ".join(setupq.EXPERIENCE_TOPICS)))
            elif not isinstance(v, bool):
                errors.append("facts.experience_topics.%s: expected true or false, got %r" % (k, v))


def _check_setup_block(errors, warnings, st):
    if st is None:
        return
    if not isinstance(st, dict):
        errors.append("setup: expected an object, got %s" % _kind(st))
        return
    d = st.get("declined", [])
    if not isinstance(d, list) or not all(isinstance(x, str) for x in d):
        errors.append("setup.declined: expected an array of question ids")
    aa = st.get("answered_at", {})
    if not isinstance(aa, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in aa.items()):
        errors.append("setup.answered_at: expected an object of question id -> date")
    try:
        known = {q["id"] for q in setupq.load_questions()[1]}
    except (OSError, ValueError, KeyError):
        known = set()
    if known and isinstance(d, list):
        unknown = [x for x in d if isinstance(x, str) and x not in known]
        if unknown:
            warnings.append("setup.declined: unknown question ids (ignored): %s" % ", ".join(unknown))


def _check_new_top_level(errors, prof):
    tr = prof.get("target_roles")
    if "target_roles" in prof and (not isinstance(tr, list) or not tr or not all(isinstance(x, str) and x.strip() for x in tr)):
        errors.append("target_roles: expected a non-empty array of job titles, got %r" % (tr,))
    wp = prof.get("work_preferences")
    if isinstance(wp, dict):
        for k in ("fully_remote", "international_remote", "hybrid", "relocation", "apply_if_geo_unverified", "apply_if_sponsorship_needed",
                  "apply_if_office_abroad", "apply_if_relocation_asked"):
            if k in wp and not isinstance(wp[k], bool):
                errors.append("work_preferences.%s: expected true or false, got %r" % (k, wp[k]))
    ident = prof.get("identity")
    if isinstance(ident, dict):
        for k in ("honorific", "phone_type", "last_name", "phone", "phone_country_code", "phone_national"):
            if k in ident and (not isinstance(ident[k], str) or not ident[k].strip()):
                errors.append("identity.%s: expected a non-empty string, got %r" % (k, ident[k]))
        em = ident.get("email")
        if isinstance(em, str) and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", em):
            errors.append("identity.email: %r is not an email address" % em)


def _check_answers_policy(errors, ap):
    if ap is None:
        return
    if not isinstance(ap, dict):
        errors.append("answers_policy: expected an object, got %s" % _kind(ap))
    elif "generate_narratives" in ap and not isinstance(ap["generate_narratives"], bool):
        errors.append("answers_policy.generate_narratives: expected true or false, got %r" % (ap["generate_narratives"],))


def _check_outreach(errors, warnings, outreach):
    """Optional ``outreach``: {experience_line: non-empty string}. A missing line is only a warning (the email uses a generic phrase)."""
    line = outreach.get("experience_line") if isinstance(outreach, dict) else None
    if isinstance(outreach, dict) and "experience_line" in outreach and not (isinstance(line, str) and line.strip()):
        errors.append("outreach.experience_line: expected a non-empty string, got %r" % (line,))
    elif not (isinstance(line, str) and line.strip()):
        warnings.append("outreach.experience_line: not set; the outreach email will say 'working in this field'")


def _check_profile(workspace, prof, errors, warnings):
    ex = _example(PROFILE)
    if not _check_shape(errors, PROFILE, prof, ex, required=PROFILE_REQUIRED):
        return
    _check_new_top_level(errors, prof)
    _check_setup_block(errors, warnings, prof.get("setup"))
    if isinstance(prof.get("run_settings"), dict):  # a non-object is already reported by the shape check
        for err in (_parallel_agents_error(prof["run_settings"]), _emails_as_drafts_error(prof["run_settings"])):
            if err:
                errors.append(err)
    _check_shape(errors, "identity", prof.get("identity"), ex["identity"], required=("first_name", "full_name", "email"))
    if isinstance(prof.get("identity"), dict) and not prof["identity"].get("phone"):
        warnings.append("identity.phone: not set; applications whose form requires a phone number will wait for you")
    _check_shape(errors, "location", prof.get("location"), ex["location"], required=("country", "country_iso2", "region"))
    if isinstance(prof.get("location"), dict):
        for k in ("address", "postal_code", "state"):
            if k in prof["location"] and prof["location"][k] is not None and not isinstance(prof["location"][k], str):
                errors.append("location.%s: expected a string, got %s" % (k, _kind(prof["location"][k])))
    if "work_preferences" in prof:
        _check_shape(errors, "work_preferences", prof.get("work_preferences"), ex["work_preferences"], required=())
    mtf = (prof.get("work_preferences") or {}).get("min_technical_fit") if isinstance(prof.get("work_preferences"), dict) else None
    if mtf is not None and (isinstance(mtf, bool) or not isinstance(mtf, (int, float)) or not 0 <= mtf <= 1):
        errors.append("work_preferences.min_technical_fit: expected a number from 0 to 1, got %r" % (mtf,))
    if "outreach" not in prof or isinstance(prof.get("outreach"), dict):
        _check_outreach(errors, warnings, prof.get("outreach"))
    _check_shape(errors, "minimum_compensation", prof.get("minimum_compensation"), ex["minimum_compensation"], optional=("basis", "apply_if_unstated"))
    _check_minimum_compensation(errors, prof.get("minimum_compensation"))
    _check_locality(errors, warnings, prof.get("locality"))
    _check_facts(errors, warnings, prof.get("facts"))
    _check_answers_policy(errors, prof.get("answers_policy"))
    if isinstance(prof.get("links"), dict):
        for k, v in prof["links"].items():
            if v is not None and not isinstance(v, str):
                errors.append("links.%s: expected string or null, got %s" % (k, _kind(v)))
    tz = prof.get("timezone")
    if _check_shape(errors, "timezone", tz, ex["timezone"]) and isinstance(tz.get("name"), str):
        try:
            tzmod.zone(tz["name"])
        except ImportError:
            warnings.append("timezone: zoneinfo unavailable, %r not verified" % tz["name"])
        except Exception:  # KeyError (unknown), ValueError (malformed)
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
            if _check_shape(errors, "cvs.%s" % k, entry, ex["cvs"]["ai"], optional=("header_email",)) and isinstance(entry.get("file"), str):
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
            errors.extend(_check_experience_dates(i, e))
    for name in ("experience", "education", "certifications", "cv_warnings"):
        if name in prof and not isinstance(prof[name], list):
            errors.append("%s: expected array, got %s" % (name, _kind(prof[name])))

    ka = prof.get("known_answers")
    if "known_answers" in prof and not isinstance(ka, list):
        errors.append("known_answers: expected an array, got %s" % _kind(ka))
    if isinstance(ka, list):
        seen = set()
        for i, e in enumerate(ka):
            where = "known_answers[%d]" % i
            if not _check_shape(errors, where, e, KNOWN_ANSWER_SHAPE, optional=("source",)):
                continue
            if e["key"] in seen:
                errors.append("%s: duplicate key %r" % (where, e["key"]))
            seen.add(e["key"])
            for p in e["patterns"]:
                _regex(errors, "%s(%s)" % (where, e["key"]), p)
    ua = prof.get("unknown_patterns")
    if "unknown_patterns" in prof and not isinstance(ua, list):
        errors.append("unknown_patterns: expected an array, got %s" % _kind(ua))
    if isinstance(ua, list):
        for i, e in enumerate(ua):
            where = "unknown_patterns[%d]" % i
            if _check_shape(errors, where, e, UNKNOWN_PATTERN_SHAPE, optional=("legal",)):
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
    g = setupq.gaps(prof)
    if g["important"]:
        shown = ", ".join(g["important"][:8]) + (", ..." if len(g["important"]) > 8 else "")
        warnings.append("setup: %d important question(s) unanswered (%s); run /job-search-setup to answer or skip them, otherwise matching forms wait for you"
                        % (len(g["important"]), shown))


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


_YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _check_experience_dates(i, e):
    """Optional CV fields used to derive current role and years per technology: title, start/end (YYYY-MM, end may be "present"),
    technologies (only those the CV names for that role)."""
    errs, where = [], "experience[%d]" % i
    if "title" in e and not isinstance(e["title"], str):
        errs.append("%s.title: expected string" % where)
    for k in ("start", "end"):
        if k in e and not (isinstance(e[k], str) and (_YM.match(e[k]) or (k == "end" and e[k].lower() == "present"))):
            errs.append("%s.%s: expected YYYY-MM%s" % (where, k, ' or "present"' if k == "end" else ""))
    if "end" in e and "start" not in e:
        errs.append("%s.start: required when end is given" % where)
    if isinstance(e.get("start"), str) and isinstance(e.get("end"), str) and _YM.match(e["start"]) and _YM.match(e["end"]) and e["end"] < e["start"]:
        errs.append("%s.end: before start" % where)
    if "technologies" in e and not (isinstance(e["technologies"], list) and all(isinstance(t, str) and t.strip() for t in e["technologies"])):
        errs.append("%s.technologies: expected array of non-empty strings" % where)
    return errs
