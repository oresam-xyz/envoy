"""
Unit tests for the Phase 6 orchestrator.

All tests use MagicMock — no real DB, network, or LLM calls.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, call, patch

import pytest

from envoy.config import AppConfig, LimitsConfig
from envoy.orchestrator import Orchestrator


def _make_row(**kwargs) -> sqlite3.Row:
    """Create a sqlite3.Row-like MagicMock with dict-style and attribute access."""
    row = MagicMock()
    row.__getitem__ = lambda self, key: kwargs[key]
    row.keys = lambda: list(kwargs.keys())
    return row


def _make_orchestrator(max_per_day: int = 5) -> tuple[Orchestrator, MagicMock]:
    """Return a (Orchestrator, db_mock) pair with LLM disabled."""
    config = AppConfig(limits=LimitsConfig(max_applications_per_day=max_per_day))
    db = MagicMock()

    with patch("envoy.llm.client.httpx.get", side_effect=Exception("offline")):
        orch = Orchestrator(config, db)

    return orch, db


# ------------------------------------------------------------------
# Test 1: daily limit prevents applications
# ------------------------------------------------------------------

def test_apply_to_candidates_respects_daily_limit():
    orch, db = _make_orchestrator(max_per_day=3)
    db.get_submitted_today.return_value = 3  # already at the limit

    runner = MagicMock()
    applied, needs_input, failed = orch._apply_to_candidates(runner)

    runner.run.assert_not_called()
    assert applied == 0
    assert needs_input == 0
    assert failed == 0


# ------------------------------------------------------------------
# Test 2: retry_needs_input creates a new application and runs it
# ------------------------------------------------------------------

def test_retry_needs_input_advances_resolved_apps():
    orch, db = _make_orchestrator()

    app_row = _make_row(id=42, job_id=7, apply_url="http://localhost:8889/apply/7")
    db.get_needs_input_applications.return_value = [app_row]
    db.get_unresolved_blocked_questions.return_value = []  # all resolved

    runner = MagicMock()
    runner.run.return_value = "submitted"

    retried, failed = orch._retry_needs_input(runner)

    # No new application row — runner resumes the existing needs_input application
    db.create_application.assert_not_called()
    runner.run.assert_called_once_with(7)
    assert retried == 1
    assert failed == 0


# ------------------------------------------------------------------
# Test 3: apply_to_candidates continues after a per-application failure
# ------------------------------------------------------------------

def test_apply_to_candidates_continues_on_failure():
    orch, db = _make_orchestrator(max_per_day=10)
    db.get_submitted_today.return_value = 0
    db.get_recent_company_application_counts.return_value = {}
    db.get_platform_bid_budgets.return_value = {}

    job1 = _make_row(id=1, ats_type="email", company="Acme", source="mock_board", apply_url="mailto:jobs@acme.com")
    job2 = _make_row(id=2, ats_type="email", company="Beta", source="mock_board", apply_url="mailto:jobs@beta.com")
    db.get_applicable_jobs.return_value = [job1, job2]

    runner = MagicMock()
    runner._find_adapter.return_value = MagicMock()
    runner.run.side_effect = [RuntimeError("boom"), "submitted"]

    applied, needs_input, failed = orch._apply_to_candidates(runner)

    assert runner.run.call_count == 2
    assert applied == 1
    assert failed == 1


# ------------------------------------------------------------------
# Test 4: run_once calls all cycle steps exactly once
# ------------------------------------------------------------------

def test_run_once_calls_all_cycle_steps():
    orch, db = _make_orchestrator()
    orch._tracker = MagicMock()  # avoid real DB calls for orchestrator_runs table

    with (
        patch("envoy.orchestrator.run_discovery", return_value={"discovered": 0, "new": 0, "duplicates": 0, "companies_created": 0, "companies_updated": 0, "errors": 0}) as mock_disc,
        patch("envoy.orchestrator.rescore_stale", return_value={"rescored": 0, "disqualified": 0}) as mock_score,
        patch("envoy.orchestrator.load_profile", return_value=MagicMock()) as mock_profile,
        patch.object(orch, "_retry_needs_input", return_value=(0, 0)) as mock_retry,
        patch.object(orch, "_apply_to_candidates", return_value=(0, 0, 0)) as mock_apply,
    ):
        orch.run_once()

    mock_disc.assert_called_once()
    mock_score.assert_called_once()
    mock_retry.assert_called_once()
    mock_apply.assert_called_once()
