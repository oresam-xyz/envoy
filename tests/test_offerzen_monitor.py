"""Unit tests for OfferZen visibility monitor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from envoy.platforms.offerzen import OfferZenStatus, _parse_status, _COOLDOWN_DAYS


# ------------------------------------------------------------------
# _parse_status unit tests
# ------------------------------------------------------------------

_SAMPLE_INITIAL_STATE = {
    "candidate": {
        "id": "6488ab6838c50200c108659b",
        "slug": "samuel-oregan",
        "current_state": "post_live",
        "transitioned_at": "2026-04-06T00:03:08.830+02:00",
    },
    "dashboard_state": {
        "state": "post_live",
        "substate": "cooldown_period",
        "metadata": {"ta_info": {}},
    },
}


def test_parse_status_cooldown():
    status = _parse_status(_SAMPLE_INITIAL_STATE)

    assert status.state == "post_live"
    assert status.substate == "cooldown_period"
    assert status.is_live is False
    assert status.can_reapply is False


def test_parse_status_cooldown_until():
    status = _parse_status(_SAMPLE_INITIAL_STATE)

    assert status.transitioned_at is not None
    assert status.cooldown_until is not None

    expected = status.transitioned_at + timedelta(days=_COOLDOWN_DAYS)
    assert status.cooldown_until == expected


def test_parse_status_cooldown_date_is_april_20():
    status = _parse_status(_SAMPLE_INITIAL_STATE)

    assert status.cooldown_until is not None
    assert status.cooldown_until.date().isoformat() == "2026-04-20"


def test_parse_status_live():
    data = {
        "candidate": {"current_state": "live", "transitioned_at": "2026-03-01T10:00:00+00:00"},
        "dashboard_state": {"state": "live", "substate": None},
    }
    status = _parse_status(data)

    assert status.is_live is True
    assert status.can_reapply is False   # already live
    assert status.cooldown_until is None


def test_parse_status_submitted_for_review():
    data = {
        "candidate": {"current_state": "submitted_for_review", "transitioned_at": None},
        "dashboard_state": {"state": "submitted_for_review", "substate": None},
    }
    status = _parse_status(data)

    assert status.is_live is False
    assert status.can_reapply is False   # awaiting TA review


def test_parse_status_vacant_can_reapply():
    data = {
        "candidate": {"current_state": "vacant", "transitioned_at": "2026-04-20T00:00:00+00:00"},
        "dashboard_state": {"state": "vacant", "substate": None},
    }
    status = _parse_status(data)

    assert status.is_live is False
    assert status.can_reapply is True
    assert status.cooldown_until is None


def test_parse_status_post_live_cooldown_ended():
    """post_live with no cooldown_period substate means the cooldown has ended."""
    data = {
        "candidate": {"current_state": "post_live", "transitioned_at": "2026-04-20T00:00:00+00:00"},
        "dashboard_state": {"state": "post_live", "substate": None},
    }
    status = _parse_status(data)

    assert status.can_reapply is True
    assert status.cooldown_until is None


def test_parse_status_unknown_fallback():
    status = _parse_status({})

    assert status.state == "unknown"
    assert status.is_live is False
    assert status.can_reapply is False
    assert status.transitioned_at is None
    assert status.cooldown_until is None


def test_parse_status_transitioned_at_parsed():
    status = _parse_status(_SAMPLE_INITIAL_STATE)

    assert status.transitioned_at is not None
    assert status.transitioned_at.year == 2026
    assert status.transitioned_at.month == 4
    assert status.transitioned_at.day == 6


# ------------------------------------------------------------------
# Integration test
# ------------------------------------------------------------------

@pytest.mark.integration
def test_get_status_live():
    """
    Integration test: fetch real OfferZen status from the live site.
    Requires Chrome running on CDP port 9222 with an authenticated OfferZen session.
    """
    from envoy.config import load_config
    from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
    from envoy.database.migration import apply_migration
    from envoy.platforms.offerzen import OfferZenMonitor

    apply_migration(_DEFAULT_DB)

    with DatabaseTracker(_DEFAULT_DB) as db:
        try:
            config = load_config("config.yaml")
        except FileNotFoundError:
            pytest.skip("config.yaml not found")

        if not config.offerzen.slug:
            pytest.skip("offerzen.slug not configured")

        monitor = OfferZenMonitor(config, db, notifier=None)
        status = monitor.get_status()

        assert status.state in (
            "post_live", "vacant", "submitted_for_review", "live", "unknown"
        )
        assert isinstance(status.is_live, bool)
        assert isinstance(status.can_reapply, bool)

        print(f"\nOfferZen status: {status.state}/{status.substate}")
        print(f"  Live:         {status.is_live}")
        print(f"  Can reapply:  {status.can_reapply}")
        if status.cooldown_until:
            print(f"  Cooldown until: {status.cooldown_until.date()}")
