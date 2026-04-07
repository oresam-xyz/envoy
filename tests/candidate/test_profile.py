"""Unit tests for CandidateProfile model and DB persistence."""

from __future__ import annotations

from pathlib import Path

import pytest

from envoy.candidate.profile import CandidateProfile, load_profile, save_profile
from envoy.database.migration import apply_migration
from envoy.database.tracker import DatabaseTracker


@pytest.fixture
def migrated_db(tmp_path: Path):
    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        yield db


def _make_profile(**kwargs) -> CandidateProfile:
    defaults = dict(
        first_name="Jane",
        last_name="Doe",
        email="jane@example.com",
        work_authorizations=["ZA", "GB"],
        salary_floor=80_000,
        salary_currency="ZAR",
        remote_ok=True,
    )
    defaults.update(kwargs)
    return CandidateProfile(**defaults)


# ---------------------------------------------------------------------------
# Model validation
# ---------------------------------------------------------------------------


def test_minimal_profile_valid():
    p = CandidateProfile(first_name="A", last_name="B", email="a@b.com")
    assert p.remote_ok is True
    assert p.work_authorizations == []
    assert p.requires_sponsorship is False
    assert p.locations == []


def test_extra_field_forbidden():
    with pytest.raises(Exception):
        CandidateProfile(first_name="A", last_name="B", email="a@b.com", unknown_field="x")


def test_work_authorizations_default_empty():
    p = CandidateProfile(first_name="A", last_name="B", email="a@b.com")
    assert p.work_authorizations == []


# ---------------------------------------------------------------------------
# DB persistence — round-trip
# ---------------------------------------------------------------------------


def test_load_profile_returns_none_when_not_set(migrated_db):
    assert load_profile(migrated_db) is None


def test_save_and_load_roundtrip(migrated_db):
    original = _make_profile()
    save_profile(migrated_db, original)
    loaded = load_profile(migrated_db)
    assert loaded is not None
    assert loaded.first_name == original.first_name
    assert loaded.last_name == original.last_name
    assert loaded.email == original.email
    assert loaded.work_authorizations == original.work_authorizations
    assert loaded.salary_floor == original.salary_floor
    assert loaded.remote_ok == original.remote_ok


def test_save_overwrites_previous(migrated_db):
    save_profile(migrated_db, _make_profile(email="first@example.com"))
    save_profile(migrated_db, _make_profile(email="second@example.com"))
    loaded = load_profile(migrated_db)
    assert loaded.email == "second@example.com"


def test_optional_fields_preserved(migrated_db):
    profile = _make_profile(
        linkedin_url="https://linkedin.com/in/janedoe",
        github_url="https://github.com/janedoe",
        resume_path="/home/jane/resume.pdf",
        gender_identity="Woman",
        ethnicity=["Black or African American"],
        veteran_status="I am not a veteran",
    )
    save_profile(migrated_db, profile)
    loaded = load_profile(migrated_db)
    assert loaded.linkedin_url == "https://linkedin.com/in/janedoe"
    assert loaded.github_url == "https://github.com/janedoe"
    assert loaded.resume_path == "/home/jane/resume.pdf"
    assert loaded.gender_identity == "Woman"
    assert loaded.ethnicity == ["Black or African American"]
    assert loaded.veteran_status == "I am not a veteran"


# ---------------------------------------------------------------------------
# skills field
# ---------------------------------------------------------------------------


def test_skills_default_empty():
    p = CandidateProfile(first_name="A", last_name="B", email="a@b.com")
    assert p.skills == []


def test_skills_round_trip(migrated_db):
    profile = _make_profile(skills=["Python", "BPMN"])
    save_profile(migrated_db, profile)
    loaded = load_profile(migrated_db)
    assert loaded.skills == ["Python", "BPMN"]
