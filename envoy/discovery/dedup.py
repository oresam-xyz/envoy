"""
Deduplication utilities for the discovery pipeline.

Before any job is inserted into the database, a dedup hash is computed from
(company_name, title, apply_url). The hash is stored in jobs.dedup_hash and
indexed for fast lookup.

Hash design:
- Fields are normalised (lowercase, stripped) independently then joined with
  a null-byte separator to prevent field-boundary collisions.
- SHA-256 hex digest — 64 character string.

Phase 10g: cross-source duplicate detection.
After a job is inserted, find_cross_source_duplicate() checks whether another
source already has a matching job for the same company + normalised title within
a 7-day posting window. Lower-ranked sources (aggregators) defer to higher-ranked
sources (direct ATS boards) via the canonical_job_id FK.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

from envoy.database.tracker import DatabaseTracker

# ---------------------------------------------------------------------------
# Intra-source dedup (hash-based)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Cross-source dedup (Phase 10g)
# ---------------------------------------------------------------------------

# Lower rank = more canonical. Direct ATS boards are preferred over aggregators.
_SOURCE_RANK: dict[str, int] = {
    "lever": 1,
    "greenhouse": 1,
    "jobspy": 2,
    "indeed": 2,
    "remoteok": 3,
    "remotive": 3,
    "hn_who_is_hiring": 4,
    "mock_board": 99,
}

# Regex strips parenthetical/dash geographic or work-mode suffixes from titles.
# Conservative — only strips well-known suffixes so false merges are rare.
_SUFFIX_RE = re.compile(
    r"\s*[\(\-]\s*"
    r"(remote|us|uk|eu|emea|europe|apac|latam|worldwide|global|onsite|hybrid)"
    r"[^)]*\)?$",
    re.IGNORECASE,
)

# Punctuation to strip (keep hyphens within words)
_PUNCT_RE = re.compile(r"[^\w\s\-]")
_MULTI_SPACE_RE = re.compile(r"\s+")


def normalise_title(title: str) -> str:
    """Normalise a job title for cross-source fuzzy matching.

    Conservative: only strips known geographic/work-mode suffixes.
    The posted_at window is the primary dedup guard; title matching is secondary.
    """
    t = title.strip()
    t = _SUFFIX_RE.sub("", t)
    t = _PUNCT_RE.sub("", t)
    t = _MULTI_SPACE_RE.sub(" ", t).strip().lower()
    return t


def _source_rank(source: str) -> int:
    return _SOURCE_RANK.get(source, 50)


def find_cross_source_duplicate(
    db: DatabaseTracker,
    company_id: int,
    source: str,
    title: str,
    posted_at: datetime,
) -> int | None:
    """Check whether an existing canonical job matches the new job cross-source.

    Returns:
        -1  — new job is MORE canonical than an existing match; caller should
              mark the existing job as a duplicate of the new job (after insert).
        int — the id of an existing canonical job the new job should defer to.
        None — no cross-source duplicate found; new job is treated as canonical.
    """
    posted_at_iso = posted_at.date().isoformat()
    candidates = db.get_jobs_in_window(company_id, posted_at_iso, window_days=7)

    new_norm = normalise_title(title)
    new_rank = _source_rank(source)

    for candidate in candidates:
        if candidate["source"] == source:
            continue  # same source — handled by intra-source dedup hash

        cand_norm = normalise_title(candidate["title"])
        if new_norm != cand_norm:
            continue  # titles don't match after normalisation

        cand_rank = _source_rank(candidate["source"])

        if new_rank < cand_rank:
            # New job is more canonical — existing candidate should defer to it
            return -1
        else:
            # New job defers to the existing canonical row (equal rank → older row wins)
            return candidate["id"]

    return None
