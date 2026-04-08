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
import time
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

    def _fetch_languages(self, encoded_path: str) -> dict[str, float]:
        """Fetch the language breakdown for a project. Returns {} on any error."""
        try:
            return self._get(
                f"{GITLAB_API_BASE}/projects/{encoded_path}/languages"
            ).json()
        except Exception:
            return {}

    def _fetch_readme(self, encoded_path: str, ref: str = "main") -> str:
        """Fetch raw README content for a project. Returns '' on any error."""
        for filename in ("README.md", "README.rst", "README", "readme.md"):
            encoded_file = urllib.parse.quote(filename, safe="")
            try:
                resp = self._get(
                    f"{GITLAB_API_BASE}/projects/{encoded_path}/repository/files/{encoded_file}/raw",
                    params={"ref": ref},
                )
                return resp.text[:3000]
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                return ""
            except Exception:
                return ""
        return ""

    def _project_to_portfolio(self, project: dict, langs: dict[str, float] | None = None) -> dict:
        """Convert a GitLab project API object to a PortfolioItem dict."""
        topics: list[str] = project.get("topics") or []
        top_langs = [
            name
            for name, _ in sorted((langs or {}).items(), key=lambda kv: kv[1], reverse=True)[:3]
        ]
        tech_stack = topics + [lang for lang in top_langs if lang not in topics]
        result: dict = {
            "title": project["name"],
            "url": project["web_url"],
            "tech_stack": tech_stack,
            "start_date": project["created_at"][:7],
        }
        description = project.get("description")
        if description:
            result["description"] = description
        return result

    def fetch_namespace_projects(self, namespace: str) -> tuple[list[dict], list[str]]:
        """
        Fetch all public projects for a GitLab user or group namespace.

        Tries /users/{namespace}/projects first; falls back to /groups/{namespace}/projects
        if the user endpoint returns 404 (groups don't appear in the users endpoint).
        Returns at most 100 projects (one page), ordered by last activity descending.
        Fetches the language breakdown for each project to populate tech_stack.

        Returns (projects, unique_languages) where unique_languages is a deduplicated
        list of all programming languages used across all projects, sorted by total
        usage share descending.
        """
        params = {"per_page": 100, "order_by": "last_activity_at", "sort": "desc"}
        for endpoint in (
            f"{GITLAB_API_BASE}/users/{namespace}/projects",
            f"{GITLAB_API_BASE}/groups/{namespace}/projects",
        ):
            try:
                projects = self._get(endpoint, params=params).json()
                result = []
                lang_totals: dict[str, float] = {}
                for p in projects:
                    if not isinstance(p, dict) or p.get("marked_for_deletion_at"):
                        continue
                    encoded = urllib.parse.quote(
                        _extract_project_path(p["web_url"]), safe=""
                    )
                    langs = self._fetch_languages(encoded)
                    for lang, pct in langs.items():
                        lang_totals[lang] = lang_totals.get(lang, 0.0) + pct
                    readme = self._fetch_readme(
                        encoded, ref=p.get("default_branch", "main")
                    )
                    portfolio = self._project_to_portfolio(p, langs)
                    if readme:
                        portfolio["description"] = readme
                    result.append(portfolio)
                    time.sleep(1)  # respect GitLab unauthenticated rate limit
                unique_langs = [
                    lang for lang, _ in sorted(lang_totals.items(), key=lambda kv: kv[1], reverse=True)
                ]
                return result, unique_langs
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                raise
        return [], []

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
        langs = self._fetch_languages(encoded)
        readme = self._fetch_readme(
            encoded, ref=project.get("default_branch", "main")
        )

        result = self._project_to_portfolio(project, langs)
        if readme:
            result["description"] = readme

        return result
