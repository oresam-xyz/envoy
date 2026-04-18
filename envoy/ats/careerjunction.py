"""
Career Junction ATS adapter.

Fetches the apply type (native vs third_party) from careerjunction.co.za
apply pages via Playwright. No screening questions on CJ — returns empty FormSpec.

Session strategy:
  1. Chrome CDP (BrowserManager) — preferred; reuses the persistent Chrome session.
  2. Firefox fallback — if Chrome is not logged in, cookies are read from
     ~/.mozilla/firefox/*/cookies.sqlite and injected into the Playwright context.
     No user action required as long as Firefox has an active careerjunction.co.za session.

Prerequisites (one-time):
  - Log in to careerjunction.co.za in Chrome or Firefox.

Submit behaviour:
  - All CJ apply-link pages show a CV confirmation step first.
  - Clicks "Continue to application" on that step and waits for the
    post-application-sent redirect → success=True.
  - If an integrated employer opens a new external ATS tab instead, the original
    tab also lands on post-application-sent — treated as success (CJ records it).
  - If no success redirect within timeout → success=False (stays awaiting_approval).

Session check note: CJ always uses "Search Jobs" as the page title regardless of the
URL loaded — title-based login detection is unreliable.  The adapter checks for login
URL redirects AND the absence of the pre-filled profile email as the auth signal.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec
from envoy.browser.firefox_cookies import (
    inject_into_playwright,
    read_firefox_cookies,
    verify_session_httpx,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.careerjunction")

_APPLY_HOST = "www.careerjunction.co.za"
_APPLY_PATH_PREFIX = "/application/apply-link/"
_ERROR_URL_FRAGMENT = "/error"

# Selectors
# The apply-link page has a CV confirmation step; this is the submit button on that page.
_CONTINUE_BTN = 'button:has-text("Continue to application")'
# Legacy — used on old integrated ATS pages that embed a screened form after continue.
_APPLY_BTN = 'input[name="ApplyNow"]'
_THIRD_PARTY_CLASS = "third-party-apply"
_PROFILE_EMAIL_INPUT = 'input[name="JobApplication.Email"]'

_NAV_TIMEOUT = 15_000    # ms
_CONFIRM_TIMEOUT = 12_000  # ms — wait for success redirect after clicking Continue
_LOGIN_PAGE_URL = "https://www.careerjunction.co.za/login"
_LOGIN_TIMEOUT = 20_000   # ms — login page nav + post-submit redirect

# Login form selectors — tried in order; CJ uses ASP.NET-style PascalCase names
_EMAIL_SELECTORS = (
    'input[type="email"]',
    'input[name*="Email"]',
    'input[id*="Email"]',
    'input[name*="email"]',
)
_PASSWORD_SELECTOR = 'input[type="password"]'
_SUBMIT_SELECTORS = (
    'button[type="submit"]',
    'input[type="submit"]',
    'button:has-text("Sign in")',
    'button:has-text("Login")',
    'button:has-text("Log in")',
)

_LOGIN_URL_SIGNALS = ("/login", "/sign-in", "/signin", "/auth/")
_SUCCESS_URL_SIGNALS = (
    "/post-application-sent",  # current CJ success redirect
    "/applied", "/success", "/thank", "/confirmation", "/complete",  # legacy / fallback
)
_SUCCESS_TITLE_SIGNALS = (
    "application submitted",
    "successfully applied",
    "thank you",
    "application complete",
)


class CareerJunctionATSAdapter(ATSAdapter):
    """Playwright-based apply adapter for careerjunction.co.za.

    Args:
        browser: BrowserManager instance (shared, CDP to persistent Chrome profile).
    """

    can_auto_submit = True
    source_name = "careerjunction"

    def __init__(self, browser: "BrowserManager") -> None:
        self._browser = browser

    def detect(self, apply_url: str) -> bool:
        return _APPLY_PATH_PREFIX in apply_url and _APPLY_HOST in apply_url

    def get_form(self, job: dict) -> FormSpec:
        return asyncio.get_event_loop().run_until_complete(self._get_form_async(job))

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit the CareerJunction application.

        For native applies: navigates to the apply page, clicks ApplyNow, and waits
        for the success redirect.

        For third-party applies: returns success=False so the application stays in
        awaiting_approval — the user completes it manually at the external ATS.
        """
        board_token = (
            filled_form.form_spec.board_token if filled_form.form_spec else None
        )
        if board_token and (board_token == "third_party" or board_token.startswith("third_party:")):
            redirect_domain = board_token.split(":", 1)[1] if ":" in board_token else "unknown"
            logger.info(
                "CareerJunction: third-party apply skip job_id=%s redirect_domain=%s",
                job.get("id"), redirect_domain,
                extra={"phase": "ats", "action": "submit_third_party_skip",
                       "redirect_domain": redirect_domain},
            )
            return ApplicationResult(
                success=False,
                redirect_domain=redirect_domain,
                notes=f"CJ third-party apply → {redirect_domain}",
            )
        return asyncio.get_event_loop().run_until_complete(self._submit_async(job))

    # ── Async implementation ──────────────────────────────────────────────────

    async def _get_form_async(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        job_id = _extract_job_id(apply_url)

        page = await self._browser.get_page()
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")

        await _ensure_session(page, apply_url)

        # Detect third-party apply: CJ marks these pages with a .third-party-apply
        # element containing a link to the external ATS.
        tp_el = page.locator(f".{_THIRD_PARTY_CLASS}").first
        if await tp_el.count():
            redirect_url = await tp_el.get_attribute("href") or ""
            if not redirect_url:
                anchor = tp_el.locator("a").first
                redirect_url = (await anchor.get_attribute("href") or "") if await anchor.count() else ""
            redirect_domain = urlparse(redirect_url).netloc or "unknown"
            logger.info(
                "CareerJunction get_form job_id=%s apply_type=third_party redirect_domain=%s",
                job_id, redirect_domain,
                extra={"phase": "ats", "action": "get_form", "job_id": job_id,
                       "apply_type": "third_party", "redirect_domain": redirect_domain},
            )
            return FormSpec(
                job_id=job.get("id", 0),
                ats_type="careerjunction",
                board_token=f"third_party:{redirect_domain}",
                questions=[],
            )

        logger.info(
            "CareerJunction get_form job_id=%s apply_type=native",
            job_id,
            extra={"phase": "ats", "action": "get_form", "job_id": job_id,
                   "apply_type": "native"},
        )

        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="careerjunction",
            board_token="native",
            questions=[],
        )

    async def _submit_async(self, job: dict) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        job_db_id = job.get("id")

        page = await self._browser.get_page()
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")

        await _ensure_session(page, apply_url)

        # Click "Continue to application" on the CV confirmation step
        btn = page.locator(_CONTINUE_BTN)
        if not await btn.count():
            raise ATSBlockedError(
                f"CareerJunction: 'Continue to application' button not found — url={apply_url!r} job_id={job_db_id}"
            )

        logger.debug(
            "CareerJunction: clicking Continue to application job_id=%s url=%r",
            job_db_id, apply_url,
            extra={"phase": "ats", "action": "submit_click"},
        )
        await btn.click()

        # Wait for success URL redirect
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
            current_url = page.url.lower()
            title = (await page.title()).lower()
            confirmed = any(s in current_url for s in _SUCCESS_URL_SIGNALS) or any(
                s in title for s in _SUCCESS_TITLE_SIGNALS
            )

        if confirmed:
            logger.info(
                "CareerJunction: submitted job_id=%s final_url=%r",
                job_db_id, page.url,
                extra={"phase": "ats", "action": "submit_success"},
            )
            return ApplicationResult(success=True, adapter="careerjunction")

        final_url = page.url
        redirect_domain = urlparse(final_url).netloc
        is_external = _APPLY_HOST not in redirect_domain.lower()
        if is_external:
            logger.info(
                "CareerJunction: third-party ATS detected at submit job_id=%s redirect_domain=%s url=%r",
                job_db_id, redirect_domain, final_url,
                extra={"phase": "ats", "action": "third_party_ats_detected",
                       "redirect_domain": redirect_domain, "job_id": job_db_id},
            )
            return ApplicationResult(
                success=False,
                redirect_domain=redirect_domain,
                notes=f"CJ third-party → {redirect_domain} (URL: {final_url})",
            )

        logger.warning(
            "CareerJunction: no confirmation page after submit job_id=%s url=%r",
            job_db_id, final_url,
            extra={"phase": "ats", "action": "submit_no_confirmation"},
        )
        return ApplicationResult(
            success=False,
            notes=f"No confirmation after submit — final URL: {final_url}",
        )


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_job_id(apply_url: str) -> str:
    import re
    m = re.search(r"/apply-link/(\d+)", apply_url)
    return m.group(1) if m else "unknown"


async def _check_page_ok(page, apply_url: str) -> None:
    """Raise ATSSessionExpiredError or ATSBlockedError on unexpected pages.

    Login detection uses two signals:
      1. URL redirect to /login (reliable)
      2. Absence of a pre-filled profile email (CJ always pre-fills when logged in)

    Title-based detection is NOT used — CJ always shows "Search Jobs" regardless of URL.
    """
    current = page.url.lower()
    if any(s in current for s in _LOGIN_URL_SIGNALS):
        raise ATSSessionExpiredError(
            "careerjunction", f"CareerJunction: redirected to login page — {page.url}"
        )
    if _ERROR_URL_FRAGMENT in current:
        raise ATSBlockedError(
            f"CareerJunction: listing unavailable or expired — {apply_url}"
        )
    title = (await page.title()).lower()
    if "blocked" in title or "access denied" in title or "something went wrong" in title:
        raise ATSBlockedError(
            f"CareerJunction: page blocked — title={title!r} url={page.url}"
        )
    # Positive auth check: profile email pre-filled only when logged in.
    # Use query_selector (non-waiting) — get_attribute waits up to 30s for the
    # element and throws TimeoutError if absent, which isn't caught as ATSSessionExpiredError.
    el = await page.query_selector(_PROFILE_EMAIL_INPUT)
    email = (await el.get_attribute("value") or "") if el else ""
    if not email:
        raise ATSSessionExpiredError(
            "careerjunction",
            f"CareerJunction: profile not pre-filled — session expired at {page.url}",
        )


async def _ensure_session(page, apply_url: str) -> None:
    """Check session; fall back to Firefox cookies then credential-based auto-login."""
    try:
        await _check_page_ok(page, apply_url)
        return
    except ATSSessionExpiredError:
        pass

    # 1. Firefox cookie injection
    ff_cookies = read_firefox_cookies("careerjunction.co.za")
    if ff_cookies and verify_session_httpx(ff_cookies, apply_url):
        logger.info(
            "CareerJunction: Chrome not logged in — injecting Firefox cookies and retrying",
            extra={"phase": "ats", "action": "session_firefox_fallback"},
        )
        await inject_into_playwright(page, ff_cookies, "careerjunction.co.za")
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        try:
            await _check_page_ok(page, apply_url)
            return
        except ATSSessionExpiredError:
            pass

    # 2. Credential-based auto-login
    await _auto_login(page, apply_url)


async def _auto_login(page, apply_url: str) -> None:
    """Log in via stored careerjunction_email / careerjunction_password credentials.

    Navigates to the CJ login page, fills the form, submits, then navigates back
    to apply_url and verifies the session.  Raises ATSSessionExpiredError if
    credentials are absent or login fails so the caller can create a review item.
    """
    from envoy.credentials.store import CredentialsStore

    try:
        store = CredentialsStore()
        email = store.get("careerjunction_email")
        password = store.get("careerjunction_password")
    except Exception:
        email = password = None

    if not email or not password:
        raise ATSSessionExpiredError(
            "careerjunction",
            "CareerJunction: session expired and no credentials stored for auto-login",
        )

    logger.info(
        "CareerJunction: attempting credential-based auto-login",
        extra={"phase": "ats", "action": "auto_login_attempt"},
    )

    await page.goto(_LOGIN_PAGE_URL, timeout=_LOGIN_TIMEOUT, wait_until="domcontentloaded")

    email_el = None
    for sel in _EMAIL_SELECTORS:
        email_el = await page.query_selector(sel)
        if email_el:
            break
    if not email_el:
        raise ATSSessionExpiredError(
            "careerjunction",
            f"CareerJunction: auto-login failed — email field not found on {page.url}",
        )
    await email_el.fill(email)

    pwd_el = await page.query_selector(_PASSWORD_SELECTOR)
    if not pwd_el:
        raise ATSSessionExpiredError(
            "careerjunction",
            f"CareerJunction: auto-login failed — password field not found on {page.url}",
        )
    await pwd_el.fill(password)

    submit_el = None
    for sel in _SUBMIT_SELECTORS:
        submit_el = await page.query_selector(sel)
        if submit_el:
            break
    if not submit_el:
        raise ATSSessionExpiredError(
            "careerjunction",
            f"CareerJunction: auto-login failed — submit button not found on {page.url}",
        )
    await submit_el.click()

    # Wait for redirect away from the login page
    try:
        await page.wait_for_url(
            lambda url: not any(s in url.lower() for s in _LOGIN_URL_SIGNALS),
            timeout=_LOGIN_TIMEOUT,
        )
    except Exception:
        raise ATSSessionExpiredError(
            "careerjunction",
            f"CareerJunction: auto-login failed — still on login page after submit: {page.url}",
        )

    logger.info(
        "CareerJunction: auto-login succeeded",
        extra={"phase": "ats", "action": "auto_login_success"},
    )

    await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
    await _check_page_ok(page, apply_url)  # raises ATSSessionExpiredError if still not authed
