"""SQLite access: schema, transactions, time helpers."""
import contextlib
import datetime
import json
import sqlite3

from .canon import KEYS_VERSION

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover - zoneinfo missing
    ZoneInfo = None

# The candidate's local timezone (profile ``timezone.name``). Set per invocation via set_local_tz(); UTC until then.
LOCAL_TZ = datetime.timezone.utc


def set_local_tz(name, utc_offset_hours=None):
    """Use the IANA zone ``name`` for naive timestamps and the email-quota day. Without a usable zone (unset, invalid, or no tz
    database, as on a plain Windows install) the profile's fixed offset, else UTC."""
    global LOCAL_TZ
    tz = datetime.timezone.utc
    if isinstance(utc_offset_hours, (int, float)) and not isinstance(utc_offset_hours, bool) and abs(utc_offset_hours) < 24:
        tz = datetime.timezone(datetime.timedelta(hours=utc_offset_hours))
    if name and ZoneInfo is not None:
        try:
            tz = ZoneInfo(str(name))
        except Exception:
            pass
    LOCAL_TZ = tz
    return tz

SCHEMA_VERSION = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS runs(
  run_id TEXT PRIMARY KEY, mode TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL DEFAULT 'running');
CREATE TABLE IF NOT EXISTS sources(
  id TEXT PRIMARY KEY, seq INTEGER NOT NULL DEFAULT 0, name TEXT, kind TEXT NOT NULL, region TEXT, country TEXT,
  urls_json TEXT NOT NULL DEFAULT '[]', search_terms_json TEXT NOT NULL DEFAULT '[]', actions_json TEXT NOT NULL DEFAULT '[]',
  extra_json TEXT NOT NULL DEFAULT '{}', notes TEXT, status TEXT NOT NULL DEFAULT 'pending', last_page INTEGER NOT NULL DEFAULT 0,
  note TEXT, last_run_id TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_sources_kind_status ON sources(kind, status, seq);
CREATE TABLE IF NOT EXISTS source_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL, run_id TEXT, status TEXT NOT NULL, last_page INTEGER, note TEXT, at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_source_events_run ON source_events(run_id, status);
CREATE TABLE IF NOT EXISTS countries(
  iso2 TEXT PRIMARY KEY, name TEXT, region TEXT, subregion TEXT, portals_json TEXT NOT NULL DEFAULT '[]',
  status_override TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS coverage(
  id INTEGER PRIMARY KEY AUTOINCREMENT, country TEXT NOT NULL, source_id TEXT, query TEXT, results INTEGER NOT NULL DEFAULT 0,
  qualifying INTEGER NOT NULL DEFAULT 0, scope TEXT NOT NULL, run_id TEXT, at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_coverage_country ON coverage(country, scope);
CREATE INDEX IF NOT EXISTS idx_coverage_run ON coverage(run_id);
CREATE TABLE IF NOT EXISTS opportunities(
  job_id TEXT PRIMARY KEY, canonical_url TEXT, employer TEXT, employer_norm TEXT, title TEXT, title_norm TEXT, ats_req_id TEXT,
  country TEXT, region TEXT, location TEXT, job_url TEXT, original_employer_url TEXT, application_url TEXT, source_id TEXT,
  source_platform TEXT, salary TEXT, currency TEXT, gross_monthly_usd REAL, salary_qualification TEXT, work_mode TEXT,
  nigeria_eligibility TEXT, home_eligibility TEXT, visa_sponsorship TEXT, technical_fit TEXT, cv_selected TEXT, duplicate_status TEXT NOT NULL DEFAULT 'UNIQUE',
  status TEXT NOT NULL DEFAULT 'NEW', application_status TEXT NOT NULL DEFAULT '', outreach_status TEXT NOT NULL DEFAULT '',
  last_verified TEXT, notes TEXT, created_run_id TEXT, qualified_run_id TEXT, qualified_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  description TEXT, posted_at TEXT, source_url TEXT, source_post_url TEXT, post_author_name TEXT, post_author_title TEXT, post_author_linkedin TEXT,
  origin TEXT NOT NULL DEFAULT 'board', salary_text TEXT, geo_facts TEXT, comp_facts TEXT);
CREATE INDEX IF NOT EXISTS idx_opp_status ON opportunities(status, application_status, outreach_status);
CREATE INDEX IF NOT EXISTS idx_opp_employer ON opportunities(employer_norm);
CREATE TABLE IF NOT EXISTS opp_keys(key TEXT PRIMARY KEY, job_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_opp_keys_job ON opp_keys(job_id);
CREATE TABLE IF NOT EXISTS applications(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, application_url TEXT, cv_filename TEXT, result TEXT NOT NULL, code TEXT,
  confirmation_evidence TEXT, ats_reference TEXT, reason TEXT, run_id TEXT, submitted_at TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_app_job ON applications(job_id);
CREATE TABLE IF NOT EXISTS contacts(
  contact_id TEXT PRIMARY KEY, contact_key TEXT NOT NULL UNIQUE, employer TEXT, employer_norm TEXT, name TEXT, position TEXT, email TEXT,
  linkedin_url TEXT, verification_status TEXT, source_post_url TEXT, job_id TEXT, notes TEXT, run_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  email_source TEXT);
CREATE INDEX IF NOT EXISTS idx_contacts_email ON contacts(email);
CREATE TABLE IF NOT EXISTS outreach(
  outreach_id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, contact_id TEXT, employer TEXT, employer_norm TEXT, email TEXT, linkedin_url TEXT,
  subject TEXT, body TEXT, cv_filename TEXT, gmail_message_ref TEXT, gmail_confirmation TEXT, sent_at TEXT, sent_day TEXT, status TEXT NOT NULL,
  code TEXT, reason TEXT, source_post_url TEXT, verification_status TEXT, reply_status TEXT, replied_at TEXT, reply_note TEXT, run_id TEXT, created_at TEXT NOT NULL,
  violations TEXT NOT NULL DEFAULT '[]', override_reason TEXT);
CREATE INDEX IF NOT EXISTS idx_outreach_email ON outreach(email, status);
CREATE INDEX IF NOT EXISTS idx_outreach_job ON outreach(job_id, status);
CREATE INDEX IF NOT EXISTS idx_outreach_employer ON outreach(employer_norm, status, sent_at);
CREATE INDEX IF NOT EXISTS idx_outreach_day ON outreach(status, sent_day);
CREATE UNIQUE INDEX IF NOT EXISTS uq_outreach_gmail_ref ON outreach(gmail_message_ref) WHERE gmail_message_ref IS NOT NULL AND gmail_message_ref<>'';
CREATE TABLE IF NOT EXISTS followups(
  followup_id INTEGER PRIMARY KEY AUTOINCREMENT, outreach_id INTEGER NOT NULL UNIQUE, due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'SCHEDULED',
  subject TEXT, body TEXT, gmail_message_ref TEXT, sent_at TEXT, sent_day TEXT, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, run_id TEXT, created_at TEXT NOT NULL,
  violations TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS idx_followups_due ON followups(status, due_at);
CREATE TABLE IF NOT EXISTS dnc(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, value TEXT NOT NULL, reason TEXT, added_at TEXT NOT NULL, UNIQUE(kind, value));
CREATE TABLE IF NOT EXISTS skipped_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, skip_key TEXT NOT NULL UNIQUE, url TEXT, employer TEXT, title TEXT, source_id TEXT, country TEXT,
  code TEXT NOT NULL, reason TEXT, alternative_source_used TEXT, job_id TEXT, phase TEXT, run_id TEXT, created_at TEXT NOT NULL,
  transient INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_skipped_run ON skipped_items(run_id, code);
CREATE TABLE IF NOT EXISTS locks(key TEXT PRIMARY KEY, owner TEXT, claimed_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checkpoints(
  id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, run_id TEXT, phase TEXT, source_id TEXT, country TEXT, page INTEGER,
  next_action TEXT, pending_json TEXT NOT NULL DEFAULT '[]', extra_json TEXT NOT NULL DEFAULT '{}', saved_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_checkpoints_mode ON checkpoints(mode, id);
CREATE TABLE IF NOT EXISTS input_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, run_id TEXT, question_key TEXT NOT NULL, label TEXT, category TEXT, kind TEXT,
  options_json TEXT NOT NULL DEFAULT '[]', legal INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'OPEN', created_at TEXT NOT NULL,
  resolved_at TEXT, UNIQUE(job_id, question_key));
CREATE INDEX IF NOT EXISTS idx_input_requests_status ON input_requests(status, question_key);
CREATE TABLE IF NOT EXISTS form_snapshots(
  job_id TEXT PRIMARY KEY, form_json TEXT NOT NULL, captured_at TEXT NOT NULL, run_id TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL DEFAULT '', type TEXT NOT NULL, ref TEXT NOT NULL, detail TEXT, at TEXT NOT NULL,
  UNIQUE(run_id, type, ref));
CREATE TABLE IF NOT EXISTS dispatches(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, dispatched_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_dispatches_run ON dispatches(run_id, kind, ref);
CREATE TABLE IF NOT EXISTS run_source_stats(
  run_id TEXT NOT NULL, source_id TEXT NOT NULL, consecutive_without_qualified INTEGER NOT NULL DEFAULT 0, parked INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT, no_progress INTEGER NOT NULL DEFAULT 0, park_reason TEXT, platform_excluded_seen INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(run_id, source_id));
CREATE TABLE IF NOT EXISTS source_progress(
  source_id TEXT NOT NULL, query TEXT NOT NULL, last_page INTEGER NOT NULL DEFAULT 0, exhausted_at TEXT, updated_at TEXT,
  PRIMARY KEY(source_id, query));
CREATE TABLE IF NOT EXISTS seen_urls(
  canonical_url TEXT PRIMARY KEY, source_id TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'seen', run_id TEXT);
"""

# Columns added after schema v1. An existing DB gets them through ALTER TABLE ADD COLUMN (idempotent, no data loss).
MIGRATION_COLUMNS = [
    ("opportunities", "description", "TEXT"), ("opportunities", "posted_at", "TEXT"), ("opportunities", "source_url", "TEXT"),
    ("opportunities", "source_post_url", "TEXT"), ("opportunities", "post_author_name", "TEXT"), ("opportunities", "post_author_title", "TEXT"),
    ("opportunities", "post_author_linkedin", "TEXT"), ("opportunities", "origin", "TEXT NOT NULL DEFAULT 'board'"),
    ("opportunities", "salary_text", "TEXT"), ("opportunities", "geo_facts", "TEXT"), ("opportunities", "comp_facts", "TEXT"),
    ("contacts", "email_source", "TEXT"),
    ("outreach", "violations", "TEXT NOT NULL DEFAULT '[]'"), ("outreach", "override_reason", "TEXT"),
    ("followups", "violations", "TEXT NOT NULL DEFAULT '[]'"),
    ("skipped_items", "transient", "INTEGER NOT NULL DEFAULT 0"),
    ("applications", "answers_json", "TEXT NOT NULL DEFAULT '[]'"),  # v4
    ("opportunities", "home_eligibility", "TEXT"),  # v5 (copied from the legacy nigeria_eligibility column, which is kept)
    ("run_source_stats", "no_progress", "INTEGER NOT NULL DEFAULT 0"), ("run_source_stats", "park_reason", "TEXT"),  # v5 (added during v5 development)
    ("run_source_stats", "platform_excluded_seen", "INTEGER NOT NULL DEFAULT 0"),  # v5 (dry/no-progress counters discount excluded-platform listings)
]


def _columns(conn, table):
    return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}


def migrate(conn):
    """Add missing columns to a DB created by an earlier version. Returns the list of columns added."""
    added = []
    for table, col, decl in MIGRATION_COLUMNS:
        if col not in _columns(conn, table):
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))
            added.append("%s.%s" % (table, col))
    return added


def connect(path):
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    migrate(conn)
    try:  # protective index; a legacy DB holding duplicates must still open (audit reports them)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_app_submitted ON applications(job_id) WHERE result='SUBMITTED'")
    except sqlite3.IntegrityError:
        pass
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    old = int(row[0]) if row and str(row[0]).isdigit() else 0
    krow = conn.execute("SELECT value FROM meta WHERE key='keys_version'").fetchone()
    kold = int(krow[0]) if krow and str(krow[0]).isdigit() else 0
    if (old and old < SCHEMA_VERSION) or (old and kold != KEYS_VERSION):
        # upgrading an existing DB, or the key-derivation logic changed: back-fill derived identity keys (idempotent)
        from . import ops
        ops.backfill_keys(conn)
    if old and kold != KEYS_VERSION or not old:
        conn.execute("INSERT INTO meta(key,value) VALUES('keys_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(KEYS_VERSION),))
    if old < SCHEMA_VERSION:
        if old < 5:  # v5: neutral column name; the legacy column is kept, never dropped
            conn.execute("UPDATE opportunities SET home_eligibility=nigeria_eligibility WHERE home_eligibility IS NULL AND nigeria_eligibility IS NOT NULL")
        conn.execute("INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))
    return conn


@contextlib.contextmanager
def tx(conn):
    """Write transaction (BEGIN IMMEDIATE). Re-entrant: joins an open transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def rd(row):
    return dict(row) if row is not None else None


def rds(rows):
    return [dict(r) for r in rows]


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso():
    return iso(utcnow())


def parse_dt(value):
    """Parse ISO-8601 (Z or offset or date-only). Naive values are the candidate's local time (profile timezone; UTC if unset)."""
    if value is None or value == "":
        return utcnow()
    if isinstance(value, datetime.datetime):
        dt = value
    else:
        s = str(value).strip().replace("Z", "+00:00")
        if "T" not in s and " " in s:
            s = s.replace(" ", "T", 1)
        try:
            dt = datetime.datetime.fromisoformat(s)
        except ValueError:
            raise ValueError("invalid datetime: %r" % (value,))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL_TZ)
    return dt


def local_day(dt):
    """Calendar day (YYYY-MM-DD) in the candidate's local timezone."""
    return parse_dt(dt).astimezone(LOCAL_TZ).date().isoformat()



def jdump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def jload(text, default=None):
    if text in (None, ""):
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default
