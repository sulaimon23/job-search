"""Registry loading and DB seeding (init)."""
from . import db
from .paths import load_json_file, REPO_ROOT

REQUIRED = ["job-sources.json", "outreach-sources.json", "countries.json"]
OPTIONAL = ["search-terms.json"]
RETIRED_NOTE = "removed from registry"
RUNTIME_EXTRA = ("parked_until", "parked_reason")  # written by the data layer, never by the registry: survive a re-sync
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


def default_search_terms(registry_dir):
    st = load_search_terms(registry_dir)
    titles = st.get("titles") or {}
    out = []
    for k in ("general", "frontend", "ai", "devops"):
        for t in titles.get(k, []):
            if t not in out:
                out.append(t)
    return out


def _upsert_source(conn, seq, sid, name, kind, region, country, urls, terms, actions, notes, extra):
    now = db.now_iso()
    extra = dict(extra or {})
    old = conn.execute("SELECT extra_json FROM sources WHERE id=?", (sid,)).fetchone()
    for k, v in (db.jload(old["extra_json"], {}) if old else {}).items():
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


def seed(conn, registry_dir):
    """Seed sources/countries. Never resets progress. Returns (counts, errors)."""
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
