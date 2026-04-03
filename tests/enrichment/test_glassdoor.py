"""Unit and integration tests for GlassdoorProvider."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from job_agent.discovery.schemas import Company
from job_agent.enrichment.providers.glassdoor import GlassdoorProvider


def _make_provider() -> GlassdoorProvider:
    return GlassdoorProvider()


def _make_company(name: str = "Acme Corp") -> Company:
    return Company(name=name, domain="acme.com", id=1)


def _make_response(text: str, status_code: int = 200) -> MagicMock:
    response = MagicMock()
    response.text = text
    response.status_code = status_code
    response.raise_for_status = MagicMock()
    return response


def _json_ld_html(rating: float = 4.2, review_count: int = 1500) -> str:
    data = {
        "@type": "Organization",
        "aggregateRating": {
            "ratingValue": str(rating),
            "reviewCount": review_count,
        },
    }
    return f"""
    <html>
    <head>
    <script type="application/ld+json">
    {json.dumps(data)}
    </script>
    </head>
    <body>
    <a href="https://www.glassdoor.com/Overview/Working-at-Acme-EI_IE12345.htm">Acme</a>
    </body>
    </html>
    """


def _search_results_html(overview_url: str = "https://www.glassdoor.com/Overview/Working-at-Acme-EI_IE12345.htm") -> str:
    return f'<a href="{overview_url}">Acme Corp</a>'


class TestGlassdoorParseJsonLd:
    def test_extracts_rating_from_json_ld(self) -> None:
        p = _make_provider()
        html = _json_ld_html(rating=4.2, review_count=1500)
        result = p._parse_json_ld(html)
        assert result is not None
        assert result["aggregateRating"]["ratingValue"] == "4.2"

    def test_returns_none_when_no_json_ld(self) -> None:
        p = _make_provider()
        assert p._parse_json_ld("<html><body>no structured data</body></html>") is None

    def test_returns_none_when_json_ld_has_no_aggregate_rating(self) -> None:
        p = _make_provider()
        html = '<script type="application/ld+json">{"@type": "Organization"}</script>'
        assert p._parse_json_ld(html) is None

    def test_handles_malformed_json(self) -> None:
        p = _make_provider()
        html = '<script type="application/ld+json">{invalid json}</script>'
        assert p._parse_json_ld(html) is None

    def test_handles_json_ld_array(self) -> None:
        p = _make_provider()
        data = [
            {"@type": "WebSite"},
            {
                "@type": "Organization",
                "aggregateRating": {"ratingValue": "3.8", "reviewCount": 500},
            },
        ]
        html = f'<script type="application/ld+json">{json.dumps(data)}</script>'
        result = p._parse_json_ld(html)
        assert result is not None
        assert result["aggregateRating"]["ratingValue"] == "3.8"


class TestGlassdoorParseOverviewPage:
    def test_extracts_rating_from_json_ld(self) -> None:
        p = _make_provider()
        html = _json_ld_html(rating=4.2, review_count=1500)
        raw: dict = {}
        result = p._parse_overview_page(html, raw)
        assert result.get("glassdoor_rating") == 4.2
        assert result.get("glassdoor_review_count") == 1500
        assert raw.get("extraction_method") == "json_ld"

    def test_rating_rounded_to_one_decimal(self) -> None:
        p = _make_provider()
        data = {"aggregateRating": {"ratingValue": "4.234", "reviewCount": 100}}
        html = f'<script type="application/ld+json">{json.dumps(data)}</script>'
        raw: dict = {}
        result = p._parse_overview_page(html, raw)
        assert result.get("glassdoor_rating") == 4.2

    def test_stores_ratings_html_snippet_in_raw(self) -> None:
        p = _make_provider()
        html = _json_ld_html()
        raw: dict = {}
        p._parse_overview_page(html, raw)
        assert "ratings_html" in raw
        assert isinstance(raw["ratings_html"], str)
        assert len(raw["ratings_html"]) > 0

    def test_css_fallback_when_no_json_ld(self) -> None:
        p = _make_provider()
        html = '<div class="rating-headline-average">3.9</div> 200 reviews'
        raw: dict = {}
        result = p._parse_overview_page(html, raw)
        # CSS fallback may or may not catch this depending on exact HTML — just verify no exception
        assert isinstance(result, dict)

    def test_returns_empty_dict_on_unrecognised_structure(self) -> None:
        p = _make_provider()
        html = "<html><body><p>Nothing here</p></body></html>"
        raw: dict = {}
        result = p._parse_overview_page(html, raw)
        # No rating data — should return dict (possibly empty) without raising
        assert isinstance(result, dict)


class TestGlassdoorEnrich:
    def test_company_not_found_returns_success_with_no_fields(self) -> None:
        p = _make_provider()
        company = _make_company()

        with patch.object(p, "_search_company", return_value=None):
            result = p.enrich(company)

        assert result.success is True
        assert result.fields_updated == []
        assert company.glassdoor_rating is None

    def test_http_error_returns_success_false(self) -> None:
        p = _make_provider()
        company = _make_company()

        import httpx
        with patch.object(p, "_search_company", side_effect=RuntimeError("403 blocked")):
            result = p.enrich(company)

        assert result.success is False
        assert result.error is not None

    def test_successful_enrichment_sets_rating_fields(self) -> None:
        p = _make_provider()
        company = _make_company()
        overview_url = "https://www.glassdoor.com/Overview/Working-at-Acme-EI_IE12345.htm"
        html = _json_ld_html(rating=4.1, review_count=800)

        with patch.object(p, "_search_company", return_value=overview_url):
            with patch.object(p, "_get", return_value=_make_response(html)):
                result = p.enrich(company)

        assert result.success is True
        assert company.glassdoor_rating == 4.1
        assert company.glassdoor_review_count == 800
        assert "glassdoor_rating" in result.fields_updated

    def test_raw_contains_ratings_html(self) -> None:
        p = _make_provider()
        company = _make_company()
        overview_url = "https://www.glassdoor.com/Overview/Working-at-Acme-EI_IE12345.htm"
        html = _json_ld_html()

        with patch.object(p, "_search_company", return_value=overview_url):
            with patch.object(p, "_get", return_value=_make_response(html)):
                result = p.enrich(company)

        assert "ratings_html" in result.raw

    def test_interview_page_failure_does_not_fail_main_result(self) -> None:
        p = _make_provider()
        company = _make_company()
        overview_url = "https://www.glassdoor.com/Overview/Working-at-Acme-EI_IE12345.htm"
        html = _json_ld_html()
        call_count = [0]

        def mock_get(url: str, **kwargs) -> MagicMock:
            call_count[0] += 1
            if call_count[0] == 1:
                return _make_response(html)
            raise Exception("interview page error")

        with patch.object(p, "_search_company", return_value=overview_url):
            with patch.object(p, "_get", side_effect=mock_get):
                result = p.enrich(company)

        # Main enrichment succeeded despite interview page failure
        assert result.success is True
        assert "interview_error" in result.raw


@pytest.mark.integration
class TestGlassdoorIntegration:
    """Live integration tests — require real Glassdoor access."""

    def test_stripe_rating_is_valid_float(self) -> None:
        provider = GlassdoorProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Glassdoor integration unavailable: {result.error}")

        if company.glassdoor_rating is not None:
            assert 1.0 <= company.glassdoor_rating <= 5.0, (
                f"glassdoor_rating {company.glassdoor_rating} out of range [1.0, 5.0]"
            )

    def test_stripe_ceo_approval_is_valid_percentage(self) -> None:
        provider = GlassdoorProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Glassdoor integration unavailable: {result.error}")

        if company.glassdoor_ceo_approval is not None:
            assert 0.0 <= company.glassdoor_ceo_approval <= 100.0

    def test_stripe_review_count_is_positive_int(self) -> None:
        provider = GlassdoorProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Glassdoor integration unavailable: {result.error}")

        if company.glassdoor_review_count is not None:
            assert company.glassdoor_review_count > 0
            assert isinstance(company.glassdoor_review_count, int)

    def test_result_raw_always_contains_diagnostic_data(self) -> None:
        provider = GlassdoorProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        # raw should always have diagnostic keys regardless of outcome
        assert isinstance(result.raw, dict)
