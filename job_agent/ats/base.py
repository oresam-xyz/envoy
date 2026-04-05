"""
Abstract base class for ATS (Applicant Tracking System) adapters.

The ATS adapter layer is responsible for fetching the application form and
submitting the completed form to a specific ATS platform.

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
    2. Subclass ATSAdapter and implement detect(), get_form(), and submit()
    3. Register in the adapter registry (to be created in Phase 3)
    4. Add any required credentials via CredentialsStore

Two-phase apply (Phase 4 design):
    get_form(job) → FormSpec    — fetch questions before answer generation
    submit(job, filled_form)    → ApplicationResult — post completed form

This separation lets the LLM (Phase 4c) see all questions before generating answers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from job_agent.ats.schemas import ApplicationResult, FilledForm, FormSpec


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
    def get_form(self, job: dict) -> FormSpec:
        """Fetch the application form for a job without submitting anything.

        Args:
            job: Job dict from the jobs table (includes apply_url, ats_type, etc.).

        Returns:
            FormSpec describing all questions on the form.
        """
        ...

    @abstractmethod
    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a completed form to the ATS.

        Args:
            job:         Job dict from the jobs table.
            filled_form: Fully resolved form with all answers and resume path.

        Returns:
            ApplicationResult with success flag, adapter name, external_id, notes.
        """
        ...
