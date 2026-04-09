"""Jobicy discovery adapter — remote job board with public JSON API.

API: GET https://jobicy.com/api/v2/remote-jobs
- No auth required (Level 1)
- Up to 100 listings per call
- Industry filter: ?industry=<slug> (dev, engineering, data-science)
- Rate limit: a few calls per day; 6-hour publication delay after site posting
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.jobicy")

_API_URL = "https://jobicy.com/api/v2/remote-jobs"
_TIMEOUT = 15.0
_RETRY_BACKOFF = [1.0, 2.0, 4.0]

# Tech-relevant industry slugs (verified against live API — dev, engineering, data-science)
_INDUSTRIES = ["dev", "engineering", "data-science"]

_PERIOD_MAP = {
    "yearly": "annual",
    "hourly": "hourly",
    "daily": "daily",
    "monthly": "monthly",
    "weekly": "weekly",
}


@register
class JobicyAdapter(BaseDiscoveryAdapter):
    name = "jobicy"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        seen: set[str] = set()
        jobs: list[Job] = []
        for industry in _INDUSTRIES:
            raw_jobs = self._fetch_industry(industry)
            for raw in raw_jobs:
                ext_id = f"jobicy_{raw['id']}"
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                job = self._normalise(raw)
                if job:
                    jobs.append(job)
        logger.info(
            "Jobicy: fetched %d jobs total",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return jobs

    def _fetch_industry(self, industry: str) -> list[dict]:
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.get(
                    _API_URL,
                    params={"count": 100, "industry": industry},
                    timeout=_TIMEOUT,
                    headers={"Accept": "application/json"},
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if not data.get("success"):
                        logger.warning(
                            "Jobicy: API error for industry=%s: %s",
                            industry, data.get("error"),
                        )
                        return []
                    raw_jobs = data.get("jobs", [])
                    logger.info(
                        "Jobicy: industry=%s → %d jobs",
                        industry, len(raw_jobs),
                        extra={"phase": "discovery", "action": "api_fetch"},
                    )
                    return raw_jobs
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "Jobicy: HTTP %d for industry=%s — not retrying",
                        resp.status_code, industry,
                    )
                    return []
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "Jobicy: request error attempt %d industry=%s: %s",
                    attempt, industry, exc,
                )
            if attempt < len(_RETRY_BACKOFF):
                time.sleep(backoff)
        logger.warning("Jobicy: all retries exhausted for industry=%s", industry)
        return []

    def _normalise(self, raw: dict) -> Job | None:
        try:
            salary_period = _PERIOD_MAP.get((raw.get("salaryPeriod") or "").lower())
            return Job(
                external_id=f"jobicy_{raw['id']}",
                source="jobicy",
                title=(raw.get("jobTitle") or "").strip(),
                company_name=(raw.get("companyName") or "").strip(),
                company_domain=None,
                location=raw.get("jobGeo") or None,
                remote=True,  # Jobicy is a remote-only board
                description=raw.get("jobDescription") or raw.get("jobExcerpt") or "",
                apply_url=raw.get("url") or "",
                url=raw.get("url") or "",
                tags=[],
                salary_min=raw.get("salaryMin"),
                salary_max=raw.get("salaryMax"),
                currency=raw.get("salaryCurrency"),
                salary_period=salary_period,
                posted_at=self._parse_date(raw.get("pubDate")),
                raw=raw,
            )
        except Exception as exc:
            logger.debug("Jobicy: failed to normalise job id=%s: %s", raw.get("id"), exc)
            return None

    @staticmethod
    def _parse_date(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
