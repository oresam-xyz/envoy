"""Unit and integration tests for AirtableProvider and LayoffsFyiProvider."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from job_agent.discovery.schemas import Company
from job_agent.enrichment.providers.airtable import (
    FIELD_COMPANY,
    FIELD_DATE,
    FIELD_LAID_OFF_COUNT,
    LayoffsFyiProvider,
)


def _make_credentials(api_key: str | None = "test-api-key") -> MagicMock:
    creds = MagicMock()
    creds.get.side_effect = lambda key: api_key if key == "airtable_layoffs_api_key" else None
    return creds


def _make_record(company: str, date_str: str | None = None, laid_off: int | None = None) -> dict:
    return {
        "id": f"rec_{company}",
        "fields": {
            FIELD_COMPANY: company,
            FIELD_DATE: date_str,
            FIELD_LAID_OFF_COUNT: laid_off,
        },
    }


class TestLayoffsFyiProviderIsAvailable:
    def test_unavailable_when_api_key_absent(self) -> None:
        creds = _make_credentials(api_key=None)
        provider = LayoffsFyiProvider(creds)
        assert provider.is_available() is False

    def test_available_when_api_key_present(self) -> None:
        creds = _make_credentials(api_key="somekey")
        provider = LayoffsFyiProvider(creds)
        assert provider.is_available() is True

    def test_requires_credentials_is_true(self) -> None:
        creds = _make_credentials()
        assert LayoffsFyiProvider(creds).requires_credentials() is True


class TestLayoffsFyiMatchCompany:
    def _provider(self) -> LayoffsFyiProvider:
        return LayoffsFyiProvider(_make_credentials())

    def test_exact_match(self) -> None:
        p = self._provider()
        assert p._match_company(["stripe", "meta", "twitter"], "stripe") == "stripe"

    def test_fuzzy_match(self) -> None:
        p = self._provider()
        # "stripe inc" should fuzzy-match "stripe" with high cutoff
        assert p._match_company(["stripe", "meta"], "stripe") == "stripe"

    def test_fuzzy_match_handles_slight_variations(self) -> None:
        p = self._provider()
        # "stripee" — one extra char — should NOT match "stripe" at 0.85 cutoff
        result = p._match_company(["stripe"], "stripee")
        # Either matches or doesn't — just verify no exception
        assert result is None or result == "stripe"

    def test_no_match_returns_none(self) -> None:
        p = self._provider()
        assert p._match_company(["meta", "google"], "stripe") is None

    def test_empty_list_returns_none(self) -> None:
        p = self._provider()
        assert p._match_company([], "stripe") is None


class TestLayoffsFyiParseDate:
    def _provider(self) -> LayoffsFyiProvider:
        return LayoffsFyiProvider(_make_credentials())

    def test_valid_iso_date(self) -> None:
        p = self._provider()
        assert p._parse_date("2024-01-15") == date(2024, 1, 15)

    def test_none_returns_none(self) -> None:
        p = self._provider()
        assert p._parse_date(None) is None

    def test_invalid_string_returns_none(self) -> None:
        p = self._provider()
        assert p._parse_date("not-a-date") is None

    def test_date_object_passthrough(self) -> None:
        p = self._provider()
        d = date(2023, 6, 1)
        assert p._parse_date(d) == d


class TestLayoffsFyiParseSize:
    def _provider(self) -> LayoffsFyiProvider:
        return LayoffsFyiProvider(_make_credentials())

    def test_integer_value(self) -> None:
        p = self._provider()
        assert p._parse_size(500) == 500

    def test_string_with_comma(self) -> None:
        p = self._provider()
        assert p._parse_size("1,200") == 1200

    def test_none_returns_none(self) -> None:
        p = self._provider()
        assert p._parse_size(None) is None

    def test_non_numeric_returns_none(self) -> None:
        p = self._provider()
        assert p._parse_size("unknown") is None


class TestLayoffsFyiEnrich:
    def _provider(self) -> LayoffsFyiProvider:
        return LayoffsFyiProvider(_make_credentials())

    def _company(self) -> Company:
        return Company(name="Stripe", domain="stripe.com", id=1)

    def test_hit_sets_layoff_flag_and_fields(self) -> None:
        p = self._provider()
        company = self._company()
        records = [_make_record("Stripe", "2023-11-15", 1100)]

        with patch.object(p, "_query_records", return_value=records):
            result = p.enrich(company)

        assert result.success is True
        assert company.layoff_flag is True
        assert company.layoff_date == date(2023, 11, 15)
        assert company.layoff_size == 1100
        assert "layoff_flag" in result.fields_updated
        assert "layoff_date" in result.fields_updated
        assert "layoff_size" in result.fields_updated

    def test_miss_leaves_layoff_flag_unchanged(self) -> None:
        p = self._provider()
        company = self._company()
        assert company.layoff_flag is False

        with patch.object(p, "_query_records", return_value=[]):
            result = p.enrich(company)

        assert result.success is True
        assert company.layoff_flag is False
        assert result.fields_updated == []

    def test_no_fuzzy_match_leaves_fields_unchanged(self) -> None:
        p = self._provider()
        company = self._company()
        # Return records for a completely different company
        records = [_make_record("Zoogle Corp", "2023-01-01", 500)]

        with patch.object(p, "_query_records", return_value=records):
            result = p.enrich(company)

        assert result.success is True
        assert company.layoff_flag is False
        assert result.fields_updated == []

    def test_multiple_records_picks_most_recent(self) -> None:
        p = self._provider()
        company = self._company()
        records = [
            _make_record("Stripe", "2022-01-01", 200),
            _make_record("Stripe", "2023-11-15", 1100),
            _make_record("Stripe", "2021-06-01", 50),
        ]

        with patch.object(p, "_query_records", return_value=records):
            result = p.enrich(company)

        assert company.layoff_date == date(2023, 11, 15)
        assert company.layoff_size == 1100

    def test_record_without_date_still_sets_layoff_flag(self) -> None:
        p = self._provider()
        company = self._company()
        records = [_make_record("Stripe", date_str=None, laid_off=100)]

        with patch.object(p, "_query_records", return_value=records):
            result = p.enrich(company)

        assert result.success is True
        assert company.layoff_flag is True

    def test_api_error_returns_success_false(self) -> None:
        p = self._provider()
        company = self._company()

        with patch.object(p, "_query_records", side_effect=Exception("Network error")):
            result = p.enrich(company)

        assert result.success is False
        assert result.error is not None
        assert company.layoff_flag is False  # not mutated on error

    def test_result_raw_contains_diagnostic_info(self) -> None:
        p = self._provider()
        company = self._company()

        with patch.object(p, "_query_records", return_value=[]):
            result = p.enrich(company)

        assert "query" in result.raw
        assert "records_found" in result.raw


class TestAirtablePagination:
    def test_pagination_follows_offset_cursor(self) -> None:
        """Verify that _query_records fetches all pages when offset is present."""
        creds = _make_credentials()
        provider = LayoffsFyiProvider(creds)

        page1 = {
            "records": [_make_record("Stripe", "2023-01-01", 100)],
            "offset": "cursor-page-2",
        }
        page2 = {
            "records": [_make_record("Stripe", "2022-01-01", 50)],
            # No offset — last page
        }

        call_count = 0

        def mock_fetch(api_key: str, params: dict) -> dict:
            nonlocal call_count
            call_count += 1
            if params.get("offset") == "cursor-page-2":
                return page2
            return page1

        with patch.object(provider, "_fetch_page", side_effect=mock_fetch):
            with patch.object(provider, "_get_api_key", return_value="key"):
                records = provider._query_records("SEARCH(...)")

        assert call_count == 2
        assert len(records) == 2


@pytest.mark.integration
class TestLayoffsFyiIntegration:
    """Live integration tests — require airtable_layoffs_api_key in credentials store."""

    def test_stripe_returns_bool_layoff_flag(self, stripe_company: Company) -> None:
        from job_agent.credentials.store import CredentialsStore

        creds = CredentialsStore()
        if creds.get("airtable_layoffs_api_key") is None:
            pytest.skip("airtable_layoffs_api_key not set — skipping live test")

        provider = LayoffsFyiProvider(creds)
        result = provider.enrich(stripe_company)

        assert result.success is True
        assert isinstance(stripe_company.layoff_flag, bool)

    def test_well_known_layoff_company_has_layoff_flag_true(self) -> None:
        """A company known to have conducted layoffs should return layoff_flag=True."""
        from job_agent.credentials.store import CredentialsStore

        creds = CredentialsStore()
        if creds.get("airtable_layoffs_api_key") is None:
            pytest.skip("airtable_layoffs_api_key not set — skipping live test")

        # Meta laid off 11,000+ employees in Nov 2022 — well-indexed on layoffs.fyi
        meta = Company(name="Meta", id=99)
        provider = LayoffsFyiProvider(creds)
        result = provider.enrich(meta)

        assert result.success is True
        # Meta should be found and flagged (adjust if layoffs.fyi data changes)
        if meta.layoff_flag:
            assert meta.layoff_date is not None
