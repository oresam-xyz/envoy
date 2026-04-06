"""Tests for the discovery runner and adapter registry."""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

import envoy.discovery.adapters  # noqa: F401 — ensure registry is populated
from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig, DiscoverySourcesConfig
from envoy.discovery.base import _REGISTRY, BaseDiscoveryAdapter, get_enabled_adapters, register
from envoy.discovery.run import run_discovery
from envoy.discovery.schemas import Job


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def all_disabled_config():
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


@pytest.fixture
def all_enabled_config():
    return AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=True,
                remotive=True,
                hn_who_is_hiring=True,
                greenhouse=True,
                lever=True,
                jobspy=True,
            )
        ),
    )


@pytest.fixture
def only_remoteok_config():
    return AppConfig(
        candidate=CandidateConfig(roles=["Engineer"]),
        discovery=DiscoveryConfig(
            sources=DiscoverySourcesConfig(
                remoteok=True,
                remotive=False,
                hn_who_is_hiring=False,
                greenhouse=False,
                lever=False,
                jobspy=False,
            )
        ),
    )


# ---------------------------------------------------------------------------
# Runner — empty results
# ---------------------------------------------------------------------------


def test_runner_all_disabled_returns_zero_summary(migrated_db, all_disabled_config):
    summary = run_discovery(all_disabled_config, migrated_db)
    assert summary == {
        "discovered": 0,
        "new": 0,
        "duplicates": 0,
        "companies_created": 0,
        "companies_updated": 0,
        "errors": 0,
    }


def test_runner_all_stubs_return_zero_summary(migrated_db, all_enabled_config):
    from envoy.discovery.adapters.remoteok import RemoteOKAdapter
    from envoy.discovery.adapters.remotive import RemotiveAdapter

    with patch.object(RemoteOKAdapter, "fetch", lambda self: []):
        with patch.object(RemotiveAdapter, "fetch", lambda self: []):
            summary = run_discovery(all_enabled_config, migrated_db)
    assert summary["discovered"] == 0
    assert summary["new"] == 0
    assert summary["errors"] == 0


# ---------------------------------------------------------------------------
# Runner — error isolation
# ---------------------------------------------------------------------------


def test_runner_one_adapter_raises_continues_others(migrated_db, all_enabled_config, caplog):
    from envoy.discovery.adapters.remoteok import RemoteOKAdapter
    from envoy.discovery.adapters.remotive import RemotiveAdapter

    def bad_fetch(self):
        raise RuntimeError("simulated network error")

    with patch.object(RemoteOKAdapter, "fetch", bad_fetch):
        with patch.object(RemotiveAdapter, "fetch", lambda self: []):
            with caplog.at_level(logging.ERROR, logger="envoy.discovery.run"):
                summary = run_discovery(all_enabled_config, migrated_db)

    assert summary["errors"] == 1
    # Other 5 adapters ran without error
    assert summary["discovered"] == 0  # remaining adapters are stubs returning []


def test_runner_failed_adapter_name_logged(migrated_db, all_enabled_config, caplog):
    from envoy.discovery.adapters.remoteok import RemoteOKAdapter
    from envoy.discovery.adapters.remotive import RemotiveAdapter

    def bad_fetch(self):
        raise RuntimeError("boom")

    with patch.object(RemoteOKAdapter, "fetch", bad_fetch):
        with patch.object(RemotiveAdapter, "fetch", lambda self: []):
            with caplog.at_level(logging.ERROR, logger="envoy.discovery.run"):
                run_discovery(all_enabled_config, migrated_db)

    assert "remoteok" in caplog.text


# ---------------------------------------------------------------------------
# get_enabled_adapters
# ---------------------------------------------------------------------------


def test_get_enabled_adapters_respects_config(only_remoteok_config):
    from envoy.discovery.adapters.remoteok import RemoteOKAdapter

    primaries, secondaries = get_enabled_adapters(only_remoteok_config)
    assert len(primaries) == 1
    assert len(secondaries) == 0
    assert isinstance(primaries[0], RemoteOKAdapter)


def test_get_enabled_adapters_unknown_source_logs_warning(all_enabled_config, caplog):
    from unittest.mock import MagicMock
    mock_db = MagicMock()
    # Temporarily remove an adapter from the registry to simulate an unknown source
    original = _REGISTRY.pop("remoteok", None)
    try:
        with caplog.at_level(logging.WARNING, logger="envoy.discovery.base"):
            primaries, secondaries = get_enabled_adapters(all_enabled_config, db=mock_db)
        assert "remoteok" in caplog.text
        # 6 enabled (remoteok, remotive, hn_who_is_hiring, greenhouse, lever, jobspy)
        # minus 1 missing (remoteok) = 5 total
        assert len(primaries) + len(secondaries) == 5
        # greenhouse and lever are secondary
        assert len(secondaries) == 2
    finally:
        if original is not None:
            _REGISTRY["remoteok"] = original
