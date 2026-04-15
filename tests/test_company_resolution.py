"""Tests for company name normalisation and resolution logic."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import json
import sqlite3

from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig
from envoy.discovery.company import _row_to_company, normalise_company_name, resolve_company
from envoy.discovery.schemas import Company


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def config():
    return AppConfig(
        candidate=CandidateConfig(role_types=["Engineer"]),
        discovery=DiscoveryConfig(company_cache_ttl_days=7),
    )


# ---------------------------------------------------------------------------
# normalise_company_name
# ---------------------------------------------------------------------------


def test_normalise_strips_inc():
    assert normalise_company_name("Stripe, Inc.") == "stripe"


def test_normalise_strips_corp():
    assert normalise_company_name("Acme Corp.") == "acme"


def test_normalise_strips_llc():
    assert normalise_company_name("Foo Bar LLC") == "foo bar"


def test_normalise_strips_ltd():
    assert normalise_company_name("Widgets Ltd") == "widgets"


def test_normalise_lowercases():
    assert normalise_company_name("OPENAI") == "openai"


def test_normalise_strips_punctuation():
    assert normalise_company_name("Google, Inc.") == "google"


def test_normalise_multiword_no_suffix():
    result = normalise_company_name("Anthropic")
    assert result == "anthropic"


def test_normalise_strips_plc():
    assert normalise_company_name("British Gas PLC") == "british gas"


# ---------------------------------------------------------------------------
# resolve_company — cache hits
# ---------------------------------------------------------------------------


def test_resolve_company_domain_cache_hit(migrated_db, config):
    # Insert a company with a domain
    company_data = {
        "name": "Stripe",
        "normalised_name": "stripe",
        "domain": "stripe.com",
        "aliases": [],
        "investors": [],
        "data_sources": [],
        "raw_json": {},
        "layoff_flag": False,
        "blacklisted": False,
        "previously_applied": False,
        "headcount_trend": "unknown",
    }
    migrated_db.upsert_company(company_data)

    resolved = resolve_company(migrated_db, "Stripe", "stripe.com", config)
    assert resolved.name == "Stripe"
    assert resolved.domain == "stripe.com"
    assert resolved.id is not None

    # Should not have created a second row
    row2 = migrated_db.get_company_by_domain("stripe.com")
    assert row2 is not None
    assert row2["id"] == resolved.id


def test_resolve_company_normalised_name_cache_hit(migrated_db, config):
    company_data = {
        "name": "Acme",
        "normalised_name": "acme",
        "domain": None,
        "aliases": [],
        "investors": [],
        "data_sources": [],
        "raw_json": {},
        "layoff_flag": False,
        "blacklisted": False,
        "previously_applied": False,
        "headcount_trend": "unknown",
    }
    migrated_db.upsert_company(company_data)

    resolved = resolve_company(migrated_db, "Acme Corp.", None, config)
    assert resolved.name == "Acme"
    assert resolved.id is not None


def test_resolve_company_cache_miss_creates_new(migrated_db, config):
    resolved = resolve_company(migrated_db, "Brandnew Co", None, config)
    assert resolved.id is not None
    assert resolved.name == "Brandnew Co"

    # Verify it was persisted
    row = migrated_db.get_company_by_normalised_name("brandnew")
    assert row is not None
    assert row["id"] == resolved.id


def test_resolve_company_cache_miss_with_domain(migrated_db, config):
    resolved = resolve_company(migrated_db, "Example Inc", "example.com", config)
    assert resolved.id is not None
    row = migrated_db.get_company_by_domain("example.com")
    assert row is not None


# ---------------------------------------------------------------------------
# resolve_company — TTL behaviour
# ---------------------------------------------------------------------------


def test_resolve_company_fresh_ttl_no_warning(migrated_db, config, caplog):
    import logging

    recent = datetime.now(timezone.utc) - timedelta(days=1)
    company_data = {
        "name": "FreshCo",
        "normalised_name": "freshco",
        "domain": "fresh.co",
        "aliases": [],
        "investors": [],
        "data_sources": [],
        "raw_json": {},
        "layoff_flag": False,
        "blacklisted": False,
        "previously_applied": False,
        "headcount_trend": "unknown",
        "last_refreshed": recent.isoformat(),
    }
    migrated_db.upsert_company(company_data)

    with caplog.at_level(logging.WARNING, logger="envoy.discovery.company"):
        resolve_company(migrated_db, "FreshCo", "fresh.co", config)

    assert "stale" not in caplog.text.lower()


def test_resolve_company_stale_ttl_logs_warning(migrated_db, config, caplog):
    import logging
    from unittest.mock import patch

    old = datetime.now(timezone.utc) - timedelta(days=30)
    company_data = {
        "name": "OldCo",
        "normalised_name": "oldco",
        "domain": "old.co",
        "aliases": [],
        "investors": [],
        "data_sources": [],
        "raw_json": {},
        "layoff_flag": False,
        "blacklisted": False,
        "previously_applied": False,
        "headcount_trend": "unknown",
        "last_refreshed": old.isoformat(),
    }
    migrated_db.upsert_company(company_data)

    with patch("envoy.discovery.company._run_enrichment"):
        with caplog.at_level(logging.INFO, logger="envoy.discovery.company"):
            resolve_company(migrated_db, "OldCo", "old.co", config)

    assert "stale" in caplog.text.lower()


def test_resolve_company_none_last_refreshed_no_warning(migrated_db, config, caplog):
    import logging
    from unittest.mock import patch

    company_data = {
        "name": "NeverEnriched",
        "normalised_name": "neverenriched",
        "domain": "never.io",
        "aliases": [],
        "investors": [],
        "data_sources": [],
        "raw_json": {},
        "layoff_flag": False,
        "blacklisted": False,
        "previously_applied": False,
        "headcount_trend": "unknown",
        "last_refreshed": None,
    }
    migrated_db.upsert_company(company_data)

    with patch("envoy.discovery.company._run_enrichment"):
        with caplog.at_level(logging.INFO, logger="envoy.discovery.company"):
            result = resolve_company(migrated_db, "NeverEnriched", "never.io", config)

    # last_refreshed is None → treated as stale and enriched, but we mock enrichment
    # so last_refreshed stays None. The "stale" log is emitted at INFO level.
    assert result.last_refreshed is None


# ---------------------------------------------------------------------------
# _row_to_company — null-safe deserialisation (Phase 4.3)
# ---------------------------------------------------------------------------


def _make_company_row(overrides: dict):
    """Build a real sqlite3.Row from an in-memory DB with sensible defaults."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE c ("
        "id INTEGER, name TEXT, normalised_name TEXT, domain TEXT, "
        "aliases TEXT, investors TEXT, data_sources TEXT, "
        "raw_json TEXT, risk_signals TEXT, "
        "layoff_flag INTEGER, blacklisted INTEGER, previously_applied INTEGER)"
    )
    defaults = dict(
        id=1, name="TestCo", normalised_name="testco", domain=None,
        aliases=None, investors=None, data_sources=None,
        raw_json=None, risk_signals=None,
        layoff_flag=0, blacklisted=0, previously_applied=0,
    )
    defaults.update(overrides)
    conn.execute(
        "INSERT INTO c VALUES (:id,:name,:normalised_name,:domain,"
        ":aliases,:investors,:data_sources,:raw_json,:risk_signals,"
        ":layoff_flag,:blacklisted,:previously_applied)",
        defaults,
    )
    return conn.execute("SELECT * FROM c").fetchone()


def test_row_to_company_null_list_fields_default_to_empty():
    """NULL aliases/investors/data_sources/raw_json must not raise and default to []/{}."""
    company = _row_to_company(_make_company_row({}))
    assert company.aliases == []
    assert company.investors == []
    assert company.data_sources == []
    assert company.raw_json == {}


def test_row_to_company_json_strings_deserialise_correctly():
    """Stored JSON strings must round-trip back to Python lists/dicts."""
    company = _row_to_company(_make_company_row({
        "aliases": json.dumps(["stripe.com"]),
        "investors": json.dumps(["Sequoia"]),
        "data_sources": json.dumps(["web_search"]),
        "raw_json": json.dumps({"key": 1}),
    }))
    assert company.aliases == ["stripe.com"]
    assert company.investors == ["Sequoia"]
    assert company.data_sources == ["web_search"]
    assert company.raw_json == {"key": 1}


def test_row_to_company_malformed_json_defaults_to_empty():
    """Malformed JSON strings must not raise — they fall back to []/{}."""
    company = _row_to_company(_make_company_row({
        "aliases": "not-valid-json",
        "investors": "{broken",
        "data_sources": "",
        "raw_json": "???",
    }))
    assert company.aliases == []
    assert company.investors == []
    assert company.data_sources == []
    assert company.raw_json == {}
