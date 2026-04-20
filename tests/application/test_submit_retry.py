"""Unit tests for Phase 4h.5 — ApplicationRunner retry backoff logic."""

from __future__ import annotations

from unittest.mock import MagicMock, call, patch

import pytest

from envoy.application.runner import ApplicationRunner
from envoy.ats.base import ATSBlockedError, ATSMaintenanceError
from envoy.ats.schemas import ApplicationResult


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _make_runner(attempt_count: int = 0, notifier=None):
    """Return an ApplicationRunner with a mocked DB and optional notifier."""
    db = MagicMock()
    db.get_submit_attempt_count.return_value = attempt_count
    # increment_submit_attempt returns attempt_count + 1 (simulates one more failure)
    db.increment_submit_attempt.side_effect = lambda app_id, backoff: attempt_count + 1
    db.get_settings.return_value = {}
    runner = ApplicationRunner(
        db=db,
        candidate=MagicMock(),
        adapters=[],
        notifier=notifier,
    )
    return runner, db


def _job(**kwargs):
    defaults = {"title": "SWE", "company": "Acme", "ats_type": "email", "apply_url": "mailto:jobs@acme.com"}
    defaults.update(kwargs)
    return defaults


# ------------------------------------------------------------------
# _handle_submit_failure — backoff schedule
# ------------------------------------------------------------------

def test_handle_failure_attempt1_returns_awaiting_approval():
    runner, db = _make_runner(attempt_count=0)
    result = runner._handle_submit_failure(1, _job(), "exception")
    assert result == "awaiting_approval"


def test_handle_failure_attempt4_returns_awaiting_approval():
    # count=3 → new_count=4, still below cap
    runner, db = _make_runner(attempt_count=3)
    result = runner._handle_submit_failure(1, _job(), "exception")
    assert result == "awaiting_approval"


def test_handle_failure_at_cap_returns_submit_failed():
    # count=4 → new_count=5, hits cap
    runner, db = _make_runner(attempt_count=4)
    db.increment_submit_attempt.return_value = 5
    result = runner._handle_submit_failure(1, _job(), "exception")
    assert result == "submit_failed"


def test_handle_failure_backoff_attempt1_is_15min():
    runner, db = _make_runner(attempt_count=0)
    runner._handle_submit_failure(1, _job(), "err")
    db.increment_submit_attempt.assert_called_once_with(1, 15)


def test_handle_failure_backoff_attempt2_is_60min():
    runner, db = _make_runner(attempt_count=1)
    runner._handle_submit_failure(1, _job(), "err")
    db.increment_submit_attempt.assert_called_once_with(1, 60)


def test_handle_failure_backoff_attempt3_is_240min():
    runner, db = _make_runner(attempt_count=2)
    runner._handle_submit_failure(1, _job(), "err")
    db.increment_submit_attempt.assert_called_once_with(1, 240)


def test_handle_failure_backoff_attempt4_is_1440min():
    runner, db = _make_runner(attempt_count=3)
    runner._handle_submit_failure(1, _job(), "err")
    db.increment_submit_attempt.assert_called_once_with(1, 1440)


def test_handle_failure_maintenance_uses_fixed_30min():
    runner, db = _make_runner(attempt_count=0)
    runner._handle_submit_failure(1, _job(), "maintenance", maintenance=True)
    db.increment_submit_attempt.assert_called_once_with(1, 30)


def test_handle_failure_maintenance_ignores_attempt_count_for_backoff():
    # Even at attempt 3, maintenance always uses 30 min
    runner, db = _make_runner(attempt_count=3)
    runner._handle_submit_failure(1, _job(), "maintenance", maintenance=True)
    db.increment_submit_attempt.assert_called_once_with(1, 30)


def test_handle_failure_maintenance_still_increments_count():
    runner, db = _make_runner(attempt_count=2)
    runner._handle_submit_failure(1, _job(), "maintenance", maintenance=True)
    db.increment_submit_attempt.assert_called_once()


# ------------------------------------------------------------------
# _handle_submit_failure — at cap: state transition, review item, Discord
# ------------------------------------------------------------------

def test_handle_failure_at_cap_transitions_state():
    runner, db = _make_runner(attempt_count=4)
    db.increment_submit_attempt.return_value = 5
    runner._handle_submit_failure(42, _job(), "ATSBlockedError")
    db.update_application_state.assert_called_once_with(42, "submit_failed")


def test_handle_failure_at_cap_creates_review_item():
    runner, db = _make_runner(attempt_count=4)
    db.increment_submit_attempt.return_value = 5
    runner._handle_submit_failure(42, _job(), "timeout")
    db.create_review_item.assert_called_once()
    args, kwargs = db.create_review_item.call_args
    assert args[0] == "submit_failed"
    assert kwargs["entity_id"] == 42
    assert kwargs["entity_table"] == "applications"
    payload = args[1]
    assert payload["app_id"] == 42
    assert payload["attempts"] == 5
    assert "timeout" in payload["reason"]


def test_handle_failure_at_cap_fires_discord():
    notifier = MagicMock()
    runner, db = _make_runner(attempt_count=4, notifier=notifier)
    db.increment_submit_attempt.return_value = 5
    runner._handle_submit_failure(42, _job(title="Dev", company="Corp"), "boom")
    notifier.notify.assert_called_once()
    category, subject, title, company = notifier.notify.call_args[0]
    assert category == "submit_failed"
    assert title == "Dev"
    assert company == "Corp"
    assert "max retries exceeded" in subject


def test_handle_failure_no_notifier_does_not_crash():
    runner, db = _make_runner(attempt_count=4, notifier=None)
    db.increment_submit_attempt.return_value = 5
    # Should not raise even with no notifier
    result = runner._handle_submit_failure(42, _job(), "err")
    assert result == "submit_failed"


def test_handle_failure_below_cap_no_state_transition():
    runner, db = _make_runner(attempt_count=0)
    runner._handle_submit_failure(1, _job(), "err")
    db.update_application_state.assert_not_called()


def test_handle_failure_below_cap_no_review_item():
    runner, db = _make_runner(attempt_count=0)
    runner._handle_submit_failure(1, _job(), "err")
    db.create_review_item.assert_not_called()


def test_handle_failure_below_cap_no_discord():
    notifier = MagicMock()
    runner, db = _make_runner(attempt_count=0, notifier=notifier)
    runner._handle_submit_failure(1, _job(), "err")
    notifier.notify.assert_not_called()


# ------------------------------------------------------------------
# submit_awaiting_approval — failure paths route through _handle_submit_failure
# ------------------------------------------------------------------

def _make_row(data: dict):
    """sqlite3.Row-like MagicMock with dict-style access."""
    row = MagicMock()
    row.__getitem__ = lambda self, k: data[k]
    row.keys = lambda: list(data.keys())
    return row


def _make_runner_for_sweep():
    """Runner wired for submit_awaiting_approval with a submittable adapter."""
    db = MagicMock()
    db.get_settings.return_value = {"limits.auto_submit_enabled": True}

    app_row = _make_row({
        "state": "awaiting_approval",
        "job_id": 7,
        "cover_letter": "cover",
        "submitted_form_json": '{"answers": []}',
        "tailored_cv_json": None,
        "agent_approved_at": "2026-01-01T00:00:00",
    })
    job_row = _make_row({
        "apply_url": "mailto:jobs@acme.com",
        "source": "mock_board",
        "ats_type": "email",
        "title": "SWE",
        "company": "Acme",
    })

    db.get_application.return_value = app_row
    db.get_job.return_value = job_row

    adapter = MagicMock()
    adapter.can_auto_submit = True
    adapter.get_form.return_value = MagicMock(questions=[], content_type="application")

    candidate = MagicMock()
    candidate.first_name = "Jane"
    candidate.last_name = "Doe"
    candidate.resume_path = ""
    candidate.photo_path = None
    candidate.linkedin_url = None

    runner = ApplicationRunner(
        db=db,
        candidate=candidate,
        adapters=[adapter],
        config=MagicMock(auto_submit_enabled=True),
    )
    runner._find_adapter = MagicMock(return_value=adapter)

    return runner, db, adapter


def test_sweep_routes_ats_blocked_to_failure_handler():
    runner, db, adapter = _make_runner_for_sweep()
    adapter.submit.side_effect = ATSBlockedError("cf challenge")

    with patch.object(runner, "_handle_submit_failure", return_value="awaiting_approval") as mock_hf:
        result = runner.submit_awaiting_approval(1, force=True)

    mock_hf.assert_called_once()
    _, _, reason = mock_hf.call_args[0]
    assert reason == "ats_blocked"
    assert mock_hf.call_args[1].get("maintenance", False) is False


def test_sweep_routes_maintenance_error_to_failure_handler():
    runner, db, adapter = _make_runner_for_sweep()
    adapter.submit.side_effect = ATSMaintenanceError("down")

    with patch.object(runner, "_handle_submit_failure", return_value="awaiting_approval") as mock_hf:
        runner.submit_awaiting_approval(1, force=True)

    mock_hf.assert_called_once()
    assert mock_hf.call_args[1].get("maintenance") is True


def test_sweep_routes_generic_exception_to_failure_handler():
    runner, db, adapter = _make_runner_for_sweep()
    adapter.submit.side_effect = RuntimeError("network blip")

    with patch.object(runner, "_handle_submit_failure", return_value="awaiting_approval") as mock_hf:
        runner.submit_awaiting_approval(1, force=True)

    mock_hf.assert_called_once()
    _, _, reason = mock_hf.call_args[0]
    assert "RuntimeError" in reason


def test_sweep_routes_success_false_to_failure_handler():
    runner, db, adapter = _make_runner_for_sweep()
    adapter.submit.return_value = ApplicationResult(
        success=False, notes="form rejected", external_id=None, adapter="email",
    )

    with patch.object(runner, "_handle_submit_failure", return_value="awaiting_approval") as mock_hf:
        runner.submit_awaiting_approval(1, force=True)

    mock_hf.assert_called_once()
    _, _, reason = mock_hf.call_args[0]
    assert "form rejected" in reason


def test_sweep_success_does_not_call_failure_handler():
    runner, db, adapter = _make_runner_for_sweep()
    adapter.submit.return_value = ApplicationResult(
        success=True, notes="ok", external_id="ext-99", adapter="email",
    )
    db.update_application_state.return_value = None
    db.update_application_status.return_value = None
    db._conn = MagicMock()

    with patch.object(runner, "_handle_submit_failure") as mock_hf:
        runner.submit_awaiting_approval(1, force=True)

    mock_hf.assert_not_called()


# ------------------------------------------------------------------
# _BACKOFF_MINUTES — class-level constant
# ------------------------------------------------------------------

def test_backoff_minutes_has_four_entries():
    assert len(ApplicationRunner._BACKOFF_MINUTES) == 4


def test_backoff_minutes_values():
    assert ApplicationRunner._BACKOFF_MINUTES == (15, 60, 240, 1440)
