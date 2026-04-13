"""
Greenhouse job board discovery adapter — secondary source.

Fetches job listings from the public Greenhouse Board API for each company whose
board token has been discovered and stored in the DB by a primary adapter. No
authentication required.

API: https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true

Board tokens accumulate automatically: when any primary adapter (remoteok,
remotive, etc.) surfaces a job whose apply_url is on boards.greenhouse.io, the
discovery handler calls update_company_board_token() to store the slug. On the
next discovery cycle, this adapter picks it up and fetches the full board.

Enable via config:
    discovery:
      sources:
        greenhouse: true
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.discovery.adapters.greenhouse")

_BASE_URL = "https://boards-api.greenhouse.io/v1/boards"
_TIMEOUT = 15.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]

# Generic Greenhouse URL path segments that get misidentified as board slugs.
# boards.greenhouse.io/job-boards/jobs/<id> — "job-boards" is a path prefix used
# by some companies, not a public API-accessible board slug.
_INVALID_SLUGS: frozenset[str] = frozenset({"job-boards", "job-boards.eu"})


@register
class GreenhouseAdapter(BaseDiscoveryAdapter):
    """Secondary discovery adapter for Greenhouse job boards.

    Queries the public Greenhouse Board API for each company slug stored in the
    DB. Runs after primary adapters so newly discovered board tokens are available.
    """

    name = "greenhouse"
    secondary = True

    def __init__(self, config: AppConfig, db: "DatabaseTracker") -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def _get_slugs(self) -> list[dict]:
        """Merge organically-discovered board tokens with user-pinned target companies."""
        organic = self._db.get_companies_with_board_token("greenhouse")
        pinned = self._db.get_target_company_tokens("greenhouse")
        seen: set[str] = set()
        merged: list[dict] = []
        for entry in organic + pinned:
            token = entry["board_token"]
            if token not in seen:
                seen.add(token)
                merged.append(entry)
        return merged

    def fetch(self) -> list[Job]:
        """Fetch listings from all Greenhouse boards stored in the DB and target_companies."""
        tokens = self._get_slugs()
        if not tokens:
            logger.debug(
                "No Greenhouse board tokens in DB — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        jobs: list[Job] = []
        for entry in tokens:
            if entry["board_token"] in _INVALID_SLUGS:
                logger.debug(
                    "Greenhouse slug=%r skipped (known-invalid slug)",
                    entry["board_token"],
                    extra={"phase": "discovery", "action": "slug_skip"},
                )
                continue
            slug_jobs = self._fetch_slug(entry["board_token"], entry["name"])
            jobs.extend(slug_jobs)
            logger.info(
                "Greenhouse slug=%r (%s) fetched %d jobs (total so far: %d)",
                entry["board_token"],
                entry["name"],
                len(slug_jobs),
                len(jobs),
                extra={"phase": "discovery", "action": "slug_complete", "slug": entry["board_token"]},
            )

        logger.info(
            "GreenhouseAdapter fetched %d jobs across %d boards",
            len(jobs),
            len(tokens),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _fetch_slug(self, slug: str, company_name: str) -> list[Job]:
        """Fetch all jobs for a single Greenhouse board slug."""
        url = f"{_BASE_URL}/{slug}/jobs?content=true"
        response = None

        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(url, timeout=_TIMEOUT)
                response.raise_for_status()
                break
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "Greenhouse slug=%r HTTP %d (attempt %d/%d)",
                    slug,
                    exc.response.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error", "slug": slug},
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(backoff)
                else:
                    return []
            except httpx.RequestError as exc:
                logger.warning(
                    "Greenhouse slug=%r request error: %s (attempt %d/%d)",
                    slug,
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error", "slug": slug},
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(backoff)
                else:
                    return []

        if response is None:
            return []

        raw_jobs: list[dict] = response.json().get("jobs", [])

        # Post-fetch fingerprint check: skip processing if count + first ID are unchanged
        new_count = len(raw_jobs)
        new_first_id = str(raw_jobs[0]["id"]) if raw_jobs else None
        count_key = f"discovery.greenhouse.{safe_key(slug)}.last_count"
        first_key = f"discovery.greenhouse.{safe_key(slug)}.last_first_id"
        stored_count = self._db.get_setting(count_key)
        stored_first = self._db.get_setting(first_key)
        if new_count == stored_count and new_first_id is not None and new_first_id == stored_first:
            logger.info(
                "Greenhouse slug=%r unchanged (count=%d, first_id=%s) — skipping",
                slug, new_count, new_first_id,
                extra={"phase": "discovery", "action": "precheck_skip", "slug": slug},
            )
            return []

        jobs: list[Job] = []
        for raw in raw_jobs:
            job = self._normalise(raw, slug, company_name)
            if job is not None:
                jobs.append(job)

        # Update fingerprint after successful processing
        self._db.set_setting(count_key, new_count)
        if new_first_id is not None:
            self._db.set_setting(first_key, new_first_id)

        return jobs

    def _normalise(self, raw: dict, slug: str, company_name: str) -> Job | None:
        """Map a Greenhouse API job dict to the Job schema."""
        try:
            job_id = raw["id"]
            location_name = raw.get("location", {}).get("name")
            return Job(
                external_id=f"greenhouse_{slug}_{job_id}",
                source="greenhouse",
                title=raw["title"],
                company_name=company_name,
                company_domain=None,
                location=location_name,
                remote=_detect_remote(raw, location_name),
                salary_min=None,
                salary_max=None,
                currency=None,
                description=raw.get("content", ""),
                apply_url=f"https://boards.greenhouse.io/{slug}/jobs/{job_id}",
                url=raw.get("absolute_url"),
                posted_at=_parse_datetime(raw.get("updated_at")),
                raw=raw,
            )
        except Exception:
            logger.exception(
                "Failed to normalise Greenhouse job: slug=%r id=%r",
                slug,
                raw.get("id"),
                extra={"phase": "discovery", "action": "normalise_error", "slug": slug},
            )
            return None


def _detect_remote(raw: dict, location_name: str | None) -> bool:
    """Return True if the listing signals a remote-friendly role."""
    if location_name and "remote" in location_name.lower():
        return True
    for dept in raw.get("departments", []):
        if "remote" in dept.get("name", "").lower():
            return True
    return False


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None
