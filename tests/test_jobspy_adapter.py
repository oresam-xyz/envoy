"""Unit tests for the JobSpy discovery adapter (mocked scrape_jobs)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from job_agent.config import AppConfig, CandidateConfig, DiscoveryConfig, JobSpyConfig, IPRotationConfig
from job_agent.discovery.adapters.jobspy import JobSpyAdapter, _row_to_job


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_config(
    search_terms: list[str] | None = None,
    location: str = "South Africa",
    results_wanted: int = 5,
    hours_old: int = 72,
    ip_rotation_enabled: bool = False,
) -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            jobspy=JobSpyConfig(
                search_terms=["software engineer"] if search_terms is None else search_terms,
                location=location,
                results_wanted=results_wanted,
                hours_old=hours_old,
            ),
            ip_rotation=IPRotationConfig(enabled=ip_rotation_enabled),
        ),
    )


def make_df(*rows: dict):
    """Build a minimal pandas DataFrame from dicts."""
    import pandas as pd
    return pd.DataFrame(list(rows))


def row_defaults(**overrides) -> dict:
    base = {
        "id": "job-001",
        "site": "indeed",
        "title": "Software Engineer",
        "company": "Acme Corp",
        "location": "Cape Town, South Africa",
        "is_remote": False,
        "min_amount": 50000.0,
        "max_amount": 80000.0,
        "currency": "ZAR",
        "description": "A great opportunity",
        "job_url": "https://example.com/job/1",
        "job_url_direct": "https://example.com/apply/1",
        "company_url": "https://acmecorp.com",
        "date_posted": date(2024, 1, 15),
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Empty DataFrame
# ---------------------------------------------------------------------------


def test_fetch_empty_dataframe_returns_empty_list():
    config = make_config()
    adapter = JobSpyAdapter(config)

    import pandas as pd
    empty_df = pd.DataFrame()

    with patch("jobspy.scrape_jobs", return_value=empty_df):
        result = adapter.fetch()

    assert result == []


# ---------------------------------------------------------------------------
# Normal rows
# ---------------------------------------------------------------------------


def test_fetch_returns_correct_number_of_jobs():
    config = make_config()
    adapter = JobSpyAdapter(config)

    df = make_df(
        row_defaults(id="j1"),
        row_defaults(id="j2"),
        row_defaults(id="j3"),
    )

    with patch("jobspy.scrape_jobs", return_value=df):
        result = adapter.fetch()

    assert len(result) == 3


def test_fetch_sets_correct_source():
    config = make_config()
    adapter = JobSpyAdapter(config)

    df = make_df(row_defaults(site="indeed"))

    with patch("jobspy.scrape_jobs", return_value=df):
        result = adapter.fetch()

    assert result[0].source == "jobspy_indeed"


def test_fetch_maps_fields_correctly():
    config = make_config()
    adapter = JobSpyAdapter(config)

    df = make_df(row_defaults())

    with patch("jobspy.scrape_jobs", return_value=df):
        result = adapter.fetch()

    job = result[0]
    assert job.external_id == "job-001"
    assert job.title == "Software Engineer"
    assert job.company_name == "Acme Corp"
    assert job.location == "Cape Town, South Africa"
    assert job.salary_min == 50000
    assert job.salary_max == 80000
    assert job.currency == "ZAR"
    assert job.apply_url == "https://example.com/apply/1"
    assert job.url == "https://example.com/job/1"
    assert job.company_domain == "acmecorp.com"
    assert job.tags == []
    assert job.raw != {}


# ---------------------------------------------------------------------------
# Null id — hash fallback
# ---------------------------------------------------------------------------


def test_fetch_null_id_generates_external_id():
    config = make_config()
    adapter = JobSpyAdapter(config)

    df = make_df(row_defaults(id=None))

    with patch("jobspy.scrape_jobs", return_value=df):
        result = adapter.fetch()

    assert result[0].external_id != ""
    assert len(result[0].external_id) == 16  # 16-char hex prefix of sha256


def test_fetch_null_id_deterministic():
    config = make_config()
    adapter = JobSpyAdapter(config)

    df1 = make_df(row_defaults(id=None))
    df2 = make_df(row_defaults(id=None))

    with patch("jobspy.scrape_jobs", return_value=df1):
        r1 = adapter.fetch()
    with patch("jobspy.scrape_jobs", return_value=df2):
        r2 = adapter.fetch()

    assert r1[0].external_id == r2[0].external_id


# ---------------------------------------------------------------------------
# Missing optional fields
# ---------------------------------------------------------------------------


def test_fetch_missing_optional_fields_no_exception():
    config = make_config()
    adapter = JobSpyAdapter(config)

    df = make_df({
        "id": "j1",
        "site": "linkedin",
        "title": "Engineer",
        "company": "TechCo",
        "job_url": "https://example.com/job",
    })

    with patch("jobspy.scrape_jobs", return_value=df):
        result = adapter.fetch()

    assert len(result) == 1
    job = result[0]
    assert job.salary_min is None
    assert job.salary_max is None
    assert job.location is None
    assert job.company_domain is None
    assert job.posted_at is None


# ---------------------------------------------------------------------------
# Multiple search terms — deduplication
# ---------------------------------------------------------------------------


def test_fetch_multiple_terms_deduplicates():
    config = make_config(search_terms=["python developer", "software engineer"])
    adapter = JobSpyAdapter(config)

    # Both terms return the same job
    same_row = row_defaults(id="dup-1")
    df = make_df(same_row)

    with patch("jobspy.scrape_jobs", return_value=df):
        result = adapter.fetch()

    assert len(result) == 1  # deduplicated


def test_fetch_multiple_terms_combined():
    config = make_config(search_terms=["python", "javascript"])
    adapter = JobSpyAdapter(config)

    df_a = make_df(row_defaults(id="a1"), row_defaults(id="a2"))
    df_b = make_df(row_defaults(id="b1"))

    with patch("jobspy.scrape_jobs", side_effect=[df_a, df_b]):
        result = adapter.fetch()

    assert len(result) == 3


# ---------------------------------------------------------------------------
# Error handling per term
# ---------------------------------------------------------------------------


def test_fetch_scrape_raises_for_one_term_continues():
    config = make_config(search_terms=["fail", "ok"])
    adapter = JobSpyAdapter(config)

    df_ok = make_df(row_defaults(id="ok-1"))

    with patch("jobspy.scrape_jobs", side_effect=[RuntimeError("network"), df_ok]):
        result = adapter.fetch()

    assert len(result) == 1
    assert result[0].external_id == "ok-1"


# ---------------------------------------------------------------------------
# No search terms
# ---------------------------------------------------------------------------


def test_fetch_no_search_terms_returns_empty():
    config = make_config(search_terms=[])
    adapter = JobSpyAdapter(config)

    with patch("jobspy.scrape_jobs") as mock_scrape:
        result = adapter.fetch()

    mock_scrape.assert_not_called()
    assert result == []


# ---------------------------------------------------------------------------
# IPRotator called between terms
# ---------------------------------------------------------------------------


def test_ip_rotator_called_between_terms():
    config = make_config(
        search_terms=["term1", "term2", "term3"],
        ip_rotation_enabled=True,
    )
    adapter = JobSpyAdapter(config)

    import pandas as pd
    empty_df = pd.DataFrame()

    with (
        patch("jobspy.scrape_jobs", return_value=empty_df),
        patch("job_agent.utils.ip_rotator.IPRotator.rotate") as mock_rotate,
        patch("job_agent.utils.ip_rotator.subprocess.run"),
        patch("job_agent.utils.ip_rotator.time.sleep"),
    ):
        adapter.fetch()

    # rotate() called once between term1→term2 and once between term2→term3
    assert mock_rotate.call_count == 2


def test_default_delay_used_when_no_rotation(migrated_db):
    config = make_config(search_terms=["a", "b"])
    adapter = JobSpyAdapter(config)

    import pandas as pd
    empty_df = pd.DataFrame()

    with (
        patch("jobspy.scrape_jobs", return_value=empty_df),
        patch("job_agent.discovery.adapters.jobspy.time") as mock_time,
    ):
        adapter.fetch()

    mock_time.sleep.assert_called_once_with(2)
