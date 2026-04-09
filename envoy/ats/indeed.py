"""
Indeed ATS adapter — manual-apply stub.

Indeed applications are not submitted automatically. The adapter stores jobs
in awaiting_approval with an empty FormSpec. The candidate opens the viewjob
URL and applies manually (one click for SmartApply jobs, one redirect click
for external apply jobs).

apply_url format: https://za.indeed.com/viewjob?jk={jk}
"""

from __future__ import annotations

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FilledForm, FormSpec


class IndeedATSAdapter(ATSAdapter):
    """ATS adapter for Indeed job applications.

    No automatic submission — all applications land in awaiting_approval.
    The candidate clicks the stored apply_url (viewjob page) and applies
    manually via SmartApply or the employer's external ATS.
    """

    def detect(self, apply_url: str) -> bool:
        return "indeed.com" in (apply_url or "").lower()

    def get_form(self, job: dict) -> FormSpec:
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="indeed",
            board_token=None,
            questions=[],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> None:  # type: ignore[override]
        raise NotImplementedError(
            "Indeed applies are manual — open the apply_url in a browser and apply directly."
        )
