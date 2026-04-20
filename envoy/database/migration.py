"""
Safe, idempotent schema migration for Phase 2.1, Phase 2.2b, and Phase 4.

Extends the Phase 1 database schema with:
- companies table (full schema including all enrichment fields)
- jobs.company_id  FK to companies
- jobs.dedup_hash  for deduplication
- jobs.score_breakdown  JSON ScoringResult breakdown (Phase 2.2b)
- jobs.disqualified     hard-disqualifier flag (Phase 2.2b)
- jobs.disqualify_reason  reason string (Phase 2.2b)
- idx_jobs_dedup_hash unique partial index (WHERE dedup_hash IS NOT NULL)
- idx_companies_normalised_name index for fast company lookup

Design:
- Opens its own raw SQLite connection — does NOT use DatabaseTracker.
- Safe to run on an existing Phase 1 database (existing data is preserved).
- Safe to run on a fresh database (all statements are IF NOT EXISTS).
- Safe to run more than once (fully idempotent).

Usage:
    from pathlib import Path
    from envoy.database.migration import apply_migration
    apply_migration(Path("~/.envoy/tracker.db").expanduser())
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

_COMPANIES_DDL = """
CREATE TABLE IF NOT EXISTS companies (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    name                        TEXT NOT NULL,
    normalised_name             TEXT NOT NULL,
    domain                      TEXT UNIQUE,
    aliases                     TEXT,
    industry                    TEXT,
    size_band                   TEXT,
    headquarters                TEXT,
    founded_year                INTEGER,
    description                 TEXT,
    glassdoor_rating            REAL,
    glassdoor_ceo_approval      REAL,
    glassdoor_review_count      INTEGER,
    blind_rating                REAL,
    blind_sentiment_summary     TEXT,
    interview_difficulty        TEXT,
    interview_experience        TEXT,
    funding_stage               TEXT,
    total_raised                INTEGER,
    last_funding_date           TEXT,
    investors                   TEXT,
    valuation_estimate          INTEGER,
    layoff_flag                 INTEGER NOT NULL DEFAULT 0,
    layoff_date                 TEXT,
    layoff_size                 INTEGER,
    headcount_trend             TEXT NOT NULL DEFAULT 'unknown',
    eng_salary_p25              INTEGER,
    eng_salary_p50              INTEGER,
    eng_salary_p75              INTEGER,
    equity_typical              TEXT,
    bonus_typical               TEXT,
    recruiter_name              TEXT,
    recruiter_email             TEXT,
    recruiter_linkedin          TEXT,
    company_match_score         REAL,
    blacklisted                 INTEGER NOT NULL DEFAULT 0,
    blacklist_reason            TEXT,
    previously_applied          INTEGER NOT NULL DEFAULT 0,
    previous_application_outcome TEXT,
    notes                       TEXT,
    last_refreshed              TEXT,
    data_sources                TEXT,
    raw_json                    TEXT
);
"""


def apply_migration(db_path: Path) -> None:
    """Apply Phase 2.1 schema extensions to the database at db_path.

    Idempotent: safe to call on an existing Phase 1 database or a fresh one.
    Existing data is never modified.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")

        # 1. Create companies table
        conn.executescript(_COMPANIES_DDL)

        # 2. Add new columns to jobs (SQLite has no ADD COLUMN IF NOT EXISTS)
        existing_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(jobs)")
        }

        if "company_id" not in existing_cols:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN company_id INTEGER REFERENCES companies(id)"
            )

        if "dedup_hash" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN dedup_hash TEXT")

        # Phase 2.2b: scoring columns
        for col, ddl in [
            ("score_breakdown",   "ALTER TABLE jobs ADD COLUMN score_breakdown TEXT"),
            ("disqualified",      "ALTER TABLE jobs ADD COLUMN disqualified INTEGER NOT NULL DEFAULT 0"),
            ("disqualify_reason", "ALTER TABLE jobs ADD COLUMN disqualify_reason TEXT"),
        ]:
            if col not in existing_cols:
                conn.execute(ddl)

        # Phase 2.2b-r: disqualified boolean → status text
        if "status" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            conn.execute("UPDATE jobs SET status = 'disqualified' WHERE disqualified = 1")
            # Backfill score_breakdown JSON: swap "disqualified" bool for "status" str
            import json as _json
            for row in conn.execute(
                "SELECT id, score_breakdown FROM jobs WHERE score_breakdown IS NOT NULL"
            ).fetchall():
                try:
                    bd = _json.loads(row[1])
                    if "disqualified" in bd:
                        bd["status"] = "disqualified" if bd.pop("disqualified") else "active"
                        conn.execute(
                            "UPDATE jobs SET score_breakdown=? WHERE id=?",
                            (_json.dumps(bd), row[0]),
                        )
                except Exception:
                    pass
            # Drop old column — requires SQLite 3.35+; silently ignored on older versions
            try:
                conn.execute("ALTER TABLE jobs DROP COLUMN disqualified")
            except Exception:
                pass

        # 3. Unique partial index on dedup_hash (NULLs excluded — pre-existing rows safe)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_dedup_hash "
            "ON jobs(dedup_hash) WHERE dedup_hash IS NOT NULL"
        )

        # 4. Index on companies.normalised_name for fast lookup
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_companies_normalised_name "
            "ON companies(normalised_name)"
        )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_companies_score "
            "ON companies(company_match_score DESC)"
        )

        # 5. jobs.salary_currency — ISO 4217 code for the job's salary values
        if "salary_currency" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN salary_currency TEXT")

        # Salary converted to candidate's preferred currency
        if "salary_min_converted" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN salary_min_converted INTEGER")
        if "salary_max_converted" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN salary_max_converted INTEGER")
        if "salary_converted_currency" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN salary_converted_currency TEXT")

        # Phase 10g: cross-source duplicate detection
        if "posted_at" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN posted_at TEXT")

        if "canonical_job_id" not in existing_cols:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN canonical_job_id INTEGER REFERENCES jobs(id)"
            )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_company_posted "
            "ON jobs(company_id, posted_at) "
            "WHERE posted_at IS NOT NULL AND company_id IS NOT NULL"
        )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_company_id ON jobs(company_id)"
        )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score DESC)"
        )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_discovered_at ON jobs(discovered_at DESC)"
        )

        # 6. exchange_rates cache table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS exchange_rates (
                from_currency  TEXT NOT NULL,
                to_currency    TEXT NOT NULL,
                rate           REAL NOT NULL,
                fetched_at     TEXT NOT NULL,
                PRIMARY KEY (from_currency, to_currency)
            )
        """)

        # 7. Pre-converted candidate salary floor per target currency
        conn.execute("""
            CREATE TABLE IF NOT EXISTS salary_floor_conversions (
                target_currency  TEXT PRIMARY KEY,
                converted_amount REAL NOT NULL,
                computed_at      TEXT NOT NULL
            )
        """)

        conn.commit()
    finally:
        conn.close()

    apply_phase4_migration(db_path)
    apply_learned_answers_migration(db_path)


def apply_learned_answers_migration(db_path: Path) -> None:
    """Add learned_answers table (idempotent)."""
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS learned_answers (
                id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                question_fingerprint TEXT NOT NULL UNIQUE,
                question_label       TEXT NOT NULL,
                field_type           TEXT NOT NULL,
                answer_value         TEXT NOT NULL,
                application_id       INTEGER,
                source               TEXT NOT NULL DEFAULT 'user_input',
                created_at           TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_learned_answers_fp
                ON learned_answers(question_fingerprint);
        """)
        conn.commit()
    finally:
        conn.close()


_BLOCKED_QUESTIONS_DDL = """
CREATE TABLE IF NOT EXISTS blocked_questions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id   INTEGER NOT NULL REFERENCES applications(id),
    job_id           INTEGER NOT NULL REFERENCES jobs(id),
    question_label   TEXT NOT NULL,
    field_type       TEXT NOT NULL,
    required         INTEGER NOT NULL DEFAULT 1,
    options_json     TEXT,
    suggested_answer TEXT,
    resolved_answer  TEXT,
    resolved_at      TEXT,
    status           TEXT NOT NULL DEFAULT 'pending'
);
"""

_CANDIDATE_PROFILE_DDL = """
CREATE TABLE IF NOT EXISTS candidate_profile (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    data_json  TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def apply_phase4_migration(db_path: Path) -> None:
    """Apply Phase 4 schema extensions to the database at db_path.

    Idempotent: safe to call on an existing database or a fresh one.

    Adds:
    - applications.state, external_id, adapter columns
    - blocked_questions table
    - candidate_profile table
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")

        # Add new columns to applications
        existing_app_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(applications)")
        }
        for col, ddl in [
            ("state",       "ALTER TABLE applications ADD COLUMN state TEXT NOT NULL DEFAULT 'pending'"),
            ("external_id", "ALTER TABLE applications ADD COLUMN external_id TEXT"),
            ("adapter",     "ALTER TABLE applications ADD COLUMN adapter TEXT"),
        ]:
            if col not in existing_app_cols:
                conn.execute(ddl)

        # Create new tables
        conn.executescript(_BLOCKED_QUESTIONS_DDL)
        conn.executescript(_CANDIDATE_PROFILE_DDL)

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_applications_job_id ON applications(job_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_applications_state ON applications(state)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_status_history_application_id ON status_history(application_id)"
        )

        conn.commit()
    finally:
        conn.close()

    apply_settings_migration(db_path)


_PORTFOLIO_ITEMS_DDL = """
CREATE TABLE IF NOT EXISTS portfolio_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    description   TEXT,
    tech_stack    TEXT,
    url           TEXT,
    role          TEXT,
    start_date    TEXT,
    end_date      TEXT,
    favorite      INTEGER NOT NULL DEFAULT 0,
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_SETTINGS_DDL = """
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def apply_settings_migration(db_path: Path) -> None:
    """Apply Phase 3b schema extensions: portfolio_items and settings tables.

    Idempotent: safe to call on an existing database or a fresh one.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(_PORTFOLIO_ITEMS_DDL)
        conn.executescript(_SETTINGS_DDL)

        # Idempotent ALTER migrations for existing DBs
        try:
            conn.execute("ALTER TABLE portfolio_items ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # already exists

        try:
            conn.execute("ALTER TABLE portfolio_items DROP COLUMN highlights")
        except sqlite3.OperationalError:
            pass  # already dropped or never existed

        try:
            conn.execute("ALTER TABLE portfolio_items ADD COLUMN summary TEXT")
        except sqlite3.OperationalError:
            pass  # already exists

        # Phase GL: rename description→readme, summary→description for portfolio items.
        # description now holds the short CV-facing text; readme holds the full README.
        try:
            conn.execute("ALTER TABLE portfolio_items ADD COLUMN readme TEXT")
            # Move existing README content to the new readme column.
            conn.execute(
                "UPDATE portfolio_items SET readme = description WHERE readme IS NULL"
            )
            # Move existing clean summaries into description (the CV-facing field).
            conn.execute(
                "UPDATE portfolio_items SET description = summary "
                "WHERE summary IS NOT NULL AND summary != ''"
            )
            # Items that had no summary: clear description (README is now in readme;
            # enrichment will regenerate description from readme).
            conn.execute(
                "UPDATE portfolio_items SET description = NULL "
                "WHERE (summary IS NULL OR summary = '') AND readme IS NOT NULL"
            )
        except sqlite3.OperationalError:
            pass  # readme column already exists — migration already ran

        # Phase 4a.1: resume_structured_json on candidate_profile
        existing_profile_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(candidate_profile)")
        }
        if "resume_structured_json" not in existing_profile_cols:
            conn.execute(
                "ALTER TABLE candidate_profile ADD COLUMN resume_structured_json TEXT"
            )

        conn.commit()
    finally:
        conn.close()

    apply_phase4e_migration(db_path)


def apply_phase4e_migration(db_path: Path) -> None:
    """Apply Phase 4e schema extensions: submitted_form_json and tailored_cv_json columns.

    Idempotent: safe to call on an existing database or a fresh one.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(applications)")}
        if "submitted_form_json" not in existing:
            conn.execute("ALTER TABLE applications ADD COLUMN submitted_form_json TEXT")
        if "tailored_cv_json" not in existing:
            conn.execute("ALTER TABLE applications ADD COLUMN tailored_cv_json TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_phase5a_migration(db_path)


_EMAIL_LOG_DDL = """
CREATE TABLE IF NOT EXISTS email_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      TEXT UNIQUE NOT NULL,
    application_id  INTEGER REFERENCES applications(id),
    received_at     TEXT NOT NULL,
    sender          TEXT,
    subject         TEXT,
    body_snippet    TEXT,
    category        TEXT,
    actioned        INTEGER NOT NULL DEFAULT 0,
    raw_json        TEXT
);
"""


def apply_phase5a_migration(db_path: Path) -> None:
    """Apply Phase 5a schema: email_log table + email columns on applications.

    Idempotent: safe to call on an existing database or a fresh one.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(_EMAIL_LOG_DDL)

        existing = {r[1] for r in conn.execute("PRAGMA table_info(applications)")}
        for col, ddl in [
            ("gmail_thread_id", "ALTER TABLE applications ADD COLUMN gmail_thread_id TEXT"),
            ("email_status",    "ALTER TABLE applications ADD COLUMN email_status TEXT"),
            ("last_email_at",   "ALTER TABLE applications ADD COLUMN last_email_at TEXT"),
        ]:
            if col not in existing:
                conn.execute(ddl)

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_log_application_id ON email_log(application_id)"
        )

        conn.commit()
    finally:
        conn.close()
    apply_location_cache_migration(db_path)


def apply_location_cache_migration(db_path: Path) -> None:
    """Add location_compat_cache table for LLM-backed location matching.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS location_compat_cache (
                job_location    TEXT NOT NULL,
                candidate_hash  TEXT NOT NULL,
                compatible      INTEGER NOT NULL,
                cached_at       TEXT NOT NULL,
                PRIMARY KEY (job_location, candidate_hash)
            );
        """)
        conn.commit()
    finally:
        conn.close()
    apply_llm_score_cache_migration(db_path)


def apply_llm_score_cache_migration(db_path: Path) -> None:
    """Add llm_score_cache table for LLM fit adjustment caching.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS llm_score_cache (
                job_id          INTEGER NOT NULL,
                candidate_hash  TEXT NOT NULL,
                adjustment      REAL NOT NULL,
                reasoning       TEXT,
                cached_at       TEXT NOT NULL,
                PRIMARY KEY (job_id, candidate_hash)
            );
        """)
        conn.commit()
    finally:
        conn.close()
    apply_remote_migration(db_path)


def apply_remote_migration(db_path: Path) -> None:
    """Add remote column to jobs table and clear stale location cache entries.

    Idempotent: safe to call on any existing database.

    - Adds jobs.remote (INTEGER, default 0) — stores the remote flag from the Job schema
      so rescore_all() no longer loses it.
    - Backfills remote=1 for all existing remoteok rows (all RemoteOK jobs are remote).
    - Clears known-bad location_compat_cache entries that were computed before the LLM
      prompt was fixed (e.g. "South Africa" incorrectly cached as not compatible).
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "remote" not in existing:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN remote INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute("UPDATE jobs SET remote = 1 WHERE source = 'remoteok'")

        # Clear cache entries that are known to be wrong due to the old LLM prompt
        # ("commuting distance" missed country-level containment) or due to salary
        # data being treated as location strings.
        _stale = (
            "South Africa",
            "South Africa, za",
            "Remoto",
            "R70,000 - R90,000 per month",
            "R100 per month",
            "R100 - R800 per month",
            "R00 per month",
        )
        conn.execute(
            f"DELETE FROM location_compat_cache "
            f"WHERE job_location IN ({','.join('?' * len(_stale))})",
            _stale,
        )

        conn.commit()
    finally:
        conn.close()

    apply_contract_migration(db_path)


def apply_contract_migration(db_path: Path) -> None:
    """Add contract role fields to the jobs table — Phase 2.3f.

    Idempotent: safe to call on any existing database.

    Adds:
      - jobs.role_type       TEXT NOT NULL DEFAULT 'unknown'
      - jobs.day_rate        INTEGER (nullable)
      - jobs.contract_length TEXT (nullable)
      - jobs.inside_ir35     INTEGER (nullable boolean)
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        for col, ddl in [
            ("role_type",       "ALTER TABLE jobs ADD COLUMN role_type TEXT NOT NULL DEFAULT 'unknown'"),
            ("day_rate",        "ALTER TABLE jobs ADD COLUMN day_rate INTEGER"),
            ("contract_length", "ALTER TABLE jobs ADD COLUMN contract_length TEXT"),
            ("inside_ir35",     "ALTER TABLE jobs ADD COLUMN inside_ir35 INTEGER"),
            ("salary_period",   "ALTER TABLE jobs ADD COLUMN salary_period TEXT"),
        ]:
            if col not in existing:
                conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()

    apply_web_signals_migration(db_path)


def apply_web_signals_migration(db_path: Path) -> None:
    """Add risk_signals JSON column to companies — Phase 2.2a.2.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(companies)")}
        if "risk_signals" not in existing:
            conn.execute("ALTER TABLE companies ADD COLUMN risk_signals TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_scoring_v2_migration(db_path)


def apply_scoring_v2_migration(db_path: Path) -> None:
    """Add scored_at and score_candidate_hash to jobs — LLM-primary scoring refactor.

    Idempotent: safe to call on any existing database.

    scored_at              TIMESTAMP — when the LLM last scored this job
    score_candidate_hash   TEXT      — candidate state hash at scoring time;
                                       mismatch triggers automatic re-score
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        for col, ddl in [
            ("scored_at",            "ALTER TABLE jobs ADD COLUMN scored_at TIMESTAMP"),
            ("score_candidate_hash", "ALTER TABLE jobs ADD COLUMN score_candidate_hash TEXT"),
        ]:
            if col not in existing:
                conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()

    apply_tags_migration(db_path)


def apply_tags_migration(db_path: Path) -> None:
    """Add tags column to jobs — LLM-extracted skill tags at discovery time.

    Idempotent: safe to call on any existing database.

    tags  TEXT  — JSON array of skill/technology strings, e.g. '["Python","React"]'
                  NULL until the job is scored by the updated analyse_job_llm.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "tags" not in existing:
            conn.execute("ALTER TABLE jobs ADD COLUMN tags TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_review_queue_migration(db_path)


def apply_review_queue_migration(db_path: Path) -> None:
    """Add review_queue and outreach_log tables — Phase 12 (Unified Review Queue).

    review_queue: general-purpose human-in-the-loop queue for any item type
        (outreach_draft, outreach_contact, inbound_reply, interview_slot).
    outreach_log: tracks proactive outreach attempts (parallel to email_log).

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS review_queue (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                type              TEXT NOT NULL,
                entity_id         INTEGER,
                entity_table      TEXT,
                payload_original  TEXT NOT NULL,
                payload_edited    TEXT,
                reason            TEXT,
                confidence        REAL,
                status            TEXT NOT NULL DEFAULT 'pending',
                created_at        TEXT NOT NULL,
                resolved_at       TEXT,
                resolution_notes  TEXT
            );

            CREATE TABLE IF NOT EXISTS outreach_log (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                source              TEXT NOT NULL,
                company_name        TEXT,
                contact_email       TEXT,
                contact_name        TEXT,
                contact_source      TEXT,
                contact_confidence  REAL,
                subject             TEXT,
                body                TEXT,
                status              TEXT NOT NULL DEFAULT 'draft',
                review_queue_id     INTEGER REFERENCES review_queue(id),
                sent_at             TEXT,
                raw_json            TEXT,
                created_at          TEXT NOT NULL
            );
        """)
        conn.commit()
    finally:
        conn.close()

    apply_orchestrator_migration(db_path)


def apply_orchestrator_migration(db_path: Path) -> None:
    """Add orchestrator_runs table for live pipeline status tracking.

    Idempotent: safe to call on any existing database.

    orchestrator_runs tracks every cycle the orchestrator runs — current stage,
    per-stage timings, errors, and the final summary. The dashboard reads this
    table to render the live pipeline flow view.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orchestrator_runs (
                id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at         TEXT NOT NULL,
                completed_at       TEXT,
                status             TEXT NOT NULL DEFAULT 'running',
                current_stage      TEXT,
                stage_started_at   TEXT,
                cycle_number       INTEGER NOT NULL DEFAULT 1,
                summary_json       TEXT,
                stage_timings_json TEXT,
                errors_json        TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS run_events (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id  INTEGER NOT NULL,
                ts      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                type    TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '{}'
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_run_events_run_id ON run_events(run_id)"
        )
        # steps_json — stores the subset of stages requested for targeted runs (NULL = full cycle)
        existing_run_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(orchestrator_runs)")
        }
        if "steps_json" not in existing_run_cols:
            conn.execute("ALTER TABLE orchestrator_runs ADD COLUMN steps_json TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_wellfound_migration(db_path)


def apply_wellfound_migration(db_path: Path) -> None:
    """Add wellfound_role_slugs cache table — Wellfound discovery adapter.

    Idempotent: safe to call on any existing database.

    wellfound_role_slugs caches search_term → Wellfound role slug mappings
    so the Playwright autocomplete search only runs once per unique term.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS wellfound_role_slugs (
                search_term TEXT PRIMARY KEY,
                slug        TEXT NOT NULL,
                cached_at   TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        conn.commit()
    finally:
        conn.close()

    apply_enrichment_history_migration(db_path)


def apply_enrichment_history_migration(db_path: Path) -> None:
    """Add company_enrichment_history table — Phase 2.2c.

    Records every enrichment attempt per company so we can distinguish
    "never fetched" (no rows) from "fetched, found nothing" (success=1, signals=0)
    and audit re-enrichment cadence.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS company_enrichment_history (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id      INTEGER NOT NULL REFERENCES companies(id),
                provider        TEXT NOT NULL,
                success         INTEGER NOT NULL DEFAULT 0,
                signals_found   INTEGER,
                fields_updated  TEXT,
                error           TEXT,
                duration_ms     INTEGER,
                ran_at          TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_enrichment_history_company "
            "ON company_enrichment_history(company_id, ran_at)"
        )
        conn.commit()
    finally:
        conn.close()

    apply_github_monitor_migration(db_path)


def apply_github_monitor_migration(db_path: Path) -> None:
    """Add GitHub monitor schema.

    - github_org, github_org_checked_at columns on companies
    - github_events_cursor table for ETag-based incremental polling

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(companies)")}
        if "github_org" not in existing:
            conn.execute("ALTER TABLE companies ADD COLUMN github_org TEXT")
        if "github_org_checked_at" not in existing:
            conn.execute(
                "ALTER TABLE companies ADD COLUMN github_org_checked_at TEXT"
            )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS github_events_cursor (
                github_org      TEXT PRIMARY KEY,
                etag            TEXT,
                last_event_id   TEXT,
                last_polled_at  TEXT NOT NULL
            )
        """)
        conn.commit()
    finally:
        conn.close()

    apply_ats_blocked_migration(db_path)


def apply_ats_blocked_migration(db_path: Path) -> None:
    """Add ATS block tracking columns to applications.

    - blocked_from_state: the state the application was in before it was blocked
    - blocked_at:         when the block occurred
    - block_reason:       short description of the block (e.g. CF challenge URL)

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(applications)")}
        if "blocked_from_state" not in existing:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN blocked_from_state TEXT"
            )
        if "blocked_at" not in existing:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN blocked_at TIMESTAMP"
            )
        if "block_reason" not in existing:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN block_reason TEXT"
            )
        conn.commit()
    finally:
        conn.close()

    apply_bid_budget_migration(db_path)
    apply_email_alert_migration(db_path)


# Free-tier default bid allocations per platform (proposals per period).
# These are the limits you get without paying for extra credits.
# Upwork: 10 connects/month ÷ 6 per proposal = ~1, but earned connects
#         typically bring it to 3 in practice.
_PLATFORM_BID_DEFAULTS: dict[str, dict] = {
    "upwork":        {"proposals_per_period": 3,  "period_days": 30},
    "freelancer":    {"proposals_per_period": 8,  "period_days": 30},
    "truelancer":    {"proposals_per_period": 10, "period_days": 30},
    "peopleperhour": {"proposals_per_period": 5,  "period_days": 30},
    "twine":         {"proposals_per_period": 1,  "period_days": 30},
}


def apply_bid_budget_migration(db_path: Path) -> None:
    """Add platform_bid_budgets table — freelance platform proposal tracking.

    Tracks how many proposals remain in the current billing period for each
    bid-limited freelance platform (Upwork, Freelancer, Truelancer, PPH).
    The orchestrator checks this table before prepping an application and
    decrements it when an application reaches awaiting_approval.

    Idempotent: safe to call on any existing database.
    """
    import datetime as _dt

    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS platform_bid_budgets (
                platform             TEXT PRIMARY KEY,
                proposals_remaining  INTEGER NOT NULL,
                proposals_per_period INTEGER NOT NULL,
                period_days          INTEGER NOT NULL DEFAULT 30,
                period_start         TEXT NOT NULL,
                updated_at           TEXT NOT NULL
            )
        """)

        # Seed defaults — INSERT OR IGNORE so existing user values are kept.
        today = _dt.date.today().isoformat()
        now = _dt.datetime.now(_dt.timezone.utc).isoformat()
        for platform, defaults in _PLATFORM_BID_DEFAULTS.items():
            conn.execute(
                """INSERT OR IGNORE INTO platform_bid_budgets
                   (platform, proposals_remaining, proposals_per_period, period_days, period_start, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    platform,
                    defaults["proposals_per_period"],
                    defaults["proposals_per_period"],
                    defaults["period_days"],
                    today,
                    now,
                ),
            )

        conn.commit()
    finally:
        conn.close()


def apply_email_alert_migration(db_path: Path) -> None:
    """Add via_email_alert flag to jobs.

    Set to 1 when a job arrives (or is matched) via an email alert adapter.
    A small score bump is applied at that point. Idempotent.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        if "via_email_alert" not in existing:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN via_email_alert INTEGER NOT NULL DEFAULT 0"
            )
        conn.commit()
    finally:
        conn.close()

    apply_slug_resolver_migration(db_path)
    apply_gitlab_monitor_migration(db_path)


def apply_slug_resolver_migration(db_path: Path) -> None:
    """Add platform_categories and platform_slug_selections tables.

    platform_categories: cached slug/ID universe per platform (TTL 7 days).
    platform_slug_selections: LLM-selected slugs per (platform, candidate_hash).

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS platform_categories (
                platform    TEXT NOT NULL,
                slug        TEXT NOT NULL,
                label       TEXT NOT NULL,
                category    TEXT,
                fetched_at  TEXT NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (platform, slug)
            );

            CREATE INDEX IF NOT EXISTS idx_platform_categories_platform
            ON platform_categories(platform, fetched_at);

            CREATE TABLE IF NOT EXISTS platform_slug_selections (
                platform        TEXT NOT NULL,
                candidate_hash  TEXT NOT NULL,
                slugs_json      TEXT NOT NULL,
                cached_at       TEXT NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (platform, candidate_hash)
            );
        """)
        conn.commit()
    finally:
        conn.close()


def apply_gitlab_monitor_migration(db_path: Path) -> None:
    """Add GitLab org monitor columns to companies and the gitlab_events_cursor table.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}

        if "gitlab_org" not in existing_cols:
            conn.execute("ALTER TABLE companies ADD COLUMN gitlab_org TEXT")

        if "gitlab_org_checked_at" not in existing_cols:
            conn.execute("ALTER TABLE companies ADD COLUMN gitlab_org_checked_at TEXT")

        conn.executescript("""
            CREATE TABLE IF NOT EXISTS gitlab_events_cursor (
                gitlab_org      TEXT PRIMARY KEY,
                etag            TEXT,
                last_event_id   TEXT,
                last_project_id INTEGER,
                last_polled_at  TEXT NOT NULL
            );
        """)
        conn.commit()
    finally:
        conn.close()

    apply_llm_usage_migration(db_path)


def apply_llm_usage_migration(db_path: Path) -> None:
    """Add llm_usage_log table for per-day LLM token usage tracking.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS llm_usage_log (
                date           TEXT NOT NULL,
                model          TEXT NOT NULL,
                input_tokens   INTEGER NOT NULL DEFAULT 0,
                output_tokens  INTEGER NOT NULL DEFAULT 0,
                call_count     INTEGER NOT NULL DEFAULT 0,
                updated_at     TEXT NOT NULL,
                PRIMARY KEY (date, model)
            );
        """)
        conn.commit()
    finally:
        conn.close()

    apply_phase12_migration(db_path)


def apply_llm_queue_migration(db_path: Path) -> None:
    """Add llm_task_queue table for Claude API credits-exhaustion review queue.

    When the Anthropic API returns HTTP 402 (credits exhausted), the orchestrator
    records affected jobs/applications here so the dashboard can surface them for
    reprocessing once credits are replenished.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS llm_task_queue (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                task_type        TEXT NOT NULL,
                job_id           INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
                application_id   INTEGER REFERENCES applications(id) ON DELETE CASCADE,
                status           TEXT NOT NULL DEFAULT 'pending',
                error_message    TEXT,
                created_at       TEXT NOT NULL,
                processed_at     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_llm_task_queue_status
                ON llm_task_queue (status);
        """)
        conn.commit()
    finally:
        conn.close()

    apply_quality_grades_migration(db_path)


def apply_quality_grades_migration(db_path: Path) -> None:
    """Add quality_grades_json column to applications.

    Stores LLM grader results (summary + cover letter pass/fail + violations)
    produced during resume tailoring and cover letter generation.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(applications)")}
        if "quality_grades_json" not in existing:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN quality_grades_json TEXT"
            )
        conn.commit()
    finally:
        conn.close()

    apply_target_companies_migration(db_path)


def apply_phase12_migration(db_path: Path) -> None:
    """Phase 12 — MCP-first pipeline: add agent_approved_at to applications.

    agent_approved_at TIMESTAMP — set by prepare_application() MCP tool when
    Claude has generated cover letter + answers.  NULL = not yet agent-approved.
    The auto-submit sweep only proceeds when this is NOT NULL.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(applications)")
        }
        if "agent_approved_at" not in existing_cols:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN agent_approved_at TIMESTAMP"
            )
        conn.commit()
    finally:
        conn.close()

    apply_inbound_email_migration(db_path)


def apply_inbound_email_migration(db_path: Path) -> None:
    """Add inbound email signal columns to jobs — Phase 11a.

    via_inbound_email  INTEGER DEFAULT 0  — 1 when job was created from a
                                            recruiter-initiated email (not a
                                            job board listing).  Triggers a
                                            +0.10 score bump at scoring time.
    inbound_sender     TEXT               — raw From: header of the source email,
                                            stored for dedup and dashboard display.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        if "via_inbound_email" not in existing:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN via_inbound_email INTEGER NOT NULL DEFAULT 0"
            )
        if "inbound_sender" not in existing:
            conn.execute("ALTER TABLE jobs ADD COLUMN inbound_sender TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_outreach_thread_id_migration(db_path)


def apply_outreach_thread_id_migration(db_path: Path) -> None:
    """Add gmail_thread_id to outreach_log for thread-based reply matching.

    Outreach sent to group addresses (e.g. hn@company.com) may receive replies
    from a different domain (e.g. david@company.co).  Sender-domain matching
    fails in that case; thread_id is the reliable link.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(outreach_log)")}
        if "gmail_thread_id" not in existing:
            conn.execute("ALTER TABLE outreach_log ADD COLUMN gmail_thread_id TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_interview_rounds_migration(db_path)


def apply_interview_rounds_migration(db_path: Path) -> None:
    """Add interview_rounds table for per-round interview tracking.

    Stores interview round data (type, scheduled date, interviewer, status,
    outcome, feedback) keyed to an application. Multiple rounds per application
    are supported via round_number.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS interview_rounds (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id   INTEGER NOT NULL REFERENCES applications(id),
                round_number     INTEGER NOT NULL DEFAULT 1,
                interview_type   TEXT,
                scheduled_at     TEXT,
                interviewer_name TEXT,
                interviewer_role TEXT,
                status           TEXT NOT NULL DEFAULT 'scheduled',
                outcome          TEXT,
                feedback         TEXT,
                created_at       TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_interview_rounds_application_id "
            "ON interview_rounds(application_id)"
        )
        conn.commit()
    finally:
        conn.close()

    apply_domain_migration(db_path)


def apply_domain_migration(db_path: Path) -> None:
    """Add jobs.domain column for LLM-classified role domain.

    domain TEXT — LLM-assigned domain label set by score_unscored_jobs().
    NULL for jobs not yet LLM-scored; overview falls back to regex for those.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        if "domain" not in existing:
            conn.execute("ALTER TABLE jobs ADD COLUMN domain TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_blocked_reasoning_migration(db_path)


def apply_blocked_reasoning_migration(db_path: Path) -> None:
    """Add blocked_questions.reasoning column.

    reasoning TEXT — LLM-generated explanation of why a question was blocked,
    shown in the dashboard to guide the user on what profile data to add.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(blocked_questions)")}
        if "reasoning" not in existing:
            conn.execute("ALTER TABLE blocked_questions ADD COLUMN reasoning TEXT")
        conn.commit()
    finally:
        conn.close()

    apply_4h5_migration(db_path)


def apply_4h5_migration(db_path: Path) -> None:
    """Add submit_attempt_count + next_submit_after to applications — Phase 4h.5.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
        if "submit_attempt_count" not in existing:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN submit_attempt_count INTEGER NOT NULL DEFAULT 0"
            )
        if "next_submit_after" not in existing:
            conn.execute(
                "ALTER TABLE applications ADD COLUMN next_submit_after TEXT"
            )
        conn.commit()
    finally:
        conn.close()


def apply_target_companies_migration(db_path: Path) -> None:
    """Add target_companies table and rename orphaned jobs from removed adapters.

    - Creates target_companies table (idempotent).
    - Renames source='anthropic_jobs' → 'greenhouse',
      external_id='anthropic_{id}' → 'greenhouse_anthropic_{id}'.
    - Renames source='mozilla' → 'greenhouse',
      external_id='mozilla_{id}' → 'greenhouse_mozilla_{id}'.
    - Data rename is guarded by a settings flag so it runs at most once.

    Idempotent: safe to call on any existing database.
    """
    db_path = Path(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS target_companies (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                domain      TEXT,
                careers_url TEXT,
                ats_type    TEXT,
                ats_token   TEXT,
                enabled     INTEGER NOT NULL DEFAULT 1,
                created_at  TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_tc_ats_type
                ON target_companies(ats_type)
                WHERE ats_type IS NOT NULL;
        """)

        # Rename jobs from the two now-deleted primary adapters so they are
        # absorbed into the greenhouse secondary adapter's namespace.
        # Guard: run at most once even if migration is called repeatedly.
        already = conn.execute(
            "SELECT 1 FROM settings "
            "WHERE key = 'migration.target_companies.jobs_renamed'"
        ).fetchone()
        if not already:
            conn.execute("""
                UPDATE jobs
                SET source = 'greenhouse',
                    external_id = 'greenhouse_anthropic_'
                        || SUBSTR(external_id, LENGTH('anthropic_') + 1)
                WHERE source = 'anthropic_jobs'
            """)
            conn.execute("""
                UPDATE jobs
                SET source = 'greenhouse',
                    external_id = 'greenhouse_mozilla_'
                        || SUBSTR(external_id, LENGTH('mozilla_') + 1)
                WHERE source = 'mozilla'
            """)
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value, updated_at) "
                "VALUES('migration.target_companies.jobs_renamed', 'true', datetime('now'))"
            )
        conn.commit()
    finally:
        conn.close()

    apply_phase12_migration(db_path)
