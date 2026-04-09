"""
PNet ATS adapter.

Returns an empty FormSpec for PNet Easy Apply ("ApplyExpress") jobs.
The candidate applies manually via the review queue.

Prerequisites (one-time manual setup):
  - Log in to pnet.co.za in the persistent Chrome profile
    (google-chrome --remote-debugging-port=9222 --user-data-dir=~/.envoy/chrome-profile)
  - Complete name and phone number in the PNet profile settings.

Bot level: 2 — authenticated Playwright via persistent Chrome profile.
No credentials stored in CredentialsStore; session maintained by Chrome profile.

Discovery counterpart: envoy/discovery/adapters/pnet.py sets apply_url to the
dynamic-apply URL for Easy Apply jobs only. External PNet listings keep the job
detail page URL and remain unapplicable (ats_type=pnet, detect() returns False).
"""

from __future__ import annotations

import logging

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormSpec

logger = logging.getLogger("envoy.ats.pnet")

_APPLY_PAGE_FRAGMENT = "dynamic-apply"


class PNetATSAdapter(ATSAdapter):
    """Easy Apply adapter for pnet.co.za (ApplyExpress workflow)."""

    def detect(self, apply_url: str) -> bool:
        """Return True for PNet dynamic-apply URLs (Easy Apply only)."""
        lower = apply_url.lower()
        return "pnet.co.za" in lower and _APPLY_PAGE_FRAGMENT in lower

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — PNet ApplyExpress has no screener questions."""
        logger.debug(
            "PNetATSAdapter.get_form: job_id=%s",
            job.get("id"),
            extra={"phase": "ats", "action": "get_form", "job_id": job.get("id")},
        )
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="pnet",
            board_token=None,
            questions=[],
        )
