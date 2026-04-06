"""
RemoteOK discovery adapter.

Fetches all current remote job listings from the public RemoteOK JSON API.
No authentication required. Single HTTP call returns all listings (~300–500).

API: https://remoteok.com/api
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.remoteok")

_API_URL = "https://remoteok.com/api"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = "envoy-job-agent/1.0 (personal job search automation)"


@register
class RemoteOKAdapter(BaseDiscoveryAdapter):
    name = "remoteok"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        logger.debug(
            "RemoteOK fetch starting",
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        raw_data = self._fetch_with_retry()
        if raw_data is None:
            return []

        # First element is a legal notice object — skip it
        job_dicts = [item for item in raw_data if isinstance(item, dict) and "id" in item]

        jobs: list[Job] = []
        seen_ids: set[str] = set()
        for raw in job_dicts:
            job = self._normalise(raw)
            if job is None:
                continue
            if job.external_id in seen_ids:
                continue
            seen_ids.add(job.external_id)
            jobs.append(job)

        logger.info(
            "RemoteOK fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    def _fetch_with_retry(self) -> list | None:
        headers = {"User-Agent": _USER_AGENT}
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(_API_URL, headers=headers, timeout=_TIMEOUT)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "RemoteOK HTTP %d (attempt %d/%d)",
                    exc.response.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except httpx.RequestError as exc:
                logger.warning(
                    "RemoteOK request error: %s (attempt %d/%d)",
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)
        return None

    def _normalise(self, raw: dict) -> Job | None:
        try:
            return Job(
                external_id=f"remoteok_{raw['id']}",
                source="remoteok",
                title=raw["position"],
                company_name=raw.get("company", ""),
                company_domain=None,
                location=raw.get("location") or None,
                remote=True,  # RemoteOK is remote-only
                salary_min=raw.get("salary_min") or None,   # API returns 0 when absent
                salary_max=raw.get("salary_max") or None,   # API returns 0 when absent
                currency="USD" if (raw.get("salary_min") or raw.get("salary_max")) else None,
                description=raw.get("description", ""),
                # RemoteOK API returns its own listing URL in apply_url.
                # Use the /l/{id} redirect URL which is the closest to an
                # actual apply link (resolves via JS click on the listing page).
                apply_url=f"https://remoteok.com/l/{raw['id']}",
                url=raw.get("url", ""),
                tags=list(raw.get("tags") or []),
                posted_at=_parse_date(raw.get("date")),
                raw=raw,
            )
        except Exception:
            logger.warning(
                "Failed to normalise RemoteOK job id=%r",
                raw.get("id"),
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None
