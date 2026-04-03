"""
RemoteOK discovery adapter stub.

TODO Phase 2.3: Implement HTTP fetch from the RemoteOK public JSON API
(https://remoteok.com/api). Normalise each listing to the Job schema and
populate tags from the listing's tags array.
"""

from __future__ import annotations

import logging

from job_agent.config import AppConfig
from job_agent.discovery.base import BaseDiscoveryAdapter, register
from job_agent.discovery.schemas import Job

logger = logging.getLogger("job_agent.discovery.adapters.remoteok")


@register
class RemoteOKAdapter(BaseDiscoveryAdapter):
    name = "remoteok"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        # TODO Phase 2.3: Fetch and normalise listings from RemoteOK public API.
        logger.debug(
            "RemoteOK adapter fetch called (stub)",
            extra={"phase": "discovery", "action": "stub_fetch"},
        )
        return []
