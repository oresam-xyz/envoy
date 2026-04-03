# TODO (Phase 2): Implement concrete job board adapters in this package.
"""
Abstract base class for job board adapters.

Each adapter is responsible for discovering job listings from a single source.
Concrete adapters live in this package alongside base.py.

Example adapters to implement in Phase 2:
    job_agent/boards/remoteok.py      — RemoteOK public JSON API
    job_agent/boards/remotive.py      — Remotive public API
    job_agent/boards/greenhouse.py    — Greenhouse Job Board API
    job_agent/boards/lever.py         — Lever Jobs API
    job_agent/boards/hn.py            — HN Who's Hiring (Algolia)
    job_agent/boards/dice.py          — Dice MCP adapter
    job_agent/boards/jobspy.py        — JobSpy MCP adapter (LinkedIn, Indeed, etc.)

Implementing a new adapter:
    1. Create job_agent/boards/<name>.py
    2. Subclass JobBoard and implement fetch_listings() and get_apply_url()
    3. Register the adapter in job_agent/boards/__init__.py
    4. Add credentials (if needed) via CredentialsStore
    5. Add a row to the job board table in README.md
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class JobBoard(ABC):
    """Base class for all job board adapters."""

    #: Short identifier used as the `source` column value in the jobs table.
    source_name: str = ""

    @abstractmethod
    def fetch_listings(
        self,
        roles: list[str],
        locations: list[str],
        *,
        remote_ok: bool = True,
    ) -> list[dict]:
        """Fetch job listings matching the given criteria.

        Args:
            roles:      Job titles to search for (e.g., ["Software Engineer"]).
            locations:  Preferred locations (e.g., ["Remote", "New York, NY"]).
            remote_ok:  Whether to include fully remote positions.

        Returns:
            List of listing dicts. Each dict must contain at minimum:
                external_id (str)  — board-specific unique identifier
                title       (str)
                company     (str)
                url         (str)  — canonical listing URL
            Optional keys: location, apply_url, salary_min, salary_max,
                            description, raw_json.
        """
        ...

    @abstractmethod
    def get_apply_url(self, listing: dict) -> str:
        """Return the direct application URL for a listing.

        This URL is used by the ATS adapter layer to classify and dispatch
        the application (Greenhouse, Lever, browser automation, etc.).

        Args:
            listing: A listing dict as returned by fetch_listings().

        Returns:
            The application URL string.
        """
        ...
