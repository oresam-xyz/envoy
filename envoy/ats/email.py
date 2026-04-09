"""
EmailATSAdapter — apply to jobs that expose a recruiter email address.

When a job's apply_url is a mailto: link (or the listing body contains a
recruiter email), this adapter returns an empty FormSpec. The candidate
applies manually via the review queue using the prepared cover letter.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import FormSpec

_PLAIN_EMAIL_RE = re.compile(r'^[\w.+-]+@[\w-]+(\.[\w-]+)+$', re.IGNORECASE)


def _extract_email(apply_url: str) -> str:
    """Extract the recipient address from a mailto: URL or plain email string."""
    url = apply_url.strip()
    if url.lower().startswith("mailto:"):
        return urlparse(url).path.strip()
    return url


class EmailATSAdapter(ATSAdapter):
    """ATS adapter for recruiter-email apply paths."""

    def detect(self, apply_url: str) -> bool:
        """Return True for mailto: URLs or plain email addresses."""
        url = apply_url.strip()
        return url.lower().startswith("mailto:") or bool(_PLAIN_EMAIL_RE.match(url))

    def get_form(self, job: dict) -> FormSpec:
        """Return a synthetic FormSpec — no network call needed."""
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="email",
            board_token=None,
            questions=[],
        )
