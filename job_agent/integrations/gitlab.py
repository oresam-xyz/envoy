"""
GitLab REST API client for portfolio project import.

Fetches public project metadata from the GitLab v4 API.
Uses httpx + Tenacity retry — same patterns as HttpScraperProvider.

GitLab API docs (no auth required for public projects):
  GET /api/v4/projects/:id          — project info
  GET /api/v4/projects/:id/languages — language breakdown (name → % float)

:id can be URL-encoded "namespace/project" path.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, wait_random

GITLAB_API_BASE = "https://gitlab.com/api/v4"
TIMEOUT = 15

_USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

_UA_CYCLE: list[int] = [0]


def _next_ua() -> str:
    idx = _UA_CYCLE[0] % len(_USER_AGENTS)
    _UA_CYCLE[0] += 1
    return _USER_AGENTS[idx]


def _extract_project_path(url: str) -> str:
    """Extract 'namespace/project' from a GitLab project URL. Raises ValueError if not matching."""
    m = re.match(r"https?://gitlab\.com/([^/?#]+/[^/?#]+)", url)
    if not m:
        raise ValueError(f"Not a recognisable GitLab project URL: {url!r}")
    return m.group(1)


def extract_gitlab_namespace(url: str) -> str | None:
    """
    Return the single-segment namespace (username or group) if the URL looks like
    a GitLab profile/group root (https://gitlab.com/{namespace}). Returns None otherwise.
    """
    if not url:
        return None
    m = re.match(r"https?://gitlab\.com/([^/?#]+)/?$", url)
    return m.group(1) if m else None


class GitLabClient:
    def __init__(self) -> None:
        self._client = httpx.Client(
            timeout=TIMEOUT,
            headers={"Accept": "application/json"},
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GitLabClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=30) + wait_random(min=0, max=2),
        reraise=True,
    )
    def _get(self, url: str, *, params: dict | None = None) -> httpx.Response:
        response = self._client.get(
            url,
            params=params,
            headers={"User-Agent": _next_ua()},
        )
        response.raise_for_status()
        return response

    def _project_to_portfolio(self, project: dict) -> dict:
        """Convert a GitLab project API object to a PortfolioItem dict."""
        topics: list[str] = project.get("topics") or []
        result: dict = {
            "title": project["name"],
            "url": project["web_url"],
            "tech_stack": topics,
            "start_date": project["created_at"][:7],
        }
        description = project.get("description")
        if description:
            result["description"] = description
        return result

    def fetch_namespace_projects(self, namespace: str) -> list[dict]:
        """
        Fetch all public projects for a GitLab user or group namespace.

        Tries /users/{namespace}/projects first; falls back to /groups/{namespace}/projects
        if the user endpoint returns 404 (groups don't appear in the users endpoint).
        Returns at most 100 projects (one page), ordered by last activity descending.
        """
        params = {"per_page": 100, "order_by": "last_activity_at", "sort": "desc"}
        for endpoint in (
            f"{GITLAB_API_BASE}/users/{namespace}/projects",
            f"{GITLAB_API_BASE}/groups/{namespace}/projects",
        ):
            try:
                projects = self._get(endpoint, params=params).json()
                return [
                    self._project_to_portfolio(p)
                    for p in projects
                    if isinstance(p, dict) and not p.get("marked_for_deletion_at")
                ]
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                raise
        return []

    def fetch_project_portfolio(self, url: str) -> dict:
        """
        Given a GitLab project URL, return pre-populated PortfolioItem fields.

        Returns dict with: title, description, url, tech_stack, start_date.
        Only fields with actual data are included — caller should merge into
        form, filling only empty fields.

        Raises ValueError for non-GitLab or unparseable URLs.
        Raises httpx.HTTPError on non-2xx after retries.
        """
        path = _extract_project_path(url)
        encoded = urllib.parse.quote(path, safe="")

        project = self._get(f"{GITLAB_API_BASE}/projects/{encoded}").json()

        try:
            langs: dict[str, float] = self._get(
                f"{GITLAB_API_BASE}/projects/{encoded}/languages"
            ).json()
        except Exception:
            langs = {}

        # Top-3 languages by percentage, descending
        top_langs = [
            name
            for name, _ in sorted(langs.items(), key=lambda kv: kv[1], reverse=True)[:3]
        ]

        topics: list[str] = project.get("topics") or []
        tech_stack = topics + [lang for lang in top_langs if lang not in topics]

        result: dict = {
            "title": project["name"],
            "url": project["web_url"],
            "tech_stack": tech_stack,
            "start_date": project["created_at"][:7],  # "YYYY-MM"
        }

        description = project.get("description")
        if description:
            result["description"] = description

        return result
