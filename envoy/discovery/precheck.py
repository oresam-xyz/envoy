"""
Pre-check utilities for discovery adapters.

Provides safe_key() for normalising search terms / slugs / IDs into
settings-table key segments. All adapters store change-detection state
under keys of the form:

    discovery.{adapter_name}.{safe_key(term)}.last_count
    discovery.{adapter_name}.{safe_key(term)}.last_first_id
    discovery.{adapter_name}.last_run_at          # timestamp variant

Using safe_key() ensures that "Software Engineer" and "software engineer"
resolve to the same key across runs, and that slashes or other characters
that could confuse key parsing are normalised away.
"""

from __future__ import annotations


def safe_key(s: str) -> str:
    """Sanitize a term, slug, or ID for use as a settings key segment.

    Examples:
        "Software Engineer"  -> "software_engineer"
        "c#/.net"            -> "c#_.net"
        "  Python  "         -> "python"
    """
    return s.strip().lower().replace(" ", "_").replace("/", "_")
