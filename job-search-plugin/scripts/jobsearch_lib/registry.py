"""Registry loading and DB seeding (init)."""
from . import db
from .paths import load_json_file, PLUGIN_ROOT

REQUIRED = ["job-sources.json", "outreach-sources.json", "countries.json"]
OPTIONAL = ["search-terms.json"]


def load_registry_file(registry_dir, name):
    path = registry_dir / name
    if not path.exists():
        return None, "registry file missing: %s" % path
    try:
        return load_json_file(path), None
    except (OSError, ValueError) as exc:
        return None, "registry file unreadable (%s): %s" % (exc, path)


def load_excluded(registry_dir):
    """excluded-platforms.json from the registry dir, falling back to the plugin's own."""
    for base in (registry_dir, PLUGIN_ROOT / "registry"):
        path = base / "excluded-platforms.json"
        if path.exists():
            return load_json_file(path)
    raise IOError("registry file missing: %s" % (PLUGIN_ROOT / "registry" / "excluded-platforms.json"))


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
    conn.execute(
        """INSERT INTO sources(id, seq, name, kind, region, country, urls_json, search_terms_json, actions_json, extra_json, notes, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, name=excluded.name, kind=excluded.kind, region=excluded.region,
             country=excluded.country, urls_json=excluded.urls_json, search_terms_json=excluded.search_terms_json,
             actions_json=excluded.actions_json, extra_json=excluded.extra_json, notes=excluded.notes""",
        (sid, seq, name, kind, region, country, db.jdump(urls or []), db.jdump(terms or []), db.jdump(actions or []),
         db.jdump(extra or {}), notes or "", now))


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
    with db.tx(conn):
        js = data.get("job-sources.json")
        if js is not None:
            for s in js.get("sources", []):
                seq += 1
                _upsert_source(conn, seq, s["id"], s.get("name") or s["id"], s.get("kind") or "job_board", s.get("region"),
                               s.get("country"), s.get("urls"), s.get("search_terms"), s.get("actions"), s.get("notes"), {})
                counts["job_sources"] += 1
        os_ = data.get("outreach-sources.json")
        if os_ is not None:
            for s in os_.get("linkedin_post_searches", []):
                seq += 1
                _upsert_source(conn, seq, s["id"], s.get("label") or s["id"], "outreach_linkedin", "global", None, [s.get("url")], [], [], "", {})
                counts["outreach_sources"] += 1
            ps = os_.get("linkedin_people_search")
            if ps:
                seq += 1
                _upsert_source(conn, seq, ps["id"], ps.get("label") or "LinkedIn people search", "outreach_linkedin", "global", None, [ps.get("url")], [], [], "", {"people_search": True})
                counts["outreach_sources"] += 1
            for s in os_.get("google_searches", []):
                seq += 1
                _upsert_source(conn, seq, s["id"], s.get("label") or s["id"], "outreach_google", "global", None, [s.get("url")], [], [], "", {})
                counts["outreach_sources"] += 1
            for s in os_.get("email_tools", []):
                seq += 1
                _upsert_source(conn, seq, s["id"], s.get("name") or s["id"], "email_tool", "global", None, s.get("urls"), [], [], "", {})
                counts["outreach_sources"] += 1
            patterns = {k: os_.get(k, []) for k in ("google_query_patterns", "people_query_patterns", "contact_roles_priority")}
            conn.execute("INSERT INTO meta(key,value) VALUES('outreach_patterns',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (db.jdump(patterns),))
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
