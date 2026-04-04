"""
Safe, idempotent schema migration for Phase 2.1 and Phase 2.2b.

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
    from job_agent.database.migration import apply_migration
    apply_migration(Path("~/.job-agent/tracker.db").expanduser())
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

        conn.commit()
    finally:
        conn.close()
