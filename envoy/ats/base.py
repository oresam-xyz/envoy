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

from envoy.ats.schemas import FilledForm, FormSpec


class ATSBlockedError(Exception):
    """Raised when an ATS adapter detects a bot-protection wall.

    ApplicationRunner catches this and transitions the application to
    ats_blocked, preserving the pre-block state for later retry.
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
