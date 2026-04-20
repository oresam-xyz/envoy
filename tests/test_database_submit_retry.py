"""Unit tests for Phase 4h.5 — DB-level retry backoff methods."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from envoy.database.tracker import DatabaseTracker
from envoy.database._applications import VALID_APPLICATION_STATES, _STATE_TRANSITIONS


@pytest.fixture
def db(tmp_path):
    from envoy.database.migration import apply_migration
    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path=db_path).close()
    apply_migration(db_path)
    tracker = DatabaseTracker(db_path=db_path)
    yield tracker
    tracker.close()


@pytest.fixture
def app(db):
    """An awaiting_approval application ready for submit tests."""
    job_id = db.upsert_job("mock_board", "ext-1", title="SWE", apply_url="http://localhost:8889/apply/1")
    app_id = db.create_application(job_id)
    db.update_application_state(app_id, "form_fetched")
    db.update_application_state(app_id, "ready_to_submit")
    db.update_application_state(app_id, "awaiting_approval")
    return app_id


# ------------------------------------------------------------------
# VALID_APPLICATION_STATES / _STATE_TRANSITIONS
# ------------------------------------------------------------------

def test_submit_failed_in_valid_states():
    assert "submit_failed" in VALID_APPLICATION_STATES


def test_awaiting_approval_can_transition_to_submit_failed():
    assert "submit_failed" in _STATE_TRANSITIONS["awaiting_approval"]


def test_submit_failed_can_transition_to_awaiting_approval():
    assert "awaiting_approval" in _STATE_TRANSITIONS["submit_failed"]


def test_submit_failed_in_active_states():
    from envoy.database._applications import _ApplicationsMixin
    assert "submit_failed" in _ApplicationsMixin._ACTIVE_STATES


# ------------------------------------------------------------------
# get_submit_attempt_count
# ------------------------------------------------------------------

def test_get_submit_attempt_count_initial(db, app):
    assert db.get_submit_attempt_count(app) == 0


def test_get_submit_attempt_count_missing_app(db):
    assert db.get_submit_attempt_count(9999) == 0


# ------------------------------------------------------------------
# increment_submit_attempt
# ------------------------------------------------------------------

def test_increment_submit_attempt_returns_new_count(db, app):
    count = db.increment_submit_attempt(app, backoff_minutes=15)
    assert count == 1


def test_increment_submit_attempt_accumulates(db, app):
    db.increment_submit_attempt(app, backoff_minutes=15)
    db.increment_submit_attempt(app, backoff_minutes=60)
    count = db.increment_submit_attempt(app, backoff_minutes=240)
    assert count == 3


def test_increment_submit_attempt_sets_future_timestamp(db, app):
    before = datetime.utcnow()
    db.increment_submit_attempt(app, backoff_minutes=15)
    row = db._conn.execute(
        "SELECT next_submit_after FROM applications WHERE id = ?", (app,)
    ).fetchone()
    ts = datetime.fromisoformat(row["next_submit_after"])
    # Should be ~15 min in the future (allow ±5s for test timing)
    assert ts > before + timedelta(minutes=14, seconds=55)
    assert ts < before + timedelta(minutes=15, seconds=5)


def test_increment_submit_attempt_updates_timestamp_each_call(db, app):
    db.increment_submit_attempt(app, backoff_minutes=15)
    ts1 = db._conn.execute(
        "SELECT next_submit_after FROM applications WHERE id = ?", (app,)
    ).fetchone()["next_submit_after"]

    db.increment_submit_attempt(app, backoff_minutes=60)
    ts2 = db._conn.execute(
        "SELECT next_submit_after FROM applications WHERE id = ?", (app,)
    ).fetchone()["next_submit_after"]

    assert ts2 > ts1


# ------------------------------------------------------------------
# reset_submit_failed
# ------------------------------------------------------------------

def test_reset_submit_failed_transitions_to_awaiting_approval(db, app):
    # Force into submit_failed via raw SQL (same path as runner)
    db._conn.execute(
        "UPDATE applications SET state = 'submit_failed', submit_attempt_count = 5 WHERE id = ?",
        (app,),
    )
    db._conn.commit()
    db.reset_submit_failed(app)
    row = db.get_application(app)
    assert row["state"] == "awaiting_approval"


def test_reset_submit_failed_clears_count(db, app):
    db._conn.execute(
        "UPDATE applications SET state = 'submit_failed', submit_attempt_count = 5 WHERE id = ?",
        (app,),
    )
    db._conn.commit()
    db.reset_submit_failed(app)
    assert db.get_submit_attempt_count(app) == 0


def test_reset_submit_failed_clears_next_submit_after(db, app):
    future = (datetime.utcnow() + timedelta(hours=24)).isoformat()
    db._conn.execute(
        "UPDATE applications SET state = 'submit_failed', submit_attempt_count = 5,"
        " next_submit_after = ? WHERE id = ?",
        (future, app),
    )
    db._conn.commit()
    db.reset_submit_failed(app)
    row = db._conn.execute(
        "SELECT next_submit_after FROM applications WHERE id = ?", (app,)
    ).fetchone()
    assert row["next_submit_after"] is None


# ------------------------------------------------------------------
# get_awaiting_approval_applications — backoff eligibility gate
# ------------------------------------------------------------------

def test_get_awaiting_approval_includes_null_backoff(db, app):
    rows = db.get_awaiting_approval_applications()
    ids = [r["id"] for r in rows]
    assert app in ids


def test_get_awaiting_approval_includes_past_backoff(db, app):
    past = (datetime.utcnow() - timedelta(minutes=1)).isoformat()
    db._conn.execute(
        "UPDATE applications SET next_submit_after = ? WHERE id = ?", (past, app)
    )
    db._conn.commit()
    rows = db.get_awaiting_approval_applications()
    assert app in [r["id"] for r in rows]


def test_get_awaiting_approval_skips_future_backoff(db, app):
    future = (datetime.utcnow() + timedelta(hours=1)).isoformat()
    db._conn.execute(
        "UPDATE applications SET next_submit_after = ? WHERE id = ?", (future, app)
    )
    db._conn.commit()
    rows = db.get_awaiting_approval_applications()
    assert app not in [r["id"] for r in rows]


def test_get_awaiting_approval_multiple_mixed(db):
    """App with past backoff appears; app with future backoff does not."""
    job1 = db.upsert_job("mock_board", "ext-a", apply_url="http://localhost:8889/apply/a")
    job2 = db.upsert_job("mock_board", "ext-b", apply_url="http://localhost:8889/apply/b")

    def _make_app(job_id):
        a = db.create_application(job_id)
        db.update_application_state(a, "form_fetched")
        db.update_application_state(a, "ready_to_submit")
        db.update_application_state(a, "awaiting_approval")
        return a

    app_ready = _make_app(job1)
    app_waiting = _make_app(job2)

    future = (datetime.utcnow() + timedelta(hours=2)).isoformat()
    db._conn.execute(
        "UPDATE applications SET next_submit_after = ? WHERE id = ?", (future, app_waiting)
    )
    db._conn.commit()

    ids = [r["id"] for r in db.get_awaiting_approval_applications()]
    assert app_ready in ids
    assert app_waiting not in ids


# ------------------------------------------------------------------
# update_application_state — submit_failed transitions via DAG
# ------------------------------------------------------------------

def test_update_state_awaiting_to_submit_failed(db, app):
    db.update_application_state(app, "submit_failed")
    assert db.get_application(app)["state"] == "submit_failed"


def test_update_state_submit_failed_to_awaiting_approval(db, app):
    db.update_application_state(app, "submit_failed")
    db.update_application_state(app, "awaiting_approval")
    assert db.get_application(app)["state"] == "awaiting_approval"


def test_update_state_submit_failed_blocks_invalid_exit(db, app):
    db.update_application_state(app, "submit_failed")
    with pytest.raises(ValueError, match="Invalid state transition"):
        db.update_application_state(app, "submitted")


# ------------------------------------------------------------------
# create_application idempotency with submit_failed in _ACTIVE_STATES
# ------------------------------------------------------------------

def test_create_application_does_not_duplicate_submit_failed(db):
    job_id = db.upsert_job("mock_board", "ext-sf", apply_url="http://localhost:8889/apply/sf")
    app_id = db.create_application(job_id)
    db.update_application_state(app_id, "form_fetched")
    db.update_application_state(app_id, "ready_to_submit")
    db.update_application_state(app_id, "awaiting_approval")
    db.update_application_state(app_id, "submit_failed")

    # Calling create_application again must return the same id, not create a new row
    second = db.create_application(job_id)
    assert second == app_id
