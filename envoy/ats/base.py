"""
Abstract base class for ATS (Applicant Tracking System) adapters.

Adapters fetch the application form (get_form) so answers can be prepped
for manual application by the candidate via the review queue dashboard.

URL classification rules:
    boards.greenhouse.io/*  → GreenhouseAdapter
    jobs.lever.co/*         → LeverAdapter
    mailto:*                → EmailATSAdapter
    <anything else>         → unknown_ats

Implementing a new adapter:
    1. Create envoy/ats/<name>.py
    2. Subclass ATSAdapter and implement detect() and get_form()
    3. Register in the adapter registry
    4. Add any required credentials via CredentialsStore
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec


class ATSBlockedError(Exception):
    """Raised when an ATS adapter detects a bot-protection wall.

    ApplicationRunner catches this and transitions the application to
    ats_blocked, preserving the pre-block state for later retry.
    """


class ATSMaintenanceError(Exception):
    """Raised when a platform is temporarily unavailable (planned or unplanned maintenance).

    Unlike ATSBlockedError this does NOT route to the review queue and does NOT
    require human action.  ApplicationRunner catches it, leaves the application in
    its current state so the next orchestrator cycle retries automatically, and
    logs a warning.
    """


class ATSSessionExpiredError(ATSBlockedError):
    """Raised when the adapter detects a login-page redirect.

    Subclasses ATSBlockedError so callers that only catch the base class
    still handle it. Carries ``board`` so ApplicationRunner can create a
    targeted, deduped review queue item.
    """

    def __init__(self, board: str, message: str) -> None:
        super().__init__(message)
        self.board = board


class ATSAdapter(ABC):
    """Base class for all ATS adapters."""

    can_auto_submit: bool = False
    """Set to True on adapters whose submit() is fully implemented and safe to call
    automatically. Defaults to False so existing adapters are unaffected."""

    source_name: str | None = None
    """Discovery source key this adapter corresponds to (matches config.discovery.sources.*).
    Set on adapters that have a 1-to-1 relationship with a discovery source so the
    settings UI can expose a per-source auto-submit override toggle.  None means the
    adapter handles jobs discovered by multiple sources (e.g. EmailATSAdapter)."""

    @abstractmethod
    def detect(self, apply_url: str) -> bool:
        """Return True if this adapter can handle the given apply URL."""
        ...

    @abstractmethod
    def get_form(self, job: dict) -> FormSpec:
        """Fetch the application form questions for a job.

        Args:
            job: Job dict from the jobs table (includes apply_url, ats_type, etc.).

        Returns:
            FormSpec describing all questions on the form.
        """
        ...

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit the completed application to the ATS.

        Only called by ApplicationRunner when can_auto_submit is True and the
        auto_submit_enabled setting is on.  Adapters that don't support
        auto-submit should leave this unimplemented (raises NotImplementedError).

        Args:
            job:         Job dict from the jobs table.
            filled_form: Resolved and filled form ready for submission.

        Returns:
            ApplicationResult(success=True) on successful submission.
            ApplicationResult(success=False, notes=...) on recoverable failure
            (runner stays at awaiting_approval for manual fallback).

        Raises:
            ATSBlockedError: on bot-detection / rate-limit — runner transitions to ats_blocked.
        """
        raise NotImplementedError(f"{type(self).__name__} does not support auto-submit")
