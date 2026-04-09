"""
Twine (twine.net) ATS adapter — manual-approve only.

Handles proposal generation for native Twine jobs (apply_url contains "twine.net/ats/").
External Twine jobs are routed to other ATS adapters by the ATS classifier.

Never auto-submits. Applications reach ``awaiting_approval`` and wait for the
candidate to review and submit the proposal manually from their Twine account.
"""

from __future__ import annotations

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormQuestion, FormSpec


class TwineATSAdapter(ATSAdapter):
    """ATS adapter for Twine.net native apply (twine.net/ats/ URLs).

    Manual-approve only — candidates review the generated proposal and submit
    from their Twine account.
    """

    def detect(self, apply_url: str) -> bool:
        return "twine.net/ats/" in (apply_url or "")

    def get_form(self, job) -> FormSpec:  # type: ignore[override]
        return FormSpec(
            job_id=int(job.get("id", 0)) if isinstance(job, dict) else getattr(job, "id", 0),
            ats_type="twine",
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

    def submit(self, job, filled_form) -> None:  # type: ignore[override]
        raise NotImplementedError(
            "TwineATSAdapter.submit() is not implemented — "
            "Twine applications are manual-approve only to avoid account flags."
        )
