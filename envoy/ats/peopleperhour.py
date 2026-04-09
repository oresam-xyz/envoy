"""
PeoplePerHour ATS adapter.

PPH proposals are not submitted automatically — the agent generates a
proposal text + bid amount and stores them in awaiting_approval so the
candidate can review, edit, and paste into PPH manually.

Proposal form fields:
  proposal_text  — textarea labelled "Proposal"
                   ApplicationRunner detects this field name and calls
                   generate_freelance_proposal() — a freelance-pitch generator
                   that uses the poster name as the greeting and writes
                   direct pitch copy rather than a cover letter.
  bid_amount     — optional input_text labelled "Bid amount (£)"
                   Pre-filled from the job's posted budget by the resolver's
                   Level 1 bid-amount mapping; left blank if no budget listed.
"""

from __future__ import annotations

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormQuestion, FormSpec


class PeoplePerHourATSAdapter(ATSAdapter):
    """ATS adapter for PeoplePerHour freelance project applications."""

    def detect(self, apply_url: str) -> bool:
        return "peopleperhour.com/freelance-jobs/" in (apply_url or "")

    def get_form(self, job: dict) -> FormSpec:
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="peopleperhour",
            board_token=None,
            content_type="proposal",
            questions=[
                FormQuestion(
                    name="proposal_text",
                    label="Proposal",
                    field_type="textarea",
                    required=True,
                ),
                FormQuestion(
                    name="bid_amount",
                    label="Bid amount (£)",
                    field_type="input_text",
                    required=False,  # optional — user edits during awaiting_approval review
                ),
            ],
        )
