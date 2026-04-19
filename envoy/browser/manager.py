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
        # Track which event loop owns the current Lock/Playwright/Browser objects.
        # asyncio.Lock is loop-bound (Python 3.10+ _LoopBoundMixin): if a new event
        # loop is detected we must recreate the lock and reset browser state so
        # _connect() can reconnect to the already-running Chrome without a pkill.
        self._owning_loop: object = None
        # Pages that already have a framenavigated listener attached — avoids
        # double-registering when get_page() returns the same page object twice.
        self._nav_listener_pages: set[int] = set()

    def _reset_for_new_loop(self) -> None:
        """Reset asyncio-loop-bound state when a new event loop is detected.

        asyncio.Lock (Python 3.10+ _LoopBoundMixin) raises RuntimeError if
        awaited from a different event loop than the one that first acquired it.
        This happens when discovery adapters call asyncio.run() (which creates
        and closes a loop) and ATS adapters later call
        asyncio.get_event_loop().run_until_complete() in a new loop.

        Resetting _browser and _playwright to None forces _connect() to do a
        fresh Playwright start + connect_over_cdp() to the already-running
        Chrome — no pkill, no blank window.
        """
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._owning_loop is not None and self._owning_loop is not current_loop:
            logger.debug(
                "BrowserManager: event loop changed — resetting Playwright/browser state "
                "to reconnect cleanly (avoids Chrome restart and blank windows)",
                extra={"phase": "browser", "action": "loop_reset"},
            )
            self._browser = None
            self._playwright = None
            self._connect_lock = asyncio.Lock()
        self._owning_loop = current_loop

    async def get_page(self) -> "Page":
        """Return a page on the managed browser, reconnecting if needed.

        Reuses an existing non-blank page where possible so that the browsing
        history looks natural and avoids Cloudflare bot-detection on fresh tabs.
        Only creates a new page when no suitable existing page is found.
        Applies playwright-stealth to every page to suppress automation signals.
        """
        self._reset_for_new_loop()
        if self._browser is None or not self._browser.is_connected():
            async with self._connect_lock:
                # Re-check after acquiring the lock — another coroutine may have connected.
                if self._browser is None or not self._browser.is_connected():
                    await self._connect()
        browser = self._browser
        assert browser is not None
        context = browser.contexts[0] if browser.contexts else await browser.new_context()

        _BLANK = {"", "about:blank", "chrome://new-tab-page/"}
        blank_page = None
        for page in context.pages:
            if page.is_closed():
                continue
            if page.url not in _BLANK:
                await self._minimize_window(page)
                await self._apply_stealth(page)
                self._attach_nav_listener(page)
                return page
            if blank_page is None:
                blank_page = page

        # Reuse an existing blank/new-tab page rather than spawning another window
        if blank_page is not None:
            logger.debug(
                "BrowserManager.get_page: reusing blank tab (url=%r) — caller should navigate immediately",
                blank_page.url,
                extra={"phase": "browser", "action": "reuse_blank_tab"},
            )
            await self._minimize_window(blank_page)
            await self._apply_stealth(blank_page)
            self._attach_nav_listener(blank_page)
            return blank_page

        logger.warning(
            "BrowserManager.get_page: no existing page found — opening new blank tab",
            extra={"phase": "browser", "action": "new_tab"},
        )
        page = await context.new_page()
        await self._minimize_window(page)
        await self._apply_stealth(page)
        self._attach_nav_listener(page)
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
    def _capture_active_wid() -> "str | None":
        """Return the X11 window ID that currently has focus, or None."""
        try:
            import shutil
            if shutil.which("xdotool"):
                r = subprocess.run(
                    ["xdotool", "getactivewindow"],
                    capture_output=True, text=True, timeout=1,
                )
                return r.stdout.strip() or None
        except Exception:
            pass
        return None

    @staticmethod
    def _restore_focus(wid: str) -> None:
        """Give keyboard focus back to a window captured by _capture_active_wid."""
        try:
            subprocess.run(
                ["xdotool", "windowfocus", "--sync", wid],
                capture_output=True, timeout=1,
            )
        except Exception:
            pass

    async def _minimize_window(self, page: "Page") -> None:
        """Minimize the Chrome window that owns this page via CDP, then restore
        focus to whichever window was active before.  Best-effort — never raises.
        """
        # Capture focus BEFORE Chrome might raise its window
        active_wid = self._capture_active_wid()

        try:
            cdp = await page.context.new_cdp_session(page)
            try:
                target_info = await cdp.send("Target.getTargetInfo")
                target_id = target_info["targetInfo"]["targetId"]
                window_info = await cdp.send(
                    "Browser.getWindowForTarget", {"targetId": target_id}
                )
                await cdp.send(
                    "Browser.setWindowBounds",
                    {
                        "windowId": window_info["windowId"],
                        "bounds": {"windowState": "minimized"},
                    },
                )
                logger.debug(
                    "BrowserManager: minimized window %d",
                    window_info["windowId"],
                    extra={"phase": "browser", "action": "window_minimized"},
                )
            finally:
                await cdp.detach()
        except Exception as exc:
            logger.debug(
                "BrowserManager: could not minimize window (%s) — continuing",
                exc,
                extra={"phase": "browser", "action": "minimize_failed"},
            )

        # Restore focus immediately after minimizing
        if active_wid:
            self._restore_focus(active_wid)

    def _attach_nav_listener(self, page: "Page") -> None:
        """Register a framenavigated listener that re-minimizes Chrome and
        restores focus after every top-level navigation on this page.

        Idempotent — safe to call multiple times for the same page object.
        """
        pid = id(page)
        if pid in self._nav_listener_pages:
            return
        self._nav_listener_pages.add(pid)

        async def _on_navigated(frame) -> None:
            if frame.parent_frame is not None:
                return  # sub-frame navigation — ignore
            active_wid = self._capture_active_wid()
            try:
                cdp = await page.context.new_cdp_session(page)
                try:
                    target_info = await cdp.send("Target.getTargetInfo")
                    target_id = target_info["targetInfo"]["targetId"]
                    window_info = await cdp.send(
                        "Browser.getWindowForTarget", {"targetId": target_id}
                    )
                    await cdp.send(
                        "Browser.setWindowBounds",
                        {
                            "windowId": window_info["windowId"],
                            "bounds": {"windowState": "minimized"},
                        },
                    )
                finally:
                    await cdp.detach()
            except Exception:
                pass
            if active_wid:
                self._restore_focus(active_wid)

        page.on("framenavigated", lambda frame: asyncio.ensure_future(_on_navigated(frame)))

    async def _minimize_after_launch(self) -> None:
        """Minimize all open Chrome windows immediately after a fresh launch.

        --start-minimized is a WM hint that may not be honoured before the
        window is painted. This CDP call enforces minimization as soon as the
        browser is reachable, preventing a blank window from flashing on screen.
        """
        if self._browser is None:
            return
        try:
            for ctx in self._browser.contexts:
                for page in ctx.pages:
                    if not page.is_closed():
                        await self._minimize_window(page)
                        break  # one page per context is enough to address the window
        except Exception:
            pass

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
        """Return True if Chrome is alive and serving the CDP debug endpoint.

        Probes Chrome directly via HTTP GET /json/version rather than using
        the cached browser object. This avoids false negatives when the cached
        Playwright/Browser instance is stale because a previous asyncio.run()
        closed the event loop that owned it (which would cause every async
        operation on the stale object to fail and make is_responsive() always
        return False, triggering an unnecessary restart_chrome() each cycle).
        """
        try:
            import httpx
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.get(f"http://localhost:{self._port}/json/version")
                return r.status_code == 200
        except Exception:
            return False

    def _build_chrome_launch_args(self) -> tuple[str, list[str]]:
        """Return (chrome_bin, chrome_args) built from current config.

        Raises BrowserManagerError if no Chrome binary is found.
        """
        chrome_args = [
            f"--remote-debugging-port={self._port}",
            f"--user-data-dir={self._user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--excludeSwitches=enable-automation",
            "--disable-session-crashed-bubble",
            "--restore-last-session=false",
        ]
        if self._headless:
            chrome_args.append("--headless=new")
        else:
            chrome_args.append("--start-minimized")

        chrome_candidates = [
            "google-chrome",
            "google-chrome-stable",
            "chromium-browser",
            "chromium",
            "/usr/bin/google-chrome",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
        ]
        for candidate in chrome_candidates:
            result = subprocess.run(["which", candidate], capture_output=True, text=True)
            if result.returncode == 0:
                return result.stdout.strip(), chrome_args

        raise BrowserManagerError(
            "Chrome/Chromium not found. Install it or start Chrome manually with "
            f"--remote-debugging-port={self._port}"
        )

    def _popen_chrome(self) -> None:
        """Launch Chrome via Popen while preventing it from stealing focus.

        On X11 with xdotool: captures the currently focused window before
        Chrome appears, then pulses windowfocus back to it from a background
        thread. Chrome takes ~200–500 ms to create its window; by the time it
        grabs focus our thread has already returned it several times. The CDP
        minimize in _minimize_after_launch() finishes the job.

        On Wayland or without xdotool: falls back to plain Popen (existing
        --start-minimized hint still applies).
        """
        import shutil
        import threading

        active_wid: str | None = None
        if shutil.which("xdotool"):
            try:
                r = subprocess.run(
                    ["xdotool", "getactivewindow"],
                    capture_output=True, text=True, timeout=1,
                )
                active_wid = r.stdout.strip() or None
            except Exception:
                pass

        self._chrome_proc = subprocess.Popen(
            [self._chrome_bin] + self._chrome_args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        if active_wid:
            def _refocus(wid: str) -> None:
                import time
                for delay in (0.05, 0.15, 0.3, 0.5, 0.8):
                    time.sleep(delay)
                    try:
                        subprocess.run(
                            ["xdotool", "windowfocus", wid],
                            capture_output=True, timeout=1,
                        )
                    except Exception:
                        break

            threading.Thread(target=_refocus, args=(active_wid,), daemon=True).start()

    def _clear_chrome_singletons(self) -> None:
        """Remove Chrome's singleton lock files from the user-data-dir.

        After a hard kill (SIGKILL) Chrome doesn't clean these up itself.
        If they're left behind the next Chrome launch detects a "running instance",
        opens a session-recovery dialog, and ignores --remote-debugging-port.
        """
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            path = self._user_data_dir / name
            try:
                if path.exists() or path.is_symlink():
                    path.unlink()
            except Exception:
                pass

    async def restart_chrome(self) -> None:
        """Kill Chrome (managed or external) and relaunch it, reconnecting via CDP."""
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
            # Best-effort pkill for externally-started Chrome
            import shutil
            if shutil.which("pkill"):
                subprocess.run(
                    ["pkill", "-KILL", "-f", f"remote-debugging-port={self._port}"],
                    capture_output=True,
                )
            await asyncio.sleep(2.0)

        # Remove singleton lock files so Chrome doesn't enter session-recovery mode
        self._clear_chrome_singletons()

        # Ensure we have a binary + args — build from config if Chrome was external
        if not self._chrome_bin or not self._chrome_args:
            try:
                self._chrome_bin, self._chrome_args = self._build_chrome_launch_args()
            except BrowserManagerError:
                logger.error(
                    "BrowserManager: cannot restart Chrome — no Chrome binary found",
                    extra={"phase": "browser", "action": "chrome_restart_failed"},
                )
                return

        await asyncio.sleep(1.0)

        # Refresh Playwright before connecting. The existing self._playwright may
        # be stale if its owning event loop was closed by a previous asyncio.run()
        # call. Using a stale Playwright instance here would cause every
        # connect_over_cdp() attempt to fail even though Chrome started fine.
        from playwright.async_api import async_playwright
        try:
            if self._playwright is not None:
                await self._playwright.stop()
        except Exception:
            pass
        self._playwright = await async_playwright().start()
        # Track the new owning loop so get_page() doesn't reset right after restart.
        try:
            self._owning_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

        import time
        self._popen_chrome()
        cdp_url = f"http://localhost:{self._port}"
        for _ in range(30):
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
                logger.info(
                    "Chrome restarted and reconnected",
                    extra={"phase": "browser", "action": "chrome_restarted"},
                )
                await self._minimize_after_launch()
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
                "CDP connection failed (%s) — refreshing Playwright before resorting to Chrome restart",
                exc,
                extra={"phase": "browser", "action": "cdp_connect_failed"},
            )

        # The Playwright instance may be stale (its underlying asyncio event loop was
        # closed when a prior asyncio.run() finished in another thread). Recreate it
        # and retry before killing Chrome — Chrome itself is likely still running fine.
        try:
            await self._playwright.stop()
        except Exception:
            pass
        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
            logger.info(
                "Connected to Chrome via CDP after Playwright refresh",
                extra={"phase": "browser", "action": "cdp_reconnect", "port": self._port},
            )
            return
        except Exception as exc:
            logger.warning(
                "CDP still failed after Playwright refresh (%s) — Chrome is not running, "
                "killing any zombie on port %d and launching",
                exc,
                self._port,
                extra={"phase": "browser", "action": "cdp_reconnect_failed"},
            )

        # Kill any Chrome already holding the debug port — if we don't, the new
        # process can't bind it and opens a normal (blank-tab) window instead.
        import shutil
        if shutil.which("pkill"):
            subprocess.run(
                ["pkill", "-KILL", "-f", f"remote-debugging-port={self._port}"],
                capture_output=True,
            )
            await asyncio.sleep(2.0)

        # Remove singleton lock files left by the killed process
        self._clear_chrome_singletons()

        # Launch Chrome with persistent user-data-dir
        self._user_data_dir.mkdir(parents=True, exist_ok=True)
        self._chrome_bin, self._chrome_args = self._build_chrome_launch_args()
        self._popen_chrome()

        # Wait for Chrome to start
        import time
        for _ in range(20):
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
                logger.info(
                    "Chrome launched and connected",
                    extra={"phase": "browser", "action": "chrome_launched", "bin": self._chrome_bin},
                )
                await self._minimize_after_launch()
                return
            except Exception:
                time.sleep(0.5)

        raise BrowserManagerError(
            f"Chrome launched but CDP not reachable on port {self._port} after 10s"
        )
