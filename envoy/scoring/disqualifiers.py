"""
Hard disqualifier checks — runs before any LLM call.

Only three non-negotiable gates remain; salary, location, language, and rate
are passed as context to the LLM so it can reason about edge cases rather than
hard-rejecting them here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.discovery.schemas import Company, Job

logger = logging.getLogger("envoy.scoring.disqualifiers")


def check_disqualifiers(
    job: "Job",
    company: "Company",
    candidate: "CandidateProfile",
    floor_cache: dict | None = None,
    location_compat: dict[str, bool] | None = None,
) -> tuple[bool, str | None]:
    """Return (is_disqualified, reason) for a job/company/candidate triple.

    Only hard, non-negotiable gates run here. Salary, location, language, and
    rate mismatches are passed as context to the LLM scorer instead.

    floor_cache and location_compat are accepted but unused — kept for call-site
    compatibility during the transition to LLM-first scoring.
    """
    # 1. Company blacklisted
    if company.blacklisted:
        reason = company.blacklist_reason or "no reason given"
        return True, f"company_blacklisted: {reason}"

    # 2. Previously applied with bad outcome at this company
    if company.previously_applied and company.previous_application_outcome in (
        "rejected", "ghosted"
    ):
        return True, f"previously_applied: {company.previous_application_outcome}"

    # 3. IR35 mismatch (contract roles only)
    if job.inside_ir35 is True:
        pref = getattr(candidate, "ir35_preference", None)
        if pref == "outside_only":
            return True, "inside_ir35"

    return False, None
