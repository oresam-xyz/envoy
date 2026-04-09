"""
We Work Remotely discovery adapter.

Fetches remote job listings from the WWR public RSS feed.
(https://weworkremotely.com/categories/remote-programming-jobs.rss)
No authentication required. Level 1 — plain httpx + stdlib XML parser.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.weworkremotely")

_FEED_URL = "https://weworkremotely.com/categories/remote-programming-jobs.rss"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_RETRY_DELAYS = (1.0, 2.0, 4.0)


@register
class WeWorkRemotelyAdapter(BaseDiscoveryAdapter):
    name = "weworkremotely"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        raw_jobs = self._fetch_feed()
        return [j for j in (self._normalise(r) for r in raw_jobs) if j is not None]

    # ------------------------------------------------------------------ HTTP

    def _fetch_feed(self) -> list[dict]:
        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), start=1):
            try:
                resp = httpx.get(
                    _FEED_URL,
                    timeout=15.0,
                    headers={
                        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) Gecko/20100101 Firefox/124.0",
                        "Accept": "application/rss+xml, application/xml, text/xml",
                    },
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    return _parse_rss(resp.text)
                if 400 <= resp.status_code < 500:
                    logger.warning("WWR: feed returned %d, not retrying", resp.status_code)
                    return []
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                last_exc = exc
            if delay is not None:
                logger.debug("WWR: attempt %d failed, retrying in %.0fs", attempt, delay)
                time.sleep(delay)
        logger.warning(
            "WWR: all retries exhausted: %s", last_exc,
            extra={"phase": "discovery", "action": "feed_error"},
        )
        return []

    # --------------------------------------------------------- Normalisation

    def _normalise(self, raw: dict[str, Any]) -> Job | None:
        try:
            return Job(
                external_id=f"weworkremotely_{raw['id']}",
                source="weworkremotely",
                title=raw["title"],
                company_name=raw["company"],
                description=_strip_html(raw.get("description", "")),
                url=raw["url"],
                apply_url=raw["url"],
                remote=True,
                posted_at=raw.get("posted_at"),
                tags=raw.get("tags", []),
                raw=raw,
            )
        except Exception as exc:
            logger.debug("WWR: failed to normalise id=%s: %s", raw.get("id"), exc)
            return None


# ------------------------------------------------------------------ Helpers

def _parse_rss(xml_text: str) -> list[dict]:
    """Parse WWR RSS XML into raw job dicts."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("WWR: RSS parse error: %s", exc)
        return []

    channel = root.find("channel")
    if channel is None:
        return []

    jobs = []
    for item in channel.findall("item"):
        link = item.findtext("link", "").strip()
        guid = item.findtext("guid", "")
        raw_title = item.findtext("title", "").strip()
        pub_date = item.findtext("pubDate", "")
        description = item.findtext("description", "")
        region = item.findtext(f"{{{_DC_NS}}}region", "")

        # WWR injects a "View all jobs" item at the end of each feed — skip it
        if not link or not raw_title or raw_title.lower().startswith("view all"):
            continue

        # Title format: "Company Name: Job Title"
        if ": " in raw_title:
            company, title = raw_title.split(": ", 1)
        else:
            company, title = "", raw_title

        # Job ID from guid anchor: "https://...#job-12345"
        m = re.search(r"#job-(\d+)", guid)
        job_id = m.group(1) if m else re.sub(r"\W+", "_", link)[-40:]

        parsed_date = _parse_date(pub_date)
        jobs.append({
            "id": job_id,
            "title": title.strip(),
            "company": company.strip(),
            "url": link,
            "description": description,
            "posted_at": parsed_date.isoformat() if parsed_date else None,
            # dc:region contains location hints, e.g. "USA Only", "Worldwide"
            "tags": [t.strip() for t in region.split(",") if t.strip()],
        })

    logger.info(
        "WWR: parsed %d jobs from feed", len(jobs),
        extra={"phase": "discovery", "action": "feed_fetch"},
    )
    return jobs


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        # RSS pubDate is RFC 2822 — email.utils handles this correctly
        return parsedate_to_datetime(value)
    except Exception:
        return None
