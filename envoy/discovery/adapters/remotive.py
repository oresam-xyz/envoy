"""
Remotive discovery adapter stub.

TODO Phase 2.3: Implement HTTP fetch from the Remotive public API
(https://remotive.com/api/remote-jobs). Respect config.discovery.remotive_cache_hours
to avoid hammering the API on frequent runs.
"""

from __future__ import annotations

import logging

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.remotive")


@register
class RemotiveAdapter(BaseDiscoveryAdapter):
    name = "remotive"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        # TODO Phase 2.3: Fetch and normalise listings from Remotive API.
        # Respect config.discovery.remotive_cache_hours TTL.
        logger.debug(
            "Remotive adapter fetch called (stub)",
            extra={"phase": "discovery", "action": "stub_fetch"},
        )
        return []
