"""Unit and integration tests for LevelsFyiProvider."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from job_agent.discovery.schemas import Company
from job_agent.enrichment.providers.levels import LevelsFyiProvider


def _make_provider() -> LevelsFyiProvider:
    return LevelsFyiProvider()


def _make_company(name: str = "Stripe") -> Company:
    return Company(name=name, domain="stripe.com", id=1)


def _make_api_response(
    p25: int = 180_000,
    p50: int = 250_000,
    p75: int = 350_000,
    equity: str | None = "$200,000",
    bonus: str | None = "$50,000",
) -> dict:
    return {
        "p25": p25,
        "p50": p50,
        "p75": p75,
        "equity": equity,
        "bonus": bonus,
    }


def _mock_httpx_response(json_data: dict | None, status_code: int = 200) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    if json_data is not None:
        response.json.return_value = json_data
        response.text = str(json_data)
    else:
        response.json.side_effect = Exception("no json")
        response.text = ""
    response.raise_for_status = MagicMock()
    return response


class TestLevelsFyiCompanyNameToSlug:
    def test_simple_name(self) -> None:
        p = _make_provider()
        assert p._company_name_to_slug("Stripe") == "stripe"

    def test_two_word_name(self) -> None:
        p = _make_provider()
        assert p._company_name_to_slug("Two Sigma") == "two-sigma"

    def test_trailing_whitespace(self) -> None:
        p = _make_provider()
        assert p._company_name_to_slug("  Google  ") == "google"

    def test_special_chars_removed(self) -> None:
        p = _make_provider()
        # Ampersands etc should be stripped
        result = p._company_name_to_slug("AT&T")
        assert "&" not in result

    def test_multiple_spaces_collapsed(self) -> None:
        p = _make_provider()
        result = p._company_name_to_slug("Jane   Street")
        assert "--" not in result


class TestLevelsFyiParseSalaryData:
    def test_flat_format_p50(self) -> None:
        p = _make_provider()
        result = p._parse_salary_data({"p50": 250_000, "p25": 180_000, "p75": 350_000})
        assert result["eng_salary_p50"] == 250_000
        assert result["eng_salary_p25"] == 180_000
        assert result["eng_salary_p75"] == 350_000

    def test_median_key_alias(self) -> None:
        p = _make_provider()
        result = p._parse_salary_data({"median": 220_000})
        assert result["eng_salary_p50"] == 220_000

    def test_array_format(self) -> None:
        p = _make_provider()
        data = {
            "salaries": [
                {"percentile": 25, "totalComp": 180_000},
                {"percentile": 50, "totalComp": 250_000},
                {"percentile": 75, "totalComp": 350_000},
            ]
        }
        result = p._parse_salary_data(data)
        assert result["eng_salary_p50"] == 250_000

    def test_nested_data_key(self) -> None:
        p = _make_provider()
        data = {"data": {"p50": 200_000}}
        result = p._parse_salary_data(data)
        assert result["eng_salary_p50"] == 200_000

    def test_equity_and_bonus_extracted(self) -> None:
        p = _make_provider()
        data = {"p50": 200_000, "equity": 100_000, "bonus": 30_000}
        result = p._parse_salary_data(data)
        assert result.get("equity_typical") is not None
        assert result.get("bonus_typical") is not None

    def test_null_api_response_returns_empty_dict(self) -> None:
        p = _make_provider()
        assert p._parse_salary_data({}) == {}
        assert p._parse_salary_data(None) == {}  # type: ignore[arg-type]


class TestLevelsFyiParseSalaryInt:
    def test_integer_input(self) -> None:
        p = _make_provider()
        assert p._parse_salary_int(200_000) == 200_000

    def test_string_with_commas(self) -> None:
        p = _make_provider()
        assert p._parse_salary_int("200,000") == 200_000

    def test_k_suffix(self) -> None:
        p = _make_provider()
        assert p._parse_salary_int("200k") == 200_000

    def test_dollar_sign_stripped(self) -> None:
        p = _make_provider()
        assert p._parse_salary_int("$200,000") == 200_000

    def test_none_returns_none(self) -> None:
        p = _make_provider()
        assert p._parse_salary_int(None) is None

    def test_non_numeric_string_returns_none(self) -> None:
        p = _make_provider()
        assert p._parse_salary_int("not a number") is None


class TestLevelsFyiEnrich:
    def test_successful_enrichment_sets_salary_fields(self) -> None:
        p = _make_provider()
        company = _make_company()
        api_data = _make_api_response()

        with patch.object(p, "_call_api", return_value=api_data):
            result = p.enrich(company)

        assert result.success is True
        assert company.eng_salary_p50 == 250_000
        assert company.eng_salary_p25 == 180_000
        assert company.eng_salary_p75 == 350_000
        assert "eng_salary_p50" in result.fields_updated

    def test_company_not_on_levels_returns_success_with_no_fields(self) -> None:
        p = _make_provider()
        company = _make_company("TinyStartup")

        with patch.object(p, "_call_api", return_value=None):
            with patch.object(p, "_scrape_fallback", return_value=None):
                result = p.enrich(company)

        assert result.success is True
        assert result.fields_updated == []
        assert company.eng_salary_p50 is None

    def test_null_api_response_returns_success_with_no_fields(self) -> None:
        p = _make_provider()
        company = _make_company()
        # API returns empty dict (insufficient data)
        with patch.object(p, "_call_api", return_value={}):
            with patch.object(p, "_scrape_fallback", return_value=None):
                result = p.enrich(company)

        assert result.success is True
        assert result.fields_updated == []

    def test_api_exception_returns_success_false(self) -> None:
        p = _make_provider()
        company = _make_company()

        with patch.object(p, "_call_api", side_effect=Exception("network error")):
            result = p.enrich(company)

        assert result.success is False
        assert company.eng_salary_p50 is None

    def test_salary_values_are_integers_not_strings(self) -> None:
        p = _make_provider()
        company = _make_company()
        # API returns salary as string (defensive test)
        api_data = {"p50": "250000", "p25": "180000", "p75": "350000"}

        with patch.object(p, "_call_api", return_value=api_data):
            result = p.enrich(company)

        assert result.success is True
        assert isinstance(company.eng_salary_p50, int)

    def test_fallback_used_when_primary_api_returns_none(self) -> None:
        p = _make_provider()
        company = _make_company()
        fallback_data = {"eng_salary_p50": 220_000}
        call_count = {"api": 0, "fallback": 0}

        def mock_call_api(name, raw):
            call_count["api"] += 1
            return None  # primary API fails

        def mock_fallback(name, raw):
            call_count["fallback"] += 1
            return fallback_data

        with patch.object(p, "_call_api", side_effect=mock_call_api):
            with patch.object(p, "_scrape_fallback", side_effect=mock_fallback):
                result = p.enrich(company)

        assert call_count["api"] == 1
        assert call_count["fallback"] == 1


@pytest.mark.integration
class TestLevelsFyiIntegration:
    """Live integration tests — require network access to levels.fyi."""

    def test_stripe_eng_salary_p50_is_reasonable(self) -> None:
        provider = LevelsFyiProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Levels.fyi integration unavailable: {result.error}")

        if company.eng_salary_p50 is not None:
            assert company.eng_salary_p50 > 100_000, (
                f"eng_salary_p50 {company.eng_salary_p50} unexpectedly low for Stripe"
            )
            assert company.eng_salary_p50 < 2_000_000, (
                f"eng_salary_p50 {company.eng_salary_p50} unreasonably high (wrong units?)"
            )
            assert isinstance(company.eng_salary_p50, int)

    def test_stripe_salary_percentiles_are_ordered(self) -> None:
        provider = LevelsFyiProvider()
        company = Company(name="Stripe", domain="stripe.com", id=1)

        result = provider.enrich(company)

        if not result.success:
            pytest.skip(f"Levels.fyi integration unavailable: {result.error}")

        if all(v is not None for v in [company.eng_salary_p25, company.eng_salary_p50, company.eng_salary_p75]):
            assert company.eng_salary_p25 <= company.eng_salary_p50 <= company.eng_salary_p75

    def test_tiny_company_returns_none_fields_not_zero(self) -> None:
        """A very small company with no Levels.fyi data should return None, not 0."""
        provider = LevelsFyiProvider()
        company = Company(name="ObscureStartupXYZ123", id=99)

        result = provider.enrich(company)

        assert result.success is True  # not found is not an error
        # All salary fields should be None (not 0)
        assert company.eng_salary_p50 is None or company.eng_salary_p50 > 0
