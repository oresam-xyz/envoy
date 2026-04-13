"""
Lever job board discovery adapter — secondary source.

Fetches job listings from the public Lever Posting API for each company whose
board token has been discovered and stored in the DB by a primary adapter. No
authentication required.

API: https://api.lever.co/v0/postings/{slug}?mode=json

The ``?mode=json`` query parameter is mandatory — without it the API returns
HTML. The EU variant (api.eu.lever.co) is tried as a fallback when the global
endpoint fails with a non-404 error.

Board tokens accumulate automatically: when any primary adapter surfaces a job
whose apply_url is on jobs.lever.co, the discovery handler stores the slug.
On the next discovery cycle, this adapter fetches the full board for that company.

Enable via config:
    discovery:
      sources:
        lever: true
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

logger = logging.getLogger("envoy.discovery.adapters.lever")

_BASE_URL_GLOBAL = "https://api.lever.co/v0/postings"
_BASE_URL_EU = "https://api.eu.lever.co/v0/postings"
_TIMEOUT = 15.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_RATE_LIMIT_DELAY = 0.6  # conservative: 2 req/sec → 600 ms between slugs


@register
class LeverAdapter(BaseDiscoveryAdapter):
    """Secondary discovery adapter for Lever job boards.

    Queries the public Lever Posting API for each company slug stored in the DB.
    Runs after primary adapters so newly discovered board tokens are available.
    No credentials required. One HTTP request per slug (plus EU fallback if needed).
    """

    name = "lever"
    secondary = True

    def __init__(self, config: AppConfig, db: "DatabaseTracker") -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def _get_slugs(self) -> list[dict]:
        """Merge organically-discovered board tokens with user-pinned target companies."""
        organic = self._db.get_companies_with_board_token("lever")
        pinned = self._db.get_target_company_tokens("lever")
        seen: set[str] = set()
        merged: list[dict] = []
        for entry in organic + pinned:
            token = entry["board_token"]
            if token not in seen:
                seen.add(token)
                merged.append(entry)
        return merged

    def fetch(self) -> list[Job]:
        """Fetch listings from all Lever boards stored in the DB and target_companies."""
        tokens = self._get_slugs()
        if not tokens:
            logger.debug(
                "No Lever board tokens in DB — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        jobs: list[Job] = []
        for i, entry in enumerate(tokens):
            if i > 0:
                time.sleep(_RATE_LIMIT_DELAY)
            slug = entry["board_token"]
            company_name = entry["name"]
            slug_jobs = self._fetch_slug(slug, company_name)
            jobs.extend(slug_jobs)
            logger.info(
                "Lever slug=%r (%s) fetched %d jobs (total so far: %d)",
                slug,
                company_name,
                len(slug_jobs),
                len(jobs),
                extra={"phase": "discovery", "action": "slug_complete", "slug": slug},
            )

        logger.info(
            "LeverAdapter fetched %d jobs across %d boards",
            len(jobs),
            len(tokens),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _fetch_slug(self, slug: str, company_name: str) -> list[Job]:
        """Fetch all jobs for a single Lever board slug.

        Tries the global API first. Falls back to the EU variant if the global
        endpoint returns a non-404 error after all retries are exhausted.
        """
        urls_to_try = [
            f"{_BASE_URL_GLOBAL}/{slug}?mode=json",
            f"{_BASE_URL_EU}/{slug}?mode=json",
        ]

        for url in urls_to_try:
            result = self._fetch_url(slug, company_name, url)
            if result is not None:
                return result

        logger.error(
            "Lever slug=%r: all endpoints failed — skipping",
            slug,
            extra={"phase": "discovery", "action": "slug_failed", "slug": slug},
        )
        return []

    def _fetch_url(self, slug: str, company_name: str, url: str) -> list[Job] | None:
        """Attempt to fetch listings from a single URL with retry logic.

        Returns:
            list[Job] on success, None on exhausted retries (caller tries next URL).
        """
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(url, timeout=_TIMEOUT)
                response.raise_for_status()
                raw_jobs: list[dict] = response.json()

                # Post-fetch fingerprint check: skip processing if count + first ID unchanged
                new_count = len(raw_jobs)
                new_first_id = str(raw_jobs[0]["id"]) if raw_jobs else None
                count_key = f"discovery.lever.{safe_key(slug)}.last_count"
                first_key = f"discovery.lever.{safe_key(slug)}.last_first_id"
                stored_count = self._db.get_setting(count_key)
                stored_first = self._db.get_setting(first_key)
                if (
                    new_count == stored_count
                    and new_first_id is not None
                    and new_first_id == stored_first
                ):
                    logger.info(
                        "Lever slug=%r unchanged (count=%d, first_id=%s) — skipping",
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

            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 404:
                    logger.warning(
                        "Lever slug=%r not found at %r (404) — skipping",
                        slug,
                        url,
                        extra={"phase": "discovery", "action": "http_404", "slug": slug},
                    )
                    return []  # slug doesn't exist — no point trying EU variant
                logger.warning(
                    "Lever slug=%r HTTP %d at %r (attempt %d/%d)",
                    slug,
                    status,
                    url,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error", "slug": slug},
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(backoff)
                else:
                    return None  # signal caller to try next URL

            except httpx.RequestError as exc:
                logger.warning(
                    "Lever slug=%r request error at %r: %s (attempt %d/%d)",
                    slug,
                    url,
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error", "slug": slug},
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(backoff)
                else:
                    return None  # signal caller to try next URL

        return None

    def _normalise(self, raw: dict, slug: str, company_name: str) -> Job | None:
        """Map a Lever API posting dict to the Job schema."""
        try:
            posting_id = raw["id"]
            categories = raw.get("categories") or {}
            location_name = categories.get("location")

            tags: list[str] = []
            if team := categories.get("team"):
                tags.append(team)
            if commitment := categories.get("commitment"):
                tags.append(commitment)

            hosted_url = raw.get("hostedUrl", "")

            return Job(
                external_id=f"lever_{slug}_{posting_id}",
                source="lever",
                title=raw["text"],
                company_name=company_name,
                company_domain=None,
                location=location_name,
                remote=_detect_remote(location_name, categories),
                salary_min=None,
                salary_max=None,
                currency=None,
                description=raw.get("descriptionPlain", ""),
                apply_url=hosted_url,
                url=hosted_url,
                tags=tags,
                posted_at=_parse_ms_epoch(raw.get("createdAt")),
                raw=raw,
            )
        except Exception:
            logger.exception(
                "Failed to normalise Lever posting: slug=%r id=%r",
                slug,
                raw.get("id"),
                extra={"phase": "discovery", "action": "normalise_error", "slug": slug},
            )
            return None


def _detect_remote(location_name: str | None, categories: dict) -> bool:
    """Return True if the listing signals a remote-friendly role."""
    if location_name and "remote" in location_name.lower():
        return True
    if commitment := categories.get("commitment"):
        if "remote" in commitment.lower():
            return True
    return False


def _parse_ms_epoch(value: int | None) -> datetime | None:
    """Convert a Lever millisecond epoch timestamp to a UTC datetime."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None
