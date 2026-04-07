"""Unit tests for the PNet discovery adapter."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig, PNetConfig
from envoy.discovery.adapters.pnet import (
    PNetAdapter,
    _build_location,
    _extract_id,
    _hours_to_age_filter,
    _parse_date,
    _parse_detail,
    _to_keyword_slug,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_config(
    search_terms: list[str] | None = None,
    results_wanted: int = 10,
    hours_old: int = 72,
    candidate_roles: list[str] | None = None,
) -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(
            roles=candidate_roles if candidate_roles is not None else ["Software Engineer"],
        ),
        discovery=DiscoveryConfig(
            pnet=PNetConfig(
                search_terms=search_terms if search_terms is not None else ["Software Engineer"],
                results_wanted=results_wanted,
                hours_old=hours_old,
            )
        ),
    )


def make_search_html(job_urls: list[str], page: int = 1, total_pages: int = 1) -> str:
    """Build minimal search results HTML with the expected selectors."""
    links = "\n".join(
        f'<a data-at="job-item-title" href="{url}">Job Title</a>'
        for url in job_urls
    )
    return f"""
    <html><body>
    {links}
    <span>Page {page} of {total_pages}</span>
    </body></html>
    """


def make_detail_html(
    title: str = "Senior Engineer",
    company: str = "Acme Corp",
    city: str = "Cape Town",
    country: str = "ZA",
    date_posted: str | None = None,
    employment_type: str = "FULL_TIME",
    description: str = "<p>We are hiring.</p>",
) -> str:
    """Build minimal job detail HTML with an LD+JSON JobPosting block."""
    import json
    from datetime import datetime, timezone
    if date_posted is None:
        date_posted = datetime.now(timezone.utc).isoformat()
    ld = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": title,
        "hiringOrganization": {"name": company},
        "jobLocation": {
            "address": {
                "addressLocality": city,
                "addressCountry": country,
            }
        },
        "datePosted": date_posted,
        "employmentType": employment_type,
        "description": description,
    }
    return f"""
    <html><head>
    <script type="application/ld+json">{json.dumps(ld)}</script>
    </head><body>Job details here</body></html>
    """


_SAMPLE_URL = "https://www.pnet.co.za/jobs--senior-engineer--12345678-inline.html"


# ---------------------------------------------------------------------------
# _parse_detail helper
# ---------------------------------------------------------------------------


def test_parse_detail_returns_job():
    html = make_detail_html()
    job = _parse_detail(html, _SAMPLE_URL, "12345678")
    assert job is not None
    assert job.external_id == "pnet_12345678"
    assert job.source == "pnet"
    assert job.title == "Senior Engineer"
    assert job.company_name == "Acme Corp"
    assert job.location == "Cape Town, ZA"
    assert job.remote is False
    assert job.description == "We are hiring."
    assert job.apply_url == _SAMPLE_URL


def test_parse_detail_remote_flag():
    html = make_detail_html(employment_type="FULL_TIME REMOTE")
    job = _parse_detail(html, _SAMPLE_URL, "12345678")
    assert job is not None
    assert job.remote is True


def test_parse_detail_parses_posted_at():
    html = make_detail_html(date_posted="2026-04-06T10:00:00+00:00")
    job = _parse_detail(html, _SAMPLE_URL, "12345678")
    assert job is not None
    assert job.posted_at == datetime(2026, 4, 6, 10, 0, 0, tzinfo=timezone.utc)


def test_parse_detail_returns_none_on_missing_ld_json():
    html = "<html><body>No LD+JSON here</body></html>"
    job = _parse_detail(html, _SAMPLE_URL, "12345678")
    assert job is None


def test_parse_detail_returns_none_on_bad_html():
    job = _parse_detail("", _SAMPLE_URL, "12345678")
    assert job is None


# ---------------------------------------------------------------------------
# fetch() basics
# ---------------------------------------------------------------------------


def test_fetch_returns_jobs():
    config = make_config()
    adapter = PNetAdapter(config)

    search_html = make_search_html([_SAMPLE_URL])
    detail_html = make_detail_html()

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.text = search_html if call_count == 1 else detail_html
        return resp

    with patch("httpx.get", side_effect=side_effect):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert len(jobs) == 1
    assert jobs[0].external_id == "pnet_12345678"
    assert jobs[0].source == "pnet"
    assert jobs[0].title == "Senior Engineer"


def test_fetch_returns_empty_when_no_search_terms():
    config = make_config(search_terms=[], candidate_roles=[])
    adapter = PNetAdapter(config)

    with patch("httpx.get") as mock_get:
        jobs = adapter.fetch()

    mock_get.assert_not_called()
    assert jobs == []


def test_fetch_falls_back_to_candidate_roles():
    config = make_config(search_terms=[], candidate_roles=["Data Scientist"])
    adapter = PNetAdapter(config)

    search_html = make_search_html([_SAMPLE_URL])
    detail_html = make_detail_html()

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.text = search_html if call_count == 1 else detail_html
        return resp

    with patch("httpx.get", side_effect=side_effect) as mock_get:
        with patch("time.sleep"):
            jobs = adapter.fetch()

    first_call_url = mock_get.call_args_list[0].args[0]
    assert "data-scientist" in first_call_url
    assert len(jobs) == 1


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


def test_deduplicates_same_job_across_search_terms():
    config = make_config(search_terms=["Engineer", "Developer"])
    adapter = PNetAdapter(config)

    # Both search terms return the same job URL
    search_html = make_search_html([_SAMPLE_URL])
    detail_html = make_detail_html()

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        # Alternate: search, detail, search, (detail skipped by dedup)
        if "inline.html" in url:
            resp.text = detail_html
        else:
            resp.text = search_html
        return resp

    with patch("httpx.get", side_effect=side_effect):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert len(jobs) == 1


# ---------------------------------------------------------------------------
# Cutoff filtering
# ---------------------------------------------------------------------------


def test_fetch_filters_old_jobs():
    config = make_config(hours_old=24)
    adapter = PNetAdapter(config)

    search_html = make_search_html([_SAMPLE_URL])
    # Job posted far in the past — should be filtered out
    detail_html = make_detail_html(date_posted="2020-01-01T00:00:00+00:00")

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.text = search_html if call_count == 1 else detail_html
        return resp

    with patch("httpx.get", side_effect=side_effect):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert jobs == []


# ---------------------------------------------------------------------------
# HTTP retry behaviour
# ---------------------------------------------------------------------------


def test_retries_on_transient_error_and_recovers():
    import httpx as _httpx

    config = make_config()
    adapter = PNetAdapter(config)

    search_html = make_search_html([_SAMPLE_URL])
    detail_html = make_detail_html()

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise _httpx.ConnectError("timeout")
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.text = search_html if call_count == 2 else detail_html
        return resp

    with patch("httpx.get", side_effect=side_effect):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert len(jobs) == 1
    assert call_count == 3  # 1 failed + 1 search retry + 1 detail


def test_returns_empty_when_all_retries_fail():
    import httpx as _httpx

    config = make_config()
    adapter = PNetAdapter(config)

    with patch("httpx.get", side_effect=_httpx.ConnectError("timeout")):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert jobs == []


def test_stops_retrying_on_429():
    import httpx as _httpx

    config = make_config()
    adapter = PNetAdapter(config)

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        raise _httpx.HTTPStatusError("rate limited", request=MagicMock(), response=mock_resp)

    with patch("httpx.get", side_effect=side_effect):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert jobs == []
    assert call_count == 1  # no retries on 429


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


def test_pagination_stops_at_results_wanted():
    config = make_config(results_wanted=1)
    adapter = PNetAdapter(config)

    url1 = "https://www.pnet.co.za/jobs--engineer--11111111-inline.html"
    url2 = "https://www.pnet.co.za/jobs--engineer--22222222-inline.html"

    # First page returns 2 results but results_wanted=1 — should stop after 1 detail
    search_html = make_search_html([url1, url2], page=1, total_pages=2)
    detail_html_1 = make_detail_html(title="Job One")

    call_count = 0

    def side_effect(url, **kwargs):
        nonlocal call_count
        call_count += 1
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.text = search_html if "inline" not in url else detail_html_1
        return resp

    with patch("httpx.get", side_effect=side_effect):
        with patch("time.sleep"):
            jobs = adapter.fetch()

    assert len(jobs) == 1


# ---------------------------------------------------------------------------
# Pure helper functions
# ---------------------------------------------------------------------------


def test_to_keyword_slug():
    assert _to_keyword_slug("Software Engineer") == "software-engineer"
    assert _to_keyword_slug("Python Developer") == "python-developer"
    assert _to_keyword_slug("  Data Scientist  ") == "data-scientist"
    assert _to_keyword_slug("C++ Engineer") == "c-engineer"


def test_hours_to_age_filter():
    assert _hours_to_age_filter(12) == "age_1"
    assert _hours_to_age_filter(24) == "age_1"
    assert _hours_to_age_filter(48) == "age_7"
    assert _hours_to_age_filter(168) == "age_7"
    assert _hours_to_age_filter(169) is None
    assert _hours_to_age_filter(720) is None


def test_extract_id():
    assert _extract_id("https://www.pnet.co.za/jobs--senior-engineer--12345678-inline.html") == "12345678"
    assert _extract_id("https://www.pnet.co.za/jobs--title--99-inline.html") == "99"
    assert _extract_id("https://example.com/no-id") is None


def test_parse_date_valid():
    dt = _parse_date("2025-06-15T09:30:00+00:00")
    assert dt == datetime(2025, 6, 15, 9, 30, 0, tzinfo=timezone.utc)


def test_parse_date_z_suffix():
    dt = _parse_date("2025-06-15T09:30:00Z")
    assert dt == datetime(2025, 6, 15, 9, 30, 0, tzinfo=timezone.utc)


def test_parse_date_none():
    assert _parse_date(None) is None
    assert _parse_date("") is None
    assert _parse_date("not-a-date") is None


def test_build_location_full():
    assert _build_location({"addressLocality": "Cape Town", "addressCountry": "ZA"}) == "Cape Town, ZA"


def test_build_location_city_only():
    assert _build_location({"addressLocality": "Johannesburg"}) == "Johannesburg"


def test_build_location_empty():
    assert _build_location({}) is None
    assert _build_location({"addressLocality": "", "addressCountry": ""}) is None
