"""
Anthropic Careers discovery adapter.

Fetches all open positions at Anthropic via the Greenhouse Boards public API
(the same backend that powers job-boards.greenhouse.io/anthropic).
No credentials or browser required — Level 1 httpx.

API endpoint:
    GET https://boards-api.greenhouse.io/v1/boards/anthropic/jobs?content=true
    Returns: JSON { "jobs": [...], "meta": {"total": N} }

Key fields per job:
    id              → Greenhouse job ID (used for external_id + apply URL)
    title           → job title
    location.name   → location string (e.g. "San Francisco, CA", "Remote-Friendly US")
    content         → HTML-entity-encoded job description (present with ?content=true)
    absolute_url    → apply URL (job-boards.greenhouse.io/anthropic/jobs/{id})
    updated_at      → ISO 8601 timestamp
    departments[]   → list of { name } — first entry used as tag

Anthropic typically has 350–450 open roles at any given time across all departments;
all fit in a single API response (no pagination required).

Enable via config:
    discovery:
      sources:
        anthropic_jobs: true
"""

from __future__ import annotations

import html
import logging
import re
import time
from datetime import datetime, timezone

import httpx

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.anthropic_jobs")

_API_URL = "https://boards-api.greenhouse.io/v1/boards/anthropic/jobs"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


@register
class AnthropicJobsAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for Anthropic Careers.

    Fetches all open positions from the Greenhouse Boards API for the
    ``anthropic`` board.  Apply URLs point directly to Greenhouse job pages so
    the existing Greenhouse ATS adapter handles form fetching and submission.
    """

    name = "anthropic_jobs"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        data = self._fetch_all()
        if data is None:
            return []

        raw_jobs = data.get("jobs", [])
        jobs: list[Job] = []
        for item in raw_jobs:
            job = self._normalise(item)
            if job is not None:
                jobs.append(job)

        logger.info(
            "Anthropic fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _fetch_all(self) -> dict | None:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        }
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.get(
                    _API_URL,
                    params={"content": "true"},
                    headers=headers,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    return resp.json()
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "Anthropic: HTTP %d — not retrying",
                        resp.status_code,
                        extra={"phase": "discovery", "action": "http_error_4xx"},
                    )
                    return None
                logger.warning(
                    "Anthropic: HTTP %d (attempt %d/%d)",
                    resp.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "Anthropic: request error attempt %d: %s",
                    attempt,
                    exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "Anthropic: all retries exhausted",
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None

    def _normalise(self, item: dict) -> Job | None:
        try:
            job_id = item.get("id")
            title = (item.get("title") or "").strip()
            if not title or not job_id:
                return None

            location_str = (item.get("location") or {}).get("name") or ""
            remote = _is_remote(location_str)

            # Greenhouse encodes content as HTML entities — unescape first, then strip tags.
            raw_content = item.get("content") or ""
            description = _strip_html(raw_content)

            # Apply URL is the direct Greenhouse job-boards link.
            apply_url = (item.get("absolute_url") or "").strip()
            if not apply_url:
                apply_url = f"https://job-boards.greenhouse.io/anthropic/jobs/{job_id}"

            # Department → tags (e.g. "Engineering & Design - Product", "Sales")
            departments = item.get("departments") or []
            tags = [d["name"] for d in departments if d.get("name")]

            posted_at = _parse_iso(item.get("first_published") or item.get("updated_at"))

            return Job(
                external_id=f"anthropic_{job_id}",
                source="anthropic_jobs",
                title=title,
                company_name="Anthropic",
                company_domain="anthropic.com",
                location=location_str or None,
                remote=remote,
                salary_min=None,
                salary_max=None,
                currency=None,
                salary_period=None,
                description=description,
                apply_url=apply_url,
                url=apply_url,
                tags=tags,
                posted_at=posted_at,
                raw=item,
            )
        except Exception:
            logger.debug(
                "Anthropic: failed to normalise item id=%s",
                item.get("id"),
                exc_info=True,
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None


# ── Helpers ───────────────────────────────────────────────────────────────────


def _strip_html(text: str) -> str:
    # Greenhouse encodes content as HTML entities — unescape first, then strip tags.
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _is_remote(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in ("remote", "anywhere", "worldwide", "work from home"))


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None
