"""
Hacker News "Who is Hiring?" discovery adapter stub.

TODO Phase 2.3: Implement fetch from the HN Algolia API to retrieve the
monthly "Ask HN: Who is Hiring?" thread, parse individual comments into
Job records, and extract tech stack tags via regex/NLP.
"""

from __future__ import annotations

import logging

from job_agent.config import AppConfig
from job_agent.discovery.base import BaseDiscoveryAdapter, register
from job_agent.discovery.schemas import Job

logger = logging.getLogger("job_agent.discovery.adapters.hn_who_is_hiring")


@register
class HNWhoIsHiringAdapter(BaseDiscoveryAdapter):
    name = "hn_who_is_hiring"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        # TODO Phase 2.3: Fetch and parse HN "Who is Hiring?" thread via Algolia API.
        logger.debug(
            "HN Who is Hiring adapter fetch called (stub)",
            extra={"phase": "discovery", "action": "stub_fetch"},
        )
        return []
