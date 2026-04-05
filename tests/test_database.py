"""Tests for the SQLite application tracker."""

import json

import pytest

from job_agent.database.tracker import DatabaseTracker


@pytest.fixture
def db(tmp_path):
    from job_agent.database.migration import apply_migration
    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path=db_path).close()  # create base schema
    apply_migration(db_path)
    tracker = DatabaseTracker(db_path=db_path)
    yield tracker
    tracker.close()


# ------------------------------------------------------------------
# Jobs
# ------------------------------------------------------------------

def test_upsert_job_returns_id(db):
    job_id = db.upsert_job("remoteok", "job-123", title="SWE", company="Acme")
    assert isinstance(job_id, int)
    assert job_id > 0


def test_upsert_job_idempotent(db):
    id1 = db.upsert_job("remoteok", "job-123", title="SWE")
    id2 = db.upsert_job("remoteok", "job-123", title="Senior SWE")
    assert id1 == id2
    row = db.get_job(id1)
    assert row["title"] == "Senior SWE"


def test_get_job_returns_row(db):
    job_id = db.upsert_job("lever", "abc", title="PM", company="Corp", location="Remote")
    row = db.get_job(job_id)
    assert row["company"] == "Corp"
    assert row["location"] == "Remote"
    assert row["source"] == "lever"


def test_get_job_missing_returns_none(db):
    assert db.get_job(9999) is None


# ------------------------------------------------------------------
# Applications
# ------------------------------------------------------------------

def test_create_application(db):
    job_id = db.upsert_job("remoteok", "j1")
    app_id = db.create_application(job_id, status="discovered")
    assert isinstance(app_id, int)
    row = db.get_application(app_id)
    assert row["status"] == "discovered"
    assert row["job_id"] == job_id


def test_create_application_invalid_status(db):
    job_id = db.upsert_job("remoteok", "j2")
    with pytest.raises(ValueError, match="Invalid status"):
        db.create_application(job_id, status="unknown_status")


def test_update_application_status(db):
    job_id = db.upsert_job("greenhouse", "g1")
    app_id = db.create_application(job_id)
    db.update_application_status(app_id, "applied")
    row = db.get_application(app_id)
    assert row["status"] == "applied"


def test_update_application_status_invalid(db):
    job_id = db.upsert_job("greenhouse", "g2")
    app_id = db.create_application(job_id)
    with pytest.raises(ValueError, match="Invalid status"):
        db.update_application_status(app_id, "ghosted")


# ------------------------------------------------------------------
# Status history
# ------------------------------------------------------------------

def test_status_history_written_on_create(db):
    job_id = db.upsert_job("remoteok", "h1")
    app_id = db.create_application(job_id, status="discovered")
    history = db.get_status_history(app_id)
    assert len(history) == 1
    assert history[0]["status"] == "discovered"


def test_status_history_appended_on_update(db):
    job_id = db.upsert_job("remoteok", "h2")
    app_id = db.create_application(job_id, status="discovered")
    db.update_application_status(app_id, "applied", notes="submitted via Greenhouse")
    db.update_application_status(app_id, "interviewing")
    history = db.get_status_history(app_id)
    assert len(history) == 3
    assert [r["status"] for r in history] == ["discovered", "applied", "interviewing"]
    assert history[1]["notes"] == "submitted via Greenhouse"


# ------------------------------------------------------------------
# Pending applications
# ------------------------------------------------------------------

def test_get_pending_applications(db):
    job1 = db.upsert_job("remoteok", "p1")
    job2 = db.upsert_job("remoteok", "p2")
    job3 = db.upsert_job("remoteok", "p3")

    app1 = db.create_application(job1, status="applied")
    app2 = db.create_application(job2, status="rejected")
    app3 = db.create_application(job3, status="offer")

    pending = db.get_pending_applications()
    pending_ids = {r["id"] for r in pending}
    assert app1 in pending_ids
    assert app2 not in pending_ids
    assert app3 not in pending_ids


# ------------------------------------------------------------------
# Scoring (Phase 2.2b) — requires migrated DB
# ------------------------------------------------------------------


@pytest.fixture
def mdb(tmp_path):
    from job_agent.database.migration import apply_migration
    db_path = tmp_path / "score_test.db"
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as tracker:
        yield tracker


def test_update_job_score(mdb):
    job_id = mdb.upsert_job("test", "s1", title="SWE")
    breakdown = {"final_score": 0.75, "signals": []}
    mdb.update_job_score(job_id, 0.75, breakdown, "active", None)
    row = mdb.get_job(job_id)
    assert row["score"] == pytest.approx(0.75)
    assert row["status"] == "active"
    assert row["disqualify_reason"] is None
    parsed = json.loads(row["score_breakdown"])
    assert parsed["final_score"] == pytest.approx(0.75)


def test_update_job_score_disqualified(mdb):
    job_id = mdb.upsert_job("test", "s2", title="PM")
    mdb.update_job_score(job_id, 0.0, {}, "disqualified", "company_blacklisted: fraud")
    row = mdb.get_job(job_id)
    assert row["status"] == "disqualified"
    assert row["disqualify_reason"] == "company_blacklisted: fraud"
    assert row["score"] == pytest.approx(0.0)
