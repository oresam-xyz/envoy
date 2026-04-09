"""
e-Merge IT Recruitment ATS adapter.

get_form() extracts CF7 hidden-field metadata from the job page via Playwright
and returns an empty FormSpec (no screening questions on e-Merge).

No credentials required.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import FormSpec

logger = logging.getLogger("envoy.ats.emerge")

_EP_HOSTS = {"e-merge.co.za", "www.e-merge.co.za"}

_PAGE_LOAD_TIMEOUT = 30_000  # ms — Playwright uses milliseconds


class EmergeATSAdapter(ATSAdapter):
    """ATS adapter for e-Merge IT Recruitment (WordPress + CF7)."""

    def __init__(self, browser: Any) -> None:
        self._browser = browser

    def detect(self, apply_url: str) -> bool:
        return "e-merge.co.za" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — CF7 has no screening questions.

        The board_token carries CF7 hidden-field metadata for reference.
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


# ── Helpers ────────────────────────────────────────────────────────────────────


_LOGIN_URL_SIGNALS = ("/login", "/sign-in", "/signin", "/auth/")
_LOGIN_TITLE_SIGNALS = ("log in", "sign in", "login")


async def _assert_not_blocked(page: Any) -> None:
    current = page.url.lower()
    if any(s in current for s in _LOGIN_URL_SIGNALS):
        raise ATSSessionExpiredError(
            "emerge", f"e-Merge: redirected to login page — {page.url}"
        )
    title = (await page.title()).lower()
    if any(t in title for t in _LOGIN_TITLE_SIGNALS):
        raise ATSSessionExpiredError(
            "emerge", f"e-Merge: login page detected — title={title!r}"
        )
    if any(t in title for t in ("404", "not found", "error", "blocked")):
        raise ATSBlockedError(f"e-Merge: unexpected page title '{title}' at {page.url}")


async def _get_input_value(page: Any, selector: str) -> str | None:
    el = await page.query_selector(selector)
    if el is None:
        return None
    return await el.get_attribute("value")


