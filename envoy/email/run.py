"""
Email monitor runner — standalone entry point (Phase 5a).

Intended to run as a separate, frequent process (every 5–10 minutes) so that
interview invites, offers, and other time-sensitive emails trigger Discord
notifications promptly — independent of the heavyweight orchestrator cycle.

Callable as a standalone CLI:
    python -m envoy.email.run

Or imported programmatically:
    from envoy.email.run import poll_email
"""

from __future__ import annotations

import argparse
import logging
import shutil

from envoy.config import AppConfig, load_config_from_db
from envoy.credentials.store import CredentialsStore
from envoy.database.migration import apply_migration
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.logging_setup import setup_logging

logger = logging.getLogger("envoy.email.run")


def poll_email(config: AppConfig, db: DatabaseTracker) -> list[dict]:
    """Build an EmailMonitor and poll once.

    Returns the list of processed email dicts (may be empty).
    Returns [] and logs a warning if credentials or profile are unavailable.
    """
    from envoy.candidate.profile import load_profile
    from envoy.email.monitor import EmailMonitor, EmailMonitorError

    profile = load_profile(db)
    if not profile or not profile.email:
        logger.info(
            "Email monitor skipped: no candidate email in profile",
            extra={"phase": "email", "action": "skip_no_profile"},
        )
        return []

    credentials_store = CredentialsStore()

    try:
        from envoy.discovery.handler import DiscoveryHandler
        from envoy.llm.client import ClaudeCliClient, _in_interactive_session
        discovery_handler = DiscoveryHandler(config, db)
        # Build LLM client for email classification independently of the business-hours
        # guard — email arrives around the clock and classification must always work.
        # Still skip when running inside an interactive Claude Code session (subprocess
        # LLM calls are redundant there) or when the claude binary is absent.
        llm_client = (
            None
            if _in_interactive_session() or not shutil.which("claude")
            else ClaudeCliClient()
        )
        monitor = EmailMonitor(
            db,
            credentials_store,
            profile.email,
            llm_client=llm_client,
            discovery_handler=discovery_handler,
            config=config,
        )
    except EmailMonitorError as exc:
        logger.warning(
            "Email monitor unavailable: %s",
            exc,
            extra={"phase": "email", "action": "init_error"},
        )
        missing = any(
            credentials_store.get(k) is None
            for k in ("gmail_client_id", "gmail_client_secret", "gmail_refresh_token")
        )
        alert_key = "gmail_auth_missing" if missing else "gmail_auth_invalid"
        message = (
            "Gmail credentials not set: gmail_client_id, gmail_client_secret, "
            "or gmail_refresh_token is missing."
            if missing
            else f"Gmail authentication failed: {exc}"
        )
        if db.get_pending_system_alert(alert_key) is None:
            db.create_review_item(
                "system_alert",
                {
                    "alert_key": alert_key,
                    "message": message,
                    "action": "Re-authenticate Gmail in Settings → Credentials",
                },
            )
        return []

    try:
        results = monitor.poll()
        logger.info(
            "Email poll complete: %d message(s) processed",
            len(results),
            extra={"phase": "email", "action": "poll_complete", "count": len(results)},
        )
        return results
    except Exception:
        logger.exception(
            "Email poll failed",
            extra={"phase": "email", "action": "poll_error"},
        )
        return []


def main() -> None:
    """CLI entry point: python -m envoy.email.run"""
    parser = argparse.ArgumentParser(description="Poll Gmail inbox for employer responses")
    parser.add_argument(
        "--config", default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    args = parser.parse_args()

    setup_logging()
    db_path = _DEFAULT_DB
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        config = load_config_from_db(db)
        results = poll_email(config, db)
        if results:
            logger.info("Processed %d email(s)", len(results))


if __name__ == "__main__":
    main()
