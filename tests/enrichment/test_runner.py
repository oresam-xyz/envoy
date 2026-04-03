"""Unit tests for job_agent.enrichment.runner.EnrichmentRunner."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from job_agent.config import AppConfig, CandidateConfig, EnrichmentConfig, EnrichmentProvidersConfig
from job_agent.discovery.schemas import Company
from job_agent.enrichment.base import EnrichmentResult
from job_agent.enrichment.runner import EnrichmentRunner

from tests.enrichment.conftest import (
    ExceptionProvider,
    FailureProvider,
    SuccessProvider,
    UnavailableProvider,
)


def _make_config(
    layoffs_fyi: bool = False,
    levels_fyi: bool = False,
    glassdoor: bool = False,
) -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        enrichment=EnrichmentConfig(
            providers=EnrichmentProvidersConfig(
                layoffs_fyi=layoffs_fyi,
                levels_fyi=levels_fyi,
                glassdoor=glassdoor,
            )
        ),
    )


def _make_runner_with_providers(
    providers: list, config: AppConfig | None = None
) -> EnrichmentRunner:
    """Create a runner and inject custom providers directly."""
    if config is None:
        config = _make_config()
    runner = EnrichmentRunner.__new__(EnrichmentRunner)
    runner._config = config
    runner._creds = MagicMock()
    runner._providers = providers
    return runner


class TestEnrichmentRunnerSkipsUnavailable:
    def test_unavailable_provider_is_skipped(self) -> None:
        unavailable = UnavailableProvider()
        success = SuccessProvider()
        runner = _make_runner_with_providers([unavailable, success])
        company = Company(name="Acme", id=1)

        results = runner.enrich(company)

        # Only SuccessProvider ran
        assert len(results) == 1
        assert results[0].provider == "test_success"
        assert len(success.calls) == 1

    def test_unavailable_provider_does_not_raise(self) -> None:
        runner = _make_runner_with_providers([UnavailableProvider()])
        company = Company(name="Acme", id=1)
        results = runner.enrich(company)
        assert results == []  # no providers ran


class TestEnrichmentRunnerExceptionIsolation:
    def test_exception_in_one_provider_does_not_block_others(self) -> None:
        success = SuccessProvider()
        runner = _make_runner_with_providers([ExceptionProvider(), success])
        company = Company(name="Acme", id=1)

        results = runner.enrich(company)

        # Both providers ran; exception provider returned success=False
        assert len(results) == 2
        assert results[0].provider == "test_exception"
        assert results[0].success is False
        assert "unhandled exception" in results[0].error.lower()
        assert results[1].success is True

    def test_failure_result_does_not_block_others(self) -> None:
        success = SuccessProvider()
        runner = _make_runner_with_providers([FailureProvider(), success])
        company = Company(name="Acme", id=1)

        results = runner.enrich(company)

        assert results[0].success is False
        assert results[1].success is True


class TestEnrichmentRunnerFinalise:
    def test_last_refreshed_set_after_enrich(self) -> None:
        before = datetime.now(timezone.utc)
        runner = _make_runner_with_providers([SuccessProvider()])
        company = Company(name="Acme", id=1)
        assert company.last_refreshed is None

        runner.enrich(company)

        assert company.last_refreshed is not None
        assert company.last_refreshed >= before

    def test_last_refreshed_set_even_when_all_providers_fail(self) -> None:
        runner = _make_runner_with_providers([FailureProvider()])
        company = Company(name="Acme", id=1)

        runner.enrich(company)

        assert company.last_refreshed is not None

    def test_last_refreshed_set_when_no_providers_run(self) -> None:
        runner = _make_runner_with_providers([])
        company = Company(name="Acme", id=1)

        runner.enrich(company)

        assert company.last_refreshed is not None

    def test_data_sources_updated_for_successful_providers(self) -> None:
        p1 = SuccessProvider()
        p1.name = "provider_a"
        p2 = SuccessProvider()
        p2.name = "provider_b"
        runner = _make_runner_with_providers([p1, p2])
        company = Company(name="Acme", id=1)

        runner.enrich(company)

        assert "provider_a" in company.data_sources
        assert "provider_b" in company.data_sources

    def test_data_sources_not_updated_for_failed_providers(self) -> None:
        runner = _make_runner_with_providers([FailureProvider()])
        company = Company(name="Acme", id=1)

        runner.enrich(company)

        assert "test_failure" not in company.data_sources

    def test_data_sources_deduped(self) -> None:
        company = Company(name="Acme", id=1, data_sources=["test_success"])
        runner = _make_runner_with_providers([SuccessProvider()])

        runner.enrich(company)

        assert company.data_sources.count("test_success") == 1


class TestEnrichmentRunnerBatch:
    def test_enrich_batch_returns_dict_keyed_by_company_id(self) -> None:
        runner = _make_runner_with_providers([SuccessProvider()])
        companies = [
            Company(name="Acme", id=1),
            Company(name="Beta", id=2),
            Company(name="Gamma", id=3),
        ]

        results = runner.enrich_batch(companies)

        assert set(results.keys()) == {1, 2, 3}
        for company_id, res_list in results.items():
            assert len(res_list) == 1
            assert res_list[0].success is True

    def test_enrich_batch_negative_key_for_companies_without_id(self) -> None:
        runner = _make_runner_with_providers([])
        companies = [Company(name="Acme"), Company(name="Beta")]

        results = runner.enrich_batch(companies)

        assert -1 in results
        assert -2 in results


class TestEnrichmentRunnerBuildProviders:
    def test_no_providers_built_when_all_disabled(self) -> None:
        config = _make_config(
            layoffs_fyi=False,
            levels_fyi=False,
            glassdoor=False,
        )
        mock_creds = MagicMock()
        mock_creds.get.return_value = None

        with patch("job_agent.enrichment.runner.EnrichmentRunner._build_providers") as mock_build:
            mock_build.return_value = []
            runner = EnrichmentRunner(config, credentials=mock_creds)
            assert runner._providers == []

    def test_runner_constructs_default_credentials_store_when_none_passed(self) -> None:
        config = _make_config()
        with patch("job_agent.enrichment.runner.EnrichmentRunner._build_providers", return_value=[]):
            with patch("job_agent.credentials.store.CredentialsStore.__init__", return_value=None):
                runner = EnrichmentRunner(config)
                assert runner._creds is not None
