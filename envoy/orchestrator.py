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

Email monitoring runs as a separate process (envoy-email-monitor.service, every 5 min)
so that interview invites and offers are notified promptly without waiting for the
heavyweight discovery/apply cycle. See envoy/email/run.py.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import signal
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from envoy.application.runner import ApplicationRunner
from envoy.ats.careerjunction import CareerJunctionATSAdapter
from envoy.ats.email import EmailATSAdapter
from envoy.ats.emerge import EmergeATSAdapter
from envoy.ats.executive_placements import ExecutivePlacementsATSAdapter
from envoy.ats.pnet import PNetATSAdapter
from envoy.ats.hire_resolve import HireResolveATSAdapter
from envoy.ats.peopleperhour import PeoplePerHourATSAdapter
from envoy.ats.freelancer import FreelancerATSAdapter
from envoy.ats.indeed import IndeedATSAdapter
from envoy.ats.twine import TwineATSAdapter
from envoy.ats.upwork import UpworkATSAdapter
from envoy.ats.workday import WorkdayATSAdapter
from envoy.ats.greenhouse import GreenhouseAdapter
from envoy.ats.jobicy import JobicyATSAdapter
from envoy.ats.lever import LeverATSAdapter
from envoy.ats.mock_board import MockBoardATSAdapter
from envoy.ats.smartrecruiters import SmartRecruitersATSAdapter
from envoy.browser.manager import BrowserManager
from envoy.candidate.profile import load_profile
from envoy.captcha.solver import CaptchaSolver
from envoy.config import AppConfig, load_config, load_config_from_db
from envoy.credentials.store import CredentialsStore
from envoy.email.notifier import DiscordNotifier
from envoy.database.migration import apply_migration, apply_llm_queue_migration
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.discovery.run import run_discovery
from envoy.enrichment.providers.contact_lookup import run_hn_contact_lookup
from envoy.llm.client import build_llm_client
from envoy.logging_setup import setup_logging
from envoy.discovery.adapters.hn_drafter import run_hn_outreach_drafts
from envoy.scoring.rescore import rescore_stale

if TYPE_CHECKING:
    pass

logger = logging.getLogger("envoy.orchestrator")

# Set by the dashboard /stop endpoint to interrupt a running cycle between stages.
# Cleared at the start of each new run so a fresh cycle is never pre-cancelled.
_cancel_event = threading.Event()

# Stages run by the daemon by default.  Scoring and applying run as separate
# systemd timer units so the daemon only handles discovery-adjacent work.
_DAEMON_DEFAULT_STEPS: frozenset[str] = frozenset({
    "discovery", "pph_notify", "hn_contact_lookup", "hn_outreach_drafts",
    # github_monitor, gitlab_monitor, outreach run as a dedicated systemd timer
    # (envoy-vcs-monitor.service) so they are not blocked behind long discovery cycles.
})


class _OrchestratorTracker:
    """Writes cycle status to the orchestrator_runs table.

    Uses a single persistent sqlite3 connection (separate from the main
    DatabaseTracker) so writes don't contend with dashboard reads.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._run_id: int | None = None
        self._errors: list[dict] = []
        self._stage_timings: dict[str, dict] = {}
        self._stage_start: float | None = None
        self._current_stage: str | None = None
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.row_factory = sqlite3.Row

    def start_run(self, steps: set[str] | None = None) -> None:
        self._errors = []
        self._stage_timings = {}
        self._current_stage = None
        self._stage_start = None
        steps_json = json.dumps(sorted(steps)) if steps else None
        cur = self._conn.execute(
            "INSERT INTO orchestrator_runs (started_at, status, steps_json) VALUES (datetime('now'), 'running', ?)",
            (steps_json,),
        )
        self._conn.commit()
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
        self._conn.execute(
            "UPDATE orchestrator_runs SET current_stage=?, stage_started_at=datetime('now'), "
            "stage_timings_json=? WHERE id=?",
            (stage, json.dumps(self._stage_timings), self._run_id),
        )
        self._conn.commit()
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
        self._conn.execute(
            "UPDATE orchestrator_runs SET errors_json=? WHERE id=?",
            (json.dumps(self._errors), self._run_id),
        )
        self._conn.commit()

    def complete_run(self, summary: dict) -> None:
        if self._current_stage and self._stage_start is not None:
            elapsed = time.time() - self._stage_start
            self._stage_timings[self._current_stage] = {"duration_seconds": round(elapsed, 1)}
        if self._run_id is None:
            return
        from envoy.events import emit, set_emitter
        emit("run_complete", summary)
        set_emitter(None)
        self._conn.execute(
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
        self._conn.commit()

    def cancel_run(self) -> None:
        """Mark the current run as interrupted due to a stop request."""
        if self._run_id is None:
            return
        from envoy.events import emit, set_emitter
        emit("run_cancelled", {"run_id": self._run_id})
        set_emitter(None)
        self._conn.execute(
            "UPDATE orchestrator_runs SET status='interrupted', completed_at=datetime('now'), "
            "current_stage=NULL, stage_started_at=NULL, errors_json=? WHERE id=?",
            (json.dumps(self._errors), self._run_id),
        )
        self._conn.commit()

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
        self._conn.execute(
            "UPDATE orchestrator_runs SET status='failed', completed_at=datetime('now'), "
            "current_stage=NULL, stage_started_at=NULL, errors_json=? WHERE id=?",
            (json.dumps(final_errors), self._run_id),
        )
        self._conn.commit()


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

        # LLM — single shared ClaudeCliClient instance; None if running inside
        # an interactive Claude Code session, during business hours, or if the
        # claude binary is not on PATH.
        self._llm = build_llm_client(self._credentials_store, db=db)

        # Browser + CAPTCHA infrastructure
        self._browser = BrowserManager(config)
        _captcha = CaptchaSolver()
        self._gmail = self._init_gmail_client()

        # ATS adapters — explicit list, not auto-discovered
        _candidate_email = None  # resolved lazily from profile when needed
        _jobicy = JobicyATSAdapter(browser=self._browser, db=self._db)
        self._adapters = [
            MockBoardATSAdapter(),
            GreenhouseAdapter(browser=self._browser, gmail_client=self._gmail),
            LeverATSAdapter(),
            SmartRecruitersATSAdapter(self._browser),
            CareerJunctionATSAdapter(self._browser),
            ExecutivePlacementsATSAdapter(credentials_store=self._credentials_store),
            PNetATSAdapter(browser=self._browser),
            EmergeATSAdapter(config=self._config, db=self._db),
            HireResolveATSAdapter(),
            PeoplePerHourATSAdapter(browser=self._browser, db=self._db),
            FreelancerATSAdapter(),
            TwineATSAdapter(),
            UpworkATSAdapter(),
            IndeedATSAdapter(browser=self._browser, db=self._db),
            WorkdayATSAdapter(self._browser),
            EmailATSAdapter(
                gmail_client=self._gmail,
                candidate_email=_candidate_email,  # patched at apply time — see _apply_to_candidates
            ),
            _jobicy,  # last — specific adapters take priority; resolves jobicy.com listings
        ]
        _jobicy.set_adapters(self._adapters)  # inject full list after build

        # Discord notifier — optional; skipped if webhook not configured
        webhook = self._credentials_store.get("discord_webhook_url")
        self._notifier = DiscordNotifier(webhook)

        # Orchestrator run tracker — writes stage transitions to orchestrator_runs table
        self._tracker = _OrchestratorTracker(db.path)

        # Mutex: only one cycle may run at a time. Prevents duplicate applications when
        # the MCP run_cycle tool and the daemon (or two MCP calls) overlap and both call
        # get_applicable_jobs before either has committed any create_application rows.
        self._run_lock = threading.Lock()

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

    def force_submit_application(self, app_id: int) -> dict:
        """Force-submit a single awaiting_approval application, bypassing per-source
        auto_submit settings.  Intended for agent use when the sweep is being blocked
        by a disabled per-source toggle or when debugging a specific application.

        Returns {"result": "submitted" | "awaiting_approval" | "skipped", "app_id": app_id}
        plus an optional "error" key if an unexpected exception occurred.
        """
        from envoy.candidate.profile import load_profile

        candidate = load_profile(self._db)
        if candidate is None:
            return {"result": "error", "app_id": app_id, "error": "No candidate profile configured"}

        # Patch the EmailATSAdapter with the candidate email before building the runner
        _candidate_email = candidate.email
        for a in self._adapters:
            if hasattr(a, "_candidate_email"):
                a._candidate_email = _candidate_email
                break

        runner = ApplicationRunner(
            self._db,
            candidate,
            self._adapters,
            self._llm,
            self._notifier,
            config=self._config.limits,
        )
        try:
            result = runner.submit_awaiting_approval(app_id, force=True)
            return {"result": result, "app_id": app_id}
        except Exception as exc:
            logger.exception(
                "force_submit_application failed for app_id=%s", app_id,
                extra={"phase": "orchestrator", "action": "force_submit_error"},
            )
            return {"result": "error", "app_id": app_id, "error": str(exc)}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run_once(self, steps: set[str] | None = None) -> dict:
        """Run one full cycle (or a subset of stages) and return the summary dict.

        Pass ``steps`` to run only specific stages, e.g. ``{"scoring"}``.
        ``None`` (default) runs all stages.

        Serialised by ``_run_lock``: if a cycle is already in progress (e.g.
        the MCP run_cycle tool fires while the daemon is mid-cycle, or two MCP
        calls overlap), the second caller blocks until the first finishes rather
        than racing to create duplicate application rows.
        """
        acquired = self._run_lock.acquire(blocking=True, timeout=300)
        if not acquired:
            logger.warning(
                "run_once: could not acquire run lock within 300 s — another cycle may be stuck",
                extra={"phase": "orchestrator", "action": "lock_timeout"},
            )
            return {"error": "lock_timeout"}
        try:
            logger.info(
                "Cycle start",
                extra={"phase": "orchestrator", "action": "cycle_start", "steps": sorted(steps) if steps else "all"},
            )
            summary = self._run_cycle(steps=steps)
            logger.info(
                "Cycle complete",
                extra={"phase": "orchestrator", "action": "cycle_complete", **summary},
            )
            return summary
        finally:
            self._run_lock.release()

    def run_daemon(self, steps: set[str] | None = None) -> None:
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
                "steps": sorted(steps) if steps else "all",
            },
        )
        while not shutdown.is_set():
            self._run_cycle(steps=steps)
            shutdown.wait(timeout=self._config.polling.discovery_interval_seconds)

        logger.info(
            "Daemon stopped",
            extra={"phase": "orchestrator", "action": "daemon_stop"},
        )

    # ------------------------------------------------------------------
    # Cycle
    # ------------------------------------------------------------------

    def _cancelled(self) -> bool:
        return _cancel_event.is_set()

    def _run_cycle(self, steps: set[str] | None = None) -> dict:
        """Run all (or a subset of) pipeline stages.

        ``steps=None`` runs every stage. Pass a set of stage IDs to skip the rest,
        e.g. ``{"scoring"}`` runs only the scoring stage.

        Smart chaining (full-cycle mode only, i.e. steps=None):
        - Scoring is skipped when discovery found no new jobs AND there are no
          previously-unscored jobs in the DB.
        - Retry+applying is skipped when there are no qualifying jobs and no
          stuck applications (needs_input / stalled) that could be unblocked.
        Explicit --steps always overrides this logic.
        """
        def _should(stage: str) -> bool:
            return steps is None or stage in steps

        # Initialise all summary buckets so the final dict is always complete
        # regardless of which stages actually ran.
        discovery_summary: dict = {"discovered": 0, "new": 0, "duplicates": 0, "errors": 0}
        scoring_summary: dict = {"rescored": 0, "disqualified": 0, "pending_grading": 0}
        email_monitor_processed: int = 0
        retried = retry_failed = applied = prepped = needs_input = apply_failed = 0
        sweep_submitted = sweep_failed = 0

        self._tracker.start_run(steps=steps)
        try:
            if _should("discovery"):
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("discovery")
                try:
                    discovery_summary = run_discovery(self._config, self._db, browser=self._browser)
                except Exception as exc:
                    self._tracker.add_error("discovery", str(exc))
                    discovery_summary = {"discovered": 0, "new": 0, "duplicates": 0, "errors": 1}
                    logger.exception("Discovery failed", extra={"phase": "orchestrator", "action": "discovery_error"})

            # Smart chain: skip scoring when there is nothing to score.
            # Only applies in full-cycle mode; explicit --steps always runs the stage.
            _scoring_needed = True
            if steps is None and _should("scoring"):
                new_jobs = discovery_summary.get("new", 0)
                if new_jobs == 0:
                    unscored_count: int = self._db._conn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE scored_at IS NULL AND status != 'disqualified'"
                    ).fetchone()[0]
                    if unscored_count == 0:
                        _scoring_needed = False
                        logger.info(
                            "Smart chain: no new or unscored jobs — skipping scoring",
                            extra={"phase": "orchestrator", "action": "smart_chain_skip_scoring"},
                        )

            if _should("scoring") and _scoring_needed:
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("scoring")
                try:
                    scoring_summary = self._rescore_stale()
                    if self._llm is not None:
                        from envoy.scoring.rescore import score_unscored_jobs
                        llm_result = score_unscored_jobs(self._config, self._db, self._llm)
                        scoring_summary["rescored"] = llm_result["rescored"]
                        scoring_summary["pending_grading"] = max(
                            0, scoring_summary.get("pending_grading", 0) - llm_result["rescored"]
                        )
                        scoring_summary["failed"] = scoring_summary.get("failed", 0) + llm_result["failed"]
                except Exception as exc:
                    self._tracker.add_error("scoring", str(exc))
                    scoring_summary = {"rescored": 0, "disqualified": 0}
                    logger.exception("Scoring failed", extra={"phase": "orchestrator", "action": "scoring_error"})

            if _should("email_monitor"):
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("email_monitor")
                try:
                    from envoy.email.run import poll_email
                    results = poll_email(self._config, self._db)
                    email_monitor_processed = len(results)
                    logger.info(
                        "Email monitor complete",
                        extra={"phase": "orchestrator", "action": "email_monitor_ok", "processed": email_monitor_processed},
                    )
                except Exception as exc:
                    self._tracker.add_error("email_monitor", str(exc))
                    logger.exception("Email monitor failed", extra={"phase": "orchestrator", "action": "email_monitor_error"})

            # GitHub org monitor — pre-hiring signals from org activity
            if _should("github_monitor"):
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("github_monitor")
                try:
                    from envoy.github.monitor import GitHubMonitor
                    gh_summary = GitHubMonitor(
                        self._config, self._db, self._credentials_store
                    ).run()
                    logger.info(
                        "GitHub monitor complete",
                        extra={"phase": "orchestrator", "action": "github_monitor_ok", **gh_summary},
                    )
                    # Enrich VCS-seeded stubs that have never been enriched.
                    # Runs unconditionally (not just when seeded_new_orgs > 0) so that
                    # stubs from prior runs that missed enrichment are picked up gradually.
                    enriched = self._enrich_unenriched_vcs_companies()
                    if enriched:
                        logger.info(
                            "Enriched %d unenriched VCS company stub(s)",
                            enriched,
                            extra={"phase": "orchestrator", "action": "vcs_stub_enrichment", "enriched": enriched},
                        )
                except Exception as exc:
                    self._tracker.add_error("github_monitor", str(exc))
                    logger.exception(
                        "GitHub monitor failed",
                        extra={"phase": "orchestrator", "action": "github_monitor_error"},
                    )

            # GitLab org monitor — pre-hiring signals from group activity
            if _should("gitlab_monitor"):
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("gitlab_monitor")
                try:
                    from envoy.gitlab.monitor import GitLabMonitor
                    gl_summary = GitLabMonitor(
                        self._config, self._db, self._credentials_store
                    ).run()
                    logger.info(
                        "GitLab monitor complete",
                        extra={"phase": "orchestrator", "action": "gitlab_monitor_ok", **gl_summary},
                    )
                except Exception as exc:
                    self._tracker.add_error("gitlab_monitor", str(exc))
                    logger.exception(
                        "GitLab monitor failed",
                        extra={"phase": "orchestrator", "action": "gitlab_monitor_error"},
                    )

            # Proactive outreach — VCS signal-triggered cold email drafts
            if _should("outreach") and self._llm is not None:
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("outreach")
                try:
                    from envoy.outreach.engine import OutreachEngine
                    _outreach_candidate = load_profile(self._db)
                    if _outreach_candidate is None:
                        raise RuntimeError("No candidate profile configured — skipping outreach")
                    outreach_summary = OutreachEngine(
                        self._config,
                        self._db,
                        self._credentials_store,
                        _outreach_candidate,
                        self._llm,
                        gmail_client=self._gmail,
                    ).run()
                    logger.info(
                        "Outreach engine complete",
                        extra={"phase": "orchestrator", "action": "outreach_ok", **outreach_summary},
                    )
                except Exception as exc:
                    self._tracker.add_error("outreach", str(exc))
                    logger.exception(
                        "Outreach engine failed",
                        extra={"phase": "orchestrator", "action": "outreach_error"},
                    )

            # PPH high-score match notifications
            if _should("pph_notify"):
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                self._tracker.start_stage("pph_notify")
                try:
                    self._notify_pph_matches()
                except Exception as exc:
                    self._tracker.add_error("pph_notify", str(exc))
                    logger.exception("PPH notification failed", extra={"phase": "orchestrator", "action": "pph_notify_error"})

            # HN outreach — contact lookup then draft generation
            if self._llm is not None:
                if _should("hn_contact_lookup"):
                    self._tracker.start_stage("hn_contact_lookup")
                    try:
                        run_hn_contact_lookup(self._db, self._llm)
                    except Exception as exc:
                        self._tracker.add_error("hn_contact_lookup", str(exc))
                        logger.exception("HN contact lookup failed", extra={"phase": "orchestrator", "action": "hn_contact_lookup_error"})

                if _should("hn_outreach_drafts"):
                    self._tracker.start_stage("hn_outreach_drafts")
                    try:
                        _profile_for_outreach = load_profile(self._db)
                        if _profile_for_outreach is not None:
                            _hn_settings = self._db.get_settings()
                            _hn_auto_submit = bool(_hn_settings.get(
                                "limits.auto_submit_enabled",
                                getattr(self._config.limits, "auto_submit_enabled", False),
                            ))
                            run_hn_outreach_drafts(
                                self._db, self._llm, _profile_for_outreach,
                                gmail_client=self._gmail,
                                auto_submit=_hn_auto_submit,
                                structured_resume=self._db.load_resume_structured(),
                            )
                    except Exception as exc:
                        self._tracker.add_error("hn_outreach_drafts", str(exc))
                        logger.exception("HN outreach drafting failed", extra={"phase": "orchestrator", "action": "hn_outreach_drafts_error"})

            # Smart chain: skip retry+applying when there is nothing actionable.
            # Only applies in full-cycle mode; explicit --steps always runs the stage.
            _apply_needed = True
            if steps is None and (_should("retry") or _should("applying")):
                has_applicable = bool(self._db.get_applicable_jobs(limit=1))
                has_stuck = bool(
                    self._db.get_needs_input_applications()
                    or self._db.get_stalled_form_fetched_applications()
                    or self._db.get_stalled_pending_applications()
                )
                if not has_applicable and not has_stuck:
                    _apply_needed = False
                    logger.info(
                        "Smart chain: no qualifying jobs or stuck applications — skipping apply",
                        extra={"phase": "orchestrator", "action": "smart_chain_skip_applying"},
                    )

            if (_should("retry") or _should("applying")) and _apply_needed:
                if self._cancelled():
                    self._tracker.cancel_run()
                    return summary
                candidate = load_profile(self._db)
                if candidate is None:
                    logger.warning(
                        "No candidate profile found — skipping application steps",
                        extra={"phase": "orchestrator", "action": "no_profile"},
                    )
                else:
                    # Patch EmailATSAdapter with the candidate's email address now
                    # that the profile is loaded (it's None at adapter-init time).
                    from envoy.ats.email import EmailATSAdapter as _EmailATSAdapter
                    for _a in self._adapters:
                        if isinstance(_a, _EmailATSAdapter):
                            _a._candidate_email = candidate.email
                            break

                    runner = ApplicationRunner(
                        self._db,
                        candidate,
                        self._adapters,
                        self._llm,
                        self._notifier,
                        config=self._config.limits,
                        grader_llm_client=None,
                    )

                    if _should("retry"):
                        self._tracker.start_stage("retry")
                        retried, retry_failed = self._retry_needs_input(runner)
                        if retry_failed:
                            self._tracker.add_error("retry", f"{retry_failed} retry attempt(s) failed")

                    if _should("applying"):
                        self._tracker.start_stage("applying")
                        applied, prepped, needs_input, apply_failed = self._apply_to_candidates(runner)
                        if apply_failed:
                            self._tracker.add_error("applying", f"{apply_failed} application(s) failed")

                        # After each apply run, sweep any awaiting_approval apps that are
                        # now eligible (e.g. auto-submit was toggled on between runs, or
                        # were prepped while the setting was off).
                        self._tracker.start_stage("sweep")
                        sweep_submitted, sweep_failed = runner.sweep_awaiting_approval()
                        if sweep_failed:
                            self._tracker.add_error("sweep", f"{sweep_failed} sweep submission(s) failed")
                        logger.info(
                            "Awaiting-approval sweep complete",
                            extra={
                                "phase": "orchestrator",
                                "action": "sweep",
                                "submitted": sweep_submitted,
                                "failed": sweep_failed,
                            },
                        )

            summary = {
                **discovery_summary,
                **scoring_summary,
                "emails_processed": email_monitor_processed,
                "retried": retried,
                "retry_failed": retry_failed,
                "applied": applied,
                "prepped": prepped,
                "needs_input": needs_input,
                "apply_failed": apply_failed,
                "sweep_submitted": sweep_submitted,
                "sweep_failed": sweep_failed,
            }
            self._tracker.complete_run(summary)
            return summary
        except Exception as exc:
            self._tracker.fail_run(str(exc))
            raise

    # ------------------------------------------------------------------
    # Public sweep — used by dashboard background task on toggle
    # ------------------------------------------------------------------

    def sweep_awaiting_approval(self) -> tuple[int, int]:
        """One-shot sweep of all awaiting_approval applications.

        Instantiates a runner and submits any apps that are now eligible for
        auto-submit.  Called by the dashboard background task when the
        auto_submit_enabled setting is toggled on.

        Returns (submitted, failed).
        """
        from envoy.candidate.profile import load_profile
        candidate = load_profile(self._db)
        if candidate is None:
            logger.warning(
                "sweep_awaiting_approval: no candidate profile — skipping",
                extra={"phase": "orchestrator", "action": "sweep_no_profile"},
            )
            return 0, 0

        if candidate.email:
            from envoy.ats.email import EmailATSAdapter as _EmailATSAdapter
            for a in self._adapters:
                if isinstance(a, _EmailATSAdapter):
                    a._candidate_email = candidate.email
                    break

        runner = ApplicationRunner(
            self._db,
            candidate,
            self._adapters,
            self._llm,
            self._notifier,
            config=self._config.limits,
            grader_llm_client=None,
        )
        submitted, failed = runner.sweep_awaiting_approval()
        logger.info(
            "Background sweep complete",
            extra={
                "phase": "orchestrator",
                "action": "sweep_complete",
                "submitted": submitted,
                "failed": failed,
            },
        )
        return submitted, failed

    def submit_awaiting_approval(self, app_id: int) -> str:
        """Submit a single awaiting_approval application via its ATS adapter.

        Returns the final state string: 'submitted', 'awaiting_approval', or 'skipped'.
        """
        from envoy.candidate.profile import load_profile
        candidate = load_profile(self._db)
        if candidate is None:
            logger.warning(
                "submit_awaiting_approval: no candidate profile — skipping app_id=%s", app_id,
                extra={"phase": "orchestrator", "action": "submit_single_no_profile"},
            )
            return "awaiting_approval"

        if candidate.email:
            from envoy.ats.email import EmailATSAdapter as _EmailATSAdapter
            for a in self._adapters:
                if isinstance(a, _EmailATSAdapter):
                    a._candidate_email = candidate.email
                    break

        runner = ApplicationRunner(
            self._db,
            candidate,
            self._adapters,
            self._llm,
            self._notifier,
            config=self._config.limits,
            grader_llm_client=None,
        )
        # force=True: dashboard approve button is an explicit manual override —
        # per-source and global auto_submit toggles must not block it.
        return runner.submit_awaiting_approval(app_id, force=True)

    # ------------------------------------------------------------------
    # PPH notifications
    # ------------------------------------------------------------------

    def _notify_pph_matches(self) -> None:
        """Fire a Discord ping for newly discovered PPH projects that score above threshold."""
        if self._notifier is None:
            return
        threshold = self._config.limits.min_match_score
        rows = self._db._conn.execute(
            """
            SELECT title, company, apply_url, score, salary_max, salary_currency
            FROM jobs
            WHERE source = 'peopleperhour'
              AND score >= ?
              AND discovered_at >= datetime('now', '-1 hour')
            ORDER BY score DESC
            LIMIT 10
            """,
            (threshold,),
        ).fetchall()
        for row in rows:
            score = row["score"] or 0.0
            if row["salary_max"]:
                currency_sym = "£" if (row["salary_currency"] or "GBP") == "GBP" else "$"
                budget = f"{currency_sym}{int(row['salary_max'])}"
            else:
                budget = "Budget not listed"
            self._notifier.notify(
                "pph_match",
                f"Score: {score:.2f} | {budget}  →  {row['apply_url'] or ''}",
                row["title"] or "PPH Project",
                row["company"] or "PeoplePerHour",
            )

    # ------------------------------------------------------------------
    # Rescore
    # ------------------------------------------------------------------

    def _rescore_stale(self, force: bool = False) -> dict:
        """Re-score jobs that are new, expired, or whose candidate hash has changed."""
        return rescore_stale(self._config, self._db, force=force)

    def _enrich_unenriched_vcs_companies(self, max_per_run: int = 10) -> int:
        """Run web_search enrichment on VCS-seeded company stubs that have never been enriched.

        Seeded stubs bypass resolve_company() so they never hit the normal enrichment
        trigger. This method provides a gradual rolling backfill — cap at 10 per run
        so the monitor stage doesn't balloon into a 10-minute enrichment batch.

        Only targets companies that came from VCS seeding (github_org or gitlab_org set)
        and have last_refreshed IS NULL. Stops gracefully if all providers are unavailable.
        """
        rows = self._db._conn.execute(
            """
            SELECT * FROM companies
            WHERE last_refreshed IS NULL
              AND (
                  (github_org IS NOT NULL AND github_org != '')
                  OR (gitlab_org IS NOT NULL AND gitlab_org != '')
              )
            ORDER BY id DESC
            LIMIT ?
            """,
            (max_per_run,),
        ).fetchall()

        if not rows:
            return 0

        from envoy.enrichment.runner import EnrichmentRunner
        from envoy.discovery.company import _row_to_company
        from envoy.discovery.company import normalise_company_name

        runner = EnrichmentRunner(self._config, self._credentials_store)
        if not runner._providers:
            return 0  # no providers enabled — skip silently

        enriched = 0
        for row in rows:
            company = _row_to_company(row)
            try:
                results = runner.enrich(company)
                company_data = company.model_dump(mode="json", exclude={"id"})
                company_data["normalised_name"] = normalise_company_name(company.name)
                self._db.upsert_company(company_data)
                if company.id is not None:
                    for result in results:
                        signals_found = (
                            len(company.risk_signals)
                            if result.success and isinstance(company.risk_signals, list)
                            else None
                        )
                        self._db.log_enrichment_run(
                            company_id=company.id,
                            provider=result.provider,
                            success=result.success,
                            signals_found=signals_found,
                            fields_updated=result.fields_updated or None,
                            error=result.error,
                            duration_ms=result.duration_ms,
                        )
                enriched += 1
            except Exception:
                logger.warning(
                    "Enrichment failed for VCS stub %r (id=%s)",
                    company.name,
                    company.id,
                    exc_info=True,
                    extra={"phase": "orchestrator", "action": "vcs_stub_enrichment_error"},
                )

        return enriched

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def _retry_needs_input(self, runner: ApplicationRunner) -> tuple[int, int]:
        """Re-attempt applications whose blocked questions are now answerable, and
        applications that stalled at 'pending' due to a maintenance skip.

        Advances the existing application through the full pipeline (re-fetches form,
        re-resolves answers). No new application row is created for either case.
        """
        retried = 0
        failed = 0

        # 1. needs_input — retry once all blocked questions are resolved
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

        # 2. form_fetched — retry applications stalled after get_form() but before
        # answer resolution. Same visibility problem as pending stalls.
        for app_row in self._db.get_stalled_form_fetched_applications():
            app_id = app_row["id"]
            job_id = app_row["job_id"]
            try:
                logger.info(
                    "Retrying stalled form_fetched application",
                    extra={"phase": "orchestrator", "action": "retry_form_fetched", "app_id": app_id, "job_id": job_id},
                )
                result = runner.run(job_id)
                logger.info(
                    "Stalled form_fetched retry result",
                    extra={"phase": "orchestrator", "action": "retry_form_fetched_result", "job_id": job_id, "result": result},
                )
                retried += 1
            except Exception:
                logger.exception(
                    "Stalled form_fetched retry failed for app_id=%s job_id=%s",
                    app_id,
                    job_id,
                    extra={"phase": "orchestrator", "action": "retry_form_fetched_error"},
                )
                failed += 1

        # 3. pending — retry applications stalled by ATSMaintenanceError.
        # get_applicable_jobs() filters out jobs that already have an application row,
        # so these would never be retried by _apply_to_candidates().
        for app_row in self._db.get_stalled_pending_applications():
            app_id = app_row["id"]
            job_id = app_row["job_id"]
            try:
                logger.info(
                    "Retrying stalled pending application (maintenance recovery)",
                    extra={"phase": "orchestrator", "action": "retry_pending", "app_id": app_id, "job_id": job_id},
                )
                result = runner.run(job_id)
                logger.info(
                    "Stalled pending retry result",
                    extra={"phase": "orchestrator", "action": "retry_pending_result", "job_id": job_id, "result": result},
                )
                retried += 1
            except Exception:
                logger.exception(
                    "Stalled pending retry failed for app_id=%s job_id=%s",
                    app_id,
                    job_id,
                    extra={"phase": "orchestrator", "action": "retry_pending_error"},
                )
                failed += 1

        return retried, failed

    @staticmethod
    def _interleave_by_board(jobs: list) -> list:
        """Round-robin jobs by ATS type so consecutive submissions hit different boards.

        Preserves relative score order within each board (SQL ordering is kept
        per-bucket). Jobs with no ats_type fall back to source as the bucket key.
        """
        from collections import defaultdict
        buckets: dict[str, list] = defaultdict(list)
        for job in jobs:
            key = job["ats_type"] or job["source"] or ""
            buckets[key].append(job)
        keys = list(buckets.keys())
        result: list = []
        while any(buckets[k] for k in keys):
            for k in keys:
                if buckets[k]:
                    result.append(buckets[k].pop(0))
        return result

    def _apply_to_candidates(self, runner: ApplicationRunner) -> tuple[int, int, int, int]:
        """Apply to qualifying jobs up to the daily limit."""
        submitted_today = self._db.get_submitted_today()
        # Read limit from DB settings so set_setting() changes take effect without restart.
        _db_settings = self._db.get_settings()
        max_per_day = int(
            _db_settings.get("limits.max_applications_per_day",
                             self._config.limits.max_applications_per_day)
        )
        remaining = max_per_day - submitted_today

        if remaining <= 0:
            logger.info(
                "Daily application limit reached",
                extra={
                    "phase": "orchestrator",
                    "action": "limit_reached",
                    "submitted_today": submitted_today,
                    "max_per_day": max_per_day,
                },
            )
            return 0, 0, 0, 0

        jobs = self._interleave_by_board(self._db.get_applicable_jobs(limit=remaining))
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
        prepped = 0
        needs_input = 0
        failed = 0

        # ATS platforms that returned ATSMaintenanceError this cycle — skip remaining
        # jobs from those boards rather than hammering a down platform job-by-job.
        maintenance_platforms: set[str] = set()

        # Load bid budgets once per cycle. Only bid-limited platforms have a row.
        # This in-memory cache is decremented as applications are prepped so that
        # multiple jobs from the same platform in one cycle are each charged.
        bid_budgets: dict[str, int] = {}
        try:
            for row in self._db.get_all_bid_budgets():
                # get_bid_budget() handles period auto-reset; we call it per-platform
                # here so the reset logic runs before we read the remaining count.
                budget = self._db.get_bid_budget(row["platform"])
                if budget is not None:
                    bid_budgets[row["platform"]] = budget["proposals_remaining"]
        except Exception:
            logger.warning(
                "Failed to load bid budgets — skipping bid-limit checks this cycle",
                exc_info=True,
                extra={"phase": "orchestrator", "action": "bid_budget_load_error"},
            )

        # Per-company application cap — enforced in-memory so the limit applies within
        # a single cycle even when multiple jobs for the same company were fetched at
        # once (the SQL cap in get_applicable_jobs only sees committed DB state).
        # Seeded from the DB with existing submitted/awaiting_approval counts.
        max_per_company: int = self._config.limits.max_per_company
        _recruiter_sources = DatabaseTracker._RECRUITER_SOURCES
        company_app_counts: dict[str, int] = {}
        if max_per_company > 0:
            try:
                company_app_counts = self._db.get_recent_company_application_counts(
                    _recruiter_sources, window_days=7
                )
            except Exception:
                logger.warning(
                    "Failed to load company application counts — per-company cap not enforced this cycle",
                    exc_info=True,
                    extra={"phase": "orchestrator", "action": "company_cap_load_error"},
                )

        delay_min = self._config.limits.submission_delay_min_seconds
        delay_max = self._config.limits.submission_delay_max_seconds

        for i, job in enumerate(jobs):
            job_id = job["id"]
            ats_type = job["ats_type"] or ""
            company = job["company"]
            source = job["source"] or ""

            # Skip if this platform hit a maintenance error earlier this cycle.
            if ats_type and ats_type in maintenance_platforms:
                logger.info(
                    "Platform %s is in maintenance — skipping job_id=%s for this cycle",
                    ats_type,
                    job_id,
                    extra={"phase": "orchestrator", "action": "maintenance_skip", "platform": ats_type, "job_id": job_id},
                )
                continue

            # Skip if this platform's proposal budget is exhausted for the period.
            if ats_type in bid_budgets and bid_budgets[ats_type] <= 0:
                logger.info(
                    "Bid budget exhausted for platform=%s — skipping job_id=%s",
                    ats_type,
                    job_id,
                    extra={
                        "phase": "orchestrator",
                        "action": "bid_budget_skip",
                        "platform": ats_type,
                        "job_id": job_id,
                    },
                )
                continue

            # Skip if per-company cap is reached for this cycle.
            if (
                max_per_company > 0
                and company
                and source not in _recruiter_sources
                and company_app_counts.get(company, 0) >= max_per_company
            ):
                logger.info(
                    "Per-company cap reached for company=%r — skipping job_id=%s",
                    company,
                    job_id,
                    extra={
                        "phase": "orchestrator",
                        "action": "company_cap_skip",
                        "company": company,
                        "cap": max_per_company,
                        "job_id": job_id,
                    },
                )
                continue

            # Pre-check: skip jobs whose apply_url has no registered adapter to avoid
            # creating phantom application records and noisy unknown_ats Discord pings.
            apply_url = job["apply_url"] or ""
            if apply_url and runner._find_adapter(apply_url) is None:
                logger.debug(
                    "No adapter for apply_url=%r (ats_type=%s) — skipping job_id=%s",
                    apply_url,
                    ats_type,
                    job_id,
                    extra={"phase": "orchestrator", "action": "no_adapter_skip", "job_id": job_id, "ats_type": ats_type},
                )
                continue

            try:
                self._db.create_application(job_id)
                result = runner.run(job_id)
                logger.info(
                    "Application result",
                    extra={"phase": "orchestrator", "action": "apply_result", "job_id": job_id, "result": result},
                )
                if result == "submitted":
                    applied += 1
                    if max_per_company > 0 and company and source not in _recruiter_sources:
                        company_app_counts[company] = company_app_counts.get(company, 0) + 1
                elif result == "awaiting_approval":
                    prepped += 1
                    # Count against per-company cap and consume one bid.
                    if max_per_company > 0 and company and source not in _recruiter_sources:
                        company_app_counts[company] = company_app_counts.get(company, 0) + 1
                    if ats_type in bid_budgets:
                        try:
                            self._db.decrement_bid(ats_type)
                            bid_budgets[ats_type] = max(0, bid_budgets[ats_type] - 1)
                            logger.info(
                                "Bid decremented for platform=%s — %d remaining",
                                ats_type,
                                bid_budgets[ats_type],
                                extra={
                                    "phase": "orchestrator",
                                    "action": "bid_decremented",
                                    "platform": ats_type,
                                    "remaining": bid_budgets[ats_type],
                                },
                            )
                        except Exception:
                            logger.warning(
                                "Failed to decrement bid for platform=%s job_id=%s",
                                ats_type,
                                job_id,
                                exc_info=True,
                            )
                elif result == "needs_input":
                    needs_input += 1
                elif result == "unknown_ats":
                    pass  # informational — not a system failure
                elif result == "skipped":
                    # ATSMaintenanceError — mark board so remaining jobs are skipped.
                    if ats_type:
                        maintenance_platforms.add(ats_type)
                else:
                    failed += 1
            except Exception:
                logger.exception(
                    "Application failed for job_id=%s",
                    job_id,
                    extra={"phase": "orchestrator", "action": "apply_error"},
                )
                failed += 1

            # Pace submissions — skip delay after the last job
            if delay_max > 0 and i < len(jobs) - 1:
                delay = random.uniform(delay_min, delay_max)
                logger.debug(
                    "Submission delay %.1fs", delay,
                    extra={"phase": "orchestrator", "action": "submission_delay"},
                )
                _cancel_event.wait(timeout=delay)  # interruptible sleep
            if self._cancelled():
                break

        return applied, prepped, needs_input, failed


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

_VALID_STEPS = frozenset({
    "discovery", "scoring", "email_monitor", "pph_notify",
    "hn_contact_lookup", "hn_outreach_drafts",
    "retry", "applying", "github_monitor", "gitlab_monitor", "outreach",
})


def main() -> None:
    """Entry point for the envoy CLI."""
    parser = argparse.ArgumentParser(description="Job agent orchestrator")
    parser.add_argument("--daemon", action="store_true", help="Run continuously")
    parser.add_argument(
        "--steps",
        default=None,
        help=(
            "Comma-separated subset of stages to run "
            f"(choices: {', '.join(sorted(_VALID_STEPS))}). "
            "Omit for all stages (one-shot) or discovery stages only (--daemon)."
        ),
    )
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

    # Resolve the steps set:
    #   --steps foo,bar  → run exactly those stages (both modes)
    #   --daemon (no --steps) → discovery-adjacent stages only
    #   one-shot (no --steps) → all stages (preserves existing behaviour)
    if args.steps:
        requested = {s.strip() for s in args.steps.split(",") if s.strip()}
        unknown = requested - _VALID_STEPS
        if unknown:
            parser.error(f"Unknown step(s): {', '.join(sorted(unknown))}. "
                         f"Valid choices: {', '.join(sorted(_VALID_STEPS))}")
        steps: set[str] | None = requested
    elif args.daemon:
        steps = set(_DAEMON_DEFAULT_STEPS)
    else:
        steps = None  # one-shot full cycle

    db_path = Path(args.db).expanduser() if args.db else _DEFAULT_DB
    apply_migration(db_path)
    apply_llm_queue_migration(db_path)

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
            orchestrator.run_daemon(steps=steps)
        else:
            orchestrator.run_once(steps=steps)


if __name__ == "__main__":
    main()
