"""
Career Junction ATS adapter.

Playwright-driven CV-on-file application submission via careerjunction.co.za.

Career Junction's apply flow (explored with a real account, 2026-04-06):
  - /application/apply-link/{id} shows a two-step pre-filled form:
      ① Email (from CJ account)
      ② CV on file (already uploaded to CJ profile)
  - Single "Continue to application" submit button — no screening questions.
  - Two apply types detected by the button's CSS class:
      third_party  → class contains "third-party-apply":
                     POSTing the form records the application in CJ AND
                     opens the external employer/agency URL in a new browser tab.
                     The external URL is returned by the POST response.
      native       → no "third-party-apply" class:
                     POST fully submits the application within CJ.

Prerequisites:
  - Chrome running with --remote-debugging-port=9222 --user-data-dir=~/.envoy/chrome-profile
  - Logged into careerjunction.co.za in that Chrome window (one-time manual setup).
    No credentials stored — session lives in the Chrome profile.

AnswerResolver is NOT called — there are no screening questions to answer.
The adapter submits the form as-is with the CV already on the CJ profile.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.careerjunction")

_APPLY_HOST = "www.careerjunction.co.za"
_APPLY_PATH_PREFIX = "/application/apply-link/"
_BASE_URL = "https://www.careerjunction.co.za"
_ERROR_URL_FRAGMENT = "/error"

# Selectors
_APPLY_BTN = 'input[name="ApplyNow"]'
_THIRD_PARTY_CLASS = "third-party-apply"

# Timeouts
_NAV_TIMEOUT = 15_000   # ms
_POPUP_TIMEOUT = 10_000  # ms waiting for new tab after submit


class CareerJunctionATSAdapter(ATSAdapter):
    """Playwright-based apply adapter for careerjunction.co.za.

    Args:
        browser: BrowserManager instance (shared, CDP to persistent Chrome profile).
    """

    def __init__(self, browser: "BrowserManager") -> None:
        self._browser = browser

    def detect(self, apply_url: str) -> bool:
        return _APPLY_PATH_PREFIX in apply_url and _APPLY_HOST in apply_url

    def get_form(self, job: dict) -> FormSpec:
        return asyncio.get_event_loop().run_until_complete(self._get_form_async(job))

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        return asyncio.get_event_loop().run_until_complete(self._submit_async(job, filled_form))

    # ── Async implementation ──────────────────────────────────────────────────

    async def _get_form_async(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        job_id = _extract_job_id(apply_url)

        page = await self._browser.get_page()
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")

        await _check_page_ok(page, apply_url)

        # Detect apply type from button class
        btn_class = await page.get_attribute(_APPLY_BTN, "class") or ""
        apply_type = "third_party" if _THIRD_PARTY_CLASS in btn_class else "native"

        logger.info(
            "CareerJunction get_form job_id=%s apply_type=%s",
            job_id,
            apply_type,
            extra={"phase": "ats", "action": "get_form", "job_id": job_id},
        )

        # CJ apply-link has no screening questions — return a minimal FormSpec.
        # apply_type is recorded in board_token for use in submit().
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="careerjunction",
            board_token=apply_type,  # "third_party" or "native"
            questions=[],
        )

    async def _submit_async(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        job_id = _extract_job_id(apply_url)
        apply_type = filled_form.form_spec.board_token or "native"

        page = await self._browser.get_page()
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await _check_page_ok(page, apply_url)

        context = page.context
        external_url: str | None = None

        if apply_type == "third_party":
            # The POST response opens the external URL in a new tab — capture it.
            try:
                async with context.expect_page(timeout=_POPUP_TIMEOUT) as popup_info:
                    await page.click(_APPLY_BTN)
                popup_page = await popup_info.value
                await popup_page.wait_for_load_state("domcontentloaded", timeout=_NAV_TIMEOUT)
                external_url = popup_page.url
                logger.info(
                    "CareerJunction third-party submit: external_url=%s job_id=%s",
                    external_url,
                    job_id,
                    extra={"phase": "ats", "action": "submit_third_party"},
                )
                # Leave the popup open — ApplicationRunner may want to inspect it.
            except Exception as exc:
                logger.warning(
                    "CareerJunction: could not capture third-party popup for job_id=%s: %s",
                    job_id,
                    exc,
                    extra={"phase": "ats", "action": "popup_miss"},
                )
                # Fall through — the main-tab POST still records the application.
                await page.click(_APPLY_BTN)
        else:
            # CJ-native: click submit, wait for navigation away from apply-link.
            url_before = page.url
            await page.click(_APPLY_BTN)
            for _ in range(20):
                await asyncio.sleep(0.5)
                if page.url != url_before:
                    break

        notes = f"external_url={external_url}" if external_url else "CJ-native submit"
        return ApplicationResult(
            success=True,
            adapter="careerjunction",
            external_id=f"careerjunction_{job_id}",
            notes=notes,
        )


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_job_id(apply_url: str) -> str:
    import re
    m = re.search(r"/apply-link/(\d+)", apply_url)
    return m.group(1) if m else "unknown"


async def _check_page_ok(page, apply_url: str) -> None:
    """Raise ATSBlockedError if the page landed on an error or block page."""
    current = page.url.lower()
    if _ERROR_URL_FRAGMENT in current:
        raise ATSBlockedError(
            f"CareerJunction: listing unavailable or expired — {apply_url}"
        )
    title = (await page.title()).lower()
    if "blocked" in title or "access denied" in title or "something went wrong" in title:
        raise ATSBlockedError(
            f"CareerJunction: page blocked — title={title!r} url={page.url}"
        )
