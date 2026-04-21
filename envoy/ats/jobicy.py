"""Jobicy ATS adapter — URL resolver + delegator.

Jobicy is a job aggregator. The apply_url at discovery time points to a
jobicy.com listing page. This adapter resolves the real employer ATS URL via
the Jobicy signals.php AJAX endpoint (httpx-first, Playwright fallback), then
delegates get_form() + submit() to the matching real ATS adapter.

can_auto_submit is set per-instance inside get_form() based on the resolved
adapter. Class-level default is True so the dashboard settings toggle appears
for "jobicy"; the per-instance value set in get_form() is authoritative at runtime.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec
from envoy.discovery.ats_classifier import classify_ats

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.ats.jobicy")

_NAV_TIMEOUT = 30_000
_CLICK_TIMEOUT = 10_000
_REDIRECT_TIMEOUT = 15_000
_HTTPX_TIMEOUT = 20.0

_APPLY_SELECTORS = [
    "button:has-text('Apply Now')",
    "button:has-text('Apply')",
    "a:has-text('Apply Now')",
]

_SIGNALS_URL = "https://jobicy.com/signals.php"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}


class JobicyATSAdapter(ATSAdapter):
    """URL resolver for Jobicy aggregator listings.

    Jobicy doesn't have its own ATS. This adapter:
      1. Resolves the real employer ATS URL via signals.php (httpx) or Playwright fallback
      2. Updates the DB and delegates to the matching real ATS adapter

    can_auto_submit is set per-instance in get_form() based on the resolved adapter.
    Class-level default is True so the dashboard settings toggle appears for "jobicy".
    """

    can_auto_submit: bool = True
    source_name = "jobicy"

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

        self._db.update_job_ats_type(job_id, real_url, new_ats_type)
        job["apply_url"] = real_url
        job["ats_type"] = new_ats_type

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
        """Resolve real employer ATS URL — httpx signals.php first, Playwright fallback."""
        try:
            return await self._resolve_via_signals(apply_url)
        except Exception as exc:
            logger.warning(
                "Jobicy: signals.php approach failed (%s) — falling back to Playwright",
                exc,
            )
        return await self._resolve_via_playwright(apply_url)

    async def _resolve_via_signals(self, apply_url: str) -> str:
        """POST to Jobicy's signals.php AJAX endpoint to get the real ATS URL.

        Jobicy embeds a per-page nonce and an obfuscated WP action name in the
        inline JS of every listing page inside a ``requestData`` object.  We
        scrape those two values and POST directly to /signals.php — identical to
        what the browser JS does when "Continue as Guest" is clicked.
        """
        post_id_match = re.search(r"/jobs/(\d+)", apply_url)
        if not post_id_match:
            raise ValueError(f"Cannot parse post_id from URL: {apply_url}")
        post_id = post_id_match.group(1)

        async with httpx.AsyncClient(
            headers={**_HEADERS, "Referer": apply_url},
            follow_redirects=True,
            timeout=_HTTPX_TIMEOUT,
        ) as client:
            resp = await client.get(apply_url)
            resp.raise_for_status()
            html = resp.text

            # The requestData JS object contains the obfuscated action and nonce.
            # Scrape the block first to avoid matching unrelated JS objects.
            block_m = re.search(r"var requestData\s*=\s*\{(.*?)\}", html, re.DOTALL)
            if not block_m:
                raise ValueError("requestData block not found on Jobicy listing page")
            block = block_m.group(1)

            action_m = re.search(r"['\"]action['\"]\s*:\s*['\"]([^'\"]+)['\"]", block)
            nonce_m = re.search(r"['\"]nonce['\"]\s*:\s*['\"]([^'\"]+)['\"]", block)
            if not action_m or not nonce_m:
                raise ValueError("action/nonce not found in requestData block")

            payload = {
                "action": action_m.group(1),
                "nonce": nonce_m.group(1),
                "post_id": post_id,
                "increment_clicks": "true",
            }

            result = await client.post(_SIGNALS_URL, data=payload)
            result.raise_for_status()
            data = result.json()

        real_url = data.get("url", "")
        if not real_url:
            raise ValueError(f"signals.php returned no URL: {data}")
        return real_url

    async def _resolve_via_playwright(self, apply_url: str) -> str:
        """Playwright fallback: capture the ATS URL from the new tab opened by Jobicy."""
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        from envoy.browser.manager import BrowserManager as _BM

        await self._browser._connect()
        context = self._browser._browser.contexts[0]

        page = await self._browser.get_page()
        new_tab = None
        try:
            await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
            await _BM.humanize(page)

            async with context.expect_page(timeout=_REDIRECT_TIMEOUT) as page_info:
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

                try:
                    await page.locator("button:has-text('Continue as Guest')").first.click(
                        timeout=8_000
                    )
                except PlaywrightTimeoutError as exc:
                    raise ATSBlockedError(
                        f"Jobicy: 'Continue as Guest' not found after opening apply panel: {apply_url}"
                    ) from exc

            new_tab = await page_info.value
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
