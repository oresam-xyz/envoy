"""Unit tests for job_agent.enrichment.base."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from job_agent.enrichment.base import BaseEnrichmentProvider, EnrichmentResult


class TestEnrichmentResult:
    def test_required_fields(self) -> None:
        result = EnrichmentResult(provider="test", success=True)
        assert result.provider == "test"
        assert result.success is True
        assert result.fields_updated == []
        assert result.error is None
        assert result.duration_ms == 0
        assert result.raw == {}
        assert result.company_id is None

    def test_all_fields(self) -> None:
        result = EnrichmentResult(
            provider="glassdoor",
            company_id=42,
            success=False,
            fields_updated=["glassdoor_rating"],
            error="HTTP 403",
            duration_ms=1500,
            raw={"url": "https://glassdoor.com/..."},
        )
        assert result.company_id == 42
        assert result.error == "HTTP 403"
        assert result.duration_ms == 1500
        assert result.raw["url"] == "https://glassdoor.com/..."

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            EnrichmentResult(provider="test", success=True, unknown_field="boom")  # type: ignore[call-arg]

    def test_model_dump_round_trips(self) -> None:
        result = EnrichmentResult(
            provider="levels_fyi",
            company_id=1,
            success=True,
            fields_updated=["eng_salary_p50"],
            duration_ms=200,
            raw={"api_url": "https://levels.fyi/api"},
        )
        data = result.model_dump(mode="json")
        assert data["provider"] == "levels_fyi"
        assert data["duration_ms"] == 200
        assert isinstance(data["fields_updated"], list)

    def test_duration_ms_must_be_int(self) -> None:
        with pytest.raises(ValidationError):
            EnrichmentResult(provider="test", success=True, duration_ms="fast")  # type: ignore[arg-type]

    def test_fields_updated_defaults_to_empty_list(self) -> None:
        r = EnrichmentResult(provider="x", success=True)
        # Mutating the default should not share state between instances
        r.fields_updated.append("foo")
        r2 = EnrichmentResult(provider="y", success=True)
        assert r2.fields_updated == []


class TestBaseEnrichmentProvider:
    def test_is_available_no_credentials_required(self) -> None:
        from tests.enrichment.conftest import SuccessProvider
        p = SuccessProvider()
        assert p.is_available() is True

    def test_is_available_credentials_required_but_absent(self) -> None:
        from tests.enrichment.conftest import UnavailableProvider
        p = UnavailableProvider()
        assert p.is_available() is False

    def test_is_available_credentials_required_and_present(self) -> None:
        from job_agent.enrichment.base import BaseEnrichmentProvider, EnrichmentResult
        from job_agent.discovery.schemas import Company

        class CredentialsProvider(BaseEnrichmentProvider):
            name = "credentialed"
            fields = []

            def requires_credentials(self) -> bool:
                return True

            def _check_credentials(self) -> bool:
                return True  # simulate credentials present

            def enrich(self, company: Company) -> EnrichmentResult:
                return EnrichmentResult(provider=self.name, success=True)

        p = CredentialsProvider()
        assert p.is_available() is True

    def test_default_check_credentials_returns_false(self) -> None:
        from job_agent.enrichment.base import BaseEnrichmentProvider, EnrichmentResult
        from job_agent.discovery.schemas import Company

        class MinimalProvider(BaseEnrichmentProvider):
            name = "minimal"
            fields = []

            def requires_credentials(self) -> bool:
                return True

            def enrich(self, company: Company) -> EnrichmentResult:
                return EnrichmentResult(provider=self.name, success=True)

        p = MinimalProvider()
        assert p._check_credentials() is False
        assert p.is_available() is False
