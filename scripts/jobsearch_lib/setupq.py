"""Setup questions: the one place that knows which facts the profile can hold, how to ask for them and how to store the answers.

The question list lives in ``registry/setup-questions.json``. This module reads it, reports which questions are still open for a
profile, validates and normalises answers by type and writes the profile atomically. It never invents a value: a question is
answered only by ``setup answer`` / ``setup scaffold`` input, declined by ``setup decline`` or stays open.
"""
import copy
import datetime
import hashlib
import json
import math
import os
import re
import shutil
import tempfile

from . import countries as countrymod
from . import fx as fxmod
from . import locality as localitymod
from .paths import REPO_ROOT, UsageError, load_json_file, user_config_dir

PROFILE = "candidate-profile.json"
SELECTION = "cv-selection.json"
QUESTIONS_FILE = "setup-questions.json"
STATE_VERSION = 1
TIERS = ("required", "important", "optional")
DEFAULT_TIERS = ("required", "important")
BATCH = 4

LANGUAGE_LEVELS = ("native", "fluent", "professional", "intermediate", "basic")
_LEVEL_SYNONYMS = {"mother tongue": "native", "mothertongue": "native", "bilingual": "native", "business": "professional", "advanced": "professional",
                   "working": "professional", "proficient": "professional", "conversational": "intermediate", "beginner": "basic",
                   "elementary": "basic", "limited": "basic"}
CEFR = ("A1", "A2", "B1", "B2", "C1", "C2")
EMPLOYMENT_TYPES = ("permanent", "contract", "freelance", "part_time", "internship")
OVERLAP_REGIONS = ("americas", "europe", "africa", "asia", "oceania")
EXPERIENCE_TOPICS = ("startup", "distributed_team", "on_call_rotation", "people_management", "technical_leadership", "llm_in_production",
                     "open_source", "customer_facing", "compliance_environments", "fintech", "remote_work")
SELF_ID_TOPICS = ("gender", "pronouns", "ethnicity", "disability", "veteran", "orientation")  # rules.EEO_TOPICS
REFEREE_KEYS = ("name", "email", "phone", "address", "relationship", "company", "title")  # rules.REFEREE_DETAILS
PERIOD_WORDS = {"hour": "hour", "hourly": "hour", "hr": "hour", "h": "hour", "day": "day", "daily": "day", "week": "week", "weekly": "week",
                "wk": "week", "month": "month", "monthly": "month", "mo": "month", "year": "year", "yearly": "year", "annual": "year",
                "annually": "year", "annum": "year", "yr": "year", "pa": "year"}
_YES = ("yes", "y", "true", "1", "ja", "oui", "si")
_NO = ("no", "n", "false", "0", "nein", "non")


class AnswerError(ValueError):
    """A value that does not fit its question; the message is shown to the user as is."""


# ------------------------------------------------------------------ registry
def questions_path(registry_dir=None):
    if registry_dir is not None and (os.path.isfile(os.path.join(str(registry_dir), QUESTIONS_FILE))):
        return os.path.join(str(registry_dir), QUESTIONS_FILE)
    return str(REPO_ROOT / "registry" / QUESTIONS_FILE)


def load_questions(registry_dir=None):
    """(groups, questions) in presentation order: by group order, then file order."""
    data = load_json_file(questions_path(registry_dir))
    groups = [g for g in data.get("groups", []) if isinstance(g, dict) and g.get("id")]
    order = {g["id"]: i for i, g in enumerate(groups)}
    qs = [q for q in data.get("questions", []) if isinstance(q, dict) and q.get("id")]
    qs = [q for _, _, q in sorted(((order.get(q.get("group"), len(order)), i, q) for i, q in enumerate(qs)), key=lambda t: (t[0], t[1]))]
    return groups, qs


def _by_id(qs):
    return {q["id"]: q for q in qs}


def paths_of(q):
    p = q.get("path")
    return list(p) if isinstance(p, list) else [p]


# ------------------------------------------------------------------ profile access
def get_path(obj, dotted, default=None):
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_path(obj, dotted, value):
    cur = obj
    parts = dotted.split(".")
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def has_value(v):
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, dict)):
        return bool(v)
    return True


def _state(prof):
    st = prof.get("setup") if isinstance(prof, dict) else None
    return st if isinstance(st, dict) else {}


def declined_ids(prof):
    d = _state(prof).get("declined")
    return [x for x in d if isinstance(x, str)] if isinstance(d, list) else []


def applies(q, prof):
    cond = q.get("applies_when")
    if not isinstance(cond, dict):
        return True
    want = [str(c).upper() for c in (cond.get("country") or [])]
    if want:
        loc = prof.get("location") if isinstance(prof.get("location"), dict) else {}
        iso = str(loc.get("country_iso2") or "").upper() or countrymod.country_iso2(loc.get("country"))
        return iso in want
    return True


def question_state(q, prof):
    """answered | declined | open (the primary path decides)."""
    if has_value(get_path(prof, paths_of(q)[0])):
        return "answered"
    if q["id"] in declined_ids(prof):
        return "declined"
    return "open"


def profile_file(workspace):
    return user_config_dir(workspace) / PROFILE


def read_profile(workspace):
    """(profile dict or None when the file does not exist). A file that cannot be parsed raises ValueError."""
    path = profile_file(workspace)
    if not path.is_file():
        return None
    try:
        data = load_json_file(path)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise ValueError("%s must contain a JSON object" % path)
    return data


TOP_ORDER = ("_readme", "version", "identity", "links", "location", "timezone", "years_experience", "target_roles", "work_preferences",
             "minimum_compensation", "locality", "run_settings", "cvs", "cv_tie_breaker", "experience", "education", "certifications",
             "cv_warnings", "facts", "answers_policy", "outreach", "known_answers", "unknown_patterns", "form_matching_note", "setup")


def _ordered(prof):
    """Stable, readable top-level key order; keys this version does not know keep their place after the known ones (before ``setup``)."""
    known = [k for k in TOP_ORDER if k in prof and k != "setup"]
    rest = [k for k in prof if k not in TOP_ORDER]
    tail = ["setup"] if "setup" in prof else []
    return {k: prof[k] for k in known + rest + tail}


def write_profile(workspace, prof, backup=True):
    write_json_atomic(profile_file(workspace), _ordered(prof), backup=backup)


def keep_copy(path):
    """Copy ``path`` to a dated backup that no later write replaces; returns the backup's path."""
    path = os.fspath(path)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest, n = "%s.%s.bak" % (path, stamp), 1
    while os.path.exists(dest):
        n += 1
        dest = "%s.%s-%d.bak" % (path, stamp, n)
    shutil.copyfile(path, dest)
    return dest


def write_json_atomic(path, obj, backup=True):
    """Write UTF-8 JSON (2-space indent) via a temp file in the same folder and os.replace. The previous file is kept once as <name>.bak."""
    path = os.fspath(path)
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    text = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if backup and os.path.isfile(path):
            shutil.copyfile(path, path + ".bak")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ countries, timezones, phone
def country_table(registry_dir=None):
    """{ISO2: {"name", "region"}} from the repo registry, overlaid with ``registry_dir``'s countries.json when present."""
    table = {}
    bases = [REPO_ROOT / "registry"]
    if registry_dir is not None:
        bases.append(os.fspath(registry_dir))
    for base in bases:
        try:
            data = load_json_file(os.path.join(os.fspath(base), "countries.json"))
        except (OSError, ValueError, TypeError):
            continue
        for c in data.get("countries", []):
            if isinstance(c, dict) and c.get("iso2"):
                table[str(c["iso2"]).upper()] = {"name": str(c.get("name") or c["iso2"]), "region": str(c.get("region") or "").lower()}
    return table


def _iso2(value, table):
    iso = countrymod.country_iso2(value)
    if not iso or iso not in table:
        raise AnswerError("%r is not a country listed in registry/countries.json (use the English name or the 2-letter ISO code)" % (value,))
    return iso


def standard_offset_hours(name):
    """Standard-time UTC offset of an IANA zone (the smaller of the January and July offsets), or None when it cannot be resolved."""
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(name)
        year = datetime.date.today().year
        offs = [datetime.datetime(year, m, 1, 12, tzinfo=zone).utcoffset() for m in (1, 7)]
        return min(o.total_seconds() for o in offs) / 3600.0
    except Exception:  # ImportError (no zoneinfo), ZoneInfoNotFoundError, ValueError (bad key)
        return None


def offset_label(hours):
    if hours == 0:
        return "UTC"
    sign = "+" if hours > 0 else "-"
    total = int(round(abs(hours) * 60))
    h, m = divmod(total, 60)
    return "UTC%s%d%s" % (sign, h, (":%02d" % m) if m else "")


def _num_clean(x):
    return int(x) if float(x).is_integer() else x


_TWO_DIGIT_CODES = {"20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44", "45", "46", "47", "48", "49", "51", "52", "53",
                    "54", "55", "56", "57", "58", "60", "61", "62", "63", "64", "65", "66", "81", "82", "84", "86", "90", "91", "92", "93", "94",
                    "95", "98"}


def split_phone(raw):
    """'+49 151 2345678' -> ('+49 151 2345678', '+49', '151 2345678'). The country code is required."""
    s = " ".join(str(raw).split())
    if s.startswith("00"):
        s = "+" + s[2:]
    m = re.match(r"^\+\s*(\d+)[\s\-.]*(.*)$", s)
    if not m:
        raise AnswerError("a phone number needs the country code, for example +49 151 2345678")
    first, rest = m.group(1), m.group(2).strip()
    if rest and len(first) <= 3:
        code, national = first, rest
    else:
        digits = first + re.sub(r"\D", "", rest)
        n = 1 if digits[0] in "17" else (2 if digits[:2] in _TWO_DIGIT_CODES else 3)
        code, national = digits[:n], digits[n:]
    national = re.sub(r"^\(0\)\s*", "", national).strip()
    total = len(code) + len(re.sub(r"\D", "", national))
    if not national or not 6 <= total <= 15:
        raise AnswerError("%r is not a valid international phone number (6 to 15 digits including the country code)" % (raw,))
    return "+%s %s" % (code, national), "+" + code, national


# ------------------------------------------------------------------ value normalisers (each returns [(dotted path, value)])
def _bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        s = v.strip().lower()
        if s in _YES:
            return True
        if s in _NO:
            return False
    raise AnswerError("expected yes or no, got %r" % (v,))


def _text(v):
    if isinstance(v, bool) or not isinstance(v, str) or not v.strip():
        raise AnswerError("expected a non-empty text, got %r" % (v,))
    return " ".join(v.split()) if "\n" not in v else v.strip()


def _number(v, q):
    if isinstance(v, bool):
        raise AnswerError("expected a number, got %r" % (v,))
    if isinstance(v, str):
        try:
            v = float(v.strip().replace(",", "."))
        except ValueError:
            raise AnswerError("expected a number, got %r" % (v,))
    if not isinstance(v, (int, float)) or not math.isfinite(v):
        raise AnswerError("expected a number, got %r" % (v,))
    if "min" in q and v < q["min"]:
        raise AnswerError("must be at least %s, got %s" % (q["min"], v))
    if "max" in q and v > q["max"]:
        raise AnswerError("must be at most %s, got %s" % (q["max"], v))
    return _num_clean(v)


def _list_of_str(v):
    if isinstance(v, str):
        v = [p for p in re.split(r"[;,\n]", v)]
    if not isinstance(v, list):
        raise AnswerError("expected a list of texts, got %r" % (v,))
    out = []
    for x in v:
        if not isinstance(x, str):
            raise AnswerError("expected only texts in the list, got %r" % (x,))
        x = " ".join(x.split())
        if x and x.lower() not in [o.lower() for o in out]:
            out.append(x)
    if not out:
        raise AnswerError("expected at least one item")
    return out


def _choice(v, options):
    if isinstance(v, str):
        for o in options:
            if v.strip().lower() == o.lower():
                return o
    raise AnswerError("expected one of %s, got %r" % (", ".join(options), v))


def _multi(v, options):
    items = _list_of_str(v)
    out = []
    for it in items:
        c = _choice(it.replace(" ", "_") if it.replace(" ", "_").lower() in options else it, options)
        if c not in out:
            out.append(c)
    return out


_MIN_AMOUNT = {"year": 100, "month": 10}  # below this in any currency the thousands were lost ("65" for 65.000)


def _money(v, q):
    periods = q.get("periods") or ["hour", "day", "week", "month", "year"]
    if isinstance(v, str):
        m = re.match(r"^\s*(?:([A-Za-z]{3})\s*)?(\d[\d.,'\u2019\s]*(?:[kK]\b)?)\s*([A-Za-z]{3})?\s*(?:/|per\b|a\b|every\b)?\s*([A-Za-z]+)?\s*$", v)
        if not m or not (m.group(1) or m.group(3)):
            raise AnswerError("expected an amount, a 3-letter currency and a period, for example 4000 USD per month; got %r" % (v,))
        v = {"amount": m.group(2).strip(), "currency": m.group(1) or m.group(3), "period": m.group(4)}
    if not isinstance(v, dict):
        raise AnswerError("expected {amount, currency, period}, got %r" % (v,))
    amount = v.get("amount")
    if isinstance(amount, str):
        # the same reader as for pay text in posts: "65.000", "65,000" and "65 000" are all sixty-five thousand
        amount = fxmod.parse_amount(amount) if re.match(r"^\s*\d[\d.,'\u2019\s]*[kK]?\s*$", amount) else None
        if amount is None:
            raise AnswerError("amount must be a number, got %r" % (v.get("amount"),))
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not 0 < amount < float("inf"):
        raise AnswerError("amount must be a positive number, got %r" % (v.get("amount"),))
    cur = v.get("currency")
    if not isinstance(cur, str) or not re.match(r"^[A-Za-z]{3}$", cur.strip()):
        raise AnswerError("currency must be a 3-letter ISO 4217 code such as USD or EUR, got %r" % (cur,))
    period = v.get("period")
    period = PERIOD_WORDS.get(period.strip().lower().rstrip(".")) if isinstance(period, str) else None
    if period not in periods:
        raise AnswerError("period must be one of %s, got %r (convert other periods first)" % ("/".join(periods), v.get("period")))
    if amount < _MIN_AMOUNT.get(period, 0):
        raise AnswerError("%s %s per %s is too small to be a salary; give the full amount, for example 4500" % (_num_clean(amount), cur.strip().upper(), period))
    basis = v.get("basis")
    if q["id"] == "pay_floor" and basis is not None and (not isinstance(basis, str) or basis.strip().lower() != "gross"):
        raise AnswerError("the pay floor must be a GROSS (pre-tax) amount; convert a net figure first")
    base = q["path"]
    out = [(base + ".amount", _num_clean(amount)), (base + ".currency", cur.strip().upper()), (base + ".period", period)]
    if q["id"] == "pay_floor":
        out.append((base + ".basis", "gross"))
    return out


def _countries(v, table):
    if isinstance(v, str):
        v = [p for p in re.split(r"[;,\n]", v) if p.strip()]
    if not isinstance(v, list) or not v:
        raise AnswerError("expected a non-empty list of countries (names or 2-letter codes)")
    out, bad = [], []
    for x in v:
        try:
            iso = _iso2(x, table)
        except AnswerError:
            bad.append(x)
            continue
        if iso not in out:
            out.append(iso)
    if bad:
        raise AnswerError("not recognised as countries: %s" % ", ".join(repr(b) for b in bad))
    return out


def _language(item):
    if isinstance(item, str):
        m = re.match(r"^\s*(.+?)\s*(?:[:\-–—]|\()\s*([A-Za-z ]+?)\)?\s*$", item)
        if not m:
            raise AnswerError("language %r needs a level, for example French: fluent" % (item,))
        item = {"name": m.group(1), "level": m.group(2)}
    if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
        raise AnswerError("each language needs a name, got %r" % (item,))
    name = " ".join(item["name"].split())
    name = name[0].upper() + name[1:]
    level = item.get("level")
    level = _LEVEL_SYNONYMS.get(level.strip().lower(), level.strip().lower()) if isinstance(level, str) else None
    if level not in LANGUAGE_LEVELS:
        raise AnswerError("level of %s must be one of %s, got %r" % (name, "/".join(LANGUAGE_LEVELS), item.get("level")))
    out = {"name": name, "level": level}
    if item.get("cefr") is not None:
        cefr = str(item["cefr"]).strip().upper()
        if cefr not in CEFR:
            raise AnswerError("cefr of %s must be one of %s, got %r" % (name, "/".join(CEFR), item["cefr"]))
        out["cefr"] = cefr
    if item.get("rating_10") is not None:
        r = item["rating_10"]
        if isinstance(r, bool) or not isinstance(r, (int, float)) or not 0 <= r <= 10:
            raise AnswerError("rating_10 of %s must be a number from 0 to 10, got %r" % (name, r))
        out["rating_10"] = _num_clean(r)
    return out


def _languages(v):
    if not isinstance(v, list) or not v:
        raise AnswerError("expected a non-empty list of {name, level}")
    out = {}
    for it in v:
        lang = _language(it)
        out[lang["name"].lower()] = lang
    return list(out.values())


def _skills(v):
    if isinstance(v, str):
        v = [p for p in re.split(r"[;,\n]", v) if p.strip()]
    if not isinstance(v, list) or not v:
        raise AnswerError("expected a non-empty list of skills")
    out = {}
    for it in v:
        if isinstance(it, str):
            it = {"name": it}
        if not isinstance(it, dict) or not isinstance(it.get("name"), str) or not it["name"].strip():
            raise AnswerError("each skill needs a name, got %r" % (it,))
        e = {"name": " ".join(it["name"].split())}
        if it.get("years") is not None:
            y = it["years"]
            if isinstance(y, bool) or not isinstance(y, (int, float)) or not 0 <= y < 80:
                raise AnswerError("years of %s must be a number >= 0, got %r" % (e["name"], y))
            e["years"] = _num_clean(y)
        out[e["name"].lower()] = e
    return list(out.values())


def _topics(v):
    if isinstance(v, str):
        v = [p.strip() for p in re.split(r"[;,\n]", v) if p.strip()]
    if isinstance(v, list):
        v = {t: True for t in v}
    if not isinstance(v, dict) or not v:
        raise AnswerError("expected {topic: yes/no} using topics from: %s" % ", ".join(EXPERIENCE_TOPICS))
    out = {}
    for k, x in v.items():
        key = str(k).strip().lower().replace(" ", "_").replace("-", "_")
        if key not in EXPERIENCE_TOPICS:
            raise AnswerError("unknown topic %r (allowed: %s)" % (k, ", ".join(EXPERIENCE_TOPICS)))
        out[key] = _bool(x)
    return out


def _locality(v, table):
    if isinstance(v, str):
        v = {"scope": v}
    if not isinstance(v, dict):
        raise AnswerError("expected {scope, regions?, countries?, include_home_country?}, got %r" % (v,))
    scope = v.get("scope")
    scope = scope.strip().lower() if isinstance(scope, str) else scope
    if scope not in localitymod.SCOPES:
        raise AnswerError("scope must be one of %s, got %r" % ("/".join(localitymod.SCOPES), v.get("scope")))
    regions = [str(r).strip().lower() for r in (v.get("regions") or [])]
    bad = [r for r in regions if r not in localitymod.REGIONS]
    if bad:
        raise AnswerError("regions %s not allowed (use %s)" % (bad, ", ".join(localitymod.REGIONS)))
    countries = _countries(v["countries"], table) if v.get("countries") else []
    if scope == "regions" and not regions:
        raise AnswerError("scope 'regions' needs at least one region")
    if scope == "countries" and not countries:
        raise AnswerError("scope 'countries' needs at least one country")
    inc = v.get("include_home_country", True)
    return {"scope": scope, "regions": regions if scope == "regions" else [], "countries": countries if scope == "countries" else [],
            "include_home_country": _bool(inc)}


def _self_id(v):
    if not isinstance(v, dict) or not v:
        raise AnswerError("expected {topic: text}, topics: %s" % ", ".join(SELF_ID_TOPICS))
    out = {}
    for k, x in v.items():
        if k not in SELF_ID_TOPICS:
            raise AnswerError("unknown topic %r (allowed: %s)" % (k, ", ".join(SELF_ID_TOPICS)))
        if isinstance(x, str) and x.strip():
            out[k] = x.strip()
        elif isinstance(x, list) and x and all(isinstance(i, str) and i.strip() for i in x):
            out[k] = [i.strip() for i in x]
        else:
            raise AnswerError("%s must be a non-empty text or list of texts, got %r" % (k, x))
    return out


def _referees(v):
    if not isinstance(v, list) or not v:
        raise AnswerError("expected a non-empty list of {name, email?, phone?, ...}")
    out = []
    for it in v:
        if isinstance(it, str):
            it = {"name": it}
        if not isinstance(it, dict) or not isinstance(it.get("name"), str) or not it["name"].strip():
            raise AnswerError("each referee needs a name, got %r" % (it,))
        e = {}
        for k, x in it.items():
            if k not in REFEREE_KEYS:
                raise AnswerError("referee key %r is not allowed (use %s)" % (k, ", ".join(REFEREE_KEYS)))
            if not isinstance(x, str) or not x.strip():
                raise AnswerError("referee %s must be a non-empty text, got %r" % (k, x))
            e[k] = x.strip()
        out.append(e)
    return out


def _date(v):
    if not isinstance(v, str):
        raise AnswerError("expected a date as YYYY-MM-DD, got %r" % (v,))
    try:
        d = datetime.datetime.strptime(v.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise AnswerError("expected a date as YYYY-MM-DD, got %r" % (v,))
    if d.year < 1900 or d > datetime.date.today():
        raise AnswerError("%s is not a plausible date of birth" % v)
    return d.isoformat()


def _timezone(v):
    given = None
    if isinstance(v, dict):
        given, name = v.get("utc_offset_hours"), v.get("name")
    else:
        name = v
    if not isinstance(name, str) or not name.strip():
        raise AnswerError("expected an IANA time zone name such as Europe/Berlin, got %r" % (v,))
    name = name.strip()
    off = standard_offset_hours(name)
    if off is None:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(name)
            known = True
        except ImportError:
            known = None
        except Exception:
            known = False
        if known is False or not re.match(r"^[A-Za-z_+\-0-9]+(/[A-Za-z_+\-0-9]+){0,2}$", name):
            raise AnswerError("%r is not a valid IANA time zone name (for example Europe/Berlin)" % name)
        if isinstance(given, bool) or not isinstance(given, (int, float)) or not -12 <= given <= 14:
            raise AnswerError("this computer cannot look up time zones: also give utc_offset_hours, for example {\"name\": %r, \"utc_offset_hours\": 1}" % name)
        off = float(given)
    off = _num_clean(round(off * 4) / 4.0)
    return [("timezone", {"name": name, "utc_offset_hours": off, "label": offset_label(off)})]


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _split_name(full):
    parts = full.split()
    return (parts[0], " ".join(parts[1:])) if len(parts) > 1 else (full, "")


def normalise(q, value, prof, table):
    """Validate ``value`` for question ``q`` and return [(dotted path, value)] to store. Raises AnswerError."""
    t, qid = q["type"], q["id"]
    if value is None:
        raise AnswerError("no value given (use `setup decline` to skip a question)")
    if t == "bool":
        return [(q["path"], _bool(value))]
    if t == "text":
        v = _text(value)
        if qid == "email" and not _EMAIL.match(v):
            raise AnswerError("%r is not an email address" % v)
        if qid == "full_name":
            first, last = _split_name(v)
            out = [("identity.full_name", v), ("identity.first_name", first)]
            out.append(("identity.last_name", last) if last else ("identity.last_name", None))
            return out
        return [(q["path"], v)]
    if t == "number":
        return [(q["path"], _number(value, q))]
    if t == "choice":
        return [(q["path"], _choice(value, q["options"]))]
    if t == "multi":
        return [(q["path"], _multi(value, q["options"]))]
    if t == "text_list":
        return [(q["path"], _list_of_str(value))]
    if t == "money":
        return _money(value, q)
    if t == "country":
        iso = _iso2(value, table)
        loc = prof.get("location") if isinstance(prof.get("location"), dict) else {}
        city = loc.get("city") if isinstance(loc.get("city"), str) and loc.get("city").strip() else None
        name = table[iso]["name"]
        return [("location.country", name), ("location.country_iso2", iso), ("location.region", table[iso]["region"] or None),
                ("location.display", "%s, %s" % (city, name) if city else name)]
    if t == "country_list":
        return [(q["path"], _countries(value, table))]
    if t == "language_list":
        return [(q["path"], _languages(value))]
    if t == "skills":
        return [(q["path"], _skills(value))]
    if t == "topics":
        # merged with stored topics so a later answer adds to, rather than erases, earlier ones
        return [(q["path"] + "." + k, x) for k, x in _topics(value).items()]
    if t == "locality":
        return [(q["path"], _locality(value, table))]
    if t == "self_id":
        return [(q["path"] + "." + k, x) for k, x in _self_id(value).items()]
    if t == "referees":
        return [(q["path"], _referees(value))]
    if t == "date":
        return [(q["path"], _date(value))]
    if t == "timezone":
        return _timezone(value)
    if t == "phone":
        if isinstance(value, dict):
            cc = str(value.get("country_code") or "").strip().lstrip("+")
            nat = str(value.get("national") or "").strip()
            value = "+%s %s" % (cc, nat) if cc and nat else ""
        full, code, national = split_phone(value)
        return [("identity.phone", full), ("identity.phone_country_code", code), ("identity.phone_national", national)]
    raise AnswerError("question type %r is not supported" % t)


# Lists a form answer reads as "everything else is No": a later answer adds to them, it never silently drops an entry. To remove
# entries give {"replace": [...]}. The answers that were given about the whole list (that it is complete, that no listed country will need a
# sponsor) are cleared when the list changes after they were given.
MERGED_LISTS = {"languages": ("languages_complete",), "skills": ("skills_complete",), "work_auth_countries": ("work_auth_complete", "work_auth_sponsorship_later"), "referees": ()}


def _list_key(item):
    return str(item.get("name") if isinstance(item, dict) else item).strip().lower()


def _merge_list(stored, new):
    """``stored`` with ``new`` added; an entry with the same name is updated and keeps the details the new one does not give."""
    out = {_list_key(x): x for x in stored} if isinstance(stored, list) else {}
    for x in new:
        old = out.get(_list_key(x))
        if isinstance(x, dict) and isinstance(old, dict):
            # a new level makes the old certificate level and rating out of date
            keep = {} if "level" in x and x.get("level") != old.get("level") else old
            x = dict(keep, **x)
        out[_list_key(x)] = x
    return list(out.values())


def _assign(prof, assignments):
    for path, value in assignments:
        if value is None:
            cur = prof
            parts = path.split(".")
            for part in parts[:-1]:
                cur = cur.get(part) if isinstance(cur, dict) else None
            if isinstance(cur, dict):
                cur.pop(parts[-1], None)
        else:
            set_path(prof, path, value)


def apply_answers(prof, answers, qs, table, today=None):
    """Apply ``answers`` ({id: value}) to ``prof`` in place. Returns (stored ids, {id: error}). Valid answers are stored even when others fail."""
    by = _by_id(qs)
    stored, errors = [], {}
    today = today or datetime.date.today().isoformat()
    for qid, value in answers.items():
        q = by.get(qid)
        if q is None:
            errors[qid] = "unknown question id"
            continue
        if not applies(q, prof) and q.get("applies_when"):
            errors[qid] = "does not apply to this profile (%s)" % json.dumps(q["applies_when"])
            continue
        replace = qid in MERGED_LISTS and isinstance(value, dict) and set(value) == {"replace"}
        try:
            assignments = normalise(q, value["replace"] if replace else value, prof, table)
        except AnswerError as exc:
            errors[qid] = str(exc)
            continue
        if qid in MERGED_LISTS:
            path, new = assignments[0]
            before = get_path(prof, path)
            if not replace:
                new = _merge_list(before, new)
                assignments = [(path, new)]
            if {_list_key(x) for x in new} != {_list_key(x) for x in before or []}:
                assignments += [(by[f]["path"], None) for f in MERGED_LISTS[qid] if f in by and f not in answers]
        _assign(prof, assignments)
        if not isinstance(prof.get("setup"), dict):
            prof["setup"] = {}
        st = prof["setup"]
        st.setdefault("version", STATE_VERSION)
        st["declined"] = [d for d in declined_ids(prof) if d != qid]
        if not isinstance(st.get("answered_at"), dict):
            st["answered_at"] = {}
        st["answered_at"][qid] = today
        stored.append(qid)
    return stored, errors


# ------------------------------------------------------------------ reports
def _public(q, prof, with_state=False):
    out = {k: q[k] for k in ("id", "group", "path", "question", "why", "type", "tier", "legal", "source") if k in q}
    for k in ("options", "hint", "periods", "applies_when"):
        if k in q:
            out[k] = q[k]
    if with_state:
        out["state"] = question_state(q, prof)
        cur = get_path(prof, paths_of(q)[0])
        if has_value(cur):
            out["current"] = cur
    return out


def _applicable(qs, prof):
    return [q for q in qs if applies(q, prof)]


def counts(qs, prof):
    c = {"required": 0, "important": 0, "optional": 0, "open": 0, "answered": 0, "declined": 0}
    for q in _applicable(qs, prof):
        s = question_state(q, prof)
        if s == "open":
            c[q["tier"]] += 1
            c["open"] += 1
        else:
            c[s] += 1
    return c


def list_questions(prof, registry_dir=None, tier=None, show_all=False):
    groups, qs = load_questions(registry_dir)
    prof = prof if isinstance(prof, dict) else {}
    tiers = (tier,) if tier else (TIERS if show_all else DEFAULT_TIERS)
    shown = []
    for q in _applicable(qs, prof):
        if q["tier"] not in tiers:
            continue
        if not show_all and question_state(q, prof) != "open":
            continue
        shown.append(q)
    titles = {g["id"]: g.get("title", g["id"]) for g in groups}
    out = [_public(q, prof, with_state=show_all) for q in shown]
    next_batch = []
    if out and not show_all:
        first = out[0]["group"]
        next_batch = [x["id"] for x in out if x["group"] == first][:BATCH]
        if len(next_batch) < BATCH:
            next_batch += [x["id"] for x in out if x["id"] not in next_batch][:BATCH - len(next_batch)]
    return {"ok": True, "profile_exists": None, "tiers": list(tiers), "counts": counts(qs, prof), "shown": len(out),
            "group_titles": {g: titles.get(g, g) for g in dict.fromkeys(x["group"] for x in out)}, "next_batch": next_batch, "questions": out}


def gaps(prof, registry_dir=None):
    """{"required": [ids], "important": [ids], "count": n}: open (unanswered, not declined) questions that apply. Never raises."""
    try:
        _groups, qs = load_questions(registry_dir)
        prof = prof if isinstance(prof, dict) else {}
        req, imp = [], []
        for q in _applicable(qs, prof):
            if question_state(q, prof) == "open":
                if q["tier"] == "required":
                    req.append(q["id"])
                elif q["tier"] == "important":
                    imp.append(q["id"])
        return {"required": req, "important": imp, "count": len(req) + len(imp)}
    except Exception:
        return {"required": [], "important": [], "count": 0}


def status(prof, registry_dir=None):
    _groups, qs = load_questions(registry_dir)
    exists = isinstance(prof, dict)
    prof = prof if exists else {}
    g = gaps(prof, registry_dir)
    c = counts(qs, prof)
    return {"ok": True, "ready": exists and not g["required"], "profile_exists": exists, "missing_required": g["required"],
            "unanswered_important": g["important"], "unanswered_optional": c["optional"], "declined": declined_ids(prof), "answered": c["answered"]}


# ------------------------------------------------------------------ commands
def answer(workspace, answers, registry_dir=None):
    if not isinstance(answers, dict) or not answers:
        raise UsageError('expected --json \'{"answers": {"<question id>": value, ...}}\'')
    prof = read_profile(workspace)
    if prof is None:
        raise UsageError("no %s in %s: run `setup scaffold` first" % (PROFILE, user_config_dir(workspace)))
    _groups, qs = load_questions(registry_dir)
    work = copy.deepcopy(prof)
    stored, errors = apply_answers(work, answers, qs, country_table(registry_dir))
    if stored:
        write_profile(workspace, work)
    return {"ok": not errors, "stored": stored, "errors": errors, "profile": str(profile_file(workspace)), "status": status(work, registry_dir)}


def decline(workspace, ids, registry_dir=None):
    prof = read_profile(workspace)
    if prof is None:
        raise UsageError("no %s in %s: run `setup scaffold` first" % (PROFILE, user_config_dir(workspace)))
    _groups, qs = load_questions(registry_dir)
    by = _by_id(qs)
    work = copy.deepcopy(prof)
    declined, errors, already = [], {}, []
    for qid in ids:
        q = by.get(qid)
        if q is None:
            errors[qid] = "unknown question id"
        elif q["tier"] == "required":
            errors[qid] = "required question: it cannot be declined"
        elif has_value(get_path(work, paths_of(q)[0])):
            already.append(qid)
        else:
            declined.append(qid)
    if declined:
        st = work.get("setup") if isinstance(work.get("setup"), dict) else {}
        st.setdefault("version", STATE_VERSION)
        cur = declined_ids(work)
        st["declined"] = cur + [d for d in declined if d not in cur]
        st.setdefault("answered_at", {})
        work["setup"] = st
        write_profile(workspace, work)
    return {"ok": not errors, "declined": declined, "already_answered": already, "errors": errors, "status": status(work, registry_dir)}


def _plain_regex(text):
    """A plain phrase as a case-insensitive-ready regex: words escaped, spaces flexible, short alphanumeric words bounded."""
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    body = r"\s+".join(re.escape(w) for w in words)
    if text.strip() and re.match(r"\w", text.strip()[0]) and len(text.strip()) <= 4:
        return r"\b" + body + r"\b"
    return body


def _selection_regex(s):
    if s.startswith("re:"):
        re.compile(s[3:])
        return s[3:]
    return _plain_regex(s)


def build_selection(cvs, tie_breaker):
    out = {}
    for key, e in cvs.items():
        titles = [t for t in (e.get("category_titles") or []) if isinstance(t, str) and t.strip()] or [e.get("title") or key]
        kws = e.get("keywords")
        if isinstance(kws, dict):
            weights = [(k, float(w)) for k, w in kws.items()]
        else:
            ks = [k for k in (kws or []) if isinstance(k, str) and k.strip()]
            if not ks:
                ks = [w for w in re.split(r"[^\w+#.]+", str(e.get("title") or key)) if len(w) > 2]
            weights = [(k, 2.5 if i < 3 else 1.5) for i, k in enumerate(ks)]
        out[key] = {"category_bonus": 6, "category_titles": [_selection_regex(t) for t in titles],
                    "evidence_keywords": {_selection_regex(k): _num_clean(w) for k, w in weights}}
    return {"version": 1, "tie_breaker": tie_breaker, "title_multiplier": 1.5,
            "notes": "Generated by `setup scaffold`. score = category_bonus (if a category_titles regex matches the title) + sum of keyword weights found in "
                     "title+description+required_skills (x title_multiplier when also in the title). Ties go to tie_breaker. Edit the keywords to the evidence "
                     "each CV really contains.",
            "cvs": out}


def scaffold(workspace, data, registry_dir=None, force=False):
    """Create candidate-profile.json and cv-selection.json from CV-extracted data (see references/candidate-profile.md)."""
    if not isinstance(data, dict):
        raise UsageError("scaffold input must be an object")
    cfg = user_config_dir(workspace)
    ppath, spath = cfg / PROFILE, cfg / SELECTION
    exists = [p.name for p in (ppath, spath) if p.is_file()]
    if exists and not force:
        raise UsageError("%s already exist(s) in %s: re-run with --force to replace them (the old files are kept as dated .bak copies)" % (", ".join(exists), cfg))
    _groups, qs = load_questions(registry_dir)
    table = country_table(registry_dir)
    errors = {}

    cvs_in = data.get("cvs")
    if not isinstance(cvs_in, dict) or not cvs_in:
        raise UsageError("scaffold needs cvs: {<key>: {file, title, header_email?, category_titles?, keywords?}}")
    ident = data.get("identity") if isinstance(data.get("identity"), dict) else {}
    loc_in = data.get("location") if isinstance(data.get("location"), dict) else {}
    email = ident.get("email")
    cvs = {}
    for key, e in cvs_in.items():
        if not isinstance(e, dict) or not isinstance(e.get("file"), str) or not e["file"].strip():
            raise UsageError("cvs.%s: expected {file, title, ...}" % key)
        cvs[key] = e
    prof = {"version": 1, "identity": {}, "links": {}, "location": {}}
    for k in ("linkedin", "github", "portfolio"):
        v = (data.get("links") or {}).get(k) if isinstance(data.get("links"), dict) else None
        if isinstance(v, str) and v.strip():
            prof["links"][k] = v.strip()
    if isinstance(loc_in.get("city"), str) and loc_in["city"].strip():
        prof["location"]["city"] = loc_in["city"].strip()
    for k in ("address", "postal_code", "state"):
        if isinstance(loc_in.get(k), str) and loc_in[k].strip():
            prof["location"][k] = loc_in[k].strip()
    if isinstance(ident.get("honorific"), str) and ident["honorific"].strip():
        prof["identity"]["honorific"] = ident["honorific"].strip()

    answers = {}
    full = ident.get("full_name") or " ".join(x for x in (ident.get("first_name"), ident.get("last_name")) if isinstance(x, str) and x.strip())
    for qid, val in (("email", email), ("full_name", full or None), ("home_country", loc_in.get("country")), ("timezone", data.get("timezone")),
                     ("years_experience", data.get("years_experience")), ("phone", ident.get("phone") or (
                         {"country_code": ident["phone_country_code"], "national": ident["phone_national"]}
                         if ident.get("phone_country_code") and ident.get("phone_national") else None))):
        if val is not None and val != "":
            answers[qid] = val
    extra = data.get("answers") if isinstance(data.get("answers"), dict) else {}
    answers.update(extra)
    # home_country is applied before the rest so every later path sees the country
    order = sorted(answers, key=lambda i: (0 if i == "home_country" else 1))
    stored, errs = apply_answers(prof, {i: answers[i] for i in order}, qs, table)
    errors.update(errs)
    for k in ("first_name", "last_name"):  # an explicit split wins over the one derived from the full name
        v = ident.get(k)
        if isinstance(v, str) and v.strip() and "full_name" in stored:
            prof["identity"][k] = v.strip()
    prof["identity"] = {k: v for k, v in prof["identity"].items() if v is not None}
    prof["cvs"] = {}
    for key, e in cvs.items():
        he = e.get("header_email") or (prof["identity"].get("email"))
        entry = {"file": e["file"].strip(), "title": str(e.get("title") or key)}
        if he:
            entry["header_email"] = he
        prof["cvs"][key] = entry
    tie = data.get("cv_tie_breaker")
    if tie not in cvs:
        counts_ = {k: sum(1 for x in (data.get("experience") or []) if isinstance(x, dict) and k in (x.get("cvs") or [])) for k in cvs}
        tie = max(cvs, key=lambda k: counts_[k])  # first key with the most roles on a tie
    prof["cv_tie_breaker"] = tie
    for name in ("experience", "education", "certifications", "cv_warnings"):
        v = data.get(name)
        prof[name] = v if isinstance(v, list) else []
    prof.setdefault("setup", {"version": STATE_VERSION, "declined": [], "answered_at": {}})
    try:
        selection = build_selection(cvs, tie)
    except re.error as exc:
        raise UsageError("a category title or keyword is not a valid pattern: %s" % exc)

    backups = []
    for path in (ppath, spath):
        if path.is_file():
            backups.append(keep_copy(path))
    write_profile(workspace, prof, backup=False)
    write_json_atomic(spath, selection, backup=False)
    from . import configcheck  # lazy: configcheck imports this module
    res = configcheck.validate(workspace)
    return {"ok": not errors, "profile": str(ppath), "selection": str(spath), "backups": backups, "stored": stored, "errors": errors,
            "validation": {"ok": res["ok"], "errors": res["errors"], "warnings": res["warnings"]}, "status": status(prof, registry_dir)}


# ------------------------------------------------------------------ migrate
# sha1[:16] of the canonical JSON of every entry the old example profile shipped (config/candidate-profile.example.json before the form
# patterns moved to registry/form-patterns.json). A profile entry that still matches one byte for byte is a stale copy, not the user's own.
LEGACY_UNKNOWN = {
    "current_role": "fdac4884a03c1e73", "third_party": "3512158901922f3e", "external_task": "c6c0bd51fc3b7943", "local_eligibility": "3ba10ccd4915e952",
    "cover_letter": "01e43dd6ac08f8a1", "contact_preference": "0da3d28ba424a99f", "consent_declaration": "ecd282791b7b4ba0",
    "timezone_commitment": "5cc1cfe237b28ea8", "education_status": "ed25cfc28286a711", "work_authorization": "ac43ad7b5b80e09c",
    "visa_sponsorship": "5d10c5f29ff06987", "security_clearance": "61cbb4c12435fc35", "criminal_record": "717b7533ec8321be",
    "nationality_citizenship": "ca6a2113bdf8f198", "passport_identity": "ae55e7f5f5b8f333", "references": "36ec8dfc3a1d1d3d",
    "availability_notice": "3957946c5476d23b", "current_salary": "2609ce23f8322582", "expected_salary": "4a100b400455c390",
    "degree_classification_gpa": "73656f79f73eb1b6", "graduation_year": "b974769e58f4e371", "date_of_birth_age": "eae47915cb049210",
    "eeo": "dcefeb62859d6d91", "years_experience_technology": "2d4aec7409907087", "certifications": "bff56c09c212da7f",
    "total_experience_qualified": "9e046b1f777956ca", "narrative": "12e739e2b7a6f99b"}
LEGACY_KNOWN = {"how_did_you_hear": "9adae68b3b3e1d07", "resume_cv": "f8f1714a0e297b2d"}
LEGACY_NOTE = "d803eaf1af0e2398"


def _hash(obj):
    return hashlib.sha1(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _shipped_patterns(registry_dir=None):
    for base in (registry_dir, REPO_ROOT / "registry"):
        if base is None:
            continue
        try:
            data = load_json_file(os.path.join(os.fspath(base), "form-patterns.json"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(data, dict):
            return data
    return {}


def migrate(workspace, registry_dir=None, dry_run=False):
    """Drop the stale copies of the shipped form patterns from an existing profile; keep the user's own entries."""
    prof = read_profile(workspace)
    if prof is None:
        raise UsageError("no %s in %s: nothing to migrate" % (PROFILE, user_config_dir(workspace)))
    shipped = _shipped_patterns(registry_dir)
    ship_unknown = {_hash(e) for e in shipped.get("unknown_patterns", []) if isinstance(e, dict)} | set(LEGACY_UNKNOWN.values())
    ship_known = {_hash(e) for e in shipped.get("known_answers", []) if isinstance(e, dict)} | set(LEGACY_KNOWN.values())
    work = copy.deepcopy(prof)
    removed = {"unknown_patterns": [], "known_answers": []}
    kept = {"unknown_patterns": [], "known_answers": []}
    for name, label, stale in (("unknown_patterns", "category", ship_unknown), ("known_answers", "key", ship_known)):
        entries = work.get(name)
        if not isinstance(entries, list):
            continue
        keep = []
        for e in entries:
            tag = e.get(label) if isinstance(e, dict) else None
            if isinstance(e, dict) and _hash(e) in stale:
                removed[name].append(tag)
            else:
                keep.append(e)
                kept[name].append(tag)
        if keep:
            work[name] = keep
        else:
            work.pop(name, None)
    note_removed = isinstance(work.get("form_matching_note"), str) and _hash(work["form_matching_note"]) == LEGACY_NOTE
    if note_removed:
        work.pop("form_matching_note", None)
    changed = work != prof
    backup = None
    if changed and not dry_run:
        backup = keep_copy(profile_file(workspace))
        write_profile(workspace, work, backup=False)
    return {"ok": True, "dry_run": bool(dry_run), "changed": changed, "removed": removed, "kept": kept, "form_matching_note_removed": note_removed,
            "summary": "removed %d unknown_patterns and %d known_answers copies of the shipped defaults; kept %d and %d of your own%s" % (
                len(removed["unknown_patterns"]), len(removed["known_answers"]), len(kept["unknown_patterns"]), len(kept["known_answers"]),
                "; dropped the old form_matching_note" if note_removed else ""),
            "backup": backup, "shipped_patterns_found": bool(shipped)}
