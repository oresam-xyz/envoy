"""
Stripe Company fixture for enrichment integration tests.

Stripe is used as the canonical test company because it is:
  - Listed on Glassdoor with ratings and review counts
  - On LinkedIn with verifiable staffCount and company data
  - On Levels.fyi with meaningful SWE salary data
  - Large enough that Layoffs.fyi may have historical entries
  - Well-known enough that company name resolution is unambiguous

Baseline tolerances are intentionally wide to accommodate natural data drift
while still catching provider breakage (e.g. wrong company, wrong units, wrong
type). Tighten them if you want sharper canary tests.
"""

from __future__ import annotations

import pytest

from job_agent.discovery.schemas import Company, HeadcountTrend


@pytest.fixture
def stripe_company() -> Company:
    """Minimal Stripe Company record for enrichment tests."""
    return Company(
        id=1,
        name="Stripe",
        domain="stripe.com",
    )


# Baseline tolerances for integration test assertions
class StripeBaselines:
    """Expected approximate values for Stripe across enrichment providers."""

    # Glassdoor — Stripe consistently rates 4.0+ as of 2024
    GLASSDOOR_RATING_MIN: float = 3.0
    GLASSDOOR_RATING_MAX: float = 5.0
    GLASSDOOR_CEO_APPROVAL_MIN: float = 0.0
    GLASSDOOR_CEO_APPROVAL_MAX: float = 100.0
    GLASSDOOR_REVIEW_COUNT_MIN: int = 100  # Stripe has thousands of reviews

    # LinkedIn — Stripe has 8,000+ employees as of 2024
    LINKEDIN_STAFF_COUNT_MIN: int = 1_000

    # Levels.fyi — Stripe pays top-of-market for SWEs
    ENG_SALARY_P50_MIN: int = 100_000  # conservative floor
    ENG_SALARY_P50_MAX: int = 1_000_000  # safety ceiling (TC not just base)

    # Headcount trend — any valid value is acceptable
    VALID_HEADCOUNT_TRENDS = set(HeadcountTrend)

    # Layoffs — Stripe did conduct layoffs in 2023; either True or False is valid
    # depending on whether LayoffsFyi indexes it and how recent the data is.
    LAYOFF_FLAG_IS_BOOL: bool = True  # just assert it's a bool, not a specific value
