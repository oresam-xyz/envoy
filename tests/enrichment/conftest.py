"""Shared fixtures for enrichment tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from job_agent.config import AppConfig, CandidateConfig, EnrichmentConfig, EnrichmentProvidersConfig
from job_agent.discovery.schemas import Company
from job_agent.enrichment.base import BaseEnrichmentProvider, EnrichmentResult


@pytest.fixture
def base_company() -> Company:
    """Minimal Company fixture for enrichment tests."""
    return Company(name="Acme Corp", domain="acme.com", id=1)


@pytest.fixture
def stripe_company() -> Company:
    """Stripe Company fixture for enrichment tests."""
    return Company(name="Stripe", domain="stripe.com", id=42)


@pytest.fixture
def enrichment_config() -> EnrichmentConfig:
    """Default EnrichmentConfig with all free providers enabled."""
    return EnrichmentConfig()


@pytest.fixture
def enrichment_config_all_disabled() -> EnrichmentConfig:
    """EnrichmentConfig with all providers disabled."""
    return EnrichmentConfig(
        providers=EnrichmentProvidersConfig(
            layoffs_fyi=False,
            levels_fyi=False,
            glassdoor=False,
        )
    )


@pytest.fixture
def app_config(enrichment_config: EnrichmentConfig) -> AppConfig:
    """AppConfig with enrichment enabled."""
    return AppConfig(
        candidate=CandidateConfig(roles=["Software Engineer"]),
        enrichment=enrichment_config,
    )


@pytest.fixture
def app_config_no_enrichment(enrichment_config_all_disabled: EnrichmentConfig) -> AppConfig:
    """AppConfig with all enrichment disabled."""
    return AppConfig(
        candidate=CandidateConfig(roles=["Software Engineer"]),
        enrichment=enrichment_config_all_disabled,
    )


@pytest.fixture
def mock_credentials() -> MagicMock:
    """CredentialsStore mock that returns None for all keys by default."""
    store = MagicMock()
    store.get.return_value = None
    return mock_credentials_with_values({})


def mock_credentials_with_values(values: dict) -> MagicMock:
    """Create a CredentialsStore mock that returns specific values."""
    store = MagicMock()
    store.get.side_effect = lambda key: values.get(key)
    return store


class SuccessProvider(BaseEnrichmentProvider):
    """Test provider that always succeeds and records which companies it saw."""

    name = "test_success"
    fields = ["notes"]

    def __init__(self, field: str = "notes", value: str = "enriched") -> None:
        self._field = field
        self._value = value
        self.calls: list[Company] = []

    def requires_credentials(self) -> bool:
        return False

    def enrich(self, company: Company) -> EnrichmentResult:
        self.calls.append(company)
        setattr(company, self._field, self._value)
        return EnrichmentResult(
            provider=self.name,
            company_id=company.id,
            success=True,
            fields_updated=[self._field],
            duration_ms=1,
        )


class FailureProvider(BaseEnrichmentProvider):
    """Test provider that always returns success=False."""

    name = "test_failure"
    fields = []

    def requires_credentials(self) -> bool:
        return False

    def enrich(self, company: Company) -> EnrichmentResult:
        return EnrichmentResult(
            provider=self.name,
            company_id=company.id,
            success=False,
            error="deliberate test failure",
            duration_ms=1,
        )


class ExceptionProvider(BaseEnrichmentProvider):
    """Test provider that raises an unhandled exception."""

    name = "test_exception"
    fields = []

    def requires_credentials(self) -> bool:
        return False

    def enrich(self, company: Company) -> EnrichmentResult:
        raise RuntimeError("unhandled exception from test provider")


class UnavailableProvider(BaseEnrichmentProvider):
    """Test provider that requires credentials but never has them."""

    name = "test_unavailable"
    fields = []

    def requires_credentials(self) -> bool:
        return True

    def _check_credentials(self) -> bool:
        return False

    def enrich(self, company: Company) -> EnrichmentResult:
        raise AssertionError("enrich() should not be called on unavailable provider")
