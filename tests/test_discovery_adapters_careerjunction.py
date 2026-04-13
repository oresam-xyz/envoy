"""Unit tests for the Career Junction discovery adapter."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from envoy.config import (
    AppConfig,
    CandidateConfig,
    CareerJunctionConfig,
    DiscoveryConfig,
)
from envoy.discovery.adapters.careerjunction import CareerJunctionAdapter


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_config(
    search_terms: list[str] | None = None,
    results_wanted: int = 100,
    candidate_roles: list[str] | None = None,
) -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(
            roles=candidate_roles if candidate_roles is not None else ["Engineer"],
        ),
        discovery=DiscoveryConfig(
            careerjunction=CareerJunctionConfig(
                search_terms=search_terms if search_terms is not None else ["Engineer"],
                results_wanted=results_wanted,
            )
        ),
    )


def make_search_html(jobs: list[dict]) -> str:
    """Build a minimal search results HTML page with job cards."""
    cards = ""
    for j in jobs:
        job_id = j.get("id", "1234567")
        title = j.get("title", "Software Engineer")
        slug = title.lower().replace(" ", "-")
        overview_items = "".join(
            f"<li>{item}</li>" for item in j.get("overview", ["Cape Town", "Posted 01 Apr 2026"])
        )
        cards += f"""
        <div class="module job-result">
          <div class="module-content">
            <div class="job-result-logo-title">
              <div class="job-result-title">
                <h2><a href="/{slug}-job-{job_id}.aspx">{title}</a></h2>
              </div>
            </div>
            <ul class="job-result-overview">{overview_items}</ul>
          </div>
        </div>
        """
    return f"<html><body>{cards}</body></html>"


def make_detail_html(
    job_id: str = "1234567",
    title: str = "Software Engineer",
    company: str = "Acme Corp",
    company_id: str = "12345",
    description: str = "We are hiring a software engineer.",
    date_posted: str = "2026/04/01 8:00:00 AM",
) -> str:
    ld_json = f"""
    {{
      "@context": "http://schema.org",
      "@type": "JobPosting",
      "title": "{title}",
      "url": "https://www.careerjunction.co.za/{title.lower().replace(' ', '-')}-job-{job_id}.aspx",
      "datePosted": "{date_posted}",
      "description": "&lt;p&gt;{description}&lt;/p&gt;"
    }}
    """
    company_slug = company.lower().replace(" ", "-")
    return f"""
    <html><body>
      <script type="application/ld+json">{ld_json}</script>
      <a href="/companies/{company_id}/{company_slug}"><img alt=""></a>
      <a href="/companies/{company_id}/{company_slug}">View agency profile</a>
      <a href="/companies/{company_id}/{company_slug}#jobs">See all {company} jobs</a>
      <a href="/application/apply-link/{job_id}" class="apply-now">Apply Now</a>
    </body></html>
    """


# ---------------------------------------------------------------------------
# fetch() basics
# ---------------------------------------------------------------------------


def _make_router(search_htmls: dict[int, str], detail_htmls: dict[str, str], empty_html: str):
    """Return a fake httpx.get that routes by URL.

    search_htmls: {page_number: html}  (keyed by ?Page= param value, 1-based)
    detail_htmls: {job_id: html}
    """
    search_page_counts: dict[str, int] = {}

    def fake_get(url, params=None, **kwargs):
        params = params or {}
        if "jobs/results" in url:
            page = int(params.get("Page", 1))
            html = search_htmls.get(page, empty_html)
        else:
            # Detail page — extract job ID from URL
            import re
            m = re.search(r"-job-(\d+)\.aspx", url)
            job_id = m.group(1) if m else ""
            html = detail_htmls.get(job_id, empty_html)
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.text = html
        return resp

    return fake_get


def test_fetch_returns_jobs():
    config = make_config()
    adapter = CareerJunctionAdapter(config)

    search_html = make_search_html([
        {"id": "2635323", "title": "Software Engineer",
         "overview": ["R 50 000", "Permanent Senior position", "Cape Town", "Posted 01 Apr 2026"]},
    ])
    detail_html = make_detail_html(
        job_id="2635323",
        title="Software Engineer",
        company="Acme Corp",
        company_id="9999",
        description="We are hiring.",
    )
    empty_html = make_search_html([])

    router = _make_router({1: search_html}, {"2635323": detail_html}, empty_html)
    with patch("httpx.get", side_effect=router), patch("time.sleep"):
        jobs = adapter.fetch()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.external_id == "careerjunction_2635323"
    assert job.source == "careerjunction"
    assert job.title == "Software Engineer"
    assert job.company_name == "Acme Corp"
    assert job.apply_url == "https://www.careerjunction.co.za/application/apply-link/2635323"
    assert job.url == "https://www.careerjunction.co.za/software-engineer-job-2635323.aspx"
    assert "We are hiring" in job.description


def test_fetch_parses_location_from_overview():
    config = make_config()
    adapter = CareerJunctionAdapter(config)

    search_html = make_search_html([{
        "id": "111",
        "title": "Developer",
        "overview": ["R Undisclosed", "Contract", "Johannesburg", "Posted 01 Apr 2026"],
    }])
    detail_html = make_detail_html(job_id="111", title="Developer")
    empty_html = make_search_html([])

    router = _make_router({1: search_html}, {"111": detail_html}, empty_html)
    with patch("httpx.get", side_effect=router), patch("time.sleep"):
        jobs = adapter.fetch()

    assert len(jobs) == 1
    assert jobs[0].location == "Johannesburg"


def test_fetch_parses_posted_at():
    config = make_config()
    adapter = CareerJunctionAdapter(config)

    search_html = make_search_html([{"id": "222", "title": "QA Engineer"}])
    detail_html = make_detail_html(
        job_id="222", title="QA Engineer", date_posted="2026/04/01 8:00:00 AM"
    )
    empty_html = make_search_html([])

    router = _make_router({1: search_html}, {"222": detail_html}, empty_html)
    with patch("httpx.get", side_effect=router), patch("time.sleep"):
        jobs = adapter.fetch()

    assert len(jobs) == 1
    assert jobs[0].posted_at == datetime(2026, 4, 1, 8, 0, 0, tzinfo=timezone.utc)


def test_fetch_stops_on_empty_search_page():
    config = make_config(results_wanted=100)
    adapter = CareerJunctionAdapter(config)

    empty_html = make_search_html([])
    resp = MagicMock(status_code=200, text=empty_html, raise_for_status=lambda: None)

    with patch("httpx.get", return_value=resp), patch("time.sleep"):
        jobs = adapter.fetch()

    assert jobs == []


def test_fetch_deduplicates_across_search_terms():
    config = make_config(search_terms=["Engineer", "Developer"])
    adapter = CareerJunctionAdapter(config)

    # Same job ID returned for both search terms
    search_html = make_search_html([{"id": "9999", "title": "Full Stack Engineer"}])
    detail_html = make_detail_html(job_id="9999", title="Full Stack Engineer")
    empty_html = make_search_html([])

    router = _make_router({1: search_html}, {"9999": detail_html}, empty_html)
    with patch("httpx.get", side_effect=router), patch("time.sleep"):
        jobs = adapter.fetch()

    assert len(jobs) == 1
    assert jobs[0].external_id == "careerjunction_9999"


def test_fetch_skips_when_no_search_terms():
    config = make_config(search_terms=[], candidate_roles=[])
    adapter = CareerJunctionAdapter(config)

    with patch("httpx.get") as mock_get:
        jobs = adapter.fetch()

    mock_get.assert_not_called()
    assert jobs == []


def test_requires_credentials_is_false():
    config = make_config()
    adapter = CareerJunctionAdapter(config)
    assert adapter.requires_credentials() is False


def test_fetch_skips_detail_on_http_error():
    """If detail page returns non-200, job is skipped gracefully."""
    config = make_config()
    adapter = CareerJunctionAdapter(config)

    search_html = make_search_html([{"id": "555", "title": "DevOps Engineer"}])
    empty_html = make_search_html([])

    import httpx as _httpx

    search_resp = MagicMock(status_code=200, text=search_html, raise_for_status=lambda: None)
    error_resp = MagicMock(status_code=404)
    def error_raise():
        raise _httpx.HTTPStatusError("404", request=MagicMock(), response=error_resp)
    error_resp.raise_for_status = error_raise
    empty_resp = MagicMock(status_code=200, text=empty_html, raise_for_status=lambda: None)

    resps = [search_resp, error_resp, empty_resp]
    idx = 0
    def fake_get(url, **kwargs):
        nonlocal idx
        r = resps[min(idx, len(resps) - 1)]
        idx += 1
        return r

    with patch("httpx.get", side_effect=fake_get), patch("time.sleep"):
        jobs = adapter.fetch()

    assert jobs == []


# ---------------------------------------------------------------------------
# ATS classifier
# ---------------------------------------------------------------------------


def test_ats_classifier_careerjunction():
    from envoy.discovery.ats_classifier import classify_ats

    result = classify_ats("https://www.careerjunction.co.za/application/apply-link/2635323")
    assert result == "careerjunction"


def test_ats_classifier_other_cj_url_not_matched():
    from envoy.discovery.ats_classifier import classify_ats

    # A generic CJ URL (not an apply-link) should not match
    result = classify_ats("https://www.careerjunction.co.za/software-engineer-job-2635323.aspx")
    assert result == "careerjunction.co.za"
