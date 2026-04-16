"""Tests for DiscoveryHandler."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig
from envoy.discovery.handler import DiscoveryHandler
from envoy.discovery.schemas import Job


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
        source="remotive",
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
# Role filtering — title is no longer a discovery gate
# ---------------------------------------------------------------------------


def test_title_mismatch_no_longer_filtered(migrated_db):
    """Jobs are stored regardless of title — role-fit is a scoring signal, not a discovery gate."""
    config = make_config(roles=["Data Scientist"])
    handler = DiscoveryHandler(config, migrated_db)
    result = handler.process([make_job(title="Business Analyst")], source="test")
    assert result.filtered == 0
    assert result.new == 1


def test_unrelated_title_still_stored(migrated_db):
    """Even a clearly unrelated title is stored; min_match_score gates application, not discovery."""
    config = make_config(roles=["Engineer"])
    handler = DiscoveryHandler(config, migrated_db)
    result = handler.process([make_job(title="Dental Receptionist")], source="test")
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


def test_process_unknown_url_sets_ats_type_to_domain(migrated_db):
    """Unrecognised URLs are classified as the domain name (not 'unknown')
    so the ATS distribution chart in the dashboard is meaningful."""
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://careers.example.com/jobs/456")
    handler.process([job], source="test")
    row = migrated_db.get_job(1)
    assert row["ats_type"] == "careers.example.com"


# ---------------------------------------------------------------------------
# Board token extraction
# ---------------------------------------------------------------------------


def test_greenhouse_board_token_stored_on_company(migrated_db):
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)
    job = make_job(apply_url="https://boards.greenhouse.io/stripe/jobs/123456")
    handler.process([job], source="test")
    # Look up the company
    from envoy.discovery.company import normalise_company_name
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
    from envoy.discovery.company import normalise_company_name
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


# ---------------------------------------------------------------------------
# Intra-source title deduplication
# ---------------------------------------------------------------------------


def test_same_title_different_url_counted_as_duplicate(migrated_db):
    """Second listing with same source+title but a different apply URL is a duplicate."""
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)

    job1 = make_job(
        external_id="hr-100",
        source="hire_resolve",
        title="Backend Developer",
        apply_url="https://hireresolve.simplify.hr/vacancy/aaa",
    )
    job2 = make_job(
        external_id="hr-101",
        source="hire_resolve",
        title="Backend Developer",
        apply_url="https://hireresolve.simplify.hr/vacancy/bbb",  # different URL
    )

    r1 = handler.process([job1], source="hire_resolve")
    assert r1.new == 1
    assert r1.duplicates == 0

    r2 = handler.process([job2], source="hire_resolve")
    assert r2.new == 0
    assert r2.duplicates == 1


def test_same_title_different_source_not_deduplicated(migrated_db):
    """Same title from two different sources should both be stored."""
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)

    job1 = make_job(
        external_id="hr-200",
        source="hire_resolve",
        title="Senior Python Developer",
        apply_url="https://hireresolve.simplify.hr/vacancy/xxx",
    )
    job2 = make_job(
        external_id="ep-200",
        source="executive_placements",
        title="Senior Python Developer",
        apply_url="https://ep.co.za/apply/yyy",
    )

    r1 = handler.process([job1], source="hire_resolve")
    r2 = handler.process([job2], source="executive_placements")
    assert r1.new == 1
    assert r2.new == 1


def test_title_dedup_is_case_insensitive_in_handler(migrated_db):
    """Title matching ignores case differences."""
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)

    job1 = make_job(
        external_id="hr-300",
        source="hire_resolve",
        title="Senior AI & Automation Specialist",
        apply_url="https://hireresolve.simplify.hr/vacancy/p1",
    )
    job2 = make_job(
        external_id="hr-301",
        source="hire_resolve",
        title="SENIOR AI & AUTOMATION SPECIALIST",
        apply_url="https://hireresolve.simplify.hr/vacancy/p2",
    )

    r1 = handler.process([job1], source="hire_resolve")
    r2 = handler.process([job2], source="hire_resolve")
    assert r1.new == 1
    assert r2.duplicates == 1


def test_different_titles_same_source_both_stored(migrated_db):
    """Distinct titles from the same source are not conflated."""
    config = make_config()
    handler = DiscoveryHandler(config, migrated_db)

    job1 = make_job(
        external_id="hr-400",
        source="hire_resolve",
        title="Backend Developer",
        apply_url="https://hireresolve.simplify.hr/vacancy/q1",
    )
    job2 = make_job(
        external_id="hr-401",
        source="hire_resolve",
        title="Senior Backend Developer",
        apply_url="https://hireresolve.simplify.hr/vacancy/q2",
    )

    r1 = handler.process([job1], source="hire_resolve")
    r2 = handler.process([job2], source="hire_resolve")
    assert r1.new == 1
    assert r2.new == 1
