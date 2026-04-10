"""
Twine (twine.net) ATS adapter — manual-approve only.

Handles proposal generation for native Twine jobs (apply_url contains "twine.net/ats/").
External Twine jobs are routed to other ATS adapters by the ATS classifier.

Never auto-submits. Applications reach ``awaiting_approval`` and wait for the
candidate to review and submit the proposal manually from their Twine account.
"""

from __future__ import annotations

import logging
import re

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import FormQuestion, FormSpec

logger = logging.getLogger("envoy.ats.twine")

_COLLAB_ID_RE = re.compile(r"/ats/([a-zA-Z0-9]+)")
_SINGLE_COLLAB_URL = "https://www.twine.net/api/notices/collaboration/{}"
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _fetch_current_pitches(apply_url: str, fallback: int) -> int:
    """Return the current num_of_pitches for a Twine collaboration.

    Attempts a fresh GET to the single-item API endpoint. Falls back to the
    stored *fallback* value on any error (404, network, parse failure).
    """
    m = _COLLAB_ID_RE.search(apply_url or "")
    if not m:
        return fallback
    collab_id = m.group(1)
    try:
        resp = httpx.get(
            _SINGLE_COLLAB_URL.format(collab_id),
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            timeout=10.0,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            data = resp.json()
            # API may wrap the object under a "collaboration" key or return it directly
            collab = data.get("collaboration") or data
            pitches = collab.get("num_of_pitches")
            if pitches is not None:
                return int(pitches)
    except Exception as exc:
        logger.debug("Twine: pitch count refresh failed for %r: %s", apply_url, exc)
    return fallback


class TwineATSAdapter(ATSAdapter):
    """ATS adapter for Twine.net native apply (twine.net/ats/ URLs).

    Manual-approve only — candidates review the generated proposal and submit
    from their Twine account.
    """

    def detect(self, apply_url: str) -> bool:
        return "twine.net/ats/" in (apply_url or "")

    def get_form(self, job) -> FormSpec:  # type: ignore[override]
        # Re-check the current pitch count before doing any work.
        # Discovery data can be stale: a job stored at 19 pitches may already
        # be at 25+ (the free-account bid limit) by the time we prepare a proposal.
        raw = job.get("raw", {}) if isinstance(job, dict) else getattr(job, "raw", {}) or {}
        stored_pitches: int = int(raw.get("num_of_pitches") or 0)
        no_limits: bool = bool(raw.get("no_pitch_limits", False))
        apply_url: str = (
            job.get("apply_url", "") if isinstance(job, dict) else getattr(job, "apply_url", "")
        ) or ""

        if not no_limits:
            current_pitches = _fetch_current_pitches(apply_url, stored_pitches)
            if current_pitches != stored_pitches:
                logger.info(
                    "Twine: pitch count updated %d → %d for %r",
                    stored_pitches,
                    current_pitches,
                    apply_url,
                )
            if current_pitches >= 25:
                raise ATSBlockedError(
                    f"Twine listing has reached the pitch limit "
                    f"({current_pitches}/25) — cannot bid on free account"
                )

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
