"""
Career Junction ATS adapter.

Fetches the apply type (native vs third_party) from careerjunction.co.za
apply pages via Playwright. No screening questions on CJ — returns empty FormSpec.

Prerequisites:
  - Chrome running with --remote-debugging-port=9222 --user-data-dir=~/.envoy/chrome-profile
  - Logged into careerjunction.co.za in that Chrome window (one-time manual setup).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import FormSpec

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.careerjunction")

_APPLY_HOST = "www.careerjunction.co.za"
_APPLY_PATH_PREFIX = "/application/apply-link/"
_ERROR_URL_FRAGMENT = "/error"

# Selectors
_APPLY_BTN = 'input[name="ApplyNow"]'
_THIRD_PARTY_CLASS = "third-party-apply"

_NAV_TIMEOUT = 15_000   # ms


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
        # apply_type is recorded in board_token for informational purposes.
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="careerjunction",
            board_token=apply_type,  # "third_party" or "native"
            questions=[],
        )


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_job_id(apply_url: str) -> str:
    import re
    m = re.search(r"/apply-link/(\d+)", apply_url)
    return m.group(1) if m else "unknown"


_LOGIN_URL_SIGNALS = ("/login", "/sign-in", "/signin", "/auth/")
_LOGIN_TITLE_SIGNALS = ("log in", "sign in", "login")


async def _check_page_ok(page, apply_url: str) -> None:
    """Raise ATSSessionExpiredError or ATSBlockedError on unexpected pages."""
    current = page.url.lower()
    if any(s in current for s in _LOGIN_URL_SIGNALS):
        raise ATSSessionExpiredError(
            "careerjunction", f"CareerJunction: redirected to login page — {page.url}"
        )
    title = (await page.title()).lower()
    if any(t in title for t in _LOGIN_TITLE_SIGNALS):
        raise ATSSessionExpiredError(
            "careerjunction", f"CareerJunction: login page detected — title={title!r}"
        )
    if _ERROR_URL_FRAGMENT in current:
        raise ATSBlockedError(
            f"CareerJunction: listing unavailable or expired — {apply_url}"
        )
    if "blocked" in title or "access denied" in title or "something went wrong" in title:
        raise ATSBlockedError(
            f"CareerJunction: page blocked — title={title!r} url={page.url}"
        )
