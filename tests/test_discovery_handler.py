"""Tests for DiscoveryHandler."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from job_agent.config import AppConfig, CandidateConfig, DiscoveryConfig
from job_agent.discovery.handler import DiscoveryHandler
from job_agent.discovery.schemas import Job


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_config(
    roles: list[str] | None = None,
    locations: list[str] | None = None,
    remote_ok: bool = True,
) -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(
            roles=roles or ["Engineer"],
            locations=locations or [],
            remote_ok=remote_ok,
        )
    )


def make_job(**kwargs) -> Job:
    defaults = dict(
        external_id="ext-1",
        source="jobspy_indeed",
        title="Software Engineer",
        company_name="Acme Corp",
        description="A great job",
        apply_url="https://example.com/apply",
        url="https://example.com/job",
    )
    defaults.update(kwargs)
    return Job(**defaults)


# ---------------------------------------------------------------------------
# Empty input
# ---------------------------------------------------------------------------


def test_process_empty_list_returns_zeros(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    result = handler.process([], source="test")
    assert result.total == 0
    assert result.new == 0
    assert result.duplicates == 0
    assert result.filtered == 0
    assert result.companies_created == 0
    assert result.companies_updated == 0
    assert result.source == "test"


# ---------------------------------------------------------------------------
# Role filtering
# ---------------------------------------------------------------------------


def test_process_filters_job_not_matching_candidate_roles(migrated_db):
    config = make_config(roles=["Data Scientist"])
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(title="Software Engineer")
    result = handler.process([job], source="test")
    assert result.filtered == 1
    assert result.new == 0


def test_process_accepts_job_matching_candidate_role(migrated_db):
    config = make_config(roles=["Software Engineer"])
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(title="Senior Software Engineer")
    result = handler.process([job], source="test")
    assert result.filtered == 0
    assert result.new == 1


def test_role_match_is_case_insensitive(migrated_db):
    config = make_config(roles=["software engineer"])
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(title="SENIOR SOFTWARE ENGINEER")
    result = handler.process([job], source="test")
    assert result.filtered == 0
    assert result.new == 1


# ---------------------------------------------------------------------------
# Location / remote filtering
# ---------------------------------------------------------------------------


def test_process_filters_remote_job_when_remote_ok_false(migrated_db):
    config = make_config(remote_ok=False)
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(remote=True)
    result = handler.process([job], source="test")
    assert result.filtered == 1
    assert result.new == 0


def test_process_filters_location_mismatch_when_remote_ok_false(migrated_db):
    config = make_config(locations=["Cape Town"], remote_ok=False)
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(remote=False, location="New York, NY")
    result = handler.process([job], source="test")
    assert result.filtered == 1
    assert result.new == 0


def test_process_accepts_location_match_when_remote_ok_false(migrated_db):
    config = make_config(locations=["Cape Town"], remote_ok=False)
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(remote=False, location="Cape Town, South Africa")
    result = handler.process([job], source="test")
    assert result.filtered == 0
    assert result.new == 1


def test_process_accepts_remote_job_when_remote_ok_true(migrated_db):
    config = make_config(locations=["Cape Town"], remote_ok=True)
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(remote=True, location=None)
    result = handler.process([job], source="test")
    assert result.filtered == 0
    assert result.new == 1


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


def test_process_deduplicates(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job()
    # First call inserts
    r1 = handler.process([job], source="test")
    assert r1.new == 1
    assert r1.duplicates == 0
    # Second call deduplicates
    r2 = handler.process([job], source="test")
    assert r2.new == 0
    assert r2.duplicates == 1


# ---------------------------------------------------------------------------
# ATS classification
# ---------------------------------------------------------------------------


def test_process_greenhouse_url_sets_ats_type(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://boards.greenhouse.io/stripe/jobs/123")
    handler.process([job], source="test")
    row = migrated_db.get_job(1)
    assert row["ats_type"] == "greenhouse"


def test_process_lever_url_sets_ats_type(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://jobs.lever.co/airbnb/abc-123")
    handler.process([job], source="test")
    row = migrated_db.get_job(1)
    assert row["ats_type"] == "lever"


def test_process_unknown_url_sets_ats_type_unknown(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://careers.example.com/jobs/456")
    handler.process([job], source="test")
    row = migrated_db.get_job(1)
    assert row["ats_type"] == "unknown"


# ---------------------------------------------------------------------------
# Board token extraction
# ---------------------------------------------------------------------------


def test_greenhouse_board_token_stored_on_company(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://boards.greenhouse.io/stripe/jobs/123456")
    handler.process([job], source="test")
    # Look up the company
    from job_agent.discovery.company import normalise_company_name
    import json
    row = migrated_db.get_company_by_normalised_name(normalise_company_name("Acme Corp"))
    assert row is not None
    raw = json.loads(row["raw_json"]) if row["raw_json"] else {}
    assert raw.get("greenhouse_slug") == "stripe"


def test_lever_board_token_stored_on_company(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://jobs.lever.co/airbnb/abc-123")
    handler.process([job], source="test")
    from job_agent.discovery.company import normalise_company_name
    import json
    row = migrated_db.get_company_by_normalised_name(normalise_company_name("Acme Corp"))
    assert row is not None
    raw = json.loads(row["raw_json"]) if row["raw_json"] else {}
    assert raw.get("lever_slug") == "airbnb"


# ---------------------------------------------------------------------------
# Company creation vs update
# ---------------------------------------------------------------------------


def test_new_job_increments_companies_created(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job()
    result = handler.process([job], source="test")
    assert result.companies_created == 1
    assert result.companies_updated == 0
