"""
CAPTCHA solver.

Solves reCAPTCHA v2 image challenges via the 2captcha GridTask API.

Flow:
  1. Detect reCAPTCHA iframe
  2. Click the checkbox — many requests auto-pass here (no charge)
  3. On image challenge: screenshot → 2captcha GridTask → tile indices → click → verify
  4. Retry up to MAX_ROUNDS if challenge refreshes
  5. Raise CaptchaSolverError if 2captcha fails — caller should cancel the application

Requires `twocaptcha_api_key` in CredentialsStore.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import random
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from playwright.async_api import Page

logger = logging.getLogger("envoy.captcha.solver")

MAX_ROUNDS = 3


class CaptchaSolverError(Exception):
    """Raised when the CAPTCHA cannot be solved — caller should cancel the application."""


class CaptchaSolver:
    """Solves reCAPTCHA v2 image challenges via 2captcha.

    Requires `twocaptcha_api_key` in CredentialsStore. Raises CaptchaSolverError
    if the key is missing or the solve fails — ATS adapters treat this as
    a signal to cancel the application rather than submit incorrectly.
    """

    def __init__(self) -> None:
        self._api_key: str | None = self._load_api_key()

    @staticmethod
    def _load_api_key() -> str | None:
        try:
            from envoy.credentials.store import CredentialsStore
            return CredentialsStore().get("twocaptcha_api_key")
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def solve(self, page: "Page") -> bool:
        """Attempt to solve any reCAPTCHA on the page.

        Returns True if passed (or no CAPTCHA present).
        Raises CaptchaSolverError if the image challenge cannot be solved.
        """
        checkbox_frame = await self._find_checkbox_frame(page)
        if checkbox_frame is None:
            logger.debug("No reCAPTCHA detected on page")
            return True

        # Click the checkbox — often auto-passes for trusted sessions (no charge)
        await asyncio.sleep(random.uniform(0.4, 1.2))
        try:
            await checkbox_frame.click("#recaptcha-anchor", timeout=5000)
            await asyncio.sleep(random.uniform(1.2, 2.2))
        except Exception as exc:
            raise CaptchaSolverError(f"Checkbox click failed: {exc}") from exc

        if await self._is_solved(checkbox_frame):
            logger.info("reCAPTCHA auto-passed", extra={"phase": "captcha", "action": "auto_pass"})
            return True

        # Image challenge — requires 2captcha
        if not self._api_key:
            raise CaptchaSolverError(
                "reCAPTCHA image challenge requires twocaptcha_api_key in CredentialsStore"
            )

        for round_num in range(1, MAX_ROUNDS + 1):
            logger.info(
                "reCAPTCHA image challenge round %d/%d",
                round_num, MAX_ROUNDS,
                extra={"phase": "captcha", "action": "challenge_round", "round": round_num},
            )

            challenge_frame = await self._find_challenge_frame(page)
            if challenge_frame is None:
                if await self._is_solved(checkbox_frame):
                    return True
                raise CaptchaSolverError("Challenge frame disappeared before solving")

            category = await self._get_category(challenge_frame)
            if not category:
                raise CaptchaSolverError("Could not read challenge category text")

            tile_count = await challenge_frame.locator("td.rc-imageselect-tile").count()
            rows = cols = 4 if tile_count == 16 else 3

            screenshot_bytes = await self._screenshot_challenge_frame(page)

            indices = await self._solve_via_2captcha(screenshot_bytes, category, rows, cols)
            logger.debug("2captcha returned tiles %s for %r", indices, category)

            await self._click_tiles(challenge_frame, indices)
            await asyncio.sleep(random.uniform(0.8, 1.8))

            try:
                await challenge_frame.locator("#recaptcha-verify-button").click(timeout=5000)
                await asyncio.sleep(random.uniform(1.5, 2.8))
            except Exception as exc:
                logger.debug("Verify click failed: %s", exc)
                continue

            if await self._is_solved(checkbox_frame):
                logger.info(
                    "reCAPTCHA solved",
                    extra={"phase": "captcha", "action": "solved", "rounds": round_num},
                )
                return True

            logger.debug("Challenge not solved after round %d, retrying", round_num)

        raise CaptchaSolverError(f"reCAPTCHA unsolvable after {MAX_ROUNDS} rounds")

    # ------------------------------------------------------------------
    # reCAPTCHA v2 token (headless, no browser)
    # ------------------------------------------------------------------

    def solve_recaptcha_v2(self, page_url: str, sitekey: str, *, is_invisible: bool = False) -> str:
        """Solve a reCAPTCHA v2 (checkbox or invisible) via 2captcha NoCaptchaTaskProxyless.

        Set is_invisible=True for invisible reCAPTCHA v2 (no checkbox shown).
        Returns the g-recaptcha-response token string. This is a synchronous
        method intended for use in non-async ATS adapters.

        Raises CaptchaSolverError if the API key is missing or solving fails.
        """
        if not self._api_key:
            raise CaptchaSolverError(
                "reCAPTCHA v2 token solve requires twocaptcha_api_key in CredentialsStore"
            )

        logger.info(
            "Submitting reCAPTCHA v2 to 2captcha: url=%s sitekey=%s invisible=%s",
            page_url, sitekey, is_invisible,
            extra={"phase": "captcha", "action": "recaptcha_v2_start"},
        )

        import time as _time

        task_payload: dict = {
            "type": "NoCaptchaTaskProxyless",
            "websiteURL": page_url,
            "websiteKey": sitekey,
        }
        if is_invisible:
            task_payload["isInvisible"] = True

        with httpx.Client(timeout=120.0) as client:
            resp = client.post(
                "https://api.2captcha.com/createTask",
                json={
                    "clientKey": self._api_key,
                    "task": task_payload,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errorId"):
                raise CaptchaSolverError(
                    f"2captcha reCAPTCHA v2 createTask error: "
                    f"{data.get('errorCode')} — {data.get('errorDescription')}"
                )
            task_id = data["taskId"]
            logger.debug("2captcha reCAPTCHA v2 task created: %s", task_id)

            for attempt in range(24):  # up to 120s
                _time.sleep(5)
                poll = client.post(
                    "https://api.2captcha.com/getTaskResult",
                    json={"clientKey": self._api_key, "taskId": task_id},
                )
                poll.raise_for_status()
                result = poll.json()

                if result.get("errorId"):
                    raise CaptchaSolverError(
                        f"2captcha reCAPTCHA v2 getTaskResult error: {result.get('errorCode')}"
                    )

                if result.get("status") == "ready":
                    token = result.get("solution", {}).get("gRecaptchaResponse", "")
                    if not token:
                        raise CaptchaSolverError("2captcha returned empty reCAPTCHA v2 token")
                    logger.info(
                        "reCAPTCHA v2 solved via 2captcha (%d attempts)",
                        attempt + 1,
                        extra={"phase": "captcha", "action": "recaptcha_v2_solved"},
                    )
                    return token

                logger.debug(
                    "reCAPTCHA v2 attempt %d: status=%s", attempt + 1, result.get("status")
                )

        raise CaptchaSolverError("2captcha reCAPTCHA v2 timed out after 120s")

    # ------------------------------------------------------------------
    # Cloudflare Turnstile
    # ------------------------------------------------------------------

    async def solve_cloudflare_turnstile(self, page: "Page") -> bool:
        """Detect and solve a Cloudflare Turnstile challenge on the page.

        Returns True if a challenge was found and solved (or not present).
        Raises CaptchaSolverError if the API key is missing or solving fails.
        """
        sitekey = await self._find_turnstile_sitekey(page)
        if sitekey is None:
            return True  # No Turnstile present

        if not self._api_key:
            raise CaptchaSolverError(
                "Cloudflare Turnstile requires twocaptcha_api_key in CredentialsStore"
            )

        logger.info(
            "Cloudflare Turnstile detected — submitting to 2captcha",
            extra={"phase": "captcha", "action": "turnstile_start"},
        )

        token = await self._solve_turnstile_via_2captcha(page.url, sitekey)
        logger.debug("Turnstile token received (%d chars)", len(token))

        # Inject token and submit
        injected = await page.evaluate(
            """(token) => {
                // Set hidden input value
                const inp = document.querySelector('[name="cf-turnstile-response"]');
                if (inp) inp.value = token;

                // Also set on any iframe-rendered widget if present
                const widget = document.querySelector('.cf-turnstile');
                if (widget) {
                    const hidden = widget.querySelector('input[type="hidden"]');
                    if (hidden) hidden.value = token;
                }

                // Click the submit button naturally — CF uses event listeners that
                // form.submit() bypasses, causing the token to be silently ignored.
                const btn = document.querySelector(
                    'button[type="submit"], input[type="submit"], #challenge-stage button'
                );
                if (btn) { btn.click(); return true; }

                // Fall back to form.submit() if no button found
                const form = document.querySelector('form');
                if (form) { form.submit(); return true; }
                return false;
            }""",
            token,
        )

        if not injected:
            raise CaptchaSolverError("Turnstile token injected but no form or button found to submit")

        await asyncio.sleep(3)  # let the form submit redirect
        logger.info(
            "Cloudflare Turnstile solved",
            extra={"phase": "captcha", "action": "turnstile_solved"},
        )
        return True

    async def _find_turnstile_sitekey(self, page: "Page") -> str | None:
        """Return the Turnstile sitekey only if a real CF Turnstile widget is present.

        Intentionally narrow: only matches elements/scripts/iframes from
        challenges.cloudflare.com. Broader patterns (any [data-sitekey],
        any script with 'sitekey=') produce false positives on pages that
        host their own widget libraries (e.g. Indeed's own CAPTCHA), causing
        2captcha to be called with a non-CF sitekey that always fails.
        """
        return await page.evaluate("""
            () => {
                // Explicit CF Turnstile widget div
                const widget = document.querySelector('.cf-turnstile[data-sitekey]');
                if (widget) return widget.getAttribute('data-sitekey');

                // CF challenge page — script src from challenges.cloudflare.com
                for (const s of document.querySelectorAll('script[src*="challenges.cloudflare.com"]')) {
                    const m = s.src.match(/sitekey=([^&"]+)/);
                    if (m) return m[1];
                }

                // CF challenge page — iframe src from challenges.cloudflare.com
                for (const f of document.querySelectorAll('iframe[src*="challenges.cloudflare.com"]')) {
                    const m = f.src.match(/sitekey=([^&"]+)/);
                    if (m) return m[1];
                }

                return null;
            }
        """)

    async def _solve_turnstile_via_2captcha(self, url: str, sitekey: str) -> str:
        """Submit a TurnstileTask to 2captcha and return the solution token."""
        logger.debug("Submitting Turnstile to 2captcha: sitekey=%s", sitekey)

        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                "https://api.2captcha.com/createTask",
                json={
                    "clientKey": self._api_key,
                    "task": {
                        "type": "TurnstileTask",
                        "websiteURL": url,
                        "websiteKey": sitekey,
                    },
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errorId"):
                raise CaptchaSolverError(
                    f"2captcha Turnstile createTask error: {data.get('errorCode')} — {data.get('errorDescription')}"
                )
            task_id = data["taskId"]
            logger.debug("2captcha Turnstile task created: %s", task_id)

            for attempt in range(24):  # up to 120s
                await asyncio.sleep(5)
                poll = await client.post(
                    "https://api.2captcha.com/getTaskResult",
                    json={"clientKey": self._api_key, "taskId": task_id},
                )
                poll.raise_for_status()
                result = poll.json()

                if result.get("errorId"):
                    raise CaptchaSolverError(
                        f"2captcha Turnstile getTaskResult error: {result.get('errorCode')}"
                    )

                if result.get("status") == "ready":
                    token = result.get("solution", {}).get("token", "")
                    if not token:
                        raise CaptchaSolverError("2captcha returned empty Turnstile token")
                    return token

                logger.debug("Turnstile attempt %d: status=%s", attempt + 1, result.get("status"))

        raise CaptchaSolverError("2captcha Turnstile timed out after 120s")

    # ------------------------------------------------------------------
    # 2captcha
    # ------------------------------------------------------------------

    async def _solve_via_2captcha(
        self, screenshot_bytes: bytes, category: str, rows: int, cols: int
    ) -> list[int]:
        """Submit the challenge image to 2captcha and return 1-based tile indices.

        Uses the GridTask REST API directly (createTask → getTaskResult).
        Returns 1-based tile indices matching the reCAPTCHA grid.
        """
        b64 = base64.b64encode(screenshot_bytes).decode()
        logger.debug("Submitting to 2captcha: %r (%dx%d grid)", category, rows, cols)

        async with httpx.AsyncClient(timeout=120.0) as client:
            # Step 1 — create task
            resp = await client.post(
                "https://api.2captcha.com/createTask",
                json={
                    "clientKey": self._api_key,
                    "task": {
                        "type": "GridTask",
                        "body": b64,
                        "imgType": "recaptcha",
                        "comment": f"Select all {category}",
                        "rows": rows,
                        "columns": cols,
                    },
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errorId"):
                raise CaptchaSolverError(
                    f"2captcha createTask error: {data.get('errorCode')} — {data.get('errorDescription')}"
                )
            task_id = data["taskId"]
            logger.debug("2captcha task created: %s", task_id)

            # Step 2 — poll for result (up to 90s)
            for attempt in range(18):
                await asyncio.sleep(5)
                poll = await client.post(
                    "https://api.2captcha.com/getTaskResult",
                    json={"clientKey": self._api_key, "taskId": task_id},
                )
                poll.raise_for_status()
                result = poll.json()

                if result.get("errorId"):
                    raise CaptchaSolverError(
                        f"2captcha getTaskResult error: {result.get('errorCode')}"
                    )

                if result.get("status") == "ready":
                    # solution.click is a list of 1-based indices
                    indices = result.get("solution", {}).get("click", [])
                    logger.debug("2captcha solution: %s", indices)
                    return [int(i) for i in indices]

                logger.debug("2captcha attempt %d: status=%s", attempt + 1, result.get("status"))

        raise CaptchaSolverError("2captcha timed out after 90s")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _find_checkbox_frame(self, page: "Page"):
        for frame in page.frames:
            if "api2/anchor" in frame.url or "recaptcha/api2/anchor" in frame.url:
                return frame
        return None

    async def _find_challenge_frame(self, page: "Page"):
        for frame in page.frames:
            if "api2/bframe" in frame.url or "recaptcha/api2/bframe" in frame.url:
                return frame
        return None

    async def _screenshot_challenge_frame(self, page: "Page") -> bytes:
        """Screenshot the bframe iframe element (Frame has no .screenshot() in Playwright)."""
        iframe_el = await page.query_selector("iframe[src*='api2/bframe']")
        if iframe_el:
            return await iframe_el.screenshot()
        return await page.screenshot()

    async def _is_solved(self, checkbox_frame) -> bool:
        try:
            anchor = checkbox_frame.locator("#recaptcha-anchor")
            aria = await anchor.get_attribute("aria-checked", timeout=2000)
            return aria == "true"
        except Exception:
            return False

    async def _get_category(self, challenge_frame) -> str:
        try:
            el = challenge_frame.locator(".rc-imageselect-desc-no-canonical strong")
            text = await el.inner_text(timeout=3000)
            if text:
                return text.strip()
        except Exception:
            pass
        try:
            el = challenge_frame.locator(".rc-imageselect-instructions")
            return (await el.inner_text(timeout=3000)).strip()
        except Exception:
            return ""

    async def _click_tiles(self, challenge_frame, indices: list[int]) -> None:
        """Click tiles by 1-based row-major index with random position jitter."""
        tiles = challenge_frame.locator("td.rc-imageselect-tile")
        count = await tiles.count()
        page = challenge_frame.page
        for idx in indices:
            if 1 <= idx <= count:
                try:
                    box = await tiles.nth(idx - 1).bounding_box()
                    if box:
                        margin_x = box["width"] * 0.2
                        margin_y = box["height"] * 0.2
                        x = box["x"] + random.uniform(margin_x, box["width"] - margin_x)
                        y = box["y"] + random.uniform(margin_y, box["height"] - margin_y)
                        await page.mouse.click(x, y)
                    else:
                        await tiles.nth(idx - 1).click(timeout=3000)
                    await asyncio.sleep(random.uniform(0.1, 0.6))
                except Exception as exc:
                    logger.debug("Tile %d click failed: %s", idx, exc)
