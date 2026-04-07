"""Tests for DiscoveryOrchestrator."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import envoy.discovery.adapters  # noqa: F401 — populate registry
from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig, DiscoverySourcesConfig
from envoy.discovery.handler import DiscoveryHandler, HandlerResult
from envoy.discovery.orchestrator import DiscoveryOrchestrator
from envoy.discovery.schemas import Job


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def all_disabled_config() -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=False,
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                jobspy=False,
            )
        ),
    )


def only_jobspy_config() -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=False,
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                jobspy=True,
            )
        ),
    )


def make_job(n: int = 0) -> Job:
    return Job(
        external_id=f"ext-{n}",
        source="jobspy_indeed",
        title="Software Engineer",
        company_name=f"Company {n}",
        description="desc",
        apply_url=f"https://example.com/jobs/{n}",
        url=f"https://example.com/jobs/{n}",
    )


def zero_handler_result(source: str = "jobspy") -> HandlerResult:
    return HandlerResult(
        source=source,
        total=0,
        new=0,
        duplicates=0,
        filtered=0,
        companies_created=0,
        companies_updated=0,
    )


# ---------------------------------------------------------------------------
# No adapters
# ---------------------------------------------------------------------------


def test_run_no_adapters_returns_zero_summary(migrated_db):
    config = all_disabled_config()
    handler = MagicMock(spec=DiscoveryHandler)
    orchestrator = DiscoveryOrchestrator(config, migrated_db, handler)
    summary = orchestrator.run()
    assert summary.discovered == 0
    assert summary.new == 0
    assert summary.duplicates == 0
    assert summary.companies_created == 0
    assert summary.companies_updated == 0
    assert summary.adapter_errors == {}
    handler.process.assert_not_called()


# ---------------------------------------------------------------------------
# Single adapter returning jobs
# ---------------------------------------------------------------------------


def test_run_one_adapter_passes_jobs_to_handler(migrated_db):
    config = only_jobspy_config()
    jobs = [make_job(i) for i in range(3)]

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = HandlerResult(
        source="jobspy",
        total=3,
        new=3,
        duplicates=0,
        filtered=0,
        companies_created=3,
        companies_updated=0,
    )

    from envoy.discovery.adapters.jobspy import JobSpyAdapter

    with patch.object(JobSpyAdapter, "fetch", return_value=jobs):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    mock_handler.process.assert_called_once_with(jobs, source="jobspy", skip_enrichment=False)
    assert summary.discovered == 3
    assert summary.new == 3
    assert summary.companies_created == 3
    assert summary.adapter_errors == {}


# ---------------------------------------------------------------------------
# Adapter raising exception
# ---------------------------------------------------------------------------


def test_run_adapter_exception_is_recorded(migrated_db):
    config = only_jobspy_config()
    mock_handler = MagicMock(spec=DiscoveryHandler)

    from envoy.discovery.adapters.jobspy import JobSpyAdapter

    with patch.object(JobSpyAdapter, "fetch", side_effect=RuntimeError("network error")):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert "jobspy" in summary.adapter_errors
    assert "network error" in summary.adapter_errors["jobspy"]
    assert summary.discovered == 0
    mock_handler.process.assert_not_called()


def test_run_adapter_exception_does_not_stop_others(migrated_db):
    """When one adapter fails, remaining adapters must still run."""
    config = AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=True,
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                jobspy=True,
            )
        ),
    )
    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    from envoy.discovery.adapters.remoteok import RemoteOKAdapter
    from envoy.discovery.adapters.jobspy import JobSpyAdapter

    with (
        patch.object(RemoteOKAdapter, "fetch", side_effect=RuntimeError("fail")),
        patch.object(JobSpyAdapter, "fetch", return_value=[]),
    ):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert len(summary.adapter_errors) == 1
    assert "remoteok" in summary.adapter_errors
    # JobSpy still ran (handler was called with empty list)
    mock_handler.process.assert_called_once()


# ---------------------------------------------------------------------------
# Aggregation across multiple adapters
# ---------------------------------------------------------------------------


def test_run_aggregates_handler_results(migrated_db):
    config = AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=True,
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                jobspy=True,
            )
        ),
    )

    result_a = HandlerResult("remoteok", total=5, new=3, duplicates=2, filtered=0,
                             companies_created=2, companies_updated=1)
    result_b = HandlerResult("jobspy", total=4, new=2, duplicates=1, filtered=1,
                             companies_created=1, companies_updated=1)

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.side_effect = [result_a, result_b]

    from envoy.discovery.adapters.remoteok import RemoteOKAdapter
    from envoy.discovery.adapters.jobspy import JobSpyAdapter

    with (
        patch.object(RemoteOKAdapter, "fetch", return_value=[make_job(i) for i in range(5)]),
        patch.object(JobSpyAdapter, "fetch", return_value=[make_job(i + 10) for i in range(4)]),
    ):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert summary.discovered == 9   # 5 + 4
    assert summary.new == 5          # 3 + 2
    assert summary.duplicates == 3   # 2 + 1
    assert summary.companies_created == 3  # 2 + 1
    assert summary.companies_updated == 2  # 1 + 1
    assert summary.adapter_errors == {}


# ---------------------------------------------------------------------------
# Parallel fetch isolation
# ---------------------------------------------------------------------------


def test_parallel_fetch_isolates_per_adapter_errors(migrated_db):
    """Two failing adapters + one succeeding: errors isolated, handler called once."""
    config = AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=True,
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                jobspy=True,
                careerjunction=True,
            )
        ),
    )

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    from envoy.discovery.adapters.remoteok import RemoteOKAdapter
    from envoy.discovery.adapters.jobspy import JobSpyAdapter
    from envoy.discovery.adapters.careerjunction import CareerJunctionAdapter

    with (
        patch.object(RemoteOKAdapter, "fetch", side_effect=RuntimeError("remoteok down")),
        patch.object(JobSpyAdapter, "fetch", side_effect=RuntimeError("jobspy down")),
        patch.object(CareerJunctionAdapter, "fetch", return_value=[make_job(0)]),
    ):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert len(summary.adapter_errors) == 2
    assert "remoteok" in summary.adapter_errors
    assert "jobspy" in summary.adapter_errors
    mock_handler.process.assert_called_once()
