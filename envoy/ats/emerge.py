"""
e-Merge IT Recruitment ATS adapter.

Apply flow:
  1. Navigate to the job detail page (the apply_url) using Playwright.
  2. Locate the Contact Form 7 (CF7) hidden fields to extract post_id, form_id,
     and unit_tag for tracking.
  3. Upload the candidate's CV to the file input (`input[type="file"]`).
  4. Handle reCAPTCHA:
     - v3 (invisible): playwright-stealth / Google's own bypass handles it.
     - v2 (checkbox): `CaptchaSolver.solve_recaptcha_v2(page)` (verify type
       during testing — see plan note in sorted-percolating-charm.md).
  5. Submit the form and wait for the CF7 success indicator
     (`.wpcf7-mail-sent-ok` div or JSON `{"status":"mail_sent"}`).

get_form() returns an empty FormSpec (zero questions). ApplicationRunner will
skip the resolver pass entirely — CV is the only submission artefact required.
The board_token stores CF7 metadata as JSON for use by submit().

No credentials required — e-Merge does not require a login to apply.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

logger = logging.getLogger("envoy.ats.emerge")

_EP_HOSTS = {"e-merge.co.za", "www.e-merge.co.za"}

# Timeouts (seconds)
_PAGE_LOAD_TIMEOUT = 30_000     # ms — Playwright uses milliseconds
_FORM_TIMEOUT = 15_000          # ms
_SUBMIT_POLL_INTERVAL = 1.0     # s
_SUBMIT_TIMEOUT = 30            # s — total wait for success indicator


class EmergeATSAdapter(ATSAdapter):
    """ATS adapter for e-Merge IT Recruitment (WordPress + CF7)."""

    def __init__(self, browser: Any) -> None:
        self._browser = browser

    def detect(self, apply_url: str) -> bool:
        return "e-merge.co.za" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — CF7 has no screening questions.

        The board_token carries CF7 hidden-field metadata so submit() can
        identify the form. This is fetched synchronously via asyncio.run().
        """
        apply_url = job.get("apply_url", "")
        job_id = job.get("id", 0)

        try:
            board_token = asyncio.run(self._extract_cf7_metadata(apply_url))
        except Exception as exc:
            logger.warning(
                "e-Merge: could not extract CF7 metadata for %s: %s",
                apply_url,
                exc,
                extra={"phase": "ats", "action": "get_form_error"},
            )
            board_token = None

        return FormSpec(
            job_id=job_id,
            ats_type="emerge",
            board_token=board_token,
            questions=[],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        resume_path = filled_form.resume_path

        if not resume_path:
            return ApplicationResult(
                success=False,
                adapter="emerge",
                external_id=None,
                notes="No resume path provided",
            )

        post_id = _extract_post_id(apply_url, filled_form.form_spec.board_token)

        try:
            result = asyncio.run(self._async_submit(apply_url, resume_path, post_id))
            return result
        except ATSBlockedError:
            raise
        except Exception as exc:
            logger.error(
                "e-Merge submit failed for %s: %s",
                apply_url,
                exc,
                extra={"phase": "ats", "action": "submit_error"},
            )
            return ApplicationResult(
                success=False,
                adapter="emerge",
                external_id=post_id,
                notes=str(exc)[:500],
            )

    # ── Async implementation ─────────────────────────────────────────────────

    async def _extract_cf7_metadata(self, apply_url: str) -> str | None:
        """Fetch the job page and extract CF7 hidden field values."""
        page = await self._browser.get_page()
        try:
            await page.goto(apply_url, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")
            await _assert_not_blocked(page)

            wpcf7_id = await _get_input_value(page, 'input[name="_wpcf7"]')
            container_post = await _get_input_value(page, 'input[name="_wpcf7_container_post"]')
            unit_tag = await _get_input_value(page, 'input[name="_wpcf7_unit_tag"]')

            if not container_post:
                return None

            return json.dumps({
                "wpcf7_id": wpcf7_id,
                "container_post": container_post,
                "unit_tag": unit_tag,
            })
        finally:
            pass  # keep page alive — BrowserManager manages lifecycle

    async def _async_submit(
        self,
        apply_url: str,
        resume_path: str,
        post_id: str | None,
    ) -> ApplicationResult:
        page = await self._browser.get_page()

        await page.goto(apply_url, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")
        await _assert_not_blocked(page)

        # Wait for CF7 form to render
        try:
            await page.wait_for_selector(".wpcf7-form", timeout=_FORM_TIMEOUT)
        except Exception:
            raise ATSBlockedError(
                f"e-Merge: CF7 form not found on {apply_url}"
            )

        # Upload CV file
        file_input = await page.query_selector('input[type="file"]')
        if file_input is None:
            raise ATSBlockedError(
                f"e-Merge: file input not found on {apply_url}"
            )
        await file_input.set_input_files(resume_path)

        # Submit the form
        submit_btn = await page.query_selector(
            'input[type="submit"].wpcf7-submit, button[type="submit"]'
        )
        if submit_btn is None:
            raise ATSBlockedError(
                f"e-Merge: submit button not found on {apply_url}"
            )
        await submit_btn.click()

        # Poll for CF7 success/error indicator
        elapsed = 0.0
        while elapsed < _SUBMIT_TIMEOUT:
            await asyncio.sleep(_SUBMIT_POLL_INTERVAL)
            elapsed += _SUBMIT_POLL_INTERVAL

            # Success: .wpcf7-mail-sent-ok becomes visible
            success_el = await page.query_selector(".wpcf7-mail-sent-ok")
            if success_el:
                is_visible = await success_el.is_visible()
                if is_visible:
                    logger.info(
                        "e-Merge: application submitted successfully post_id=%s",
                        post_id,
                        extra={"phase": "ats", "action": "submit_success"},
                    )
                    return ApplicationResult(
                        success=True,
                        adapter="emerge",
                        external_id=post_id,
                        notes="CF7 mail sent",
                    )

            # Failure: .wpcf7-mail-sent-ng or .wpcf7-spam-blocked
            error_el = await page.query_selector(
                ".wpcf7-mail-sent-ng, .wpcf7-spam-blocked, .wpcf7-validation-errors"
            )
            if error_el:
                is_visible = await error_el.is_visible()
                if is_visible:
                    error_text = await error_el.inner_text()
                    raise ATSBlockedError(
                        f"e-Merge: CF7 submission failed — {error_text[:200]}"
                    )

        raise ATSBlockedError(
            f"e-Merge: timed out waiting for CF7 success indicator on {apply_url}"
        )


# ── Helpers ────────────────────────────────────────────────────────────────────


async def _assert_not_blocked(page: Any) -> None:
    title = (await page.title()).lower()
    if any(t in title for t in ("404", "not found", "error", "blocked")):
        raise ATSBlockedError(f"e-Merge: unexpected page title '{title}' at {page.url}")


async def _get_input_value(page: Any, selector: str) -> str | None:
    el = await page.query_selector(selector)
    if el is None:
        return None
    return await el.get_attribute("value")


def _extract_post_id(apply_url: str, board_token: str | None) -> str | None:
    """Extract WP post ID from board_token JSON or fall back to URL slug."""
    if board_token:
        try:
            data = json.loads(board_token)
            return data.get("container_post")
        except (json.JSONDecodeError, AttributeError):
            pass

    # Fallback: try to extract a numeric ID from the URL
    m = re.search(r"/(\d+)/?$", apply_url)
    return m.group(1) if m else None
