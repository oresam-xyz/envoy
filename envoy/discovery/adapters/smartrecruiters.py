"""
SmartRecruiters discovery adapter — secondary source.

Fetches job listings from the SmartRecruiters public Posting API for each
company whose identifier has been discovered and stored in the DB by a
primary adapter.  No authentication required.

API: GET https://api.smartrecruiters.com/v1/companies/{companyIdentifier}/postings
     Response: { "offset": int, "limit": int, "totalFound": int, "content": [...] }

Board tokens accumulate automatically: when any primary adapter surfaces a job
whose apply_url is on jobs.smartrecruiters.com, the ATS classifier extracts the
company identifier (first path segment) and stores it via update_company_board_token().
On the next discovery cycle this adapter picks it up and fetches the full board.

Enable via config:
    discovery:
      sources:
        smartrecruiters: true

Note: There is no public global cross-company search API.  Discovery is
secondary-only — the SmartRecruiters adapter only runs once at least one
company identifier has been discovered by a primary adapter.
"""

from __future__ import annotations

import logging
import random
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

logger = logging.getLogger("envoy.discovery.adapters.smartrecruiters")

_API_BASE = "https://api.smartrecruiters.com/v1/companies"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_SIZE = 100
_PAGE_DELAY_MIN = 0.2
_PAGE_DELAY_MAX = 0.6
_USER_AGENT = "envoy-job-agent/1.0 (personal job search automation)"


@register
class SmartRecruitersDiscoveryAdapter(BaseDiscoveryAdapter):
    """Secondary discovery adapter for SmartRecruiters job boards.

    Queries the public SmartRecruiters Posting API for each company identifier
    stored in the DB.  Runs after primary adapters so newly discovered company
    identifiers are available.
    """

    name = "smartrecruiters"
    secondary = True

    def __init__(self, config: AppConfig, db: "DatabaseTracker") -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def _get_slugs(self) -> list[dict]:
        """Merge organically-discovered company IDs with user-pinned target companies."""
        organic = self._db.get_companies_with_board_token("smartrecruiters")
        pinned = self._db.get_target_company_tokens("smartrecruiters")
        seen: set[str] = set()
        merged: list[dict] = []
        for entry in organic + pinned:
            token = entry["board_token"]
            if token not in seen:
                seen.add(token)
                merged.append(entry)
        return merged

    def fetch(self) -> list[Job]:
        """Fetch listings from all SmartRecruiters companies stored in the DB and target_companies."""
        tokens = self._get_slugs()
        if not tokens:
            logger.debug(
                "No SmartRecruiters company identifiers in DB — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        jobs: list[Job] = []
        for entry in tokens:
            company_identifier = entry["board_token"]
            company_name = entry.get("name", company_identifier)

            # Pre-check: probe total count before full fetch
            current_count = self._probe_count(company_identifier)
            stored_key = f"discovery.smartrecruiters.{safe_key(company_identifier)}.last_count"
            stored_count = self._db.get_setting(stored_key)
            if current_count is not None and current_count == stored_count:
                logger.info(
                    "SmartRecruiters company=%r count unchanged (%d) — skipping",
                    company_identifier, current_count,
                    extra={"phase": "discovery", "action": "precheck_skip"},
                )
                continue

            company_jobs = self._fetch_company(company_identifier, company_name)
            jobs.extend(company_jobs)
            logger.info(
                "SmartRecruiters company=%r fetched %d jobs (total so far: %d)",
                company_identifier,
                len(company_jobs),
                len(jobs),
                extra={
                    "phase": "discovery",
                    "action": "company_complete",
                    "company": company_identifier,
                },
            )

            # Update stored count after successful fetch
            if current_count is not None:
                self._db.set_setting(stored_key, current_count)

        logger.info(
            "SmartRecruitersDiscoveryAdapter fetched %d jobs across %d companies",
            len(jobs),
            len(tokens),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _probe_count(self, company_identifier: str) -> int | None:
        """Return the total posting count for a company via a minimal API call.

        Returns None on any error so the caller proceeds with the full fetch.
        """
        url = f"{_API_BASE}/{company_identifier}/postings"
        data = self._get_page(url, {"limit": 1, "offset": 0}, company_identifier)
        if data is not None:
            return data.get("totalFound")
        return None

    def _fetch_company(self, company_identifier: str, company_name: str) -> list[Job]:
        """Fetch all active postings for a single company."""
        url = f"{_API_BASE}/{company_identifier}/postings"
        jobs: list[Job] = []
        offset = 0

        while True:
            params = {"limit": _PAGE_SIZE, "offset": offset}
            data = self._get_page(url, params, company_identifier)
            if data is None:
                break

            items = data.get("content") or []
            if not items:
                break

            for raw in items:
                job = self._normalise(raw, company_identifier, company_name)
                if job is not None:
                    jobs.append(job)

            total_found = data.get("totalFound", 0)
            offset += len(items)
            if offset >= total_found:
                break

            time.sleep(random.uniform(_PAGE_DELAY_MIN, _PAGE_DELAY_MAX))

        return jobs

    def _get_page(
        self, url: str, params: dict, company_identifier: str
    ) -> dict | None:
        headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}

        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(url, params=params, headers=headers, timeout=_TIMEOUT)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "SmartRecruiters company=%r HTTP %d (attempt %d/%d)",
                    company_identifier,
                    exc.response.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except httpx.RequestError as exc:
                logger.warning(
                    "SmartRecruiters company=%r request error: %s (attempt %d/%d)",
                    company_identifier,
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        return None

    def _normalise(
        self, raw: dict, company_identifier: str, company_name: str
    ) -> Job | None:
        try:
            posting_id = raw["id"]
            company_obj = raw.get("company") or {}
            # Prefer company name from the posting; fall back to the name from the DB
            resolved_company_name = company_obj.get("name") or company_name
            resolved_company_id = company_obj.get("identifier") or company_identifier
            location_obj = raw.get("location") or {}

            apply_url = raw.get("applyUrl") or (
                f"https://jobs.smartrecruiters.com/{resolved_company_id}/{posting_id}"
            )

            description = (
                (raw.get("jobAd") or {})
                .get("sections", {})
                .get("jobDescription", {})
                .get("text", "")
            )

            return Job(
                external_id=f"smartrecruiters_{posting_id}",
                source="smartrecruiters",
                title=raw["name"],
                company_name=resolved_company_name,
                company_domain=None,
                location=_build_location(location_obj),
                remote=bool(location_obj.get("remote", False)),
                salary_min=None,
                salary_max=None,
                currency=None,
                description=description,
                apply_url=apply_url,
                url=raw.get("postingUrl") or apply_url,
                tags=[],
                posted_at=_parse_date(raw.get("releasedDate")),
                raw=raw,
            )
        except Exception:
            logger.warning(
                "Failed to normalise SmartRecruiters job id=%r",
                raw.get("id"),
                exc_info=True,
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None


# ── Helpers ───────────────────────────────────────────────────────────────────


def _build_location(loc: dict) -> str | None:
    city = loc.get("city") or ""
    country = loc.get("country") or ""
    parts = [p for p in (city, country) if p]
    return ", ".join(parts) if parts else None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None
