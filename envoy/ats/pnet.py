"""
PNet ATS adapter.

Handles PNet ApplyExpress ("Easy Apply") jobs via Playwright + persistent Chrome
session. The candidate's PNet profile is pre-filled — ApplyExpress presents a
confirmation page with a single submit button.

Prerequisites (one-time manual setup):
  - Log in to pnet.co.za in the persistent Chrome profile, OR log in via Firefox.
    (google-chrome --remote-debugging-port=9222 --user-data-dir=~/.envoy/chrome-profile)
  - Complete name and phone number in the PNet profile settings.

Session strategy:
  1. Chrome CDP (BrowserManager) — preferred; reuses the persistent Chrome session.
  2. Firefox fallback — if Chrome is not logged in, cookies are read from
     ~/.mozilla/firefox/*/cookies.sqlite and injected into the Playwright context.
     No user action required as long as Firefox has an active pnet.co.za session.

Bot level: 2 — authenticated Playwright via persistent Chrome profile (or Firefox fallback).
No credentials stored in CredentialsStore; session maintained by browser profile.

Discovery counterpart: envoy/discovery/adapters/pnet.py sets apply_url to the
dynamic-apply URL for Easy Apply jobs only. External PNet listings keep the job
detail page URL and remain unapplicable (ats_type=pnet, detect() returns False).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec
from envoy.browser.firefox_cookies import (
    inject_into_playwright,
    read_firefox_cookies,
    verify_session_httpx,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.pnet")

_APPLY_PAGE_FRAGMENT = "dynamic-apply"
_NAV_TIMEOUT = 20_000  # ms
_CONFIRM_TIMEOUT = 10_000  # ms after submit click

# Selectors tried in order when looking for the submit button.
# Primary: data-testid="sendApplication" (confirmed via DOM inspection of live page).
# Fallbacks cover potential layout changes.
_SUBMIT_SELECTORS = [
    "button[data-testid='sendApplication']",
    "button[data-testid='apply-button']",
    "button[data-testid='submit-button']",
    "button:has-text('Send application')",
    "button:has-text('Send Application')",
    "button[type='submit']:not([id*='claude'])",
    "button:has-text('Apply Now')",
    "button:has-text('Apply')",
    "button:has-text('Submit Application')",
]

_LOGIN_URL_SIGNALS = ("/login", "/sign-in", "/signin", "/auth/", "/account/login")
_LOGIN_TITLE_SIGNALS = ("log in", "sign in", "login")
_SUCCESS_URL_SIGNALS = ("/success", "/thank", "/confirmation", "/applied", "/complete")
_SUCCESS_TITLE_SIGNALS = (
    "application submitted",
    "successfully applied",
    "thank you",
    "application complete",
)


class PNetATSAdapter(ATSAdapter):
    """Easy Apply adapter for pnet.co.za (ApplyExpress workflow).

    Args:
        browser: BrowserManager instance (shared CDP connection to persistent
                 Chrome profile). Required for submit(); optional for get_form().
    """

    can_auto_submit = True
    source_name = "pnet"

    def __init__(self, browser: "BrowserManager | None" = None) -> None:
        self._browser = browser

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

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Click the ApplyExpress confirm button using the persistent Chrome session.

        Navigates to the dynamic-apply URL, checks the session is active, finds
        the submit button, clicks it, and waits for the success page.
        """
        if self._browser is None:
            return ApplicationResult(
                success=False,
                notes="PNetATSAdapter.submit requires a BrowserManager — "
                      "pass browser= to the constructor",
            )
        return asyncio.get_event_loop().run_until_complete(
            self._submit_async(job)
        )

    # ── Async implementation ──────────────────────────────────────────────────

    async def _submit_async(self, job: dict) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        job_db_id = job.get("id")

        page = await self._browser.get_page()  # type: ignore[union-attr]
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")

        try:
            await _check_pnet_session(page, apply_url)
        except ATSSessionExpiredError:
            # Chrome is not logged in — try injecting Firefox cookies and retry.
            ff_cookies = read_firefox_cookies("pnet.co.za")
            if ff_cookies and verify_session_httpx(ff_cookies, apply_url):
                logger.info(
                    "PNet: Chrome not logged in — injecting Firefox cookies and retrying",
                    extra={"phase": "ats", "action": "session_firefox_fallback"},
                )
                await inject_into_playwright(page, ff_cookies, "pnet.co.za")
                await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
                await _check_pnet_session(page, apply_url)  # raises if still not logged in
            else:
                raise

        # ApplyExpress is a React SPA — wait for the primary submit button to render
        # before iterating selectors. Falls back gracefully if it times out.
        try:
            await page.wait_for_selector(
                "[data-testid='sendApplication']", timeout=10_000
            )
        except Exception:
            pass  # try selectors anyway; will raise ATSBlockedError if none found

        logger.debug(
            "PNetATSAdapter._submit_async: loaded %r job_id=%s",
            page.url, job_db_id,
            extra={"phase": "ats", "action": "submit_navigate"},
        )

        # Find and click the submit button — try each selector in priority order
        clicked = False
        for selector in _SUBMIT_SELECTORS:
            try:
                el = page.locator(selector)
                if await el.count():
                    await el.first.click()
                    clicked = True
                    logger.debug(
                        "PNetATSAdapter: clicked submit via selector %r job_id=%s",
                        selector, job_db_id,
                        extra={"phase": "ats", "action": "submit_click", "selector": selector},
                    )
                    break
            except Exception:
                continue

        if not clicked:
            raise ATSBlockedError(
                f"PNet: no submit button found on page — url={page.url!r} job_id={job_db_id}"
            )

        # Wait for confirmation — URL change or success element
        confirmed = False
        try:
            await page.wait_for_url(
                lambda url: any(s in url.lower() for s in _SUCCESS_URL_SIGNALS),
                timeout=_CONFIRM_TIMEOUT,
            )
            confirmed = True
        except Exception:
            pass

        if not confirmed:
            # Fallback: check current URL and page title
            current_url = page.url.lower()
            title = (await page.title()).lower()
            confirmed = any(s in current_url for s in _SUCCESS_URL_SIGNALS) or any(
                s in title for s in _SUCCESS_TITLE_SIGNALS
            )

        if confirmed:
            logger.info(
                "PNetATSAdapter: submitted job_id=%s url=%r",
                job_db_id, page.url,
                extra={"phase": "ats", "action": "submit_success"},
            )
            return ApplicationResult(success=True, adapter="pnet")

        logger.warning(
            "PNetATSAdapter: no confirmation after submit job_id=%s url=%r",
            job_db_id, page.url,
            extra={"phase": "ats", "action": "submit_no_confirmation"},
        )
        return ApplicationResult(
            success=False,
            notes=f"No confirmation page after submit — final URL: {page.url}",
        )


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _check_pnet_session(page, apply_url: str) -> None:
    """Raise ATSSessionExpiredError if the browser is not logged in to PNet."""
    current = page.url.lower()
    title = (await page.title()).lower()

    if any(s in current for s in _LOGIN_URL_SIGNALS):
        raise ATSSessionExpiredError(
            "pnet",
            f"PNet: redirected to login page — {page.url}",
        )
    if any(t in title for t in _LOGIN_TITLE_SIGNALS):
        raise ATSSessionExpiredError(
            "pnet",
            f"PNet: login page detected — title={title!r}",
        )
    if "pnet.co.za" not in current:
        raise ATSBlockedError(
            f"PNet: unexpected redirect away from pnet.co.za — {page.url!r}"
        )
