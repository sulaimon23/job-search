-- Schema written by job-search plugin v1.0 (before BUILD-SPEC 8 amendments); used by the migration test.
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
  nigeria_eligibility TEXT, visa_sponsorship TEXT, technical_fit TEXT, cv_selected TEXT, duplicate_status TEXT NOT NULL DEFAULT 'UNIQUE',
  status TEXT NOT NULL DEFAULT 'NEW', application_status TEXT NOT NULL DEFAULT '', outreach_status TEXT NOT NULL DEFAULT '',
  last_verified TEXT, notes TEXT, created_run_id TEXT, qualified_run_id TEXT, qualified_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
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
  linkedin_url TEXT, verification_status TEXT, source_post_url TEXT, job_id TEXT, notes TEXT, run_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_contacts_email ON contacts(email);
CREATE TABLE IF NOT EXISTS outreach(
  outreach_id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, contact_id TEXT, employer TEXT, employer_norm TEXT, email TEXT, linkedin_url TEXT,
  subject TEXT, body TEXT, cv_filename TEXT, gmail_message_ref TEXT, gmail_confirmation TEXT, sent_at TEXT, sent_day TEXT, status TEXT NOT NULL,
  code TEXT, reason TEXT, source_post_url TEXT, verification_status TEXT, reply_status TEXT, replied_at TEXT, reply_note TEXT, run_id TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_outreach_email ON outreach(email, status);
CREATE INDEX IF NOT EXISTS idx_outreach_job ON outreach(job_id, status);
CREATE INDEX IF NOT EXISTS idx_outreach_employer ON outreach(employer_norm, status, sent_at);
CREATE INDEX IF NOT EXISTS idx_outreach_day ON outreach(status, sent_day);
CREATE UNIQUE INDEX IF NOT EXISTS uq_outreach_gmail_ref ON outreach(gmail_message_ref) WHERE gmail_message_ref IS NOT NULL AND gmail_message_ref<>'';
CREATE TABLE IF NOT EXISTS followups(
  followup_id INTEGER PRIMARY KEY AUTOINCREMENT, outreach_id INTEGER NOT NULL UNIQUE, due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'SCHEDULED',
  subject TEXT, body TEXT, gmail_message_ref TEXT, sent_at TEXT, sent_day TEXT, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, run_id TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_followups_due ON followups(status, due_at);
CREATE TABLE IF NOT EXISTS dnc(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, value TEXT NOT NULL, reason TEXT, added_at TEXT NOT NULL, UNIQUE(kind, value));
CREATE TABLE IF NOT EXISTS skipped_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, skip_key TEXT NOT NULL UNIQUE, url TEXT, employer TEXT, title TEXT, source_id TEXT, country TEXT,
  code TEXT NOT NULL, reason TEXT, alternative_source_used TEXT, job_id TEXT, phase TEXT, run_id TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_skipped_run ON skipped_items(run_id, code);
CREATE TABLE IF NOT EXISTS locks(key TEXT PRIMARY KEY, owner TEXT, claimed_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checkpoints(
  id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, run_id TEXT, phase TEXT, source_id TEXT, country TEXT, page INTEGER,
  next_action TEXT, pending_json TEXT NOT NULL DEFAULT '[]', extra_json TEXT NOT NULL DEFAULT '{}', saved_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_checkpoints_mode ON checkpoints(mode, id);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL DEFAULT '', type TEXT NOT NULL, ref TEXT NOT NULL, detail TEXT, at TEXT NOT NULL,
  UNIQUE(run_id, type, ref));
INSERT INTO meta(key,value) VALUES('schema_version','1');
