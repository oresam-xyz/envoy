"""Unit tests for AnswerResolver — no network, no LLM."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from job_agent.ats.resolver import AnswerResolver
from job_agent.ats.schemas import FormQuestion, FormSpec, QuestionOption
from job_agent.candidate.profile import CandidateProfile
from job_agent.database.migration import apply_migration
from job_agent.database.tracker import DatabaseTracker


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def migrated_db(tmp_path: Path):
    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        yield db


def _make_candidate(**kwargs) -> CandidateProfile:
    defaults = dict(
        first_name="Jane",
        last_name="Doe",
        email="jane@example.com",
        phone="+27 82 000 0000",
        linkedin_url="https://linkedin.com/in/janedoe",
        github_url="https://github.com/janedoe",
        work_authorizations=["ZA", "GB"],
        requires_sponsorship=False,
        salary_floor=80_000,
        salary_currency="ZAR",
        remote_ok=True,
        locations=["Cape Town"],
        referral_source="LinkedIn",
        gender_identity="Woman",
        veteran_status="I am not a veteran",
        disability_status="I don't have a disability",
    )
    defaults.update(kwargs)
    return CandidateProfile(**defaults)


def _make_question(label: str, field_type: str = "input_text", required: bool = True, **kwargs) -> FormQuestion:
    return FormQuestion(name=label.lower().replace(" ", "_"), label=label, field_type=field_type, required=required, **kwargs)


def _make_resolver(db, candidate, llm=None) -> AnswerResolver:
    return AnswerResolver(db, candidate, llm_client=llm)


def _resolve_one(resolver, question, job=None):
    return resolver._resolve_one(question, job or {})


# ---------------------------------------------------------------------------
# Fingerprint
# ---------------------------------------------------------------------------


def test_fingerprint_determinism():
    fp1 = AnswerResolver.__new__(AnswerResolver)._question_fingerprint("What is your email?")
    fp2 = AnswerResolver.__new__(AnswerResolver)._question_fingerprint("What is your email?")
    assert fp1 == fp2


def test_fingerprint_case_insensitive():
    r = AnswerResolver.__new__(AnswerResolver)
    assert r._question_fingerprint("Email") == r._question_fingerprint("email")
    assert r._question_fingerprint("  Email  ") == r._question_fingerprint("email")


def test_fingerprint_different_labels_differ():
    r = AnswerResolver.__new__(AnswerResolver)
    assert r._question_fingerprint("email") != r._question_fingerprint("phone")


# ---------------------------------------------------------------------------
# Level 1 — profile mapping
# ---------------------------------------------------------------------------


def test_level1_email_resolved(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Email address"))
    assert r.source == "profile"
    assert r.answer == "jane@example.com"
    assert r.confidence == 1.0


def test_level1_first_name(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("First name"))
    assert r.source == "profile"
    assert r.answer == "Jane"


def test_level1_last_name(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Last name"))
    assert r.source == "profile"
    assert r.answer == "Doe"


def test_level1_surname(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Surname"))
    assert r.source == "profile"
    assert r.answer == "Doe"


def test_level1_phone(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Phone number"))
    assert r.source == "profile"
    assert r.answer == candidate.phone


def test_level1_linkedin(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("LinkedIn profile URL"))
    assert r.source == "profile"
    assert r.answer == candidate.linkedin_url


def test_level1_github(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("GitHub profile"))
    assert r.source == "profile"
    assert r.answer == candidate.github_url


def test_level1_unset_optional_field_falls_through(migrated_db):
    candidate = _make_candidate(phone=None)
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Phone number", required=False))
    # phone is None → falls through levels → skipped (optional)
    assert r.source == "skipped"


def test_level1_unset_required_field_blocked(migrated_db):
    candidate = _make_candidate(phone=None)
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Phone number", required=True))
    assert r.source == "blocked"


# ---------------------------------------------------------------------------
# Work authorisation mapping
# ---------------------------------------------------------------------------


def test_work_auth_za_in_profile_yes(migrated_db):
    candidate = _make_candidate(work_authorizations=["ZA", "GB"])
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Are you authorized to work in South Africa?"))
    assert r.source == "profile"
    assert r.answer == "Yes"


def test_work_auth_uk_in_profile_yes(migrated_db):
    candidate = _make_candidate(work_authorizations=["ZA", "GB"])
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Are you authorized to work in the UK?"))
    assert r.source == "profile"
    assert r.answer == "Yes"


def test_work_auth_uk_not_in_profile_no(migrated_db):
    candidate = _make_candidate(work_authorizations=["ZA"])
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Are you authorized to work in the UK?"))
    assert r.source == "profile"
    assert r.answer == "No"


def test_work_auth_us_not_in_profile_no(migrated_db):
    candidate = _make_candidate(work_authorizations=["ZA", "GB"])
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Are you legally authorized to work in the United States?"))
    assert r.source == "profile"
    assert r.answer == "No"


def test_work_auth_no_country_in_label_required_blocked(migrated_db):
    candidate = _make_candidate(work_authorizations=["ZA"])
    resolver = _make_resolver(migrated_db, candidate)
    # "right to work" with no country → cannot determine jurisdiction
    r = _resolve_one(resolver, _make_question("Do you have the right to work?", required=True))
    assert r.source == "blocked"


def test_work_auth_sponsorship_not_required(migrated_db):
    candidate = _make_candidate(requires_sponsorship=False)
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Will you require sponsorship to work in this role?"))
    assert r.source == "profile"
    assert r.answer == "No"


def test_work_auth_sponsorship_required(migrated_db):
    candidate = _make_candidate(requires_sponsorship=True)
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("Will you require sponsorship?"))
    assert r.source == "profile"
    assert r.answer == "Yes"


# ---------------------------------------------------------------------------
# Level 2 — learned_answers exact fingerprint
# ---------------------------------------------------------------------------


def test_level2_exact_fingerprint_match(migrated_db):
    candidate = _make_candidate()
    # Pre-seed a learned answer for a question not mapped at Level 1
    label = "How many years of Python experience do you have?"
    fp = hashlib.sha256(label.lower().strip().encode()).hexdigest()
    migrated_db.save_learned_answer(fp, label, "input_text", "7", None, "user_input")

    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question(label))
    assert r.source == "learned_exact"
    assert r.answer == "7"
    assert r.confidence == 0.9


def test_level2_miss_falls_to_blocked_without_llm(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    r = _resolve_one(resolver, _make_question("How many years of Rust experience do you have?", required=True))
    assert r.source == "blocked"


# ---------------------------------------------------------------------------
# Required vs optional
# ---------------------------------------------------------------------------


def test_required_unresolved_becomes_blocked(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    q = _make_question("Describe your experience with quantum computing", field_type="textarea", required=True)
    r = _resolve_one(resolver, q)
    assert r.source == "blocked"


def test_optional_unresolved_becomes_skipped(migrated_db):
    candidate = _make_candidate()
    resolver = _make_resolver(migrated_db, candidate)
    q = _make_question("Describe your experience with quantum computing", field_type="textarea", required=False)
    r = _resolve_one(resolver, q)
    assert r.source == "skipped"


# ---------------------------------------------------------------------------
# resolve_form — integration of all levels
# ---------------------------------------------------------------------------


def test_resolve_form_returns_filled_and_blocked(migrated_db):
    candidate = _make_candidate(work_authorizations=["ZA"])
    resolver = _make_resolver(migrated_db, candidate)

    questions = [
        _make_question("First name"),
        _make_question("Email"),
        _make_question("Are you authorized to work in the UK?"),         # → No (profile)
        _make_question("Describe your greatest achievement", field_type="textarea"),  # → blocked
    ]
    form_spec = FormSpec(job_id=1, ats_type="greenhouse", board_token="test", questions=questions)
    filled, blocked = resolver.resolve_form(form_spec)

    filled_names = {f.name for f in filled}
    assert "first_name" in filled_names
    assert "email" in filled_names
    assert "are_you_authorized_to_work_in_the_uk?" in filled_names

    assert len(blocked) == 1
    assert blocked[0].label == "Describe your greatest achievement"


# ---------------------------------------------------------------------------
# Application state machine
# ---------------------------------------------------------------------------


def test_application_state_forward_valid(migrated_db):
    job_id = migrated_db.upsert_job("test", "j1", title="SWE", company="Acme")
    app_id = migrated_db.create_application(job_id)
    # pending → form_fetched is valid
    migrated_db.update_application_state(app_id, "form_fetched")
    row = migrated_db.get_application(app_id)
    assert row["state"] == "form_fetched"


def test_application_state_invalid_transition_raises(migrated_db):
    job_id = migrated_db.upsert_job("test", "j2", title="SWE", company="Acme")
    app_id = migrated_db.create_application(job_id)
    # pending → submitted is not a valid direct transition
    with pytest.raises(ValueError, match="Invalid state transition"):
        migrated_db.update_application_state(app_id, "submitted")


def test_application_state_full_happy_path(migrated_db):
    job_id = migrated_db.upsert_job("test", "j3", title="SWE", company="Acme")
    app_id = migrated_db.create_application(job_id)
    migrated_db.update_application_state(app_id, "form_fetched")
    migrated_db.update_application_state(app_id, "ready_to_submit")
    migrated_db.update_application_state(app_id, "submitted", external_id="ext-123", adapter="greenhouse")
    row = migrated_db.get_application(app_id)
    assert row["state"] == "submitted"
    assert row["external_id"] == "ext-123"
    assert row["adapter"] == "greenhouse"


def test_application_state_needs_input_path(migrated_db):
    job_id = migrated_db.upsert_job("test", "j4", title="SWE", company="Acme")
    app_id = migrated_db.create_application(job_id)
    migrated_db.update_application_state(app_id, "form_fetched")
    migrated_db.update_application_state(app_id, "needs_input")
    migrated_db.update_application_state(app_id, "ready_to_submit")
    migrated_db.update_application_state(app_id, "submitted")
    row = migrated_db.get_application(app_id)
    assert row["state"] == "submitted"
