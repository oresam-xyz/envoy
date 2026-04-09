"""Arc.dev discovery adapter — Level 1 httpx, __NEXT_DATA__ extraction.

Arc.dev is a remote developer marketplace with two job types:
  arcJobs      Arc-exclusive listings (company hidden until apply)
  externalJobs Aggregated from LinkedIn/company boards (company shown, links out)

Discovery is fully server-side rendered — all jobs embedded in __NEXT_DATA__ on
the public /remote-jobs page.  No bot detection, no credentials required (Level 1).

Apply flow:
  arcJobs      apply_url = Arc detail page (requires Arc developer account — not
               automatable; stored and scored but never auto-submitted)
  externalJobs apply_url = raw["url"] (LinkedIn, Greenhouse, Lever, etc.) — ATS
               classifier will detect and route to the correct existing adapter

Enable via config:
  discovery:
    sources:
      arc_dev: true
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.arc_dev")

_BASE_URL = "https://arc.dev/remote-jobs"
_TIMEOUT = 15.0
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)


@register
class ArcDevAdapter(BaseDiscoveryAdapter):
    name = "arc_dev"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        html = self._get(_BASE_URL)
        if not html:
            return []

        m = _NEXT_DATA_RE.search(html)
        if not m:
            logger.warning("arc_dev: __NEXT_DATA__ not found in page")
            return []

        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError as exc:
            logger.warning("arc_dev: failed to parse __NEXT_DATA__: %s", exc)
            return []

        page_props = data.get("props", {}).get("pageProps", {})
        arc_jobs = page_props.get("arcJobs") or []
        ext_jobs = page_props.get("externalJobs") or []

        jobs: list[Job] = []
        for raw in arc_jobs:
            job = self._normalise_arc(raw)
            if job:
                jobs.append(job)
        for raw in ext_jobs:
            # Resolve the real external apply URL from the detail page.
            # The listing page omits job.url — it's only present on the detail page.
            real_url = self._resolve_ext_url(raw)
            job = self._normalise_ext(raw, real_url)
            if job:
                jobs.append(job)

        logger.info(
            "arc_dev: fetched %d jobs (%d arc-exclusive, %d external)",
            len(jobs),
            len(arc_jobs),
            len(ext_jobs),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return jobs

    # ------------------------------------------------------------------
    # Normalisation helpers
    # ------------------------------------------------------------------

    def _normalise_arc(self, raw: dict) -> Job | None:
        """Normalise an Arc-exclusive job (company hidden)."""
        try:
            random_key = raw["randomKey"]
            url_string = raw.get("urlString") or random_key
            detail_url = f"https://arc.dev/remote-jobs/details/{url_string}-{random_key}"

            salary_min, salary_max, salary_period = self._extract_salary(raw)

            return Job(
                external_id=f"arc_dev_{random_key}",
                source="arc_dev",
                title=(raw.get("title") or "").strip(),
                company_name="Arc Exclusive",  # deliberately hidden by Arc until apply
                company_domain=None,
                location=None,
                remote=True,
                description="",  # not available on listing page; fetched by handler if needed
                apply_url=detail_url,
                url=detail_url,
                tags=[c["name"] for c in (raw.get("categories") or []) if c.get("name")],
                salary_min=salary_min,
                salary_max=salary_max,
                currency="USD" if (salary_min or salary_max) else None,
                salary_period=salary_period,
                role_type="permanent" if raw.get("jobType") == "permanent" else "contract",
                posted_at=self._parse_timestamp(raw.get("postedAt")),
                raw=raw,
            )
        except Exception as exc:
            logger.debug(
                "arc_dev: failed to normalise arc job key=%s: %s",
                raw.get("randomKey"),
                exc,
            )
            return None

    def _resolve_ext_url(self, raw: dict) -> str | None:
        """Fetch the external job detail page to extract the real apply URL."""
        random_key = raw.get("randomKey", "")
        url_string = raw.get("urlString") or random_key
        detail_url = f"https://arc.dev/remote-jobs/j/{url_string}-{random_key}"
        html = self._get(detail_url)
        if not html:
            return None
        m = _NEXT_DATA_RE.search(html)
        if not m:
            return None
        try:
            data = json.loads(m.group(1))
            job_data = data.get("props", {}).get("pageProps", {}).get("job") or {}
            return job_data.get("url") or None
        except (json.JSONDecodeError, KeyError):
            return None

    def _normalise_ext(self, raw: dict, resolved_url: str | None = None) -> Job | None:
        """Normalise an external (aggregated) job — company shown, links out."""
        try:
            random_key = raw["randomKey"]
            url_string = raw.get("urlString") or random_key
            arc_url = f"https://arc.dev/remote-jobs/j/{url_string}-{random_key}"
            apply_url = resolved_url or arc_url

            company = raw.get("company") or {}
            company_name = (company.get("name") or "").strip() or "Unknown"
            company_domain = self._extract_domain(company.get("officialSiteUrl"))

            salary_min, salary_max, salary_period = self._extract_salary(raw)

            return Job(
                external_id=f"arc_dev_ext_{random_key}",
                source="arc_dev",
                title=(raw.get("title") or "").strip(),
                company_name=company_name,
                company_domain=company_domain,
                location=None,
                remote=True,
                description="",
                apply_url=apply_url,
                url=arc_url,
                tags=[c["name"] for c in (raw.get("categories") or []) if c.get("name")],
                salary_min=salary_min,
                salary_max=salary_max,
                currency="USD" if (salary_min or salary_max) else None,
                salary_period=salary_period,
                role_type="permanent" if raw.get("jobType") == "permanent" else "contract",
                posted_at=self._parse_timestamp(raw.get("postedAt")),
                raw=raw,
            )
        except Exception as exc:
            logger.debug(
                "arc_dev: failed to normalise ext job key=%s: %s",
                raw.get("randomKey"),
                exc,
            )
            return None

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _get(self, url: str) -> str | None:
        last_exc: Exception | None = None
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.get(
                    url,
                    timeout=_TIMEOUT,
                    headers={"Accept": "text/html,application/xhtml+xml"},
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    return resp.text
                if 400 <= resp.status_code < 500:
                    logger.warning("arc_dev: HTTP %d — not retrying", resp.status_code)
                    return None
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                logger.debug("arc_dev: request error attempt %d: %s", attempt, exc)
            if attempt < len(_RETRY_BACKOFF):
                time.sleep(backoff)
        logger.warning("arc_dev: all retries exhausted: %s", last_exc)
        return None

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_salary(raw: dict) -> tuple[int | None, int | None, str | None]:
        """Return (salary_min, salary_max, period) from Arc job dict."""
        annual_min = raw.get("minAnnualSalary")
        annual_max = raw.get("maxAnnualSalary")
        if annual_min or annual_max:
            return annual_min, annual_max, "annual"
        hourly_min = raw.get("minHourlyRate")
        hourly_max = raw.get("maxHourlyRate")
        if hourly_min or hourly_max:
            return hourly_min, hourly_max, "hourly"
        return None, None, None

    @staticmethod
    def _parse_timestamp(value: int | float | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (ValueError, OSError):
            return None

    @staticmethod
    def _extract_domain(url: str | None) -> str | None:
        if not url:
            return None
        try:
            host = urlparse(url).netloc
            return host.removeprefix("www.") or None
        except Exception:
            return None
