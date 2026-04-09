"""
Executive Placements ATS adapter.

Returns an empty FormSpec for ExecutivePlacements / JobPlacements one-click apply jobs.
The candidate applies manually via the review queue.

Prerequisites for the apply page:
  - Chrome running with --remote-debugging-port=9222
  - EP credentials in CredentialsStore (for reference only):
      executive_placements_username
      executive_placements_password
"""

from __future__ import annotations

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormSpec


class ExecutivePlacementsATSAdapter(ATSAdapter):
    """ATS adapter for ExecutivePlacements / JobPlacements (one-click apply)."""

    def detect(self, apply_url: str) -> bool:
        lower = apply_url.lower()
        return "executiveplacements.com" in lower or "jobplacements.com" in lower

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — EP is a one-click apply platform."""
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="executive_placements",
            board_token=None,
            questions=[],
        )

