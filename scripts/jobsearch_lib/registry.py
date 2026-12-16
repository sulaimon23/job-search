"""Registry loading and DB seeding (init)."""
import re
from urllib.parse import quote, quote_plus

from . import cv, db, roles as roles_mod
from .paths import load_json_file, REPO_ROOT

REQUIRED = ["job-sources.json", "outreach-sources.json", "countries.json"]
OPTIONAL = ["search-terms.json"]
RETIRED_NOTE = "removed from registry"
RUNTIME_EXTRA = ("parked_until", "parked_reason", "refresh")  # written by the data layer, never by the registry: survive a re-sync
JOB_SOURCE_KNOWN = ("id", "name", "kind", "region", "country", "urls", "search_terms", "actions", "notes")
OUTREACH_LISTS = ("linkedin_post_searches", "google_searches", "email_tools")


def load_registry_file(registry_dir, name):
    path = registry_dir / name
    if not path.exists():
        return None, "registry file missing: %s" % path
    try:
        return load_json_file(path), None
    except (OSError, ValueError) as exc:
        return None, "registry file unreadable (%s): %s" % (exc, path)


def load_excluded(registry_dir):
    """excluded-platforms.json from the registry dir, falling back to the repo's own."""
    for base in (registry_dir, REPO_ROOT / "registry"):
        path = base / "excluded-platforms.json"
        if path.exists():
            return load_json_file(path)
    raise IOError("registry file missing: %s" % (REPO_ROOT / "registry" / "excluded-platforms.json"))


def load_search_terms(registry_dir):
    data, err = load_registry_file(registry_dir, "search-terms.json")
    return data or {}


class TermList(list):
    """Search terms plus where they came from: ``from_profile`` (derived from the candidate's roles), ``explicit`` (the candidate
    wrote ``target_roles``) and ``software`` (the candidate has a software role, or names none)."""
    from_profile = False
    explicit = False
    software = True


def registry_titles(registry_dir):
    """The registry's built-in (software) title groups: {group: [titles]}."""
    titles = load_search_terms(registry_dir).get("titles")
    return titles if isinstance(titles, dict) else {}


def default_search_terms(registry_dir, workspace=None):
    """Search terms for every source without terms of its own. With a ``workspace`` whose profile names roles they come from the
    profile (roles.profile_roles) plus, for a software role, the registry's synonyms for it; otherwise the registry's software list."""
    groups = registry_titles(registry_dir)
    prof = sel = None
    if workspace is not None:
        try:
            prof = cv.load_profile(workspace)
        except (OSError, ValueError):
            prof = None
        try:
            sel = cv.load_selection(workspace)
        except (OSError, ValueError):
            sel = None
    roles, source = roles_mod.profile_roles(prof, sel)
    out = TermList()
    if roles:
        out.from_profile = True
        out.explicit = source == "target_roles"
        out.software = roles_mod.is_software(prof, sel)
        seen = set()

        def add(t):
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        for r in roles:
            for t in roles_mod.role_variants(r):
                add(t)
        for r in roles:  # registry synonyms only for the software roles the candidate has
            if not roles_mod.SOFTWARE_RX.search(r):
                continue
            for key, rx in roles_mod.GROUP_RX:
                if rx.search(r):
                    for t in groups.get(key, []):
                        add(t)
        return out
    for k in ("general", "frontend", "ai", "devops"):
        for t in groups.get(k, []):
            if t not in out:
                out.append(t)
    return out


# Registry languages -> the countries whose job boards use them (registry/search-terms.json local_language_terms)
LANGUAGE_COUNTRIES = {"de": ("DE", "AT", "CH", "LI", "LU"), "fr": ("FR", "BE", "CH", "LU", "MC", "CA"), "es": ("ES", "MX", "AR", "CL", "CO", "PE", "UY", "EC", "VE"),
                      "pt": ("PT", "BR", "AO", "MZ"), "pl": ("PL",), "cs": ("CZ",), "it": ("IT", "SM", "CH"), "nl": ("NL", "BE", "SR"), "ja": ("JP",)}


def local_language_terms(registry_dir, iso2, workspace=None):
    """Local-language job titles for a country. They translate the registry's software titles, so a candidate who has no software
    role gets none (the agent translates the candidate's own roles instead). {} when nothing applies."""
    iso2 = str(iso2 or "").upper()
    if workspace is not None:
        try:
            prof = cv.load_profile(workspace)
        except (OSError, ValueError):
            prof = None
        if not roles_mod.is_software(prof):
            return {}
    terms = load_search_terms(registry_dir).get("local_language_terms")
    if not isinstance(terms, dict):
        return {}
    return {lang: list(v) for lang, v in terms.items() if iso2 in LANGUAGE_COUNTRIES.get(lang, ()) and isinstance(v, list)}


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40] or "role"


def _outreach_profile(workspace, registry_dir, os_):
    """(technical candidate?, {"linkedin": [...], "google": [...]} searches built from the candidate's roles). No workspace or no
    profile: technical, nothing built (the registry's own searches as they are)."""
    built = {"linkedin": [], "google": []}
    if workspace is None:
        return True, built
    try:
        prof = cv.load_profile(workspace)
    except (OSError, ValueError):
        return True, built
    try:
        sel = cv.load_selection(workspace)
    except (OSError, ValueError):
        sel = None
    roles, source = roles_mod.profile_roles(prof, sel)
    sw = roles_mod.is_software(prof, sel)
    if not roles or (sw and source != "target_roles"):
        return sw, built  # a software candidate's CV titles are covered by the curated searches
    tpl = os_.get("role_searches") if isinstance(os_.get("role_searches"), dict) else {}
    for role in roles[:4]:
        slug = _slug(role)
        for n, t in enumerate(tpl.get("linkedin") or []):
            text = t.replace("{role}", role)
            built["linkedin"].append({"id": "li-role-%s-%d" % (slug, n + 1), "label": text, "url": "https://www.linkedin.com/search/results/content/?keywords=%s&origin=GLOBAL_SEARCH_HEADER" % quote(text)})
        for n, t in enumerate(tpl.get("google") or []):
            text = t.replace("{role}", role)
            built["google"].append({"id": "g-role-%s-%d" % (slug, n + 1), "label": "Google: " + text, "url": "https://www.google.com/search?q=" + quote_plus(text)})
    return sw, built


def _upsert_source(conn, seq, sid, name, kind, region, country, urls, terms, actions, notes, extra):
    now = db.now_iso()
    extra = dict(extra or {})
    old = conn.execute("SELECT extra_json FROM sources WHERE id=?", (sid,)).fetchone()
    old_extra = (db.jload(old["extra_json"], {}) or {}) if old else {}
    for k, v in old_extra.items():
        if k in RUNTIME_EXTRA:
            extra[k] = v
    conn.execute(
        """INSERT INTO sources(id, seq, name, kind, region, country, urls_json, search_terms_json, actions_json, extra_json, notes, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, name=excluded.name, kind=excluded.kind, region=excluded.region,
             country=excluded.country, urls_json=excluded.urls_json, search_terms_json=excluded.search_terms_json,
             actions_json=excluded.actions_json, extra_json=excluded.extra_json, notes=excluded.notes""",
        (sid, seq, name, kind, region, country, db.jdump(urls or []), db.jdump(terms or []), db.jdump(actions or []),
         db.jdump(extra or {}), notes or "", now))
    # a source retired by pruning (see _prune_removed_sources) that is back in the registry is served again; no other status is reset
    conn.execute("UPDATE sources SET status='pending', note=NULL, updated_at=? WHERE id=? AND status='skipped' AND note=?", (now, sid, RETIRED_NOTE))
    if old and extra.get("feed") and not old_extra.get("feed"):  # now read as a feed: whatever the browser met there no longer counts
        conn.execute("UPDATE sources SET status='pending', last_page=0, note=NULL, updated_at=? WHERE id=?", (now, sid))
        conn.execute("DELETE FROM source_progress WHERE source_id=?", (sid,))


def _prune_removed_sources(conn, keep_ids):
    """Sources dropped from the registry stop being served: never-started ones with no history are deleted, others marked ``skipped``.

    Only ``pending`` and ``in_progress`` rows are touched (an ``in_progress`` one is always marked, never deleted, so its
    history and ``last_page`` survive a revival); ``done``/``blocked`` rows keep their state.
    Returns (deleted, marked_skipped).
    """
    deleted = marked = 0
    now = db.now_iso()
    for (sid, status) in conn.execute("SELECT id, status FROM sources WHERE status IN ('pending','in_progress')").fetchall():
        if sid in keep_ids:
            continue
        used = conn.execute(
            "SELECT 1 FROM source_events WHERE source_id=? UNION ALL SELECT 1 FROM coverage WHERE source_id=? "
            "UNION ALL SELECT 1 FROM opportunities WHERE source_id=? UNION ALL SELECT 1 FROM skipped_items WHERE source_id=? LIMIT 1",
            (sid, sid, sid, sid)).fetchone()
        if used or status == "in_progress":
            conn.execute("UPDATE sources SET status='skipped', note=?, updated_at=? WHERE id=?", (RETIRED_NOTE, now, sid))
            marked += 1
        else:
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))
            deleted += 1
    return deleted, marked


def seed(conn, registry_dir, workspace=None):
    """Seed sources/countries. Never resets progress. Returns (counts, errors). With a ``workspace`` the outreach searches follow the
    candidate's roles (see role_outreach); without one every registry search is seeded as before."""
    errors = []
    counts = {"job_sources": 0, "outreach_sources": 0, "countries": 0}
    missing = []
    data = {}
    for name in REQUIRED + OPTIONAL:
        d, err = load_registry_file(registry_dir, name)
        if err:
            if name in REQUIRED:
                errors.append(err)
                missing.append(str(registry_dir / name))
        else:
            data[name] = d
    seq = 0
    keep = set()
    prune = True
    js = data.get("job-sources.json")
    if js is not None and not (isinstance(js, dict) and isinstance(js.get("sources"), list) and js["sources"]):
        errors.append("registry job-sources.json has no non-empty 'sources' list; sources were not updated or pruned")
        js, prune = None, False
    os_ = data.get("outreach-sources.json")
    if os_ is not None:
        ok = isinstance(os_, dict) and all(isinstance(os_.get(k), (list, type(None))) for k in OUTREACH_LISTS) and \
            isinstance(os_.get("linkedin_people_search"), (dict, type(None)))
        if not ok or not (any(os_.get(k) for k in OUTREACH_LISTS) or os_.get("linkedin_people_search")):
            errors.append("registry outreach-sources.json has none of its source lists (%s, linkedin_people_search); sources were not "
                          "updated or pruned" % ", ".join(OUTREACH_LISTS))
            os_, prune = None, False
    with db.tx(conn):
        if js is not None:
            for s in js["sources"]:
                seq += 1
                keep.add(s["id"])
                _upsert_source(conn, seq, s["id"], s.get("name") or s["id"], s.get("kind") or "job_board", s.get("region"),
                               s.get("country"), s.get("urls"), s.get("search_terms"), s.get("actions"), s.get("notes"),
                               {k: v for k, v in s.items() if k not in JOB_SOURCE_KNOWN})
                counts["job_sources"] += 1
        if os_ is not None:
            sw, built = _outreach_profile(workspace, registry_dir, os_)
            os_ = dict(os_, linkedin_post_searches=[x for x in os_.get("linkedin_post_searches") or [] if sw or "software" not in (x.get("professions") or ())] + built["linkedin"],
                       google_searches=[x for x in os_.get("google_searches") or [] if sw or "software" not in (x.get("professions") or ())] + built["google"])
            for s in os_.get("linkedin_post_searches") or []:
                seq += 1
                keep.add(s["id"])
                _upsert_source(conn, seq, s["id"], s.get("label") or s["id"], "outreach_linkedin", "global", None, [s.get("url")], [], [], "", {})
                counts["outreach_sources"] += 1
            ps = os_.get("linkedin_people_search")
            if ps:
                seq += 1
                keep.add(ps["id"])
                _upsert_source(conn, seq, ps["id"], ps.get("label") or "LinkedIn people search", "outreach_people", "global", None, [ps.get("url")], [], [], "", {"people_search": True})
                counts["outreach_sources"] += 1
            for s in os_.get("google_searches") or []:
                seq += 1
                keep.add(s["id"])
                _upsert_source(conn, seq, s["id"], s.get("label") or s["id"], "outreach_google", "global", None, [s.get("url")], [], [], "", {})
                counts["outreach_sources"] += 1
            for s in os_.get("email_tools") or []:
                seq += 1
                keep.add(s["id"])
                _upsert_source(conn, seq, s["id"], s.get("name") or s["id"], "email_tool", "global", None, s.get("urls"), [], [], "", {})
                counts["outreach_sources"] += 1
            patterns = {k: os_.get(k, []) for k in ("google_query_patterns", "people_query_patterns", "contact_roles_priority")}
            if sw:  # engineering searches and the engineering contact list belong to technical candidates
                patterns["google_query_patterns"] = patterns["google_query_patterns"] + os_.get("google_query_patterns_software", [])
                patterns["people_query_patterns"] = patterns["people_query_patterns"] + os_.get("people_query_patterns_software", [])
                patterns["contact_roles_priority"] = os_.get("contact_roles_priority_technical") or patterns["contact_roles_priority"]
            conn.execute("INSERT INTO meta(key,value) VALUES('outreach_patterns',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (db.jdump(patterns),))
        if prune and js is not None and os_ is not None:  # prune only when both source registries were read and well-formed
            counts["sources_removed"], counts["sources_retired"] = _prune_removed_sources(conn, keep)
        cs = data.get("countries.json")
        if cs is not None:
            now = db.now_iso()
            for c in cs.get("countries", []):
                iso = str(c["iso2"]).upper()
                conn.execute(
                    """INSERT INTO countries(iso2, name, region, subregion, portals_json, updated_at) VALUES(?,?,?,?,?,?)
                       ON CONFLICT(iso2) DO UPDATE SET name=excluded.name, region=excluded.region, subregion=excluded.subregion,
                         portals_json=excluded.portals_json""",
                    (iso, c.get("name"), c.get("region"), c.get("subregion"), db.jdump(c.get("national_portals") or []), now))
                counts["countries"] += 1
    return counts, errors, missing
