"""
OfferZen visibility monitor — Phase OZ.

Polls the candidate's OfferZen dashboard, reports visibility state, and
automatically clicks "Reapply to OfferZen" when the cooldown period ends.
After a successful reapply, sends a brief email to the Talent Advisor via Gmail.

State cycle:
    vacant → submitted_for_review → live (28 days) → post_live/cooldown_period (14 days) → vacant

Usage:
    # Standalone
    python -m envoy.platforms.offerzen

    # Programmatic
    from envoy.platforms.offerzen import OfferZenMonitor
    monitor = OfferZenMonitor(config, db, notifier, gmail_client)
    status = monitor.run()   # sync — wraps async internally
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.database.tracker import DatabaseTracker
    from envoy.email.gmail_client import GmailClient
    from envoy.email.notifier import DiscordNotifier

logger = logging.getLogger("envoy.platforms.offerzen")

_INITIAL_STATE_URL = "https://www.offerzen.com/candidate/{slug}/initial_state"
_DASHBOARD_URL = "https://www.offerzen.com/candidate/{slug}/dashboard"
_SIGN_IN_URL = "https://www.offerzen.com/users/sign_in"
_COOLDOWN_DAYS = 14

# States where the Reapply button should not be clicked
_NO_REAPPLY_STATES = {"live", "submitted_for_review", "unknown"}

_TA_EMAIL_SUBJECT = "My OfferZen profile is ready for review"
_TA_EMAIL_BODY = """\
Hi {ta_name},

I've just submitted my profile on OfferZen and it should be ready for your review.

Looking forward to hearing from you!

Best,
{candidate_name}
"""


@dataclass
class OfferZenStatus:
    """Current visibility state of the candidate's OfferZen profile."""

    state: str                        # post_live | vacant | submitted_for_review | live | unknown
    substate: str | None              # cooldown_period | None
    transitioned_at: datetime | None
    is_live: bool                     # state == "live"
    can_reapply: bool                 # button is enabled; ready to submit for review
    cooldown_until: datetime | None   # transitioned_at + 14d (only set during cooldown)
    ta_name: str | None = field(default=None)   # Talent Advisor first name (e.g. "Aneeqah")
    ta_email: str | None = field(default=None)  # Talent Advisor email (@offerzen.com)
    ta_phone: str | None = field(default=None)  # Talent Advisor phone


class OfferZenMonitor:
    """Polls OfferZen visibility state and triggers reapply when cooldown ends.

    Auth is provided by the persistent Chrome profile via BrowserManager CDP.
    No credentials are stored — the session cookie is shared from the user's browser.

    Optional gmail_client enables sending a profile-ready email to the TA after reapply.
    """

    def __init__(
        self,
        config: "AppConfig",
        db: "DatabaseTracker",
        notifier: "DiscordNotifier | None" = None,
        gmail_client: "GmailClient | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._notifier = notifier
        self._gmail = gmail_client
        self._slug = config.offerzen.slug

    # ------------------------------------------------------------------
    # Public sync API (wraps async internally — matches ATS adapter pattern)
    # ------------------------------------------------------------------

    def get_status(self) -> OfferZenStatus:
        """Fetch current visibility state. Sync wrapper around async implementation."""
        return asyncio.run(self._async_get_status())

    def reapply(self) -> bool:
        """Click the Reapply button if enabled. Sync wrapper around async implementation."""
        return asyncio.run(self._async_reapply())

    def run(self) -> OfferZenStatus:
        """
        Main entry point — poll state, reapply if eligible, fire Discord notifications.
        Returns the current OfferZenStatus.
        """
        return asyncio.run(self._async_run())

    # ------------------------------------------------------------------
    # Async implementation
    # ------------------------------------------------------------------

    async def _async_ensure_logged_in(self, browser, page) -> bool:
        """Log in if not already authenticated. Returns True if session is active."""
        from envoy.credentials.store import CredentialsStore

        # Navigate to dashboard — if redirected to sign_in, we need to log in
        await page.goto(_DASHBOARD_URL.format(slug=self._slug), timeout=15000)
        await browser.humanize(page, scroll=False)

        if "sign_in" not in page.url and "offerzen.com" in page.url:
            logger.info(
                "OfferZen session active",
                extra={"phase": "offerzen", "action": "session_active"},
            )
            return True

        logger.info(
            "OfferZen session expired — logging in",
            extra={"phase": "offerzen", "action": "login_start"},
        )

        store = CredentialsStore()
        email = store.get("offerzen_email")
        password = store.get("offerzen_password")

        if not email or not password:
            logger.error(
                "OfferZen credentials not found in store — set offerzen_email and offerzen_password",
                extra={"phase": "offerzen", "action": "login_no_creds"},
            )
            return False

        await page.goto(_SIGN_IN_URL, timeout=15000)
        await browser.humanize(page, scroll=False)

        await page.fill('#user_email', email)
        await page.fill('#user_password', password)
        await page.click('input[type="submit"]')

        # Wait for redirect away from sign_in
        for _ in range(20):
            await asyncio.sleep(0.5)
            if "sign_in" not in page.url:
                break

        if "sign_in" in page.url:
            logger.error(
                "OfferZen login failed — still on sign_in page",
                extra={"phase": "offerzen", "action": "login_failed"},
            )
            return False

        logger.info(
            "OfferZen login successful",
            extra={"phase": "offerzen", "action": "login_success"},
        )
        return True

    async def _async_get_status(self) -> OfferZenStatus:
        """Fetch /initial_state via browser session and parse into OfferZenStatus."""
        from envoy.browser.manager import BrowserManager

        async with BrowserManager(self._config) as browser:
            page = await browser.get_page()

            await self._async_ensure_logged_in(browser, page)

            url = _INITIAL_STATE_URL.format(slug=self._slug)
            try:
                data: dict = await page.evaluate(
                    f"fetch('{url}').then(r => r.json())"
                )
            except Exception as exc:
                logger.warning(
                    "OfferZen initial_state fetch failed: %s",
                    exc,
                    extra={"phase": "offerzen", "action": "fetch_state"},
                )
                return OfferZenStatus(
                    state="unknown",
                    substate=None,
                    transitioned_at=None,
                    is_live=False,
                    can_reapply=False,
                    cooldown_until=None,
                )

        if not data or not isinstance(data, dict):
            logger.warning(
                "OfferZen initial_state returned unexpected data: %r",
                data,
                extra={"phase": "offerzen", "action": "fetch_state_bad_response"},
            )
            return OfferZenStatus(
                state="unknown",
                substate=None,
                transitioned_at=None,
                is_live=False,
                can_reapply=False,
                cooldown_until=None,
            )

        return _parse_status(data)

    async def _async_reapply(self) -> bool:
        """Navigate to dashboard and click Reapply to OfferZen if the button is enabled."""
        from envoy.ats.base import ATSBlockedError
        from envoy.browser.manager import BrowserManager

        async with BrowserManager(self._config) as browser:
            page = await browser.get_page()

            logger.info(
                "Navigating to OfferZen dashboard for reapply",
                extra={"phase": "offerzen", "action": "reapply_navigate"},
            )
            await self._async_ensure_logged_in(browser, page)

            title = await page.title()
            if "blocked" in title.lower() or "403" in title:
                raise ATSBlockedError(f"OfferZen navigation blocked: {page.url}")

            btn = page.locator('button:has-text("Reapply to OfferZen")')
            try:
                await btn.wait_for(timeout=10000)
            except Exception:
                logger.info(
                    "Reapply button not found on page",
                    extra={"phase": "offerzen", "action": "reapply_no_button"},
                )
                return False

            if await btn.is_disabled():
                logger.info(
                    "Reapply button is disabled — cooldown not yet ended",
                    extra={"phase": "offerzen", "action": "reapply_disabled"},
                )
                return False

            logger.info(
                "Clicking Reapply to OfferZen",
                extra={"phase": "offerzen", "action": "reapply_click"},
            )
            await btn.click()
            await asyncio.sleep(3)

            logger.info(
                "Reapply clicked successfully",
                extra={"phase": "offerzen", "action": "reapply_success"},
            )
            return True

    async def _async_run(self) -> OfferZenStatus:
        """Poll state, persist to DB, reapply if eligible, fire Discord notifications."""
        settings = self._db.get_settings()
        prev_state = settings.get("offerzen.last_state", "")

        status = await self._async_get_status()

        # Persist state
        now_iso = datetime.now(timezone.utc).isoformat()
        self._db.set_setting("offerzen.last_state", status.state)
        self._db.set_setting("offerzen.last_substate", status.substate or "")
        self._db.set_setting("offerzen.is_live", "true" if status.is_live else "false")
        self._db.set_setting(
            "offerzen.cooldown_until",
            status.cooldown_until.isoformat() if status.cooldown_until else "",
        )
        self._db.set_setting("offerzen.last_checked", now_iso)

        logger.info(
            "OfferZen status",
            extra={
                "phase": "offerzen",
                "action": "status",
                "state": status.state,
                "substate": status.substate,
                "is_live": status.is_live,
                "can_reapply": status.can_reapply,
                "ta_name": status.ta_name,
                "cooldown_until": str(status.cooldown_until.date()) if status.cooldown_until else None,
            },
        )

        # Reapply if eligible
        if status.can_reapply:
            try:
                clicked = await self._async_reapply()
                if clicked:
                    self._db.set_setting("offerzen.reapplied_at", now_iso)
                    self._send_ta_email(status)
                    ta_line = f" — TA: {status.ta_name}" if status.ta_name else ""
                    self._notify(
                        "offerzen_reapplied",
                        f"Reapply submitted{ta_line}. Email sent to TA. Will go live next Monday.",
                    )
                    logger.info(
                        "OfferZen reapply submitted",
                        extra={"phase": "offerzen", "action": "reapplied", "ta": status.ta_name},
                    )
            except Exception:
                logger.exception(
                    "OfferZen reapply failed",
                    extra={"phase": "offerzen", "action": "reapply_error"},
                )

        # State change notifications
        if prev_state and prev_state != status.state:
            if status.state == "live":
                self._notify(
                    "offerzen_live",
                    "OfferZen profile is now LIVE. Companies can see your profile for the next 28 days.",
                )
            elif status.state == "post_live" and prev_state == "live":
                cooldown_date = status.cooldown_until.date() if status.cooldown_until else "unknown"
                self._notify(
                    "offerzen_cooldown",
                    f"28-day window ended. Cooldown until {cooldown_date}.",
                )

        return status

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _send_ta_email(self, status: OfferZenStatus) -> None:
        """Send a profile-ready email to the Talent Advisor via Gmail. Never raises."""
        if self._gmail is None:
            logger.info(
                "Gmail client not configured — skipping TA email",
                extra={"phase": "offerzen", "action": "ta_email_skipped"},
            )
            return

        if not status.ta_email:
            logger.info(
                "No TA email in status — skipping TA email",
                extra={"phase": "offerzen", "action": "ta_email_no_address"},
            )
            return

        ta_name = status.ta_name or "there"
        candidate_name = self._config.offerzen.candidate_name or "Samuel"

        subject = _TA_EMAIL_SUBJECT
        body = _TA_EMAIL_BODY.format(ta_name=ta_name, candidate_name=candidate_name)

        try:
            msg_id, _ = self._gmail.send_message(to=status.ta_email, subject=subject, body=body)
            logger.info(
                "TA email sent to %s (msg_id=%s)",
                status.ta_email,
                msg_id,
                extra={"phase": "offerzen", "action": "ta_email_sent", "ta": ta_name},
            )
        except Exception as exc:
            logger.warning(
                "Failed to send TA email: %s",
                exc,
                extra={"phase": "offerzen", "action": "ta_email_error"},
            )

    def _notify(self, category: str, subject: str) -> None:
        """Fire a Discord notification. Never raises."""
        if self._notifier is None:
            return
        try:
            self._notifier.notify(
                category=category,
                subject=subject,
                job_title="OfferZen Profile",
                company="OfferZen",
            )
        except Exception as exc:
            logger.warning(
                "OfferZen Discord notification failed: %s",
                exc,
                extra={"phase": "offerzen", "action": "notify_error", "category": category},
            )


# ------------------------------------------------------------------
# Parsing
# ------------------------------------------------------------------

def _parse_status(data: dict) -> OfferZenStatus:
    """Parse the /initial_state JSON response into OfferZenStatus."""
    candidate = data.get("candidate") or {}
    dashboard = data.get("dashboard_state") or {}
    ta_info = (dashboard.get("metadata") or {}).get("ta_info") or {}

    state: str = dashboard.get("state") or candidate.get("current_state") or "unknown"
    substate: str | None = dashboard.get("substate") or None

    transitioned_at: datetime | None = None
    raw_ts = candidate.get("transitioned_at")
    if raw_ts:
        try:
            transitioned_at = datetime.fromisoformat(raw_ts)
        except ValueError:
            pass

    is_live = state == "live"
    in_cooldown = substate == "cooldown_period"
    can_reapply = state not in _NO_REAPPLY_STATES and not in_cooldown

    cooldown_until: datetime | None = None
    if in_cooldown and transitioned_at is not None:
        cooldown_until = transitioned_at + timedelta(days=_COOLDOWN_DAYS)

    return OfferZenStatus(
        state=state,
        substate=substate,
        transitioned_at=transitioned_at,
        is_live=is_live,
        can_reapply=can_reapply,
        cooldown_until=cooldown_until,
        ta_name=ta_info.get("name") or None,
        ta_email=ta_info.get("email") or None,
        ta_phone=ta_info.get("phone") or None,
    )


# ------------------------------------------------------------------
# CLI entry point
# ------------------------------------------------------------------

async def _main_async() -> None:
    import sys
    from envoy.config import load_config, load_config_from_db
    from envoy.credentials.store import CredentialsStore
    from envoy.database.migration import apply_migration
    from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
    from envoy.email.notifier import DiscordNotifier

    apply_migration(_DEFAULT_DB)

    with DatabaseTracker(_DEFAULT_DB) as db:
        import pathlib
        config_path = pathlib.Path("config.yaml")
        if config_path.exists():
            yaml_cfg = load_config(config_path)
            db.seed_settings_from_config(yaml_cfg)
            config = load_config_from_db(db)
        else:
            config = load_config()

        if not config.offerzen.enabled:
            print("OfferZen monitor disabled (set offerzen.enabled: true in config.yaml)")
            sys.exit(0)

        if not config.offerzen.slug:
            print("OfferZen slug not configured (set offerzen.slug in config.yaml)")
            sys.exit(1)

        store = CredentialsStore()
        webhook = store.get("discord_webhook_url")
        notifier = DiscordNotifier(webhook) if webhook else None

        # Gmail client for TA email — optional
        gmail_client = None
        try:
            from envoy.email.gmail_client import GmailClient, GmailClientError
            client_id = store.get("gmail_client_id")
            client_secret = store.get("gmail_client_secret")
            refresh_token = store.get("gmail_refresh_token")
            if all([client_id, client_secret, refresh_token]):
                gmail_client = GmailClient(client_id, client_secret, refresh_token)
        except Exception as exc:
            print(f"Gmail client unavailable — TA email disabled: {exc}")

        monitor = OfferZenMonitor(config, db, notifier, gmail_client)
        status = await monitor._async_run()

        print(f"State:        {status.state}/{status.substate}")
        print(f"Live:         {status.is_live}")
        print(f"Can reapply:  {status.can_reapply}")
        if status.cooldown_until:
            print(f"Cooldown until: {status.cooldown_until.date()}")
        if status.ta_name:
            print(f"Talent Advisor: {status.ta_name} ({status.ta_email})")


if __name__ == "__main__":
    asyncio.run(_main_async())
