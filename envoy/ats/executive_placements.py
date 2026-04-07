"""
Executive Placements ATS adapter.

Handles one-click application submission on the ExecutivePlacements /
JobPlacements platform.  EP and JobPlacements.com are the same backend —
logging in via EP sets a session cookie on the jobplacements.com domain.

Apply flow (authenticated):
  1. Check session: GET jobplacements.com/liHomeC.asp
     If "Logout" link present → session active, skip login
     Else → POST executiveplacements.com/login2.asp with credentials

  2. Navigate to job detail page:
     jobplacements.com/Display_Job_Details_Full.asp?jobid={jobID}

  3. Click "Apply For This Job" (.btn-orange button)
     → triggers XHR POST to jobplacements.com/Apply_Job.asp

  4. Wait for success redirect to joblistI.asp?applied=

This is a one-click apply — no CV upload or form filling required.
The candidate's profile and stored CV on the platform are used automatically.
get_form() returns an empty FormSpec (zero questions).

Prerequisites:
  - Chrome running with --remote-debugging-port=9222
  - EP credentials in CredentialsStore:
      executive_placements_username
      executive_placements_password
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.credentials.store import CredentialsStore

logger = logging.getLogger("envoy.ats.executive_placements")

_EP_BASE = "https://www.executiveplacements.com"
_JP_BASE = "https://www.jobplacements.com"
_LOGIN_URL = f"{_EP_BASE}/login2.asp"
_DASHBOARD_URL = f"{_JP_BASE}/liHomeC.asp"
_JOB_DETAIL_URL = f"{_JP_BASE}/Display_Job_Details_Full.asp"
_APPLY_BUTTON_SELECTOR = ".btn-orange"
_SUCCESS_URL_FRAGMENT = "joblistI.asp?applied="
_SESSION_CHECK_SELECTOR = 'a[href*="logout"]'
_APPLY_TIMEOUT_S = 15


class ExecutivePlacementsATSAdapter(ATSAdapter):
    """One-click apply adapter for ExecutivePlacements / JobPlacements platform.

    Args:
        browser:     BrowserManager — shared Playwright CDP session
        credentials: CredentialsStore — for EP username/password
    """

    def __init__(
        self,
        browser: "BrowserManager",
        credentials: "CredentialsStore",
    ) -> None:
        self._browser = browser
        self._credentials = credentials

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

    def detect(self, apply_url: str) -> bool:
        """Return True for executiveplacements.com or jobplacements.com URLs."""
        lower = apply_url.lower()
        return "executiveplacements.com" in lower or "jobplacements.com" in lower

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — EP is a one-click apply platform.

        No screener questions exist; the ApplicationRunner skips the resolver
        pass when questions is empty.
        """
        job_id_str = _extract_job_id(job.get("apply_url", ""))
        logger.debug(
            "ExecutivePlacementsATSAdapter.get_form: job_id=%s",
            job_id_str,
            extra={"phase": "ats", "action": "get_form", "job_id": job_id_str},
        )
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="executive_placements",
            board_token=None,
            questions=[],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a one-click application via the EP/JP platform.

        Uses the persistent Playwright Chrome session. Logs in if needed,
        then clicks the "Apply For This Job" button on the job detail page.
        """
        return asyncio.run(self._async_submit(job, filled_form))

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _async_submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        job_id = _extract_job_id(apply_url)
        if not job_id:
            return ApplicationResult(
                success=False,
                adapter="executive_placements",
                external_id=None,
                notes=f"Cannot extract jobID from apply_url: {apply_url!r}",
            )

        page = await self._browser.get_page()

        # Step 1: Ensure session is active
        await self._ensure_logged_in(page)

        # Step 2: Navigate to job detail page
        job_url = f"{_JOB_DETAIL_URL}?jobid={job_id}"
        logger.debug(
            "ExecutivePlacementsATSAdapter: navigating to %s",
            job_url,
            extra={"phase": "ats", "action": "navigate", "job_id": job_id},
        )
        await page.goto(job_url, wait_until="domcontentloaded", timeout=30_000)

        # Step 3: Check apply button is present
        try:
            await page.wait_for_selector(_APPLY_BUTTON_SELECTOR, timeout=8_000)
        except Exception:
            # Button absent — job expired or already applied
            title = await page.title()
            raise ATSBlockedError(
                f"Apply button not found on {job_url!r} (page title: {title!r}). "
                "Job may have expired or been previously applied to."
            )

        # Step 4: Click and wait for success redirect
        logger.info(
            "ExecutivePlacementsATSAdapter: clicking Apply on job_id=%s",
            job_id,
            extra={"phase": "ats", "action": "apply_click", "job_id": job_id},
        )
        url_before = page.url
        await page.click(_APPLY_BUTTON_SELECTOR)

        # Poll for success redirect
        for _ in range(_APPLY_TIMEOUT_S * 2):
            await asyncio.sleep(0.5)
            current_url = page.url
            if _SUCCESS_URL_FRAGMENT in current_url:
                logger.info(
                    "ExecutivePlacementsATSAdapter: application submitted job_id=%s",
                    job_id,
                    extra={"phase": "ats", "action": "submitted", "job_id": job_id},
                )
                return ApplicationResult(
                    success=True,
                    adapter="executive_placements",
                    external_id=job_id,
                    notes="Applied via one-click on jobplacements.com",
                )
            if current_url != url_before and _SUCCESS_URL_FRAGMENT not in current_url:
                # Navigated somewhere unexpected
                title = await page.title()
                logger.warning(
                    "ExecutivePlacementsATSAdapter: unexpected redirect to %s (title=%r)",
                    current_url,
                    title,
                    extra={"phase": "ats", "action": "unexpected_redirect"},
                )

        raise ATSBlockedError(
            f"Apply button clicked but no success redirect after {_APPLY_TIMEOUT_S}s "
            f"(last URL: {page.url!r})"
        )

    async def _ensure_logged_in(self, page) -> None:
        """Check session and log in if needed."""
        await page.goto(_DASHBOARD_URL, wait_until="domcontentloaded", timeout=20_000)
        logout_el = await page.query_selector(_SESSION_CHECK_SELECTOR)
        if logout_el:
            logger.debug(
                "ExecutivePlacementsATSAdapter: session active",
                extra={"phase": "ats", "action": "session_active"},
            )
            return

        # Session not active — log in
        username = self._credentials.get("executive_placements_username") or ""
        password = self._credentials.get("executive_placements_password") or ""
        if not username or not password:
            raise ATSBlockedError(
                "EP credentials not configured. Set executive_placements_username "
                "and executive_placements_password in CredentialsStore."
            )

        logger.info(
            "ExecutivePlacementsATSAdapter: logging in as %s",
            username,
            extra={"phase": "ats", "action": "login"},
        )
        await page.goto(_LOGIN_URL, wait_until="domcontentloaded", timeout=20_000)

        # Fill login form
        await page.fill('input[name="username"], input[type="text"]', username)
        await page.fill('input[type="password"]', password)
        await page.click('button[type="submit"], input[type="submit"]')

        # Wait for redirect away from login page (max 10s)
        for _ in range(20):
            await asyncio.sleep(0.5)
            if "login" not in page.url.lower():
                break

        # Verify login succeeded
        logout_el = await page.query_selector(_SESSION_CHECK_SELECTOR)
        if not logout_el:
            raise ATSBlockedError(
                "EP login failed — check executive_placements_username / password "
                f"credentials. Current URL: {page.url!r}"
            )

        logger.info(
            "ExecutivePlacementsATSAdapter: login successful",
            extra={"phase": "ats", "action": "login_success"},
        )


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_job_id(apply_url: str) -> str | None:
    """Extract the numeric jobID from an EP or JP apply URL.

    Handles:
      https://www.executiveplacements.com/cvs.asp?jobID=1277942  → "1277942"
      https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=1277942 → "1277942"
    """
    if not apply_url:
        return None
    try:
        parsed = urlparse(apply_url)
        qs = parse_qs(parsed.query, keep_blank_values=False)
        # Try both casings (jobID and jobid)
        for key in ("jobID", "jobid", "jobId"):
            values = qs.get(key) or qs.get(key.lower())
            if values:
                return values[0]
    except Exception:
        pass
    return None
