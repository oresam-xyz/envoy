"""Shared pytest fixtures for Phase 2.1 tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from envoy.database.migration import apply_migration, apply_target_companies_migration
from envoy.database.tracker import DatabaseTracker


@pytest.fixture
def migrated_db(tmp_path: Path):
    """DatabaseTracker backed by a migrated temporary database.

    Creates Phase 1 tables via DatabaseTracker first, then applies the Phase 2.1
    migration on top. This mirrors the real startup sequence.
    """
    db_path = tmp_path / "test.db"
    # Phase 1 tables (jobs, applications, status_history)
    DatabaseTracker(db_path).close()
    # Phase 2.1 extensions (companies, dedup columns, indexes)
    apply_migration(db_path)
    # Later migrations needed by secondary adapters (greenhouse, lever, smartrecruiters)
    apply_target_companies_migration(db_path)
    with DatabaseTracker(db_path) as db:
        yield db
