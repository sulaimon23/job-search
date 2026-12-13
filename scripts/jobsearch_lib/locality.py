"""Locality setting: which countries/regions the candidate is willing to work in (profile ``locality``)."""
from . import roles
from .countries import as_list, country_iso2
from .paths import REPO_ROOT, load_json_file

SCOPES = ("worldwide", "regions", "countries")
REGIONS = ("africa", "americas", "asia", "europe", "oceania")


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


def resolve(profile, region_of):
    """Resolve ``profile['locality']`` to an allowed set.

    Returns ``{"worldwide", "countries", "regions", "source_regions", "region_of"}``. A missing or malformed ``locality``
    means worldwide, so older profiles keep working unchanged. ``regions`` are fully open; ``countries`` are
    individually open; ``source_regions`` are the regions whose region-wide job boards are offered.
    """
    prof = profile if isinstance(profile, dict) else {}
    loc = prof.get("locality")
    out = {"worldwide": True, "countries": set(), "regions": set(), "source_regions": set(), "region_of": region_of,
           "software": roles.is_software(prof)}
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


def country_allowed(res, iso2):
    if res["worldwide"]:
        return True
    iso2 = str(iso2 or "").upper()
    return iso2 in res["countries"] or res["region_of"].get(iso2) in res["regions"]


def source_allowed(res, region, country):
    """Global (region-less, country-less) sources always pass; a source country follows the country rule, else its region."""
    if res["worldwide"]:
        return True
    country = str(country or "").upper()
    if country:
        return country_allowed(res, country)
    region = str(region or "").strip().lower()
    return region in ("", "global") or region in res["source_regions"]
