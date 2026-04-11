"""
Upwork ATS adapter — manual-approve only.

Handles proposal generation for Upwork job listings. Never auto-submits —
each proposal costs 6 Connects (~$0.90). Applications reach awaiting_approval
for candidate review and manual submission from their Upwork account.

Proposal form fields:
  proposal_text — textarea, main proposal body. ApplicationRunner generates
                  a freelance pitch via generate_freelance_proposal() and
                  injects it here (consistent with all other freelance adapters).
  bid_amount    — optional input_text for hourly rate or fixed-price bid.
                  Pre-filled from the job's posted budget by the resolver's
                  Level 1 bid_amount mapping; left blank if no budget listed.

detect() matches Upwork job listing URLs (/jobs/..._~{id}/).
get_form() returns a static FormSpec with the above two fields plus any
screening questions scraped from the Playwright apply page (if available).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormQuestion, FormSpec

if TYPE_CHECKING:
    pass

logger = logging.getLogger("envoy.ats.upwork")

# Job URL: /jobs/{title-slug}_~{hex-id}/
_JOB_ID_RE = re.compile(r"_~([0-9a-f]+)", re.IGNORECASE)


class UpworkATSAdapter(ATSAdapter):
    """ATS adapter for Upwork freelance project applications.

    Manual-approve only — candidates review the generated proposal and bid,
    then submit from their Upwork account to preserve Connects credits.
    """

    def detect(self, apply_url: str) -> bool:
        return "upwork.com/jobs/" in (apply_url or "")

    def get_form(self, job) -> FormSpec:  # type: ignore[override]
        """Return a FormSpec for the Upwork proposal.

        Static fields always present: cover_letter + bid_amount.
        Screening questions scraped from the apply page are appended when
        a BrowserManager is available; falls back to static-only on any error.
        """
        job_id = self._extract_job_id(job)

        # TODO: when auto-submit is implemented, remove bid_amount from questions
        # and store pricing context in board_token instead:
        #   board_token = json.dumps({
        #       "recommended_bid": raw.get("connects_cost"),  # Upwork doesn't expose
        #       "budget_min": job.get("salary_min"),          # recommended_bid directly;
        #       "budget_max": job.get("salary_max"),          # use budget midpoint.
        #       "salary_period": job.get("salary_period"),
        #   })
        # Then compute in submit(): budget_max → budget_min → midpoint → fallback.
        # This matches the Freelancer/PPH pattern and prevents currency confusion.
        static_questions = [
            FormQuestion(
                name="proposal_text",
                label="Proposal",
                field_type="textarea",
                required=True,
            ),
            FormQuestion(
                name="bid_amount",
                label="Bid / Hourly Rate",
                field_type="input_text",
                required=False,
            ),
        ]

        return FormSpec(
            job_id=job_id,
            ats_type="upwork",
            board_token=None,
            content_type="proposal",
            questions=static_questions,
        )

    def submit(self, job, filled_form) -> None:  # type: ignore[override]
        raise NotImplementedError(
            "UpworkATSAdapter.submit() is not implemented — "
            "Upwork proposals require manual submission to preserve Connects credits."
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_job_id(job) -> int:
        """Return the DB job ID from the job object or dict."""
        if isinstance(job, dict):
            return int(job.get("id", 0))
        return int(getattr(job, "id", 0))
