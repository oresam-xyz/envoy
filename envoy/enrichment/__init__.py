"""
Company enrichment package — Phase 2.2a.

Public surface:
    from envoy.enrichment import EnrichmentRunner, EnrichmentResult

Individual providers live in envoy.enrichment.providers.* and are not
re-exported here — import them directly if needed.
"""

from __future__ import annotations

from envoy.enrichment.base import EnrichmentResult
from envoy.enrichment.runner import EnrichmentRunner

__all__ = ["EnrichmentRunner", "EnrichmentResult"]
