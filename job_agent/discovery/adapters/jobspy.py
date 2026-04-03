"""
JobSpy discovery adapter stub.

TODO Phase 2.3: Implement using the JobSpy library to aggregate listings
from Indeed, LinkedIn, ZipRecruiter, and Glassdoor. Read search configuration
from config.discovery.jobspy (search_terms, location, results_wanted, hours_old).
"""

from __future__ import annotations

import logging

from job_agent.config import AppConfig
from job_agent.discovery.base import BaseDiscoveryAdapter, register
from job_agent.discovery.schemas import Job

logger = logging.getLogger("job_agent.discovery.adapters.jobspy")


@register
class JobSpyAdapter(BaseDiscoveryAdapter):
    name = "jobspy"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        # TODO Phase 2.3: Use JobSpy to scrape Indeed, LinkedIn, ZipRecruiter, Glassdoor.
        # Read config from self._config.discovery.jobspy.
        logger.debug(
            "JobSpy adapter fetch called (stub)",
            extra={"phase": "discovery", "action": "stub_fetch"},
        )
        return []
