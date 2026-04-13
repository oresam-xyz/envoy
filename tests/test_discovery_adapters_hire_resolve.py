"""
Unit tests for the Hire Resolve discovery adapter.

All HTTP calls are mocked — no real network access.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from envoy.config import (
    AppConfig,
    CandidateConfig,
    DiscoveryConfig,
    DiscoverySourcesConfig,
    HireResolveConfig,
)
from envoy.discovery.adapters.hire_resolve import (
    HireResolveAdapter,
    _extract_location,
    _is_remote,
    _parse_salary,
    _parse_wp_date,
    _strip_html,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

REST_ITEM_1 = {
    "id": 56238,
    "date_gmt": "2024-04-01T08:00:00",
    "title": {"rendered": "Senior Python Developer"},
    "content": {"rendered": "<p>Build backend systems for a leading fintech in Cape Town.</p>"},
    "link": "https://hireresolve.co.za/job/senior-python-developer/",
    "status": "publish",
    "meta": {
        "_application": "https://hireresolve.simplify.hr/vacancy/abc123",
        "_company_name": "Hire Resolve",
        "_job_location": "",
        "_job_salary": "R900 000",
        "_remote_position": 0,
    },
    "job_listing_region": [],
    "job-categories": [],
    "job-types": [],
}

REST_ITEM_2 = {
    "id": 56999,
    "date_gmt": "2024-04-02T09:30:00",
    "title": {"rendered": "Data Engineer"},
    "content": {"rendered": "<p>Join a remote-first data team in Johannesburg.</p>"},
    "link": "https://hireresolve.co.za/job/data-engineer/",
    "status": "publish",
    "meta": {
        "_application": "https://hireresolve.simplify.hr/vacancy/def456",
        "_company_name": "Hire Resolve",
        "_job_location": "Johannesburg",
        "_job_salary": "",
        "_remote_position": 1,
    },
    "job_listing_region": [],
    "job-categories": [],
    "job-types": [],
}

REST_ITEM_EMAIL_APPLY = {
    "id": 57000,
    "date_gmt": "2024-04-03T10:00:00",
    "title": {"rendered": "Marketing Manager"},
    "content": {"rendered": "<p>Cape Town-based marketing role.</p>"},
    "link": "https://hireresolve.co.za/job/marketing-manager/",
    "status": "publish",
    "meta": {
        "_application": "jobs@hireresolve.co.za",
        "_company_name": "Hire Resolve",
        "_job_location": "",
        "_job_salary": "R600 000",
        "_remote_position": 0,
    },
    "job_listing_region": [],
    "job-categories": [],
    "job-types": [],
}

REST_ITEM_NO_APPLY_URL = {
    "id": 57001,
    "date_gmt": "2024-04-04T11:00:00",
    "title": {"rendered": "Project Manager"},
    "content": {"rendered": "<p>Project manager role in Cape Town.</p>"},
    "link": "https://hireresolve.co.za/job/project-manager/",
    "status": "publish",
    "meta": {
        "_application": "",
        "_company_name": "Hire Resolve",
        "_job_location": "",
        "_job_salary": "",
        "_remote_position": 0,
    },
    "job_listing_region": [],
    "job-categories": [],
    "job-types": [],
}


def make_config(
    search_terms: list[str] | None = None,
    max_jobs: int = 100,
) -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(role_types=["Engineer", "Developer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(hire_resolve=True),
            hire_resolve=HireResolveConfig(
                search_terms=search_terms or [],
                max_jobs=max_jobs,
            ),
        ),
    )


def _mock_response(items: list[dict], total_pages: int = 1, status_code: int = 200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = items
    resp.headers = {
        "X-WP-Total": str(len(items)),
        "X-WP-TotalPages": str(total_pages),
    }
    return resp


# ── REST API path ─────────────────────────────────────────────────────────────

class TestRestApiPath:
    def test_fetches_jobs_from_rest_api(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1, REST_ITEM_2])):
            jobs = adapter.fetch()

        assert len(jobs) == 2
        assert jobs[0].external_id == "hire_resolve_56238"
        assert jobs[0].title == "Senior Python Developer"
        assert jobs[0].apply_url == "https://hireresolve.simplify.hr/vacancy/abc123"
        assert jobs[1].external_id == "hire_resolve_56999"

    def test_deduplicates_across_search_terms(self):
        config = make_config(search_terms=["python", "developer"])
        adapter = HireResolveAdapter(config)

        # Both terms return the same item
        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert len(jobs) == 1

    def test_pagination_stops_when_page_exhausted(self):
        config = AppConfig(
            candidate=CandidateConfig(role_types=["Engineer"]),
            discovery=DiscoveryConfig(
                sources=DiscoverySourcesConfig(hire_resolve=True),
                hire_resolve=HireResolveConfig(max_jobs=100),
            ),
        )
        adapter = HireResolveAdapter(config)

        page1 = _mock_response([REST_ITEM_1], total_pages=2)
        page2 = _mock_response([REST_ITEM_2], total_pages=2)

        with patch("httpx.get", side_effect=[page1, page2]):
            jobs = adapter.fetch()

        assert len(jobs) == 2

    def test_pagination_stops_at_total_pages(self):
        config = make_config(search_terms=["engineer"])
        adapter = HireResolveAdapter(config)

        # Only 1 page even though per_page items returned
        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1], total_pages=1)):
            jobs = adapter.fetch()

        assert len(jobs) == 1

    def test_http_error_returns_empty(self):
        config = make_config(search_terms=["engineer"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([], status_code=401)):
            jobs = adapter.fetch()

        assert jobs == []

    def test_empty_search_terms_falls_back_to_candidate_roles(self):
        config = make_config(search_terms=[])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])) as mock_get:
            jobs = adapter.fetch()

        # Should have been called once per candidate role
        assert mock_get.call_count == 2  # "Engineer" + "Developer"
        assert len(jobs) == 1  # deduped

    def test_no_search_terms_no_roles_returns_empty(self):
        config = AppConfig(
            candidate=CandidateConfig(role_types=[]),
            discovery=DiscoveryConfig(
                sources=DiscoverySourcesConfig(hire_resolve=True),
                hire_resolve=HireResolveConfig(search_terms=[]),
            ),
        )
        adapter = HireResolveAdapter(config)
        jobs = adapter.fetch()
        assert jobs == []

    def test_max_jobs_limits_output(self):
        config = make_config(search_terms=["engineer"], max_jobs=1)
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1, REST_ITEM_2])):
            jobs = adapter.fetch()

        assert len(jobs) == 1


# ── Normalisation ─────────────────────────────────────────────────────────────

class TestNormalisation:
    def test_external_id_prefix(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert jobs[0].external_id == "hire_resolve_56238"

    def test_source_is_hire_resolve(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert jobs[0].source == "hire_resolve"

    def test_currency_is_zar(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert jobs[0].currency == "ZAR"

    def test_salary_parsed(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert jobs[0].salary_min == 900000
        assert jobs[0].salary_max == 900000

    def test_email_apply_url_passthrough(self):
        config = make_config(search_terms=["marketing"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_EMAIL_APPLY])):
            jobs = adapter.fetch()

        assert jobs[0].apply_url == "jobs@hireresolve.co.za"

    def test_missing_apply_url_falls_back_to_job_page(self):
        config = make_config(search_terms=["pm"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_NO_APPLY_URL])):
            jobs = adapter.fetch()

        assert jobs[0].apply_url == "https://hireresolve.co.za/job/project-manager/"

    def test_remote_from_meta(self):
        config = make_config(search_terms=["data"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_2])):
            jobs = adapter.fetch()

        assert jobs[0].remote is True

    def test_location_from_meta(self):
        config = make_config(search_terms=["data"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_2])):
            jobs = adapter.fetch()

        assert jobs[0].location == "Johannesburg"

    def test_location_extracted_from_description_when_meta_empty(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        # Description mentions "Cape Town"
        assert jobs[0].location == "Cape Town"

    def test_posted_at_parsed(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert jobs[0].posted_at == datetime(2024, 4, 1, 8, 0, 0, tzinfo=timezone.utc)

    def test_company_name_from_meta(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert jobs[0].company_name == "Hire Resolve"

    def test_description_html_stripped(self):
        config = make_config(search_terms=["python"])
        adapter = HireResolveAdapter(config)

        with patch("httpx.get", return_value=_mock_response([REST_ITEM_1])):
            jobs = adapter.fetch()

        assert "<p>" not in jobs[0].description
        assert "fintech" in jobs[0].description


# ── Helper functions ──────────────────────────────────────────────────────────

class TestHelpers:
    def test_strip_html_removes_tags(self):
        assert _strip_html("<p>Hello <b>world</b></p>") == "Hello world"

    def test_strip_html_normalises_whitespace(self):
        assert _strip_html("<p>a  b</p><p>c</p>") == "a b c"

    def test_strip_html_decodes_entities(self):
        assert "&amp;" not in _strip_html("rock &amp; roll")
        assert "rock & roll" in _strip_html("rock &amp; roll")

    def test_is_remote_detects_remote(self):
        assert _is_remote("Fully remote position") is True
        assert _is_remote("Work from home") is True
        assert _is_remote("WFH allowed") is True

    def test_is_remote_false_for_onsite(self):
        assert _is_remote("Based in Cape Town office") is False

    def test_parse_salary_r300_000(self):
        mn, mx, cur, period = _parse_salary("R300 000")
        assert mn == 300000
        assert mx == 300000
        assert cur == "ZAR"
        assert period == "annual"

    def test_parse_salary_r1_500_000(self):
        mn, mx, cur, period = _parse_salary("R1 500 000")
        assert mn == 1500000
        assert mx == 1500000
        assert cur == "ZAR"
        assert period == "annual"

    def test_parse_salary_empty(self):
        mn, mx, cur, period = _parse_salary("")
        assert mn is None
        assert mx is None
        assert cur is None
        assert period is None

    def test_parse_salary_no_r_prefix(self):
        mn, mx, cur, period = _parse_salary("negotiable")
        assert mn is None

    def test_parse_salary_monthly(self):
        mn, mx, cur, period = _parse_salary("R50 000 per month")
        assert mn == 50000
        assert mx == 50000
        assert cur == "ZAR"
        assert period == "monthly"

    def test_parse_salary_pm_shorthand(self):
        mn, mx, cur, period = _parse_salary("R45 000 pm")
        assert mn == 45000
        assert mx == 45000
        assert period == "monthly"

    def test_extract_location_cape_town(self):
        assert _extract_location("Role based in Cape Town.") == "Cape Town"

    def test_extract_location_johannesburg(self):
        assert _extract_location("Join our team in Johannesburg.") == "Johannesburg"

    def test_extract_location_none_when_no_city(self):
        assert _extract_location("Competitive salary offered.") is None

    def test_parse_wp_date_valid(self):
        dt = _parse_wp_date("2024-04-01T08:00:00")
        assert dt == datetime(2024, 4, 1, 8, 0, 0, tzinfo=timezone.utc)

    def test_parse_wp_date_none(self):
        assert _parse_wp_date(None) is None

    def test_parse_wp_date_invalid(self):
        assert _parse_wp_date("not-a-date") is None


# ── ATS classifier integration ────────────────────────────────────────────────

class TestAtsClassifier:
    def test_classifies_simplify_hr_url(self):
        from envoy.discovery.ats_classifier import classify_ats

        assert classify_ats("https://hireresolve.simplify.hr/vacancy/abc123") == "hire_resolve"

    def test_classifies_apply_url(self):
        from envoy.discovery.ats_classifier import classify_ats

        assert classify_ats("https://hireresolve.simplify.hr/Vacancy/Apply/abc123") == "hire_resolve"

    def test_hireresolve_co_za_not_classified_as_hire_resolve(self):
        from envoy.discovery.ats_classifier import classify_ats

        # The job detail page on hireresolve.co.za is not an ATS apply URL —
        # classifier returns the domain name (not "unknown") for unrecognised URLs.
        result = classify_ats("https://hireresolve.co.za/job/senior-python-developer/")
        assert result == "hireresolve.co.za"


# ── Integration smoke test ────────────────────────────────────────────────────

@pytest.mark.integration
def test_live_fetch_returns_jobs():
    """Smoke test: fetch real listings from hireresolve.co.za."""
    config = make_config(search_terms=["engineer"])
    adapter = HireResolveAdapter(config)

    jobs = adapter.fetch()

    assert len(jobs) > 0
    assert all(j.external_id.startswith("hire_resolve_") for j in jobs)
    assert all(j.source == "hire_resolve" for j in jobs)
    assert all(j.currency == "ZAR" for j in jobs)
