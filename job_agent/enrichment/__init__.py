"""
Company enrichment package — Phase 2.2a.

Public surface:
    from job_agent.enrichment import EnrichmentRunner, EnrichmentResult

Individual providers live in job_agent.enrichment.providers.* and are not
re-exported here — import them directly if needed.
"""

from __future__ import annotations

from job_agent.enrichment.base import EnrichmentResult
from job_agent.enrichment.runner import EnrichmentRunner

__all__ = ["EnrichmentRunner", "EnrichmentResult"]
