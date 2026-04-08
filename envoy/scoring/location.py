"""LLM-backed location compatibility resolution with SQLite caching."""

from __future__ import annotations

import hashlib
import json
import logging

logger = logging.getLogger("envoy.scoring.location")


def candidate_locations_hash(locations: list[str]) -> str:
    """Short stable hash of the candidate's locations list — used as cache key."""
    key = "|".join(sorted(loc.lower() for loc in locations))
    return hashlib.sha256(key.encode()).hexdigest()[:16]


# Non-geographic terms that should not be sent to the LLM as candidate locations.
# Includes non-English synonyms for "remote" that appear in job location fields.
_NON_GEOGRAPHIC = {
    "remote", "remote-only", "anywhere", "worldwide", "global",
    "remoto",       # Portuguese / Spanish
    "à distance",   # French
    "hybrid",       # not a specific city
}


def resolve_location_compat(
    job_locations: list[str],
    candidate_locations: list[str],
    llm,  # LLMClient — not typed to avoid import cycle
) -> dict[str, bool]:
    """Ask the LLM which job_locations are within commuting distance of any candidate location.

    Returns ``{job_location: compatible}`` for every entry in ``job_locations``.

    On any LLM error, all locations are returned as compatible=True (permissive
    fallback — the existing substring check was already too aggressive, so we
    should not add new disqualifications when the oracle is unavailable).
    """
    if not job_locations:
        return {}

    # Strip non-geographic terms (e.g. "Remote") before sending to LLM —
    # they confuse the model and are already handled by the scorer's remote flag.
    geo_locs = [
        loc for loc in candidate_locations
        if loc.lower().strip() not in _NON_GEOGRAPHIC
    ]
    if not geo_locs:
        # No actual geographic candidate locations — nothing to compare against.
        return {loc: False for loc in job_locations}

    try:
        result = llm.complete_structured(
            prompt=(
                f"The candidate is based in: {json.dumps(geo_locs)}\n\n"
                f"These are locations listed on job postings: {json.dumps(job_locations)}\n\n"
                "For each job location, determine if the candidate could reasonably work there. "
                "A job location is compatible if it is: "
                "(a) the same city or a nearby suburb/area within commuting distance, "
                "(b) a region, province, or country that CONTAINS the candidate's city "
                "(e.g., 'South Africa' contains 'Cape Town', 'Western Cape' contains 'Cape Town'), or "
                "(c) a suburb or district within the candidate's city. "
                "Use your geographic knowledge. Return ONLY the compatible items from the job posting list."
            ),
            schema={
                "type": "object",
                "properties": {
                    "compatible": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Items from the job posting locations list that are commutable from a candidate location",
                    }
                },
                "required": ["compatible"],
            },
        )
        compatible_set = set(result.get("compatible", []))
        return {loc: loc in compatible_set for loc in job_locations}
    except Exception as exc:
        logger.warning(
            "Location LLM check failed (%s) — treating all %d location(s) as compatible",
            exc,
            len(job_locations),
        )
        return {loc: True for loc in job_locations}
