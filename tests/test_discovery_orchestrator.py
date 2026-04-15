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
        candidate=CandidateConfig(role_types=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
            )
        ),
    )


def only_remotive_config() -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(role_types=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remotive=True,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
            )
        ),
    )


def make_job(n: int = 0) -> Job:
    return Job(
        external_id=f"ext-{n}",
        source="remotive",
        title="Software Engineer",
        company_name=f"Company {n}",
        description="desc",
        apply_url=f"https://example.com/jobs/{n}",
        url=f"https://example.com/jobs/{n}",
    )


def zero_handler_result(source: str = "remotive") -> HandlerResult:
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
    config = only_remotive_config()
    jobs = [make_job(i) for i in range(3)]

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = HandlerResult(
        source="remotive",
        total=3,
        new=3,
        duplicates=0,
        filtered=0,
        companies_created=3,
        companies_updated=0,
    )

    from envoy.discovery.adapters.remotive import RemotiveAdapter

    with patch.object(RemotiveAdapter, "fetch", return_value=jobs):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    mock_handler.process.assert_called_once_with(jobs, source="remotive", skip_enrichment=False)
    assert summary.discovered == 3
    assert summary.new == 3
    assert summary.companies_created == 3
    assert summary.adapter_errors == {}


# ---------------------------------------------------------------------------
# Adapter raising exception
# ---------------------------------------------------------------------------


def test_run_adapter_exception_is_recorded(migrated_db):
    config = only_remotive_config()
    mock_handler = MagicMock(spec=DiscoveryHandler)

    from envoy.discovery.adapters.remotive import RemotiveAdapter

    with patch.object(RemotiveAdapter, "fetch", side_effect=RuntimeError("network error")):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert "remotive" in summary.adapter_errors
    assert "network error" in summary.adapter_errors["remotive"]
    assert summary.discovered == 0
    mock_handler.process.assert_not_called()


def test_run_adapter_exception_does_not_stop_others(migrated_db):
    """When one adapter fails, remaining adapters must still run."""
    config = AppConfig(
        candidate=CandidateConfig(role_types=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remotive=True,
                careerjunction=True,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
            )
        ),
    )
    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    from envoy.discovery.adapters.remotive import RemotiveAdapter
    from envoy.discovery.adapters.careerjunction import CareerJunctionAdapter

    with (
        patch.object(RemotiveAdapter, "fetch", side_effect=RuntimeError("fail")),
        patch.object(CareerJunctionAdapter, "fetch", return_value=[]),
    ):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert len(summary.adapter_errors) == 1
    assert "remotive" in summary.adapter_errors
    # CareerJunction still ran (handler was called with empty list)
    mock_handler.process.assert_called_once()


# ---------------------------------------------------------------------------
# Aggregation across multiple adapters
# ---------------------------------------------------------------------------


def test_run_aggregates_handler_results(migrated_db):
    config = AppConfig(
        candidate=CandidateConfig(role_types=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remotive=True,
                careerjunction=True,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
            )
        ),
    )

    result_a = HandlerResult("remotive", total=5, new=3, duplicates=2, filtered=0,
                             companies_created=2, companies_updated=1)
    result_b = HandlerResult("careerjunction", total=4, new=2, duplicates=1, filtered=1,
                             companies_created=1, companies_updated=1)

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.side_effect = [result_a, result_b]

    from envoy.discovery.adapters.remotive import RemotiveAdapter
    from envoy.discovery.adapters.careerjunction import CareerJunctionAdapter

    with (
        patch.object(RemotiveAdapter, "fetch", return_value=[make_job(i) for i in range(5)]),
        patch.object(CareerJunctionAdapter, "fetch", return_value=[make_job(i + 10) for i in range(4)]),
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
        candidate=CandidateConfig(role_types=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remotive=True,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                careerjunction=True,
                pnet=True,
            )
        ),
    )

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    from envoy.discovery.adapters.remotive import RemotiveAdapter
    from envoy.discovery.adapters.careerjunction import CareerJunctionAdapter
    from envoy.discovery.adapters.pnet import PNetAdapter

    with (
        patch.object(RemotiveAdapter, "fetch", side_effect=RuntimeError("remotive down")),
        patch.object(PNetAdapter, "fetch", side_effect=RuntimeError("pnet down")),
        patch.object(CareerJunctionAdapter, "fetch", return_value=[make_job(0)]),
    ):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert len(summary.adapter_errors) == 2
    assert "remotive" in summary.adapter_errors
    assert "pnet" in summary.adapter_errors
    mock_handler.process.assert_called_once()


# ------------------------------------------------------------------
# Rate limiter — 429/503 backoff
# ------------------------------------------------------------------

def test_http_429_triggers_backoff(migrated_db):
    """An adapter that raises an httpx 429 response error should be marked backed-off."""
    import httpx
    from envoy.config import LimitsConfig

    config = only_remotive_config()
    config.limits = LimitsConfig(board_rate_limits={"remotive": 0.0})

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    # Build a realistic httpx.HTTPStatusError with status_code=429
    request = httpx.Request("GET", "https://remotive.com/api/remote-jobs")
    response = httpx.Response(429, request=request)
    exc_429 = httpx.HTTPStatusError("429 Too Many Requests", request=request, response=response)

    from envoy.discovery.adapters.remotive import RemotiveAdapter

    with patch.object(RemotiveAdapter, "fetch", side_effect=exc_429):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert "remotive" in summary.adapter_errors
    assert orchestrator._rate_limiter.is_backed_off("remotive")


def test_backed_off_adapter_is_skipped(migrated_db):
    """An adapter already in backoff must be skipped without being submitted to the pool."""
    from envoy.config import LimitsConfig

    config = only_remotive_config()
    config.limits = LimitsConfig(board_rate_limits={"remotive": 0.0})

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    from envoy.discovery.adapters.remotive import RemotiveAdapter

    with patch.object(RemotiveAdapter, "fetch", return_value=[make_job(0)]) as mock_fetch:
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        # Pre-mark remotive as backed off
        orchestrator._rate_limiter.back_off("remotive", 300)
        summary = orchestrator.run()

    mock_fetch.assert_not_called()
    assert "remotive" in summary.adapter_errors
    assert "backed off" in summary.adapter_errors["remotive"]


def test_non_rate_limit_error_does_not_trigger_backoff(migrated_db):
    """A generic RuntimeError must not set the rate-limit backoff."""
    from envoy.config import LimitsConfig

    config = only_remotive_config()
    config.limits = LimitsConfig(board_rate_limits={"remotive": 0.0})

    mock_handler = MagicMock(spec=DiscoveryHandler)
    mock_handler.process.return_value = zero_handler_result()

    from envoy.discovery.adapters.remotive import RemotiveAdapter

    with patch.object(RemotiveAdapter, "fetch", side_effect=RuntimeError("network error")):
        orchestrator = DiscoveryOrchestrator(config, migrated_db, mock_handler)
        summary = orchestrator.run()

    assert "remotive" in summary.adapter_errors
    assert not orchestrator._rate_limiter.is_backed_off("remotive")
