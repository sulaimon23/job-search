"""Test helpers: temporary workspace, fixture registry, in-process CLI runner."""
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPTS = os.path.join(REPO, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from jobsearch_lib import cli  # noqa: E402

CV_FILES = ["Jane_Doe_AI.pdf", "Jane_Doe_DevOps.pdf", "Jane_Doe_Resume.pdf"]
FIXTURE_CONFIG = os.path.join(HERE, "fixtures", "job-search-config")
RATES = ["--rate", "EUR=0.9", "--rate", "GBP=0.8"]
T0 = "2026-03-10T10:00:00Z"


def write_fixture_registry(d):
    os.makedirs(d, exist_ok=True)
    files = {
        "job-sources.json": {"version": 1, "sources": [
            {"id": "globalboard", "name": "Global Board", "kind": "job_board", "region": "global", "country": None, "urls": ["https://globalboard.example/"],
             "search_terms": ["frontend"], "actions": ["open_site"], "notes": ""},
            {"id": "workafro", "name": "WorkAfro", "kind": "job_board", "region": "africa", "country": None, "urls": ["https://workafro.example/"],
             "actions": [], "notes": ""},
            {"id": "ng-board", "name": "NG Board", "kind": "job_board", "region": "africa", "country": "NG", "urls": ["https://ngboard.example/"]},
            {"id": "acme-careers", "name": "Acme Careers", "kind": "employer", "region": "europe", "country": "DE", "urls": ["https://acme.example/careers"]},
            {"id": "ats-one", "name": "ATS One", "kind": "ats", "region": "global", "country": None, "urls": ["https://ats.example/"]},
        ]},
        "outreach-sources.json": {"version": 1,
            "linkedin_post_searches": [{"id": "li-posts-1", "label": "LI hiring posts", "url": "https://www.linkedin.com/search/results/content/?keywords=hiring"}],
            "linkedin_people_search": {"id": "li-people", "url": "https://www.linkedin.com/search/results/people/"},
            "google_searches": [{"id": "google-1", "label": "Google hiring", "url": "https://www.google.com/search?q=hiring"}],
            "google_query_patterns": ["site:linkedin.com/posts hiring {role}"], "people_query_patterns": ["{company} engineering manager"],
            "email_tools": [{"id": "hunter", "name": "Hunter", "urls": ["https://hunter.io/"]}], "contact_roles_priority": ["CTO", "Engineering Manager"]},
        "countries.json": {"version": 1, "countries": [
            {"iso2": "NG", "name": "Nigeria", "region": "africa", "subregion": "Western Africa", "national_portals": []},
            {"iso2": "KE", "name": "Kenya", "region": "africa", "subregion": "Eastern Africa", "national_portals": []},
            {"iso2": "DE", "name": "Germany", "region": "europe", "subregion": "Western Europe", "national_portals": []},
            {"iso2": "US", "name": "United States", "region": "americas", "subregion": "Northern America", "national_portals": []},
            {"iso2": "HK", "name": "Hong Kong", "region": "asia", "subregion": "Eastern Asia", "national_portals": []}]},
        "search-terms.json": {"titles": {"frontend": ["frontend engineer"], "general": ["software engineer"], "ai": ["ai engineer"], "devops": ["devops engineer"]},
                              "core_filters": [], "date_filters": [], "local_language_terms": {}},
    }
    for name, obj in files.items():
        with open(os.path.join(d, name), "w") as fh:
            json.dump(obj, fh)


class Env(object):
    def __init__(self, with_cvs=True, with_config=True):
        self.root = tempfile.mkdtemp(prefix="jobsearch-test-")
        self.ws = os.path.join(self.root, "workspace")
        self.reg = os.path.join(self.root, "registry")
        os.makedirs(self.ws)
        write_fixture_registry(self.reg)
        if with_config:
            shutil.copytree(FIXTURE_CONFIG, os.path.join(self.ws, "job-search-config"))
        if with_cvs:
            os.makedirs(os.path.join(self.ws, "cvs"))
            for f in CV_FILES:
                with open(os.path.join(self.ws, "cvs", f), "wb") as fh:
                    fh.write(b"%PDF-1.4\n%dummy\n")
        self.last_code = None

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    @property
    def db_path(self):
        return os.path.join(self.ws, ".job-search-state", "jobsearch.db")

    def sql(self, query, args=()):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(query, args).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def body(self, employer, contact_name=None):
        """Template-compliant outreach body (what `outreach compose` returns) for an employer."""
        return self.run("outreach", "compose", json={"employer": employer, "contact_name": contact_name})["body"]

    def run(self, *argv, **kw):
        """run('opp','upsert', json={...}) -> dict. kw: json=obj, rates=True, expect=exit code (default 0),
        offline=False to let a command use the (mocked) HTTP fetch."""
        args = ["--workspace", self.ws, "--registry-dir", self.reg] + (["--offline"] if kw.get("offline", True) else [])
        if kw.get("rates", True):
            args += RATES
        args += [str(a) for a in argv]
        if "json" in kw:
            args += ["--json", json.dumps(kw["json"])]
        out = io.StringIO()
        code = cli.main(args, stdout=out)
        self.last_code = code
        expect = kw.get("expect", 0)
        text = out.getvalue()
        assert text.count("\n") == 1, "expected exactly one JSON line, got %r" % text
        res = json.loads(text)
        if expect is not None and code != expect:
            raise AssertionError("exit code %s != %s for %s -> %s" % (code, expect, argv, res))
        return res


class BaseCase(unittest.TestCase):
    with_cvs = True

    def setUp(self):
        self.env = Env(self.with_cvs)
        self.addCleanup(self.env.cleanup)
        r = self.env.run("init")
        self.assertTrue(r["ok"], r)

    def run_cli(self, *a, **k):
        return self.env.run(*a, **k)
