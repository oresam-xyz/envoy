# TODO (Phase 3): Implement concrete ATS adapters in this package.
"""
Abstract base class for ATS (Applicant Tracking System) adapters.

The ATS adapter layer is responsible for submitting applications to a specific
ATS platform once a job listing's apply URL has been classified.

URL classification rules (applied at apply-time):
    boards.greenhouse.io/*  → GreenhouseAdapter
    jobs.lever.co/*         → LeverAdapter
    *.workday.com/*         → BrowserAutomationAdapter
    mailto:*                → EmailAdapter (Phase 5)
    <anything else>         → BrowserAutomationAdapter (fallback)

Concrete adapters to implement in Phase 3:
    job_agent/ats/greenhouse.py   — Greenhouse Candidates API
    job_agent/ats/lever.py        — Lever application submission endpoint
    job_agent/ats/browser.py      — Playwright-based browser automation fallback

Implementing a new adapter:
    1. Create job_agent/ats/<name>.py
    2. Subclass ATSAdapter and implement detect() and apply()
    3. Register in the adapter registry (to be created in Phase 3)
    4. Add any required credentials via CredentialsStore
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class ATSAdapter(ABC):
    """Base class for all ATS submission adapters."""

    @abstractmethod
    def detect(self, apply_url: str) -> bool:
        """Return True if this adapter can handle the given apply URL.

        Args:
            apply_url: The direct application URL from the job listing.

        Returns:
            True if this adapter owns the URL pattern.
        """
        ...

    @abstractmethod
    def apply(
        self,
        job: dict,
        resume_path: str,
        cover_letter: str,
    ) -> dict:
        """Submit an application to the ATS.

        Args:
            job:           Job dict from the jobs table (includes apply_url).
            resume_path:   Absolute path to the resume file (PDF).
            cover_letter:  Cover letter text body.

        Returns:
            Result dict with at minimum:
                success     (bool)
                adapter     (str)   — adapter name
                external_id (str | None)  — ATS-assigned application ID, if available
                notes       (str | None)
        """
        ...
