"""
Candidate salary floor conversion cache.

Pre-converts the candidate's salary_floor into every distinct job currency found
in the DB and persists the results to `salary_floor_conversions`. This means
scoring never needs to call the Frankfurter API or touch the exchange_rates table.

Refresh triggers:
- Immediately on profile save when salary_floor or salary_currency changes
- Lazily at scoring time if the stored values are older than 7 days
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.database.tracker import DatabaseTracker
    from envoy.candidate.profile import CandidateProfile

logger = logging.getLogger("envoy.candidate.salary")

_REFRESH_TTL_SECONDS = 7 * 24 * 3600  # 7 days


def refresh_due(db: "DatabaseTracker") -> bool:
    """Return True if stored conversions are missing or older than 7 days."""
    stored = db.get_salary_floor_conversions()
    if not stored:
        return True
    oldest = min(datetime.fromisoformat(v[1]) for v in stored.values())
    if oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - oldest).total_seconds()
    return age >= _REFRESH_TTL_SECONDS


def update_job_salary_conversions(
    profile: "CandidateProfile",
    db: "DatabaseTracker",
) -> None:
    """Convert every job's salary into the candidate's preferred currency and persist.

    Safe to call repeatedly — overwrites existing converted values.
    No-op if salary_currency is not set on the profile or no jobs have salary data.
    """
    from envoy.utils.currency import CurrencyConverter

    cand_currency = (profile.salary_currency or "").upper()
    if not cand_currency:
        logger.debug("salary_currency not set on profile — skipping job salary conversion")
        return

    rows = db.get_jobs_with_salary()
    if not rows:
        logger.debug("No jobs with salary data — skipping job salary conversion")
        return

    converter = CurrencyConverter(db)
    updated = 0
    for row in rows:
        job_currency = (row["salary_currency"] or "").upper()
        if not job_currency:
            continue
        min_c = (
            int(round(converter.convert(row["salary_min"], job_currency, cand_currency)))
            if row["salary_min"] is not None else None
        )
        max_c = (
            int(round(converter.convert(row["salary_max"], job_currency, cand_currency)))
            if row["salary_max"] is not None else None
        )
        db.update_job_salary_converted(row["id"], min_c, max_c, cand_currency)
        updated += 1

    logger.info("Job salary conversions updated: %d rows → %s", updated, cand_currency)


def compute_and_store_floor_conversions(
    profile: "CandidateProfile",
    db: "DatabaseTracker",
) -> None:
    """Convert salary_floor into every distinct job currency and persist to DB.

    No-op if salary_floor or salary_currency is not set, or if no jobs with
    a known currency exist yet.
    """
    from envoy.utils.currency import CurrencyConverter

    floor = profile.salary_floor or 0
    src = (profile.salary_currency or "").upper()
    if not floor or not src:
        logger.debug("salary_floor or salary_currency not set — skipping conversion")
        return

    currencies = db.get_distinct_job_currencies()
    if not currencies:
        logger.debug("No job currencies in DB yet — skipping conversion")
        return

    converter = CurrencyConverter(db)
    result: dict[str, float] = {}
    for tgt in currencies:
        tgt = tgt.upper()
        result[tgt] = float(floor) if tgt == src else converter.convert(floor, src, tgt)

    db.save_salary_floor_conversions(result)
    logger.info(
        "Salary floor conversions stored: %s",
        {k: round(v, 2) for k, v in result.items()},
    )
    update_job_salary_conversions(profile, db)
