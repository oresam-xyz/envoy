"""Working Nomads discovery adapter — public JSON API, no auth required (Level 1).

API: GET https://www.workingnomads.com/api/exposed_jobs/?category=development
Returns a flat JSON array of current active listings (no pagination).
~27 of ~36 results are "Development" category; the rest are filtered client-side.
"""

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger(__name__)

_API_URL = "https://www.workingnomads.com/api/exposed_jobs/?category=development"
_TIMEOUT = 15.0
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_REDIRECT_DELAY = 0.3  # seconds between redirect-follow HEAD calls


@register
class WorkingNomadsAdapter(BaseDiscoveryAdapter):
    name = "working_nomads"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        raw_jobs = self._fetch_jobs()
        dev_jobs = [j for j in raw_jobs if j.get("category_name") == "Development"]
        logger.info(
            "Working Nomads: %d total fetched, %d development",
            len(raw_jobs),
            len(dev_jobs),
            extra={"phase": "discovery", "action": "fetch"},
        )
        results: list[Job] = []
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            for raw in dev_jobs:
                job = self._normalise(raw, client)
                if job is not None:
                    results.append(job)
        return results

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _fetch_jobs(self) -> list[dict[str, Any]]:
        for attempt, backoff in enumerate([0.0] + _RETRY_BACKOFF):
            if backoff:
                time.sleep(backoff)
            try:
                with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as client:
                    resp = client.get(_API_URL)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                logger.warning(
                    "Working Nomads fetch attempt %d failed: %s",
                    attempt + 1,
                    exc,
                    extra={"phase": "discovery", "action": "fetch_error"},
                )
        return []

    def _resolve_apply_url(self, client: httpx.Client, wn_url: str) -> str:
        """Follow the /job/go/{id}/ redirect to get the real employer URL."""
        try:
            resp = client.head(wn_url)
            resolved = str(resp.url)
            if resolved != wn_url:
                return resolved
        except Exception:
            pass
        return wn_url

    def _normalise(self, raw: dict[str, Any], client: httpx.Client) -> Job | None:
        try:
            wn_url: str = raw["url"]
            match = re.search(r"/job/go/(\d+)/", wn_url)
            if not match:
                return None
            job_id = match.group(1)

            # Follow redirect to get the real employer apply URL
            time.sleep(_REDIRECT_DELAY)
            apply_url = self._resolve_apply_url(client, wn_url)

            # Parse tags (comma-separated string)
            tags_raw = raw.get("tags") or ""
            tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

            # Parse pub_date (ISO 8601 with timezone offset)
            pub_date: datetime | None = None
            if raw.get("pub_date"):
                try:
                    pub_date = datetime.fromisoformat(raw["pub_date"]).astimezone(timezone.utc)
                except ValueError:
                    pass

            location_str = (raw.get("location") or "").strip()
            remote = bool(
                location_str
                and any(kw in location_str.lower() for kw in ("anywhere", "worldwide", "remote"))
            )

            return Job(
                external_id=f"workingnomads_{job_id}",
                source="working_nomads",
                title=(raw.get("title") or "").strip(),
                company_name=(raw.get("company_name") or "").strip(),
                description=(raw.get("description") or "").strip(),
                url=wn_url,
                apply_url=apply_url,
                location=location_str or None,
                remote=remote,
                tags=tags,
                posted_at=pub_date,
                raw=raw,
            )
        except Exception as exc:
            logger.debug(
                "Working Nomads normalise failed: %s | raw=%s",
                exc,
                raw,
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None
