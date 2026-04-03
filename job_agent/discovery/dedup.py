"""
Deduplication utilities for the discovery pipeline.

Before any job is inserted into the database, a dedup hash is computed from
(company_name, title, apply_url). The hash is stored in jobs.dedup_hash and
indexed for fast lookup.

Hash design:
- Fields are normalised (lowercase, stripped) independently then joined with
  a null-byte separator to prevent field-boundary collisions.
- SHA-256 hex digest — 64 character string.
"""

from __future__ import annotations

import hashlib

from job_agent.database.tracker import DatabaseTracker


def compute_dedup_hash(company_name: str, title: str, apply_url: str) -> str:
    """Return a stable SHA-256 hex digest for a job, used for deduplication.

    The hash is case-insensitive and whitespace-insensitive. A null-byte
    separator between fields prevents collisions across field boundaries.
    """
    normalised = "\x00".join(
        [
            company_name.lower().strip(),
            title.lower().strip(),
            apply_url.lower().strip(),
        ]
    )
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def is_duplicate(db: DatabaseTracker, dedup_hash: str) -> bool:
    """Return True if a job with this dedup_hash already exists in the database."""
    return db.get_job_by_dedup_hash(dedup_hash) is not None
