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
    """Return a (Orchestrator, db_mock) pair with LLM disabled.

    The mock DB returns scoring.mode='agent' so build_llm_client() returns None
    without needing to patch any network layer.
    """
    config = AppConfig(limits=LimitsConfig(max_applications_per_day=max_per_day))
    db = MagicMock()
    db.get_settings.return_value = {"scoring.mode": "agent"}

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


# ------------------------------------------------------------------
# Test 5: _interleave_by_board round-robins across ATS types
# ------------------------------------------------------------------

def _job(id: int, ats_type: str, source: str = "") -> dict:
    return {"id": id, "ats_type": ats_type, "source": source or ats_type, "company": "Co"}


def test_interleave_by_board_round_robins():
    jobs = [
        _job(1, "greenhouse"),
        _job(2, "greenhouse"),
        _job(3, "lever"),
        _job(4, "greenhouse"),
        _job(5, "lever"),
        _job(6, "email"),
    ]
    result = Orchestrator._interleave_by_board(jobs)
    # First pass: one from each bucket; second pass: remaining
    ids = [j["id"] for j in result]
    assert ids == [1, 3, 6, 2, 5, 4]


def test_interleave_single_board_unchanged_order():
    jobs = [_job(i, "greenhouse") for i in range(5)]
    result = Orchestrator._interleave_by_board(jobs)
    assert [j["id"] for j in result] == list(range(5))


def test_interleave_empty_list():
    assert Orchestrator._interleave_by_board([]) == []


def test_interleave_falls_back_to_source_when_no_ats_type():
    jobs = [
        {"id": 1, "ats_type": None, "source": "pnet", "company": "A"},
        {"id": 2, "ats_type": None, "source": "careerjunction", "company": "B"},
        {"id": 3, "ats_type": None, "source": "pnet", "company": "C"},
    ]
    result = Orchestrator._interleave_by_board(jobs)
    ids = [j["id"] for j in result]
    assert ids == [1, 2, 3]


def test_interleave_preserves_intra_board_order():
    """Within each ATS bucket the original (score-sorted) order must be preserved."""
    jobs = [
        _job(10, "greenhouse"),  # highest score in bucket
        _job(20, "lever"),
        _job(11, "greenhouse"),
        _job(21, "lever"),
        _job(12, "greenhouse"),
    ]
    result = Orchestrator._interleave_by_board(jobs)
    greenhouse_ids = [j["id"] for j in result if j["ats_type"] == "greenhouse"]
    lever_ids = [j["id"] for j in result if j["ats_type"] == "lever"]
    assert greenhouse_ids == [10, 11, 12]
    assert lever_ids == [20, 21]
