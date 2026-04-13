"""
Shared Firefox cookie utilities for ATS adapters.

Three capabilities:
  1. read_firefox_cookies(domain) — extract cookies from the Firefox SQLite store
     for a given domain, without disturbing a running Firefox process.
  2. verify_session_httpx(cookies, url, signal) — lightweight session check via
     httpx: GET the URL with the cookies and look for a signal string.
  3. inject_into_playwright(page, cookies, domain) — seed a Playwright browser
     context with Firefox cookies so Playwright-based adapters can reuse an
     existing Firefox login without the user logging in to Chrome separately.

Typical usage pattern in a Playwright-based ATS adapter:

    from envoy.browser.firefox_cookies import (
        inject_into_playwright,
        read_firefox_cookies,
        verify_session_httpx,
    )
    from envoy.ats.base import ATSSessionExpiredError

    try:
        await page.goto(apply_url, ...)
        await _check_session(page)          # raises ATSSessionExpiredError
    except ATSSessionExpiredError:
        ff = read_firefox_cookies("example.com")
        if ff and verify_session_httpx(ff, apply_url):
            await inject_into_playwright(page, ff, "example.com")
            await page.goto(apply_url, ...)  # retry with injected cookies
            await _check_session(page)       # raises again if still expired
        else:
            raise
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import httpx

logger = logging.getLogger("envoy.browser.firefox_cookies")

_FIREFOX_DIR = Path.home() / ".mozilla" / "firefox"
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:136.0) Gecko/20100101 Firefox/136.0"
)


def read_firefox_cookies(domain: str) -> dict[str, str]:
    """Return cookies for *domain* from the most recently modified Firefox profile.

    Copies the SQLite database before reading to avoid lock contention with a
    live Firefox process.  Returns an empty dict if no Firefox profile exists or
    no cookies match the domain.

    Args:
        domain: Hostname fragment to match, e.g. ``"pnet.co.za"``.
                Matched with SQL ``LIKE '%<domain>%'``.
    """
    if not _FIREFOX_DIR.exists():
        return {}

    cookie_files = sorted(
        _FIREFOX_DIR.glob("*/cookies.sqlite"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not cookie_files:
        return {}

    tmp = tempfile.mktemp(suffix=".sqlite")
    try:
        shutil.copy2(str(cookie_files[0]), tmp)
        conn = sqlite3.connect(tmp)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT name, value FROM moz_cookies WHERE host LIKE ?",
            (f"%{domain}%",),
        ).fetchall()
        conn.close()
        return {r["name"]: r["value"] for r in rows}
    except Exception as exc:
        logger.debug(
            "firefox_cookies: could not read cookies for %r: %s",
            domain, exc,
            extra={"phase": "browser", "action": "firefox_cookie_error"},
        )
        return {}
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def verify_session_httpx(
    cookies: dict[str, str],
    url: str,
    signal: str = "logout",
    user_agent: str = _DEFAULT_USER_AGENT,
    timeout: float = 15.0,
) -> bool:
    """Return True if *cookies* yield an authenticated session at *url*.

    Makes a lightweight GET request and checks whether *signal* (case-insensitive)
    appears in the response body.  The default signal ``"logout"`` works for most
    sites that show a "Log out" link only when the user is authenticated.

    Args:
        cookies:    Cookie dict to include in the request.
        url:        URL to GET (typically the job page or home page of the site).
        signal:     String to look for in the response body.
        user_agent: User-Agent header to send.
        timeout:    Request timeout in seconds.
    """
    try:
        r = httpx.get(
            url,
            cookies=cookies,
            headers={"User-Agent": user_agent},
            follow_redirects=True,
            timeout=timeout,
        )
        return signal.lower() in r.text.lower()
    except Exception as exc:
        logger.debug(
            "firefox_cookies: verify_session_httpx failed for %r: %s",
            url, exc,
            extra={"phase": "browser", "action": "verify_session_error"},
        )
        return False


async def inject_into_playwright(
    page,
    cookies: dict[str, str],
    domain: str,
    path: str = "/",
) -> None:
    """Add *cookies* to *page*'s Playwright browser context for *domain*.

    Seeds an existing Chrome/Chromium Playwright context with cookies extracted
    from Firefox, enabling adapters to reuse a Firefox login without the user
    having to log Chrome in separately.

    Args:
        page:    Playwright Page object (context.add_cookies is called on its context).
        cookies: Cookie name→value dict (e.g. from read_firefox_cookies).
        domain:  Cookie domain, e.g. ``"pnet.co.za"`` (leading dot added automatically).
        path:    Cookie path (default ``"/"``).
    """
    if not cookies:
        return
    # Leading dot covers both the apex domain and all subdomains.
    cookie_domain = domain if domain.startswith(".") else f".{domain}"
    playwright_cookies = [
        {"name": name, "value": value, "domain": cookie_domain, "path": path}
        for name, value in cookies.items()
    ]
    try:
        await page.context.add_cookies(playwright_cookies)
        logger.info(
            "firefox_cookies: injected %d cookies for %r into Playwright context",
            len(playwright_cookies), cookie_domain,
            extra={"phase": "browser", "action": "inject_cookies_ok"},
        )
    except Exception as exc:
        logger.warning(
            "firefox_cookies: inject_into_playwright failed for domain %r: %s",
            domain, exc,
            extra={"phase": "browser", "action": "inject_cookies_error"},
        )
