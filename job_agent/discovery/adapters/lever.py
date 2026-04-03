"""
Lever job board discovery adapter stub.

TODO Phase 2.3: Implement fetch from the Lever Jobs API
(https://jobs.lever.co/{company}/). Requires a list of known Lever company
slugs, populated dynamically by the discovery pipeline as companies are
identified.
"""

from __future__ import annotations

import logging

from job_agent.config import AppConfig
from job_agent.discovery.base import BaseDiscoveryAdapter, register
from job_agent.discovery.schemas import Job

logger = logging.getLogger("job_agent.discovery.adapters.lever")


@register
class LeverAdapter(BaseDiscoveryAdapter):
    name = "lever"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        # TODO Phase 2.3: Fetch listings from known Lever company slugs.
        # Company slug list is populated dynamically at runtime — no seed data.
        logger.debug(
            "Lever adapter fetch called (stub)",
            extra={"phase": "discovery", "action": "stub_fetch"},
        )
        return []
