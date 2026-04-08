"""
Phase 6 orchestrator — autonomous job application loop.

Two run modes:
    Single-shot (default): one full cycle, then exit. Use with cron.
    Daemon (--daemon):     loops forever, sleeping discovery_interval_seconds between cycles.

Cycle steps:
    1. run_discovery()         — fetch new listings from enabled adapters
    2. _rescore_stale()        — re-score new/expired/hash-mismatched jobs
    3. retry_needs_input()     — re-attempt applications where blocked questions are now resolved
    4. apply_to_candidates()   — apply to qualifying jobs up to the daily limit
    5. _poll_email()           — poll Gmail inbox for employer responses (Phase 5a)
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from envoy.application.runner import ApplicationRunner
from envoy.ats.careerjunction import CareerJunctionATSAdapter
from envoy.ats.email import EmailATSAdapter
from envoy.ats.emerge import EmergeATSAdapter
from envoy.ats.executive_placements import ExecutivePlacementsATSAdapter
from envoy.ats.pnet import PNetATSAdapter
from envoy.ats.hire_resolve import HireResolveATSAdapter
from envoy.ats.greenhouse import GreenhouseAdapter
from envoy.ats.lever import LeverATSAdapter
from envoy.ats.mock_board import MockBoardATSAdapter
from envoy.ats.smartrecruiters import SmartRecruitersATSAdapter
from envoy.browser.manager import BrowserManager
from envoy.candidate.profile import load_profile
from envoy.captcha.solver import CaptchaSolver
from envoy.config import AppConfig, load_config, load_config_from_db
from envoy.credentials.store import CredentialsStore
from envoy.email.notifier import DiscordNotifier
from envoy.database.migration import apply_migration
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.discovery.run import run_discovery
from envoy.llm.client import LLMClient
from envoy.logging_setup import setup_logging
from envoy.scoring.rescore import rescore_stale

if TYPE_CHECKING:
    pass

logger = logging.getLogger("envoy.orchestrator")


class _OrchestratorTracker:
    """Writes cycle status to the orchestrator_runs table.

    Uses its own sqlite3 connection so it doesn't interfere with the main
    DatabaseTracker connection. WAL mode makes concurrent access safe.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._run_id: int | None = None
        self._errors: list[dict] = []
        self._stage_timings: dict[str, dict] = {}
        self._stage_start: float | None = None
        self._current_stage: str | None = None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.execute("PRAGMA journal_mode = WAL")
        conn.row_factory = sqlite3.Row
        return conn

    def start_run(self) -> None:
        self._errors = []
        self._stage_timings = {}
        self._current_stage = None
        self._stage_start = None
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO orchestrator_runs (started_at, status) VALUES (datetime('now'), 'running')"
            )
            self._run_id = cur.lastrowid
        from envoy.events import EventEmitter, set_emitter
        set_emitter(EventEmitter(self._db_path, self._run_id))

    def start_stage(self, stage: str) -> None:
        if self._current_stage and self._stage_start is not None:
            elapsed = time.time() - self._stage_start
            self._stage_timings[self._current_stage] = {"duration_seconds": round(elapsed, 1)}
        self._current_stage = stage
        self._stage_start = time.time()
        if self._run_id is None:
            return
        with self._connect() as conn:
            conn.execute(
                "UPDATE orchestrator_runs SET current_stage=?, stage_started_at=datetime('now'), "
                "stage_timings_json=? WHERE id=?",
                (stage, json.dumps(self._stage_timings), self._run_id),
            )
        from envoy.events import emit
        emit("stage_change", {"stage": stage})

    def add_error(self, stage: str, message: str) -> None:
        self._errors.append({
            "stage": stage,
            "message": str(message)[:500],
            "ts": datetime.now(timezone.utc).isoformat(),
        })
        if self._run_id is None:
            return
        with self._connect() as conn:
            conn.execute(
                "UPDATE orchestrator_runs SET errors_json=? WHERE id=?",
                (json.dumps(self._errors), self._run_id),
            )

    def complete_run(self, summary: dict) -> None:
        if self._current_stage and self._stage_start is not None:
            elapsed = time.time() - self._stage_start
            self._stage_timings[self._current_stage] = {"duration_seconds": round(elapsed, 1)}
        if self._run_id is None:
            return
        from envoy.events import emit, set_emitter
        emit("run_complete", summary)
        set_emitter(None)
        with self._connect() as conn:
            conn.execute(
                "UPDATE orchestrator_runs SET status='completed', completed_at=datetime('now'), "
                "current_stage=NULL, stage_started_at=NULL, summary_json=?, "
                "stage_timings_json=?, errors_json=? WHERE id=?",
                (
                    json.dumps(summary),
                    json.dumps(self._stage_timings),
                    json.dumps(self._errors),
                    self._run_id,
                ),
            )

    def fail_run(self, error: str) -> None:
        final_errors = self._errors + [{
            "stage": self._current_stage or "unknown",
            "message": str(error)[:500],
            "ts": datetime.now(timezone.utc).isoformat(),
        }]
        from envoy.events import emit, set_emitter
        emit("run_failed", {"stage": self._current_stage or "unknown", "error": str(error)[:500]})
        set_emitter(None)
        if self._run_id is None:
            return
        with self._connect() as conn:
            conn.execute(
                "UPDATE orchestrator_runs SET status='failed', completed_at=datetime('now'), "
                "current_stage=NULL, stage_started_at=NULL, errors_json=? WHERE id=?",
                (json.dumps(final_errors), self._run_id),
            )


class Orchestrator:
    """Coordinates discovery, scoring, and application submission."""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseTracker,
        credentials_store: CredentialsStore | None = None,
    ) -> None:
        self._config = config
        self._db = db
        self._credentials_store = credentials_store or CredentialsStore()

        # LLM — optional; disabled if Ollama is unreachable
        self._llm: LLMClient | None = None
        try:
            httpx.get(config.llm.base_url + "/api/tags", timeout=3.0)
            self._llm = LLMClient(config.llm.base_url, config.llm.model)
            logger.info(
                "LLM connected",
                extra={"phase": "orchestrator", "action": "llm_init", "model": config.llm.model},
            )
        except Exception:
            logger.warning(
                "Ollama unreachable — LLM features disabled",
                extra={"phase": "orchestrator", "action": "llm_init"},
            )

        # Browser + CAPTCHA infrastructure
        self._browser = BrowserManager(config)
        _captcha = CaptchaSolver()
        _gmail = self._init_gmail_client()

        # ATS adapters — explicit list, not auto-discovered
        self._adapters = [
            MockBoardATSAdapter(),
            GreenhouseAdapter(),
            LeverATSAdapter(),
            SmartRecruitersATSAdapter(self._browser),
            CareerJunctionATSAdapter(self._browser),
            ExecutivePlacementsATSAdapter(self._browser, self._credentials_store),
            PNetATSAdapter(self._browser),
            EmergeATSAdapter(self._browser),
            HireResolveATSAdapter(),
            EmailATSAdapter(_gmail),
        ]

        # Discord notifier — optional; skipped if webhook not configured
        webhook = self._credentials_store.get("discord_webhook_url")
        self._notifier = DiscordNotifier(webhook)

        # Email monitor — optional; skipped if credentials/profile unavailable
        self._monitor = self._init_email_monitor()

        # Orchestrator run tracker — writes stage transitions to orchestrator_runs table
        self._tracker = _OrchestratorTracker(db.path)

    # ------------------------------------------------------------------
    # Initialisation helpers
    # ------------------------------------------------------------------

    def _init_gmail_client(self):
        """Try to build a GmailClient. Returns None if credentials unavailable."""
        from envoy.email.gmail_client import GmailClient, GmailClientError
        try:
            creds = self._credentials_store
            client_id = creds.get("gmail_client_id")
            client_secret = creds.get("gmail_client_secret")
            refresh_token = creds.get("gmail_refresh_token")
            if not all([client_id, client_secret, refresh_token]):
                return None
            return GmailClient(client_id, client_secret, refresh_token)
        except GmailClientError:
            logger.warning(
                "Gmail credentials unavailable — OTP interception disabled",
                extra={"phase": "orchestrator", "action": "gmail_init"},
            )
            return None
        except Exception as exc:
            logger.warning(
                "GmailClient init failed: %s",
                exc,
                extra={"phase": "orchestrator", "action": "gmail_init"},
            )
            return None

    def _init_email_monitor(self):
        """Try to build an EmailMonitor. Returns None if credentials/address unavailable."""
        from envoy.email.monitor import EmailMonitor

        try:
            profile = load_profile(self._db)
            if not profile or not profile.email:
                logger.info(
                    "Email monitor skipped: no candidate email in profile",
                    extra={"phase": "orchestrator", "action": "email_monitor_init"},
                )
                return None
            from envoy.discovery.handler import DiscoveryHandler
            _alert_handler = DiscoveryHandler(self._config, self._db)
            monitor = EmailMonitor(
                self._db,
                self._credentials_store,
                profile.email,
                llm_client=self._llm,
                discovery_handler=_alert_handler,
            )
            logger.info(
                "Email monitor initialised",
                extra={"phase": "orchestrator", "action": "email_monitor_init", "email": profile.email},
            )
            return monitor
        except Exception as exc:
            logger.warning(
                "Email monitor unavailable: %s",
                exc,
                extra={"phase": "orchestrator", "action": "email_monitor_init"},
            )
            return None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run_once(self) -> dict:
        """Run one full cycle and return the summary dict."""
        logger.info("Cycle start", extra={"phase": "orchestrator", "action": "cycle_start"})
        summary = self._run_cycle()
        logger.info(
            "Cycle complete",
            extra={"phase": "orchestrator", "action": "cycle_complete", **summary},
        )
        return summary

    def run_daemon(self) -> None:
        """Loop continuously until SIGTERM or SIGINT."""
        shutdown = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: shutdown.set())
        signal.signal(signal.SIGINT, lambda *_: shutdown.set())

        logger.info(
            "Daemon started",
            extra={
                "phase": "orchestrator",
                "action": "daemon_start",
                "interval_seconds": self._config.polling.discovery_interval_seconds,
            },
        )
        while not shutdown.is_set():
            self._run_cycle()
            shutdown.wait(timeout=self._config.polling.discovery_interval_seconds)

        logger.info(
            "Daemon stopped",
            extra={"phase": "orchestrator", "action": "daemon_stop"},
        )

    # ------------------------------------------------------------------
    # Cycle
    # ------------------------------------------------------------------

    def _run_cycle(self) -> dict:
        self._tracker.start_run()
        try:
            self._tracker.start_stage("discovery")
            try:
                discovery_summary = run_discovery(self._config, self._db, browser=self._browser)
            except Exception as exc:
                self._tracker.add_error("discovery", str(exc))
                discovery_summary = {"discovered": 0, "new": 0, "duplicates": 0, "errors": 1}
                logger.exception("Discovery failed", extra={"phase": "orchestrator", "action": "discovery_error"})

            self._tracker.start_stage("scoring")
            try:
                scoring_summary = self._rescore_stale()
            except Exception as exc:
                self._tracker.add_error("scoring", str(exc))
                scoring_summary = {"rescored": 0, "disqualified": 0}
                logger.exception("Scoring failed", extra={"phase": "orchestrator", "action": "scoring_error"})

            candidate = load_profile(self._db)
            if candidate is None:
                logger.warning(
                    "No candidate profile found — skipping application steps",
                    extra={"phase": "orchestrator", "action": "no_profile"},
                )
                result = {
                    **discovery_summary,
                    **scoring_summary,
                    "retried": 0,
                    "retry_failed": 0,
                    "applied": 0,
                    "needs_input": 0,
                    "apply_failed": 0,
                }
                self._tracker.complete_run(result)
                return result

            runner = ApplicationRunner(self._db, candidate, self._adapters, self._llm, self._notifier)

            self._tracker.start_stage("retry")
            retried, retry_failed = self._retry_needs_input(runner)
            if retry_failed:
                self._tracker.add_error("retry", f"{retry_failed} retry attempt(s) failed")

            self._tracker.start_stage("applying")
            applied, needs_input, apply_failed = self._apply_to_candidates(runner)
            if apply_failed:
                self._tracker.add_error("applying", f"{apply_failed} application(s) failed")

            self._tracker.start_stage("email")
            emails = self._poll_email()

            self._tracker.start_stage("offerzen")
            offerzen = self._monitor_offerzen()

            summary = {
                **discovery_summary,
                **scoring_summary,
                "retried": retried,
                "retry_failed": retry_failed,
                "applied": applied,
                "needs_input": needs_input,
                "apply_failed": apply_failed,
                "emails_processed": len(emails),
                **offerzen,
            }
            self._tracker.complete_run(summary)
            return summary
        except Exception as exc:
            self._tracker.fail_run(str(exc))
            raise

    # ------------------------------------------------------------------
    # Rescore
    # ------------------------------------------------------------------

    def _rescore_stale(self, force: bool = False) -> dict:
        """Re-score jobs that are new, expired, or whose candidate hash has changed."""
        return rescore_stale(self._config, self._db, force=force)

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def _retry_needs_input(self, runner: ApplicationRunner) -> tuple[int, int]:
        """Re-attempt applications whose blocked questions are now answerable.

        Advances the existing needs_input application through the full pipeline
        (re-fetches form, re-resolves answers). The runner finds it via the
        needs_input → form_fetched state transition added in Phase 6.
        No new application row is created.
        """
        retried = 0
        failed = 0
        for app_row in self._db.get_needs_input_applications():
            app_id = app_row["id"]
            job_id = app_row["job_id"]
            try:
                unresolved = self._db.get_unresolved_blocked_questions(app_id)
                if unresolved:
                    continue  # still blocked — wait for user to supply answers

                logger.info(
                    "All blocked questions resolved — retrying application",
                    extra={"phase": "orchestrator", "action": "retry", "app_id": app_id, "job_id": job_id},
                )
                result = runner.run(job_id)
                logger.info(
                    "Retry result",
                    extra={"phase": "orchestrator", "action": "retry_result", "job_id": job_id, "result": result},
                )
                retried += 1
            except Exception:
                logger.exception(
                    "Retry failed for app_id=%s job_id=%s",
                    app_id,
                    job_id,
                    extra={"phase": "orchestrator", "action": "retry_error"},
                )
                failed += 1

        return retried, failed

    def _apply_to_candidates(self, runner: ApplicationRunner) -> tuple[int, int, int]:
        """Apply to qualifying jobs up to the daily limit."""
        submitted_today = self._db.get_submitted_today()
        remaining = self._config.limits.max_applications_per_day - submitted_today

        if remaining <= 0:
            logger.info(
                "Daily application limit reached",
                extra={
                    "phase": "orchestrator",
                    "action": "limit_reached",
                    "submitted_today": submitted_today,
                    "max_per_day": self._config.limits.max_applications_per_day,
                },
            )
            return 0, 0, 0

        jobs = self._db.get_applicable_jobs(limit=remaining)
        logger.info(
            "Applying to candidates",
            extra={
                "phase": "orchestrator",
                "action": "apply_start",
                "eligible": len(jobs),
                "remaining_quota": remaining,
            },
        )

        applied = 0
        needs_input = 0
        failed = 0

        for job in jobs:
            job_id = job["id"]
            try:
                self._db.create_application(job_id)
                result = runner.run(job_id)
                logger.info(
                    "Application result",
                    extra={"phase": "orchestrator", "action": "apply_result", "job_id": job_id, "result": result},
                )
                if result == "submitted":
                    applied += 1
                elif result == "needs_input":
                    needs_input += 1
                elif result == "unknown_ats":
                    pass  # informational — not a system failure
                else:
                    failed += 1
            except Exception:
                logger.exception(
                    "Application failed for job_id=%s",
                    job_id,
                    extra={"phase": "orchestrator", "action": "apply_error"},
                )
                failed += 1

        return applied, needs_input, failed

    def _monitor_offerzen(self) -> dict:
        """Check OfferZen visibility state and reapply if eligible.

        Skipped when offerzen.enabled is false or slug is not configured.
        Respects check_interval_hours — skips if checked recently.
        """
        if not self._config.offerzen.enabled or not self._config.offerzen.slug:
            return {}

        from datetime import datetime, timezone

        # Respect check_interval_hours — avoid hammering OfferZen
        settings = self._db.get_settings()
        last_checked_iso = settings.get("offerzen.last_checked", "")
        if last_checked_iso:
            try:
                last_checked = datetime.fromisoformat(last_checked_iso)
                interval_hours = self._config.offerzen.check_interval_hours
                elapsed = (datetime.now(timezone.utc) - last_checked).total_seconds() / 3600
                if elapsed < interval_hours:
                    logger.info(
                        "OfferZen check skipped (checked %.1fh ago, interval=%dh)",
                        elapsed,
                        interval_hours,
                        extra={"phase": "offerzen", "action": "check_skipped"},
                    )
                    return {}
            except ValueError:
                pass

        from envoy.platforms.offerzen import OfferZenMonitor

        try:
            monitor = OfferZenMonitor(self._config, self._db, self._notifier, self._init_gmail_client())
            status = monitor.run()
            return {
                "offerzen_state": status.state,
                "offerzen_live": status.is_live,
            }
        except Exception:
            logger.exception(
                "OfferZen monitor failed",
                extra={"phase": "offerzen", "action": "monitor_error"},
            )
            return {}

    def _poll_email(self) -> list[dict]:
        """Poll the Gmail inbox. Returns processed email dicts (empty if monitor unavailable)."""
        if self._monitor is None:
            return []
        try:
            return self._monitor.poll()
        except Exception:
            logger.exception(
                "Email poll failed",
                extra={"phase": "orchestrator", "action": "email_poll"},
            )
            return []


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

def main() -> None:
    """Entry point for the envoy CLI."""
    parser = argparse.ArgumentParser(description="Job agent orchestrator")
    parser.add_argument("--daemon", action="store_true", help="Run continuously")
    parser.add_argument(
        "--db",
        default=None,
        help="Path to SQLite DB (default: ~/.envoy/tracker.db)",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    args = parser.parse_args()

    setup_logging()

    db_path = Path(args.db).expanduser() if args.db else _DEFAULT_DB
    apply_migration(db_path)

    with DatabaseTracker(db_path) as db:
        # Seed settings from yaml if present (INSERT OR IGNORE — preserves user changes)
        config_path = Path(args.config)
        if config_path.exists():
            yaml_config = load_config(config_path)
            db.seed_settings_from_config(yaml_config)

        # DB is the live source of truth post-seeding
        config = load_config_from_db(db)

        orchestrator = Orchestrator(config, db)

        if args.daemon:
            orchestrator.run_daemon()
        else:
            orchestrator.run_once()


if __name__ == "__main__":
    main()
