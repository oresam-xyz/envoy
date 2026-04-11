"""Jobicy ATS adapter — URL resolver + delegator.

Jobicy is a job aggregator. The apply_url at discovery time points to a
jobicy.com listing page. This adapter resolves the real employer ATS URL via
Playwright, updates the DB, then delegates get_form() + submit() to the
matching real ATS adapter.

can_auto_submit is set per-instance inside get_form() based on the resolved
adapter. Class-level default is False (safe for the runner pre-resolution).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec
from envoy.discovery.ats_classifier import classify_ats

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.ats.jobicy")

_NAV_TIMEOUT = 30_000   # ms — Jobicy pages can be slow
_CLICK_TIMEOUT = 10_000
_REDIRECT_TIMEOUT = 15_000

# Selectors for the primary apply trigger (opens the apply panel if not already open)
_APPLY_SELECTORS = [
    "button:has-text('Apply Now')",
    "button:has-text('Apply')",
    "a:has-text('Apply Now')",
]


class JobicyATSAdapter(ATSAdapter):
    """Playwright-based URL resolver for Jobicy aggregator listings.

    Jobicy doesn't have its own ATS. This adapter:
      1. Navigates to the jobicy.com listing page
      2. Clicks "Apply for this job" (handles "Continue as Guest" if present)
      3. Captures the real employer ATS URL
      4. Updates the DB and delegates to the matching real ATS adapter

    can_auto_submit is set per-instance in get_form() based on the resolved adapter.
    Class-level default is False (no-op before resolution).
    """

    can_auto_submit: bool = False

    def __init__(self, browser: "BrowserManager", db: "DatabaseTracker") -> None:
        self._browser = browser
        self._db = db
        self._adapters: list[ATSAdapter] = []
        self._resolved_adapter: ATSAdapter | None = None

    def set_adapters(self, adapters: list[ATSAdapter]) -> None:
        """Inject the full adapter list after orchestrator builds it."""
        self._adapters = adapters

    def detect(self, apply_url: str) -> bool:
        return "jobicy.com" in apply_url.lower()

    def get_form(self, job: dict) -> FormSpec:
        return asyncio.get_event_loop().run_until_complete(self._get_form_async(job))

    async def _get_form_async(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        job_id = job.get("id", 0)

        real_url = await self._resolve_real_url(apply_url)
        new_ats_type = classify_ats(real_url)

        logger.info(
            "Jobicy resolved apply_url for job_id=%s: %s → %s (ats_type=%s)",
            job_id, apply_url, real_url, new_ats_type,
            extra={"phase": "ats", "action": "url_resolved", "job_id": job_id},
        )

        # Persist resolved URL and update job dict in-place so downstream steps use it
        self._db.update_job_ats_type(job_id, real_url, new_ats_type)
        job["apply_url"] = real_url
        job["ats_type"] = new_ats_type

        # Delegate to the real ATS adapter
        real_adapter = next(
            (a for a in self._adapters if a is not self and a.detect(real_url)),
            None,
        )
        if real_adapter is not None:
            self._resolved_adapter = real_adapter
            self.can_auto_submit = real_adapter.can_auto_submit
            logger.info(
                "Jobicy delegating to %s for job_id=%s",
                type(real_adapter).__name__, job_id,
                extra={"phase": "ats", "action": "delegate", "job_id": job_id},
            )
            return real_adapter.get_form(job)

        # No adapter for the resolved URL — still prep cover letter + CV for manual apply
        self._resolved_adapter = None
        self.can_auto_submit = False
        logger.info(
            "Jobicy: no adapter for ats_type=%s — prepping for manual apply (job_id=%s)",
            new_ats_type, job_id,
            extra={"phase": "ats", "action": "no_adapter", "job_id": job_id},
        )
        return FormSpec(
            job_id=job_id,
            ats_type=new_ats_type,
            board_token=None,
            questions=[],
            content_type="cover_letter",
        )

    async def _resolve_real_url(self, apply_url: str) -> str:
        """Navigate to a Jobicy listing page and resolve the real employer ATS URL.

        Jobicy opens the employer ATS in a new tab when the candidate clicks
        "Continue as Guest". Strategy:
          1. Set up a new-page listener on the browser context.
          2. Click "Apply Now" (opens the apply panel), then "Continue as Guest".
          3. Capture the URL of the newly opened tab.
          4. Close the new tab to keep the browser clean.
        """
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        from envoy.browser.manager import BrowserManager as _BM

        await self._browser._connect()
        context = self._browser._browser.contexts[0]

        page = await self._browser.get_page()
        new_tab = None
        try:
            await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
            await _BM.humanize(page)

            # Arm new-tab capture before clicking (Jobicy opens ATS in a new tab)
            async with context.expect_page(timeout=_REDIRECT_TIMEOUT) as page_info:
                # Open the apply panel
                opened_panel = False
                for selector in _APPLY_SELECTORS:
                    try:
                        await page.locator(selector).first.click(timeout=_CLICK_TIMEOUT)
                        opened_panel = True
                        break
                    except PlaywrightTimeoutError:
                        continue

                if not opened_panel:
                    raise ATSBlockedError(
                        f"Jobicy: could not find Apply button on listing page: {apply_url}"
                    )

                # Click "Continue as Guest" — this triggers the new-tab navigation
                try:
                    await page.locator("button:has-text('Continue as Guest')").first.click(
                        timeout=8_000
                    )
                except PlaywrightTimeoutError as exc:
                    raise ATSBlockedError(
                        f"Jobicy: 'Continue as Guest' not found after opening apply panel: {apply_url}"
                    ) from exc

            new_tab = await page_info.value
            # New tab starts at about:blank — wait for it to navigate to the real URL
            await new_tab.wait_for_url(
                lambda url: url not in ("about:blank", "", "chrome://new-tab-page/"),
                timeout=_REDIRECT_TIMEOUT,
            )
            await new_tab.wait_for_load_state("domcontentloaded", timeout=_REDIRECT_TIMEOUT)
            real_url = new_tab.url

        except ATSBlockedError:
            raise
        except Exception as exc:
            raise ATSBlockedError(
                f"Jobicy: unexpected error resolving apply URL {apply_url}: {exc}"
            ) from exc
        finally:
            if new_tab is not None:
                try:
                    await new_tab.close()
                except Exception:
                    pass

        return real_url

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        if self._resolved_adapter is not None:
            return self._resolved_adapter.submit(job, filled_form)
        raise NotImplementedError(
            "JobicyATSAdapter: no real adapter resolved — cannot auto-submit"
        )
