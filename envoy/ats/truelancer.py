"""
Truelancer ATS adapter — manual-approve only.

Bidding on Truelancer requires credits and human judgment on bid amount.
This adapter never auto-submits. Applications reach ``awaiting_approval``
and wait for the candidate to review and submit the proposal manually
from their Truelancer account.

``get_form()`` returns a FormSpec so the LLM can draft a proposal via the
normal ApplicationRunner answer flow. ``submit()`` is not implemented.
"""

from __future__ import annotations

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormQuestion, FormSpec


class TruelancerATSAdapter(ATSAdapter):
    """Adapter for Truelancer.com project listings.

    Manual-approve only — no auto-submission to preserve credits budget.
    """

    def detect(self, apply_url: str) -> bool:
        return "truelancer.com/freelance-project/" in (apply_url or "")

    def get_form(self, job: dict) -> FormSpec:
        import json as _json
        # TODO: when auto-submit is implemented, remove bid_amount from questions
        # and store pricing context in board_token instead:
        #   board_token = _json.dumps({
        #       "recommended_bid": raw.get("recommended_bid"),
        #       "budget_min": job.get("salary_min"),
        #       "budget_max": job.get("salary_max"),
        #   })
        # Then compute in submit(): recommended_bid → budget midpoint → fallback.
        # This matches the Freelancer pattern and prevents currency confusion.
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="truelancer",
            board_token=None,
            content_type="proposal",
            questions=[
                FormQuestion(
                    name="proposal_text",
                    label="Proposal (cover letter)",
                    field_type="textarea",
                    required=True,
                ),
                FormQuestion(
                    name="bid_amount",
                    label="Bid amount (USD)",
                    field_type="input_text",
                    required=False,
                ),
            ],
        )

    def submit(self, job: dict, filled_form) -> None:  # type: ignore[override]
        raise NotImplementedError(
            "TruelancerATSAdapter.submit() is not implemented — "
            "Truelancer applications are manual-approve only to preserve credits budget."
        )
