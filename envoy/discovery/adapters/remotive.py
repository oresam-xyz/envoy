"""
Remotive discovery adapter.

Fetches remote job listings from the Remotive public API
(https://remotive.com/api/remote-jobs). No authentication required.

Rate limit: 4 requests/day. Responses are cached locally at
~/.envoy/remotive_cache.json for config.discovery.remotive_cache_hours (default 6).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.remotive")

_API_URL = "https://remotive.com/api/remote-jobs"
_CACHE_PATH = Path.home() / ".envoy" / "remotive_cache.json"
_RETRY_DELAYS = (1.0, 2.0, 4.0)  # seconds between retries
_CACHE_LOCK = threading.Lock()    # guards concurrent writes to _CACHE_PATH


@register
class RemotiveAdapter(BaseDiscoveryAdapter):
    name = "remotive"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        cache_hours = getattr(self._config.discovery, "remotive_cache_hours", 6)
        raw_jobs = self._load_cache(cache_hours)
        if raw_jobs is None:
            raw_jobs = self._call_api()
            if raw_jobs:
                self._save_cache(raw_jobs)
        return [j for j in (self._normalise(r) for r in raw_jobs) if j is not None]

    # ------------------------------------------------------------------
    # Cache helpers
    # ------------------------------------------------------------------

    def _load_cache(self, cache_hours: int) -> list[dict] | None:
        """Return cached jobs if the cache is still fresh, else None."""
        if cache_hours <= 0 or not _CACHE_PATH.exists():
            return None
        try:
            data = json.loads(_CACHE_PATH.read_text())
            fetched_at = datetime.fromisoformat(data["fetched_at"])
            age_hours = (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600
            if age_hours < cache_hours:
                logger.info(
                    "Remotive: using cached response (%.1fh old, TTL %dh)",
                    age_hours,
                    cache_hours,
                    extra={"phase": "discovery", "action": "cache_hit"},
                )
                return data["jobs"]
        except Exception as exc:
            logger.debug("Remotive: cache unreadable, will re-fetch: %s", exc)
        return None

    def _save_cache(self, jobs: list[dict]) -> None:
        with _CACHE_LOCK:
            try:
                _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                _CACHE_PATH.write_text(
                    json.dumps(
                        {"fetched_at": datetime.now(timezone.utc).isoformat(), "jobs": jobs},
                        default=str,
                    )
                )
            except Exception as exc:
                logger.warning("Remotive: failed to write cache: %s", exc)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _call_api(self) -> list[dict]:
        """Fetch jobs from the Remotive API with up to 3 retries."""
        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), start=1):
            try:
                resp = httpx.get(
                    _API_URL,
                    timeout=15.0,
                    headers={"Accept": "application/json"},
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    jobs = data.get("jobs", [])
                    logger.info(
                        "Remotive: fetched %d jobs from API",
                        len(jobs),
                        extra={"phase": "discovery", "action": "api_fetch"},
                    )
                    return jobs
                # 4xx — don't retry
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "Remotive: API returned %d, not retrying", resp.status_code
                    )
                    return []
                # 5xx — fall through to retry
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                last_exc = exc

            if delay is not None:
                logger.debug("Remotive: attempt %d failed, retrying in %.0fs", attempt, delay)
                time.sleep(delay)

        logger.warning(
            "Remotive: all retries exhausted: %s",
            last_exc,
            extra={"phase": "discovery", "action": "api_error"},
        )
        return []

    # ------------------------------------------------------------------
    # Normalisation
    # ------------------------------------------------------------------

    def _normalise(self, raw: dict[str, Any]) -> Job | None:
        try:
            return Job(
                external_id=f"remotive_{raw['id']}",
                source="remotive",
                title=raw.get("title", "").strip(),
                company_name=raw.get("company_name", "").strip(),
                description=_strip_html(raw.get("description", "")),
                url=raw["url"],
                apply_url=raw["url"],
                location=raw.get("candidate_required_location") or None,
                remote=True,
                posted_at=_parse_date(raw.get("publication_date")),
                salary_min=_parse_salary(raw.get("salary", ""), index=0),
                salary_max=_parse_salary(raw.get("salary", ""), index=1),
                tags=_build_tags(raw.get("category"), raw.get("tags")),
                raw=raw,
            )
        except Exception as exc:
            logger.debug(
                "Remotive: failed to normalise job id=%s: %s",
                raw.get("id"),
                exc,
            )
            return None


# ------------------------------------------------------------------
# Pure helpers
# ------------------------------------------------------------------

def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _parse_salary(text: str, index: int) -> int | None:
    """Extract the index-th integer (0=min, 1=max) from a salary string.

    Handles 'k' suffix (e.g. '80k' → 80000). Returns None if not found.
    """
    if not text:
        return None
    try:
        # Normalise 'k' suffix before extracting digits
        normalised = re.sub(r"(\d+)\s*k", lambda m: str(int(m.group(1)) * 1000), text, flags=re.IGNORECASE)
        numbers = [int(n.replace(",", "")) for n in re.findall(r"[\d,]+", normalised)]
        if not numbers:
            return None
        if len(numbers) == 1:
            return numbers[0]
        return numbers[min(index, len(numbers) - 1)]
    except (ValueError, OverflowError):
        return None


def _build_tags(category: str | None, tags: list | None) -> list[str]:
    result: list[str] = []
    if category:
        result.append(category)
    if tags:
        result.extend(str(t) for t in tags if t)
    return result
