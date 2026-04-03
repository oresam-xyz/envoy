"""
Generic HTTP scraper base class for enrichment providers.

All providers that scrape public web pages or hit internal HTTP APIs inherit
from HttpScraperProvider. It provides:
  - A lazy httpx.Client session (created on first request, reused across calls)
  - Tenacity retry with exponential backoff on _get() and _post()
  - Optional Playwright fallback for JavaScript-rendered pages
  - CSS text extraction helper using stdlib html.parser (no lxml/bs4 required)
  - JSON extraction helper
  - Context manager support for session cleanup

Subclasses customise behaviour via ClassVar attributes:
    requires_js     — set True to use Playwright instead of httpx
    timeout_seconds — request timeout (default: 15)
    extra_headers   — merged into every request's headers

DO NOT override _get() or _post() in subclasses. Override _build_headers() if
you need per-provider header customisation beyond extra_headers.
"""

from __future__ import annotations

import json
import logging
import time
from html.parser import HTMLParser
from typing import Any, ClassVar

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, wait_random

from job_agent.enrichment.base import BaseEnrichmentProvider

logger = logging.getLogger("job_agent.enrichment.providers.http_scraper")

# Realistic browser User-Agent strings — rotated per-request to reduce fingerprinting.
_USER_AGENTS: list[str] = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

_UA_CYCLE: list[int] = [0]  # mutable so tests can reset it


def _next_ua() -> str:
    idx = _UA_CYCLE[0] % len(_USER_AGENTS)
    _UA_CYCLE[0] += 1
    return _USER_AGENTS[idx]


# ---------------------------------------------------------------------------
# Minimal CSS-selector-like text extractor using stdlib html.parser
# ---------------------------------------------------------------------------

class _TagTextExtractor(HTMLParser):
    """
    Extract text content of the first element matching a simple CSS selector.

    Supports: tag, tag.class, tag#id, .class, #id
    Does NOT support: combinators, pseudo-classes, attribute selectors.
    """

    def __init__(self, tag: str, class_: str | None, id_: str | None) -> None:
        super().__init__()
        self._target_tag = tag or ""
        self._target_class = class_
        self._target_id = id_
        self._depth = 0
        self._found = False
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._found:
            self._depth += 1
            return
        attr_dict = dict(attrs)
        tag_match = not self._target_tag or tag == self._target_tag
        class_match = not self._target_class or self._target_class in (attr_dict.get("class") or "").split()
        id_match = not self._target_id or attr_dict.get("id") == self._target_id
        if tag_match and class_match and id_match:
            self._found = True
            self._depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self._found:
            self._depth -= 1
            if self._depth <= 0:
                self._found = False

    def handle_data(self, data: str) -> None:
        if self._found:
            self._text.append(data)

    @property
    def result(self) -> str | None:
        text = "".join(self._text).strip()
        return text if text else None


def _parse_simple_selector(selector: str) -> tuple[str, str | None, str | None]:
    """Parse 'tag.class#id' into (tag, class_, id_). All components optional."""
    tag = ""
    class_ = None
    id_ = None
    remainder = selector
    if "#" in remainder:
        remainder, id_part = remainder.split("#", 1)
        id_ = id_part
    if "." in remainder:
        remainder, class_part = remainder.split(".", 1)
        class_ = class_part
    tag = remainder.lower()
    return tag, class_, id_


# ---------------------------------------------------------------------------
# HttpScraperProvider
# ---------------------------------------------------------------------------

class HttpScraperProvider(BaseEnrichmentProvider):
    """
    Base class for providers that scrape public web pages or hit internal APIs.

    Subclasses should set class attributes to customise behaviour:
        requires_js     — True to use Playwright (default: False)
        timeout_seconds — per-request timeout in seconds (default: 15)
        extra_headers   — additional headers merged into every request

    Session lifecycle:
        The httpx.Client is created lazily on the first call to _get() or _post().
        Use as a context manager to ensure cleanup:
            with GlassdoorProvider() as p:
                result = p.enrich(company)
        Or call close() explicitly when done.
    """

    requires_js: ClassVar[bool] = False
    timeout_seconds: ClassVar[int] = 15
    extra_headers: ClassVar[dict[str, str]] = {}

    def __init__(self) -> None:
        self._client: httpx.Client | None = None

    def requires_credentials(self) -> bool:
        return False

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                follow_redirects=True,
                timeout=self.timeout_seconds,
                headers=self._build_headers(),
            )
        return self._client

    def _build_headers(self) -> dict[str, str]:
        base = {
            "User-Agent": _next_ua(),
            "Accept-Language": "en-US,en;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        base.update(self.extra_headers)
        return base

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=30) + wait_random(min=0, max=2),
        reraise=True,
    )
    def _get(self, url: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET url with retry on transient failures. Raises on non-2xx after retries."""
        logger.debug(
            "GET %s",
            url,
            extra={"phase": "enrichment", "action": "http_get"},
        )
        if self.requires_js:
            return self._get_playwright(url, params=params)
        client = self._get_client()
        response = client.get(url, params=params)
        response.raise_for_status()
        return response

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=30) + wait_random(min=0, max=2),
        reraise=True,
    )
    def _post(self, url: str, *, json_body: dict[str, Any] | None = None) -> httpx.Response:
        """POST url with JSON body and retry on transient failures."""
        logger.debug(
            "POST %s",
            url,
            extra={"phase": "enrichment", "action": "http_post"},
        )
        client = self._get_client()
        response = client.post(
            url,
            json=json_body,
            headers={**self._build_headers(), "Content-Type": "application/json"},
        )
        response.raise_for_status()
        return response

    def _get_playwright(
        self, url: str, *, params: dict[str, Any] | None = None
    ) -> httpx.Response:
        """Fetch url via Playwright (JS rendering). Returns a mock httpx.Response-like object."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is required for this provider but is not installed. "
                "Install it with: pip install playwright && playwright install chromium"
            ) from exc

        full_url = url
        if params:
            from urllib.parse import urlencode
            full_url = f"{url}?{urlencode(params)}"

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(
                user_agent=_next_ua(),
                extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
            )
            page.goto(full_url, wait_until="networkidle", timeout=self.timeout_seconds * 1000)
            html = page.content()
            status = page.evaluate("() => 200")  # Playwright doesn't expose status easily
            browser.close()

        # Wrap in a minimal object that mimics httpx.Response enough for callers
        return _PlaywrightResponse(html=html, status_code=200, url=full_url)

    def _extract_text(self, html: str, selector: str) -> str | None:
        """
        Extract text content of the first element matching a simple CSS selector.

        Supports: 'div', 'div.class-name', '#element-id', '.class-name'
        Returns None if the selector finds nothing.
        """
        tag, class_, id_ = _parse_simple_selector(selector)
        extractor = _TagTextExtractor(tag, class_, id_)
        extractor.feed(html)
        return extractor.result

    def _extract_json(self, response: httpx.Response) -> dict | None:
        """Parse JSON from a response, returning None on failure."""
        try:
            return response.json()
        except Exception:
            try:
                return json.loads(response.text)
            except Exception:
                return None

    def close(self) -> None:
        """Close the underlying httpx session."""
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> "HttpScraperProvider":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class _PlaywrightResponse:
    """Minimal httpx.Response-compatible wrapper for Playwright page content."""

    def __init__(self, html: str, status_code: int, url: str) -> None:
        self.text = html
        self.status_code = status_code
        self.url = url

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=None,  # type: ignore[arg-type]
                response=None,  # type: ignore[arg-type]
            )

    def json(self) -> dict:
        return json.loads(self.text)
