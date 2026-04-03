"""
Enrichment provider base classes.

All enrichment providers inherit from BaseEnrichmentProvider and return an
EnrichmentResult. EnrichmentResult is a Pydantic model for consistency with
the rest of the codebase (Company, Job, configs).

Design notes:
- Providers mutate the Company object in place (same convention as Phase 2.1 stubs).
- Providers NEVER raise — all exceptions are caught and returned as
  EnrichmentResult(success=False, error=...).
- is_available() is checked by the runner before calling enrich(); providers that
  require credentials return False when those credentials are absent.
- name must be a snake_case identifier matching the config key in
  EnrichmentProvidersConfig.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from job_agent.discovery.schemas import Company

logger = logging.getLogger("job_agent.enrichment.base")


class EnrichmentResult(BaseModel):
    """
    Structured result from a single provider run against a single company.

    ``fields_updated`` lists the Company attribute names that were modified.
    ``raw`` holds provider-specific diagnostic data (HTML snippets, API response
    excerpts, URLs attempted) — never store PII or full page content here, but
    include enough to diagnose breakage without re-running.
    ``duration_ms`` enables per-provider latency tracking in structured logs.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str
    company_id: int | None = None
    success: bool
    fields_updated: list[str] = Field(default_factory=list)
    error: str | None = None
    duration_ms: int = 0
    raw: dict = Field(default_factory=dict)


class BaseEnrichmentProvider(ABC):
    """
    Contract all enrichment providers must implement.

    Subclasses must set:
        name  — snake_case string, matches EnrichmentProvidersConfig field name
        fields — list of Company attribute names this provider populates

    ``enrich()`` is the only method the runner calls directly. It must:
    - Mutate the Company object in place
    - Return an EnrichmentResult documenting success, timing, and diagnostics
    - NEVER raise — catch all exceptions and return EnrichmentResult(success=False)

    ``is_available()`` is checked by the runner before calling ``enrich()``.
    Providers requiring credentials return False when those credentials are absent.
    """

    name: str = ""
    fields: list[str] = []

    @abstractmethod
    def requires_credentials(self) -> bool:
        """Return True if this provider needs credentials to operate."""
        ...

    @abstractmethod
    def enrich(self, company: "Company") -> EnrichmentResult:
        """Run enrichment against company, mutating it in place. Never raises."""
        ...

    def is_available(self) -> bool:
        """Return True if this provider can run right now."""
        if not self.requires_credentials():
            return True
        return self._check_credentials()

    def _check_credentials(self) -> bool:
        """Override in subclasses that need credentials. Default: False."""
        return False
