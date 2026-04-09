"""
Freelancer.com ATS adapter — manual-approve only.

Bidding on Freelancer.com costs Connects (a limited paid credit). This adapter
never auto-submits. Applications reach ``awaiting_approval`` and wait for the
candidate to review and submit the proposal manually (or approve for future
automated submission once a Connect budget strategy is defined).

``get_form()`` returns a FormSpec describing the proposal fields so the LLM
can draft a proposal text via the normal ApplicationRunner answer flow.
``submit()`` is intentionally not implemented — ApplicationRunner will never
call it because the application stays in ``awaiting_approval``.
"""

from __future__ import annotations

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormQuestion, FormSpec


class FreelancerATSAdapter(ATSAdapter):
    """Adapter for Freelancer.com project listings.

    Manual-approve only — no auto-submission to preserve Connects budget.
    """

    def detect(self, apply_url: str) -> bool:
        return "freelancer.com/projects/" in (apply_url or "")

    def get_form(self, job: dict) -> FormSpec:
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="freelancer",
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
                    label="Bid amount",
                    field_type="input_text",
                    required=False,
                ),
            ],
        )

    def submit(self, job: dict, filled_form) -> None:  # type: ignore[override]
        raise NotImplementedError(
            "FreelancerATSAdapter.submit() is not implemented — "
            "Freelancer applications are manual-approve only to preserve Connects budget."
        )
