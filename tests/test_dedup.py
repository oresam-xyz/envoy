"""Tests for deduplication utilities."""

from __future__ import annotations

import pytest

from job_agent.discovery.dedup import compute_dedup_hash, is_duplicate


# ---------------------------------------------------------------------------
# compute_dedup_hash
# ---------------------------------------------------------------------------


def test_hash_is_deterministic():
    h1 = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    h2 = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    assert h1 == h2


def test_hash_is_hex_string():
    h = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    assert isinstance(h, str)
    assert len(h) == 64  # SHA-256 hex digest
    int(h, 16)  # raises if not valid hex


def test_hash_case_insensitive():
    h_lower = compute_dedup_hash("acme", "engineer", "https://example.com/apply")
    h_upper = compute_dedup_hash("ACME", "ENGINEER", "HTTPS://EXAMPLE.COM/APPLY")
    assert h_lower == h_upper


def test_hash_whitespace_insensitive():
    h_normal = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    h_padded = compute_dedup_hash("  Acme  ", "  Engineer  ", "  https://example.com/apply  ")
    assert h_normal == h_padded


def test_hash_different_company_differs():
    h1 = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    h2 = compute_dedup_hash("Beta Corp", "Engineer", "https://example.com/apply")
    assert h1 != h2


def test_hash_different_title_differs():
    h1 = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    h2 = compute_dedup_hash("Acme", "Designer", "https://example.com/apply")
    assert h1 != h2


def test_hash_different_url_differs():
    h1 = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply/1")
    h2 = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply/2")
    assert h1 != h2


def test_hash_field_boundary_no_collision():
    # Without a separator, ("ab", "cdef") and ("abc", "def") would produce the same hash
    h1 = compute_dedup_hash("ab", "cdef", "url")
    h2 = compute_dedup_hash("abc", "def", "url")
    assert h1 != h2


# ---------------------------------------------------------------------------
# is_duplicate
# ---------------------------------------------------------------------------


def test_is_duplicate_false_for_new_hash(migrated_db):
    assert is_duplicate(migrated_db, "a" * 64) is False


def test_is_duplicate_true_after_insert(migrated_db):
    job_id = migrated_db.upsert_job(
        "remoteok",
        "ext-001",
        title="Engineer",
        company="Acme",
        description="desc",
        apply_url="https://example.com/apply",
        url="https://example.com/job/1",
    )
    dedup_hash = compute_dedup_hash("Acme", "Engineer", "https://example.com/apply")
    migrated_db.update_job_dedup_hash(job_id, dedup_hash, None)

    assert is_duplicate(migrated_db, dedup_hash) is True


def test_is_duplicate_null_hash_not_counted(migrated_db):
    # Jobs with NULL dedup_hash must not trigger is_duplicate for any hash value
    migrated_db.upsert_job(
        "remoteok",
        "ext-002",
        title="Designer",
        company="Acme",
        description="desc",
        apply_url="https://example.com/apply2",
        url="https://example.com/job/2",
    )
    # No call to update_job_dedup_hash — hash remains NULL
    some_hash = compute_dedup_hash("Acme", "Designer", "https://example.com/apply2")
    assert is_duplicate(migrated_db, some_hash) is False
