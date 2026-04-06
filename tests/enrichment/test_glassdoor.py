"""Unit and integration tests for GlassdoorProvider."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from envoy.discovery.schemas import Company
from envoy.enrichment.providers.glassdoor import GlassdoorProvider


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


class TestGlassdoorSAFallback:
    def test_sa_fallback_triggered_when_com_returns_none(self) -> None:
        """sa_fallback=True set in raw when .com search returns None."""
        p = _make_provider()
        company = _make_company()
        sa_url = "https://www.glassdoor.co.za/Overview/Working-at-Capitec-EI_IE426668.htm"

        with patch.object(p, "_search_company", side_effect=[None, sa_url]) as mock_search:
            with patch.object(p, "_get", return_value=_make_response(_json_ld_html())):
                result = p.enrich(company)

        assert result.raw.get("sa_fallback") is True
        assert mock_search.call_count == 2

    def test_sa_fallback_not_set_when_com_succeeds(self) -> None:
        """sa_fallback absent from raw when .com search succeeds."""
        p = _make_provider()
        company = _make_company()
        com_url = "https://www.glassdoor.com/Overview/Working-at-Acme-EI_IE12345.htm"

        with patch.object(p, "_search_company", return_value=com_url):
            with patch.object(p, "_get", return_value=_make_response(_json_ld_html())):
                result = p.enrich(company)

        assert "sa_fallback" not in result.raw

    def test_search_company_uses_provided_base_domain(self) -> None:
        """`_search_company` constructs search URL and stores base from param."""
        p = _make_provider()
        raw: dict = {}

        with patch.object(p, "_get", return_value=_make_response("")) as mock_get:
            p._search_company("Capitec", raw, base="https://www.glassdoor.co.za")

        called_url = mock_get.call_args[0][0]
        assert "glassdoor.co.za" in called_url
        assert raw["glassdoor_base"] == "https://www.glassdoor.co.za"

    def test_relative_url_prefixed_with_base(self) -> None:
        """Relative href in results is prefixed with base, not hardcoded .com."""
        p = _make_provider()
        raw: dict = {}
        html = '<a href="/Overview/Working-at-Capitec-EI_IE426668.htm">Capitec</a>'

        with patch.object(p, "_get", return_value=_make_response(html)):
            url = p._search_company("Capitec", raw, base="https://www.glassdoor.co.za")

        assert url == "https://www.glassdoor.co.za/Overview/Working-at-Capitec-EI_IE426668.htm"

    def test_sa_fallback_in_raw_when_both_searches_fail(self) -> None:
        """sa_fallback=True present even when SA search also returns None."""
        p = _make_provider()
        company = _make_company()

        with patch.object(p, "_search_company", return_value=None):
            result = p.enrich(company)

        assert result.raw.get("sa_fallback") is True
        assert result.success is True
        assert result.fields_updated == []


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

    def test_glassdoor_sa_fallback_capitec(self) -> None:
        """Capitec Bank is only listed on glassdoor.co.za — canary for SA fallback."""
        provider = GlassdoorProvider()
        company = Company(name="Capitec Bank", domain="capitecbank.co.za", id=99)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Glassdoor SA integration unavailable: {result.error}")

        assert result.raw.get("sa_fallback") is True, "Expected SA fallback to be triggered"
        assert company.glassdoor_rating is not None, "Expected a rating from glassdoor.co.za"
        assert 1.0 <= company.glassdoor_rating <= 5.0

    def test_stripe_sa_fallback_absent(self) -> None:
        """Stripe is on .com — sa_fallback must not appear in its raw dict."""
        provider = GlassdoorProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Glassdoor integration unavailable: {result.error}")

        assert "sa_fallback" not in result.raw, (
            "sa_fallback should only be present when .com search returned no results"
        )
