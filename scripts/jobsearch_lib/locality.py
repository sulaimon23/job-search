"""Locality setting: which countries/regions the candidate is willing to work in (profile ``locality``), and in which order."""
import re

from . import roles
from .countries import as_list, country_by_name, country_iso2
from .paths import REPO_ROOT, load_json_file

SCOPES = ("worldwide", "regions", "countries")
REGIONS = ("africa", "americas", "asia", "europe", "oceania")
LAST = 2  # the tier served only when nothing else is left

# Postings often name only the city. Limited to countries people commonly exclude or defer.
_CITIES = {"IN": ("bengaluru", "bangalore", "hyderabad", "mumbai", "pune", "chennai", "delhi", "new delhi", "gurgaon", "gurugram", "noida", "kolkata", "ahmedabad"),
           "PK": ("karachi", "lahore", "islamabad", "rawalpindi"),
           "BD": ("dhaka", "chittagong", "chattogram"),
           "NG": ("lagos", "abuja", "port harcourt", "ibadan")}
_CITY_RX = [(iso, re.compile(r"\b(%s)\b" % "|".join(names))) for iso, names in _CITIES.items()]
_WORK_MODE_ONLY = re.compile(r"^\W*((fully )?remote( position)?|hybrid|on-?site|in-office)\W*$", re.I)


def country_regions(registry_dir=None):
    """{ISO2: region} from countries.json in ``registry_dir`` (falling back to the repo's own registry)."""
    for base in (registry_dir, REPO_ROOT / "registry"):
        if base is None:
            continue
        try:
            data = load_json_file(base / "countries.json")
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        return {str(c["iso2"]).upper(): str(c.get("region") or "").lower()
                for c in data.get("countries", []) if isinstance(c, dict) and c.get("iso2")}
    return {}


def country_subregions(registry_dir=None):
    """{ISO2: subregion} from countries.json in ``registry_dir`` (falling back to the repo's own registry)."""
    for base in (registry_dir, REPO_ROOT / "registry"):
        if base is None:
            continue
        try:
            data = load_json_file(base / "countries.json")
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        return {str(c["iso2"]).upper(): str(c.get("subregion") or "")
                for c in data.get("countries", []) if isinstance(c, dict) and c.get("iso2")}
    return {}


def country_positions(registry_dir=None):
    """{ISO2: place inside its own region} in countries.json order, so sorting by it takes the regions in turn."""
    seen, out = {}, {}
    for iso, region in country_regions(registry_dir).items():
        out[iso] = seen.get(region, 0)
        seen[region] = out[iso] + 1
    return out


def resolve(profile, region_of):
    """Resolve ``profile['locality']`` to an allowed set.

    Returns ``{"worldwide", "countries", "regions", "source_regions", "region_of"}``. A missing or malformed ``locality``
    means worldwide, so older profiles keep working unchanged. ``regions`` are fully open; ``countries`` are
    individually open; ``source_regions`` are the regions whose region-wide job boards are offered.
    """
    prof = profile if isinstance(profile, dict) else {}
    loc = prof.get("locality")
    out = {"worldwide": True, "countries": set(), "regions": set(), "source_regions": set(), "region_of": region_of,
           "software": roles.is_software(prof), "excluded": set(), "last": set(), "priority_regions": set(), "main": [],
           "board_languages": set()}
    if isinstance(loc, dict):  # these apply whatever the scope
        out["board_languages"] = {str(x).strip().lower() for x in as_list(loc.get("board_languages"))}
        out["excluded"] = {country_iso2(c) for c in as_list(loc.get("excluded_countries")) if country_iso2(c)}
        out["last"] = {country_iso2(c) for c in as_list(loc.get("last_countries")) if country_iso2(c)}
        out["priority_regions"] = {str(r).strip().lower() for r in as_list(loc.get("priority_regions"))}
        out["main"] = [i for i in (country_iso2(c) for c in as_list(loc.get("main_countries"))) if i and i not in out["excluded"] | out["last"]]
    if not isinstance(loc, dict):
        return out
    scope = str(loc.get("scope") or "worldwide").strip().lower()
    if scope not in SCOPES:
        return out
    if scope == "worldwide":
        return out
    out["worldwide"] = False
    if scope == "regions":
        out["regions"] = {str(r).strip().lower() for r in as_list(loc.get("regions"))}
    else:
        out["countries"] = {country_iso2(c) for c in as_list(loc.get("countries")) if country_iso2(c)}
    if loc.get("include_home_country", True) is not False:
        pl = prof.get("location") or {}
        home = str(pl.get("country_iso2") or "").upper() or country_iso2(pl.get("country"))
        if home:
            out["countries"].add(home)
            hr = region_of.get(home) or str(pl.get("region") or "").strip().lower()
            if hr:
                out["source_regions"].add(hr)
    out["source_regions"] |= out["regions"] | {region_of[c] for c in out["countries"] if region_of.get(c)}
    return out


def language_allowed(res, lang):
    """A board or search term in ``lang`` (none given: English) is used unless ``locality.board_languages`` leaves it out."""
    wanted = res.get("board_languages") if res else None
    return not wanted or (lang or "en") in wanted


def country_allowed(res, iso2):
    iso2 = str(iso2 or "").upper()
    if iso2 in res.get("excluded", ()):
        return False
    if res["worldwide"]:
        return True
    return iso2 in res["countries"] or res["region_of"].get(iso2) in res["regions"]


def source_allowed(res, region, country):
    """Global (region-less, country-less) sources always pass; a source country follows the country rule, else its region."""
    if str(country or "").upper() in res.get("excluded", ()):
        return False
    if res["worldwide"]:
        return True
    country = str(country or "").upper()
    if country:
        return country_allowed(res, country)
    region = str(region or "").strip().lower()
    return region in ("", "global") or region in res["source_regions"]


def country_tier(res, iso2):
    """0 = preferred (or no preference set), 1 = the rest, LAST = a ``last_countries`` entry."""
    iso2 = str(iso2 or "").upper()
    if iso2 in res.get("last", ()):
        return LAST
    wanted = res.get("priority_regions")
    return 1 if wanted and res["region_of"].get(iso2) not in wanted else 0


def source_tier(res, region, country):
    """A country's source follows that country; a region-wide one is LAST when its region holds a ``last_countries`` entry."""
    if res is None:
        return 0
    if str(country or "").strip():
        return country_tier(res, country)
    region = str(region or "").strip().lower()
    if region in ("", "global"):
        return 0
    if region in {res["region_of"].get(c) for c in res.get("last", ())}:
        return LAST
    wanted = res.get("priority_regions")
    return 1 if wanted and region not in wanted else 0


def _countries_named(place):
    low = place.lower()
    out = {iso for iso, rx in _CITY_RX if rx.search(low)}
    for part in re.split(r"[,()\[\]:\u00b7]|\s[-\u2013\u2014]\s|\bor\b|\band\b|\+", place):
        iso = country_by_name(part.strip()) if part.strip() else ""
        if iso:
            out.add(iso)
    return out


def job_tier(res, country, location):
    """Tier of a vacancy from its place text (else its country code): the best of the places it names, or None when every one
    of them is excluded. A place no country can be read from counts as preferred, so it is never dropped by guesswork."""
    if res is None or not (res.get("excluded") or res.get("last") or res.get("priority_regions")):
        return 0
    places = [p for p in re.split(r"[;|/]", str(location or "")) if p.strip() and not _WORK_MODE_ONLY.match(p)]
    named = [_countries_named(p) for p in places]
    if not any(named):
        named = [{country_iso2(country)}] if country_iso2(country) else [set()]
    tiers = []
    for isos in named:
        if not isos:
            tiers.append(0)
        tiers.extend(country_tier(res, i) for i in isos if i not in res.get("excluded", ()))
    return min(tiers) if tiers else None
