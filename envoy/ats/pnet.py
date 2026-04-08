"""
PNet ATS adapter.

Handles Easy Apply ("I'm interested") application submission on pnet.co.za.

Apply flow (ApplyExpress):
  1. Navigate to /job/{externalId}/application/dynamic-apply?workflow=ApplyExpress
  2. Check for profile-incomplete modal — profile must have name + phone filled.
  3. Upload tailored CV via the file input.
  4. Wait for the "Send application" button to become enabled.
  5. Click submit.
  6. Poll for URL transition away from the dynamic-apply page.

Prerequisites (one-time manual setup):
  - Log in to pnet.co.za in the persistent Chrome profile
    (google-chrome --remote-debugging-port=9222 --user-data-dir=~/.envoy/chrome-profile)
  - Complete name and phone number in the PNet profile settings.
    The "Send application" button stays disabled until both fields are present.

Bot level: 2 — authenticated Playwright via persistent Chrome profile.
No credentials stored in CredentialsStore; session maintained by Chrome profile.

Discovery counterpart: envoy/discovery/adapters/pnet.py sets apply_url to the
dynamic-apply URL for Easy Apply jobs only. External PNet listings keep the job
detail page URL and remain unapplicable (ats_type=pnet, detect() returns False).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.pnet")

_APPLY_PAGE_FRAGMENT = "dynamic-apply"
_SUBMIT_BTN_SELECTOR = '[data-testid="sendApplication"]'
_PROFILE_MODAL_SELECTOR = '[data-testid="profile-completeness-edit-profile-bt"]'
_UPLOAD_TIMEOUT_S = 5
_SUBMIT_TIMEOUT_S = 15


class PNetATSAdapter(ATSAdapter):
    """Easy Apply adapter for pnet.co.za (ApplyExpress workflow).

    Args:
        browser: BrowserManager — shared Playwright CDP session.
    """

    def __init__(self, browser: "BrowserManager") -> None:
        self._browser = browser

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

    def detect(self, apply_url: str) -> bool:
        """Return True for PNet dynamic-apply URLs (Easy Apply only)."""
        lower = apply_url.lower()
        return "pnet.co.za" in lower and _APPLY_PAGE_FRAGMENT in lower

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — PNet ApplyExpress has no screener questions.

        All candidate fields (name, email, phone) are pre-filled from the PNet
        profile. The ApplicationRunner skips the resolver pass for empty forms.
        """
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

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a PNet Easy Apply application via Playwright."""
        return asyncio.run(self._async_submit(job, filled_form))

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _async_submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        job_external_id = job.get("external_id")

        page = await self._browser.get_page()

        # Step 1: Navigate to apply page
        logger.debug(
            "PNetATSAdapter: navigating to %s",
            apply_url,
            extra={"phase": "ats", "action": "navigate", "job_id": job.get("id")},
        )
        await page.goto(apply_url, wait_until="domcontentloaded", timeout=30_000)

        # Step 2: Verify we're still on PNet (not redirected to login)
        if "pnet.co.za" not in page.url:
            raise ATSBlockedError(
                f"PNet redirected away from apply page to {page.url!r}. "
                "The Chrome session may not be logged in — navigate to pnet.co.za "
                "in your Chrome window and log in, then retry."
            )

        # Allow React to render
        await asyncio.sleep(1)

        # Step 3: Check for profile-incomplete modal
        modal_btn = await page.query_selector(_PROFILE_MODAL_SELECTOR)
        if modal_btn and await modal_btn.is_visible():
            raise ATSBlockedError(
                "PNet profile is incomplete (name or phone number missing). "
                "Please log in to pnet.co.za and add your name and phone number "
                "in Profile settings, then retry."
            )

        # Step 4: Upload tailored CV
        resume_path = filled_form.resume_path
        if resume_path:
            logger.debug(
                "PNetATSAdapter: uploading CV %s",
                resume_path,
                extra={"phase": "ats", "action": "cv_upload", "job_id": job.get("id")},
            )
            cv_input = page.locator('input[type="file"]').first
            await cv_input.set_input_files(resume_path)
            # Wait for the upload XHR (POST /application/process-bff/v1/upload-cv)
            await asyncio.sleep(_UPLOAD_TIMEOUT_S)

        # Step 5: Wait for "Send application" button to become enabled
        for _ in range(20):  # up to 10 s
            btn = await page.query_selector(_SUBMIT_BTN_SELECTOR)
            if btn and not await btn.is_disabled():
                break
            await asyncio.sleep(0.5)
        else:
            raise ATSBlockedError(
                "PNet 'Send application' button is still disabled after CV upload. "
                "Profile may be incomplete or CV upload failed."
            )

        # Step 6: Click submit
        logger.info(
            "PNetATSAdapter: submitting application for job_id=%s",
            job.get("id"),
            extra={"phase": "ats", "action": "submit_click", "job_id": job.get("id")},
        )
        url_before = page.url
        await page.click(_SUBMIT_BTN_SELECTOR)

        # Step 7: Poll for success (URL transitions away from dynamic-apply page)
        for _ in range(_SUBMIT_TIMEOUT_S * 2):
            await asyncio.sleep(0.5)
            current_url = page.url
            if _APPLY_PAGE_FRAGMENT not in current_url and current_url != url_before:
                if "/error/" in current_url:
                    title = await page.title()
                    raise ATSBlockedError(
                        f"PNet returned an error after submission: {current_url!r} "
                        f"(title: {title!r})"
                    )
                logger.info(
                    "PNetATSAdapter: application submitted job_id=%s final_url=%s",
                    job.get("id"),
                    current_url,
                    extra={"phase": "ats", "action": "submitted", "job_id": job.get("id")},
                )
                return ApplicationResult(
                    success=True,
                    adapter="pnet",
                    external_id=job_external_id,
                    notes="Applied via PNet Easy Apply (ApplyExpress)",
                )

        raise ATSBlockedError(
            f"PNet application submitted but no success confirmation after {_SUBMIT_TIMEOUT_S}s. "
            f"Last URL: {page.url!r}"
        )
