"""
Browser session manager.

Manages the Playwright/CDP connection to a persistent Chrome instance.
Chrome should be running with --remote-debugging-port=<port> and
--user-data-dir=<dir> so sessions (cookies, logins) persist across restarts.

Falls back to launching Chrome directly if CDP is unavailable.
"""

from __future__ import annotations

import asyncio
import logging
import random
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Browser, Page
    from envoy.config import AppConfig

logger = logging.getLogger("envoy.browser.manager")


class BrowserManagerError(Exception):
    pass


class BrowserManager:
    """Manages a persistent Playwright/CDP connection to Chrome.

    Usage (async context manager):
        async with BrowserManager(config) as bm:
            page = await bm.get_page()

    Or manually:
        bm = BrowserManager(config)
        page = await bm.get_page()
        await bm.close()
    """

    def __init__(self, config: "AppConfig") -> None:
        self._port = config.browser.chrome_debug_port
        self._user_data_dir = Path(config.browser.chrome_user_data_dir).expanduser()
        self._headless = config.browser.headless
        self._browser: "Browser | None" = None
        self._playwright = None
        self._chrome_proc: "subprocess.Popen | None" = None
        self._chrome_bin: str | None = None
        self._chrome_args: list[str] = []
        self._connect_lock = asyncio.Lock()

    async def get_page(self) -> "Page":
        """Return a page on the managed browser, reconnecting if needed.

        Reuses an existing non-blank page where possible so that the browsing
        history looks natural and avoids Cloudflare bot-detection on fresh tabs.
        Only creates a new page when no suitable existing page is found.
        Applies playwright-stealth to every page to suppress automation signals.
        """
        if self._browser is None or not self._browser.is_connected():
            async with self._connect_lock:
                # Re-check after acquiring the lock — another coroutine may have connected.
                if self._browser is None or not self._browser.is_connected():
                    await self._connect()
        browser = self._browser
        assert browser is not None
        context = browser.contexts[0] if browser.contexts else await browser.new_context()

        _BLANK = {"", "about:blank", "chrome://new-tab-page/"}
        for page in context.pages:
            if page.url not in _BLANK and not page.is_closed():
                await self._apply_stealth(page)
                return page

        page = await context.new_page()
        await self._apply_stealth(page)
        return page

    @staticmethod
    async def _apply_stealth(page: "Page") -> None:
        """Apply playwright-stealth patches to hide automation signals."""
        try:
            from playwright_stealth import stealth_async
            await stealth_async(page)
        except Exception:
            pass  # stealth not installed or failed — continue without it

    @staticmethod
    async def humanize(page: "Page", scroll: bool = True) -> None:
        """Simulate human-like behaviour after a page load.

        Moves the mouse to a few random positions, optionally scrolls a short
        distance, and waits for a realistic reading interval. Call this after
        every page.goto() to reduce Cloudflare's behavioural risk score.
        """
        try:
            # Get viewport dimensions
            vp = page.viewport_size or {"width": 1280, "height": 800}
            w, h = vp["width"], vp["height"]

            # 2-4 natural mouse movements across the page
            moves = random.randint(2, 4)
            for _ in range(moves):
                x = random.uniform(w * 0.1, w * 0.9)
                y = random.uniform(h * 0.1, h * 0.8)
                await page.mouse.move(x, y)
                await asyncio.sleep(random.uniform(0.05, 0.18))

            # Optional short scroll — looks like skimming the page
            if scroll:
                scroll_px = random.randint(80, 350)
                await page.mouse.wheel(0, scroll_px)
                await asyncio.sleep(random.uniform(0.3, 0.8))
                # Scroll back slightly — humans rarely scroll to exact positions
                await page.mouse.wheel(0, -random.randint(20, 80))

            # Realistic pause — simulates reading before next action
            await asyncio.sleep(random.uniform(0.6, 1.4))
        except Exception:
            pass  # Never let humanize crash the caller

    async def is_responsive(self, timeout: float = 5.0) -> bool:
        """Return True if the CDP-connected Chrome is alive and responding.

        Opens a blank context, fetches the title with a tight timeout, and
        closes the context. Safe to call before any long browser operation.
        """
        if self._browser is None or not self._browser.is_connected():
            return False
        try:
            async def _ping() -> None:
                ctx = await self._browser.new_context()  # type: ignore[union-attr]
                try:
                    page = await ctx.new_page()
                    await page.title()
                finally:
                    await ctx.close()

            await asyncio.wait_for(_ping(), timeout=timeout)
            return True
        except Exception:
            return False

    async def restart_chrome(self) -> None:
        """Kill the managed Chrome process and reconnect via CDP.

        Only works when BrowserManager launched Chrome itself (i.e.
        `_chrome_proc` is set). When Chrome was started externally this is a
        no-op — the caller should start Chrome manually.
        """
        logger.warning(
            "BrowserManager: restarting Chrome",
            extra={"phase": "browser", "action": "chrome_restart"},
        )

        # Disconnect Playwright first
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None

        # Kill the tracked Chrome process
        if self._chrome_proc is not None:
            try:
                self._chrome_proc.kill()
                self._chrome_proc.wait(timeout=5)
            except Exception:
                pass
            self._chrome_proc = None
        else:
            # Try a best-effort pkill by port (external Chrome)
            import shutil
            if shutil.which("pkill"):
                subprocess.run(
                    ["pkill", "-f", f"remote-debugging-port={self._port}"],
                    capture_output=True,
                )
            await asyncio.sleep(1.0)

        if not self._chrome_bin or not self._chrome_args:
            logger.error(
                "BrowserManager: cannot restart Chrome — launch args not recorded "
                "(Chrome was started externally)",
                extra={"phase": "browser", "action": "chrome_restart_failed"},
            )
            return

        await asyncio.sleep(1.0)
        import time
        self._chrome_proc = subprocess.Popen(
            [self._chrome_bin] + self._chrome_args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cdp_url = f"http://localhost:{self._port}"
        for _ in range(20):
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(cdp_url)  # type: ignore[union-attr]
                logger.info(
                    "Chrome restarted and reconnected",
                    extra={"phase": "browser", "action": "chrome_restarted"},
                )
                return
            except Exception:
                time.sleep(0.5)

        logger.error(
            "BrowserManager: Chrome restarted but CDP not reachable on port %d",
            self._port,
            extra={"phase": "browser", "action": "chrome_restart_failed"},
        )

    async def close(self) -> None:
        """Disconnect from the browser (does NOT kill the Chrome process)."""
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    async def __aenter__(self) -> "BrowserManager":
        return self

    async def __aexit__(self, *_) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _connect(self) -> None:
        """Connect to Chrome via CDP, launching it if necessary."""
        from playwright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        cdp_url = f"http://localhost:{self._port}"

        # Try CDP first — reuses the already-logged-in Chrome session
        try:
            self._browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
            logger.info(
                "Connected to Chrome via CDP",
                extra={"phase": "browser", "action": "cdp_connect", "port": self._port},
            )
            return
        except Exception as exc:
            logger.warning(
                "CDP connection failed (%s) — launching Chrome",
                exc,
                extra={"phase": "browser", "action": "cdp_connect_failed"},
            )

        # Launch Chrome with persistent user-data-dir
        self._user_data_dir.mkdir(parents=True, exist_ok=True)
        chrome_args = [
            f"--remote-debugging-port={self._port}",
            f"--user-data-dir={self._user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            # Anti-detection: remove Chrome-level automation indicators that
            # bot detectors (DataDome, Cloudflare) check before JS stealth runs
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--excludeSwitches=enable-automation",
        ]
        if self._headless:
            chrome_args.append("--headless=new")

        # Try to find Chrome/Chromium
        chrome_candidates = [
            "google-chrome",
            "google-chrome-stable",
            "chromium-browser",
            "chromium",
            "/usr/bin/google-chrome",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
        ]
        chrome_bin = None
        for candidate in chrome_candidates:
            result = subprocess.run(
                ["which", candidate], capture_output=True, text=True
            )
            if result.returncode == 0:
                chrome_bin = result.stdout.strip()
                break

        if chrome_bin is None:
            raise BrowserManagerError(
                "Chrome/Chromium not found. Install it or start Chrome manually with "
                f"--remote-debugging-port={self._port}"
            )

        self._chrome_bin = chrome_bin
        self._chrome_args = chrome_args
        self._chrome_proc = subprocess.Popen(
            [chrome_bin] + chrome_args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Wait for Chrome to start
        import time
        for _ in range(20):
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
                logger.info(
                    "Chrome launched and connected",
                    extra={"phase": "browser", "action": "chrome_launched", "bin": chrome_bin},
                )
                return
            except Exception:
                time.sleep(0.5)

        raise BrowserManagerError(
            f"Chrome launched but CDP not reachable on port {self._port} after 10s"
        )
