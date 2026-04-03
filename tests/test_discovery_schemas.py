"""Tests for Job and Company Pydantic schemas."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from job_agent.discovery.schemas import Company, HeadcountTrend, Job

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

VALID_JOB_KWARGS = {
    "external_id": "abc123",
    "source": "remoteok",
    "title": "Senior Engineer",
    "company_name": "Acme Corp",
    "description": "A great job.",
    "apply_url": "https://example.com/apply",
    "url": "https://example.com/job/abc123",
}


# ---------------------------------------------------------------------------
# Job schema
# ---------------------------------------------------------------------------


def test_job_valid_construction():
    job = Job(**VALID_JOB_KWARGS)
    assert job.external_id == "abc123"
    assert job.source == "remoteok"
    assert job.title == "Senior Engineer"
    assert job.company_name == "Acme Corp"
    assert job.description == "A great job."
    assert job.apply_url == "https://example.com/apply"
    assert job.url == "https://example.com/job/abc123"


@pytest.mark.parametrize(
    "missing_field",
    ["external_id", "source", "title", "company_name", "description", "apply_url", "url"],
)
def test_job_missing_required_field_raises(missing_field: str):
    kwargs = {k: v for k, v in VALID_JOB_KWARGS.items() if k != missing_field}
    with pytest.raises(ValidationError):
        Job(**kwargs)


def test_job_tags_default_empty_list():
    job = Job(**VALID_JOB_KWARGS)
    assert job.tags == []


def test_job_tags_accepts_list():
    job = Job(**VALID_JOB_KWARGS, tags=["python", "django"])
    assert job.tags == ["python", "django"]


def test_job_posted_at_none_valid():
    job = Job(**VALID_JOB_KWARGS, posted_at=None)
    assert job.posted_at is None


def test_job_posted_at_datetime_valid():
    now = datetime.now(timezone.utc)
    job = Job(**VALID_JOB_KWARGS, posted_at=now)
    assert job.posted_at == now


def test_job_discovered_at_auto_set():
    before = datetime.now(timezone.utc)
    job = Job(**VALID_JOB_KWARGS)
    after = datetime.now(timezone.utc)
    assert job.discovered_at is not None
    assert job.discovered_at.tzinfo is not None
    assert before <= job.discovered_at <= after


def test_job_remote_defaults_false():
    job = Job(**VALID_JOB_KWARGS)
    assert job.remote is False


def test_job_raw_defaults_empty_dict():
    job = Job(**VALID_JOB_KWARGS)
    assert job.raw == {}


# ---------------------------------------------------------------------------
# Company schema
# ---------------------------------------------------------------------------


def test_company_valid_construction():
    company = Company(name="Stripe")
    assert company.name == "Stripe"
    assert company.id is None


def test_company_bool_defaults_false():
    company = Company(name="Stripe")
    assert company.layoff_flag is False
    assert company.blacklisted is False
    assert company.previously_applied is False


def test_company_list_defaults_empty():
    company = Company(name="Stripe")
    assert company.aliases == []
    assert company.investors == []
    assert company.data_sources == []


def test_company_last_refreshed_defaults_none():
    company = Company(name="Stripe")
    assert company.last_refreshed is None


def test_company_headcount_trend_defaults_unknown():
    company = Company(name="Stripe")
    assert company.headcount_trend == HeadcountTrend.UNKNOWN


def test_company_match_score_defaults_none():
    company = Company(name="Stripe")
    assert company.company_match_score is None


def test_company_optional_fields_accept_none():
    company = Company(
        name="Test",
        domain=None,
        glassdoor_rating=None,
        funding_stage=None,
        recruiter_email=None,
    )
    assert company.domain is None
    assert company.glassdoor_rating is None
