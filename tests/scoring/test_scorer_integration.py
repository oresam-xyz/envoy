"""Integration tests for Phase 2.2b scoring — uses real SQLite DB."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from job_agent.config import AppConfig, CandidateConfig, ScoringConfig
from job_agent.database.migration import apply_migration
from job_agent.database.tracker import DatabaseTracker
from job_agent.scoring.run import rescore_all


@pytest.fixture
def cfg():
    return AppConfig(
        candidate=CandidateConfig(roles=["engineer"], salary_floor=80_000),
        scoring=ScoringConfig(),
    )


@pytest.fixture
def scored_db(tmp_path: Path, cfg):
    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        # Insert two companies
        co1_id = db.upsert_company({
            "name": "GoodCorp",
            "normalised_name": "goodcorp",
            "domain": "goodcorp.com",
            "glassdoor_rating": 4.5,
            "glassdoor_review_count": 150,
            "layoff_flag": 0,
            "headcount_trend": "growing",
        })
        co2_id = db.upsert_company({
            "name": "ShakyCorp",
            "normalised_name": "shakycorp",
            "domain": "shakycorp.com",
            "layoff_flag": 1,
            "layoff_date": "2025-06-01",
            "headcount_trend": "shrinking",
        })
        co3_id = db.upsert_company({
            "name": "Blacklisted Inc",
            "normalised_name": "blacklisted inc",
            "domain": "bad.com",
            "blacklisted": 1,
            "blacklist_reason": "fraud",
        })

        now = datetime.now(timezone.utc).isoformat()

        # Three jobs
        j1 = db.upsert_job("test", "ext-1", title="Engineer", description="good",
                            apply_url="https://goodcorp.com/a", url="https://goodcorp.com",
                            salary_min=100_000)
        db.update_job_dedup_hash(j1, "hash1", co1_id)

        j2 = db.upsert_job("test", "ext-2", title="Engineer", description="shaky",
                            apply_url="https://shakycorp.com/a", url="https://shakycorp.com",
                            salary_min=85_000)
        db.update_job_dedup_hash(j2, "hash2", co2_id)

        j3 = db.upsert_job("test", "ext-3", title="Engineer", description="bad",
                            apply_url="https://bad.com/a", url="https://bad.com",
                            salary_min=90_000)
        db.update_job_dedup_hash(j3, "hash3", co3_id)

        yield db, (j1, j2, j3)


@pytest.mark.integration
def test_rescore_all_returns_counts(scored_db, cfg):
    db, (j1, j2, j3) = scored_db
    result = rescore_all(cfg, db)
    # j3 is blacklisted → disqualified; j1 + j2 scored
    assert result["rescored"] == 2
    assert result["disqualified"] == 1


@pytest.mark.integration
def test_rescore_all_writes_score_to_db(scored_db, cfg):
    db, (j1, j2, j3) = scored_db
    rescore_all(cfg, db)
    row1 = db.get_job(j1)
    row2 = db.get_job(j2)
    assert row1["score"] is not None
    assert row2["score"] is not None
    # Good company should score higher than shaky
    assert row1["score"] > row2["score"]


@pytest.mark.integration
def test_rescore_all_writes_disqualified(scored_db, cfg):
    db, (j1, j2, j3) = scored_db
    rescore_all(cfg, db)
    row3 = db.get_job(j3)
    assert row3["status"] == "disqualified"
    assert row3["disqualify_reason"] is not None


@pytest.mark.integration
def test_score_breakdown_json_round_trip(scored_db, cfg):
    db, (j1, j2, j3) = scored_db
    rescore_all(cfg, db)
    row = db.get_job(j1)
    assert row["score_breakdown"] is not None
    breakdown = json.loads(row["score_breakdown"])
    assert "final_score" in breakdown
    assert "company_score" in breakdown
    assert "job_score" in breakdown
    assert "signals" in breakdown
    assert isinstance(breakdown["signals"], list)
