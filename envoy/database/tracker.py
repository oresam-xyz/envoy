"""
SQLite-backed application tracker.

Tables:
    jobs             — discovered job listings
    applications     — application records per job
    status_history   — audit trail of status transitions

Default database location: ~/.envoy/tracker.db
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from envoy.database._jobs import _JobsMixin
from envoy.database._companies import _CompaniesMixin
from envoy.database._applications import (
    _ApplicationsMixin,
    ApplicationStatus,
    VALID_STATUSES,
    ApplicationState,
    VALID_APPLICATION_STATES,
    _STATE_TRANSITIONS,
)
from envoy.database._candidate import _CandidateMixin
from envoy.database._settings import _SettingsMixin
from envoy.database._llm import _LLMMixin
from envoy.database._platform import _PlatformMixin
from envoy.database._comms import _CommsMixin
from envoy.database._cache import _CacheMixin
from envoy.database._target_companies import _TargetCompaniesMixin

_DEFAULT_DB = Path(os.environ.get("ENVOY_DB_PATH", str(Path.home() / ".envoy" / "tracker.db")))

_DDL = """
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    title         TEXT,
    company       TEXT,
    location      TEXT,
    url           TEXT,
    apply_url     TEXT,
    ats_type      TEXT,
    salary_min    INTEGER,
    salary_max    INTEGER,
    description   TEXT,
    raw_json      TEXT,
    discovered_at TEXT NOT NULL,
    score         REAL,
    score_breakdown   TEXT,       -- JSON ScoringResult breakdown
    status            TEXT NOT NULL DEFAULT 'active',
    disqualify_reason TEXT,
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS applications (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id         INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'discovered',
    applied_at     TEXT,
    last_updated   TEXT NOT NULL,
    resume_version TEXT,
    cover_letter   TEXT,
    adapter_used   TEXT,
    notes          TEXT
);

CREATE TABLE IF NOT EXISTS status_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    status         TEXT NOT NULL,
    changed_at     TEXT NOT NULL,
    notes          TEXT
);

CREATE TABLE IF NOT EXISTS location_compat_cache (
    job_location    TEXT NOT NULL,
    candidate_hash  TEXT NOT NULL,
    compatible      INTEGER NOT NULL,   -- 1 = within commuting distance, 0 = too far
    cached_at       TEXT NOT NULL,
    PRIMARY KEY (job_location, candidate_hash)
);

CREATE TABLE IF NOT EXISTS llm_score_cache (
    job_id          INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    candidate_hash  TEXT NOT NULL,
    adjustment      REAL NOT NULL,      -- one of {-0.10, -0.05, 0.00, +0.05, +0.10}
    reasoning       TEXT,               -- one-sentence LLM explanation
    cached_at       TEXT NOT NULL,
    PRIMARY KEY (job_id, candidate_hash)
);
"""


class DatabaseTracker(
    _JobsMixin,
    _CompaniesMixin,
    _ApplicationsMixin,
    _CandidateMixin,
    _SettingsMixin,
    _LLMMixin,
    _PlatformMixin,
    _CommsMixin,
    _CacheMixin,
    _TargetCompaniesMixin,
):
    """Manages job and application records in a local SQLite database."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.path = Path(db_path) if db_path else _DEFAULT_DB
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._create_tables()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "DatabaseTracker":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _create_tables(self) -> None:
        self._conn.executescript(_DDL)
        self._conn.commit()
