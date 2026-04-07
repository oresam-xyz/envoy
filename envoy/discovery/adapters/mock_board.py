"""
Mock board discovery adapter — safe local testing.

Queries http://localhost:8889/v1/boards/mock/jobs and normalises results to
list[Job]. Disabled by default — enable with discovery.sources.mock_board: true.

Config: discovery.mock_board.base_url, discovery.mock_board.board_token

Run the mock server before using this adapter:
    uvicorn tools.mock_board.main:app --port 8889 --reload
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.mock_board")


@register
class MockBoardAdapter(BaseDiscoveryAdapter):
    """
    Discovery adapter for the local mock job board (tools/mock_board/).

    On connection error (server not running): logs a clear message and returns [].
    No retries — if the local server is down, it's down.
    """

    name = "mock_board"
    skip_enrichment = True  # fake companies — enrichment calls would always timeout

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        """GET {base_url}/v1/boards/{board_token}/jobs and return list[Job]."""
        cfg = self._config.discovery.mock_board
        url = f"{cfg.base_url}/v1/boards/{cfg.board_token}/jobs"

        logger.debug(
            "MockBoardAdapter fetching: url=%r",
            url,
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        try:
            response = httpx.get(url, timeout=10.0)
            response.raise_for_status()
        except httpx.ConnectError:
            logger.error(
                "Mock board server is not running — start with: "
                "uvicorn tools.mock_board.main:app --port 8889",
                extra={"phase": "discovery", "action": "connect_error"},
            )
            return []
        except httpx.HTTPStatusError as exc:
            logger.error(
                "Mock board returned HTTP %d: %s",
                exc.response.status_code,
                exc.response.text[:200],
                extra={"phase": "discovery", "action": "http_error"},
            )
            return []
        except httpx.RequestError as exc:
            logger.error(
                "Mock board request failed: %s",
                exc,
                extra={"phase": "discovery", "action": "request_error"},
            )
            return []

        data = response.json()
        raw_jobs: list[dict] = data.get("jobs", [])

        jobs: list[Job] = []
        for raw in raw_jobs:
            job = self._normalise(raw, cfg.base_url, cfg.board_token)
            if job is not None:
                jobs.append(job)

        logger.info(
            "MockBoardAdapter fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _normalise(self, raw: dict, base_url: str, board_token: str) -> Job | None:
        """Map a Greenhouse-format job dict to the Job schema."""
        try:
            job_id = raw["id"]
            return Job(
                external_id=f"mock_{job_id}",
                source="mock_board",
                title=raw["title"],
                company_name=raw.get("company", "Unknown"),
                company_domain=None,  # enrichment runner will resolve
                location=raw.get("location", {}).get("name"),
                remote=bool(raw.get("remote", False)),
                salary_min=raw.get("salary_min"),
                salary_max=raw.get("salary_max"),
                currency="USD",
                description=raw.get("content", ""),
                apply_url=raw.get("apply_url") or f"{base_url}/v1/boards/{board_token}/jobs/{job_id}",
                url=f"{base_url}/jobs/{job_id}",
                posted_at=_parse_datetime(raw.get("updated_at")),
                raw=raw,
            )
        except Exception:
            logger.exception(
                "Failed to normalise mock board job: %r",
                raw.get("id"),
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None
