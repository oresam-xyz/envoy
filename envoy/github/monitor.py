"""
GitHub Org Monitor.

Polls the GitHub Events API for each company org mapped in the DB, classifies
events into typed pre-hiring signals, and merges them into company.risk_signals
alongside web_search signals.  The LLM scorer reads risk_signals without any
changes required.

Credential: CredentialsStore key ``github_token`` (personal access token).
If absent the monitor exits immediately as a no-op.

Signals are tagged ``"source": "github"`` so they coexist cleanly with
``"source": "web_search"`` signals in the same JSON list.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.credentials.store import CredentialsStore
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.github.monitor")

_GITHUB_API = "https://api.github.com"
_USER_AGENT = "envoy-job-agent/1.0"
_REQUEST_TIMEOUT = 15

# Tech keywords used for CreateEvent classification.
# If a new repo's name or description matches any of these and the candidate's
# skills list is empty / unavailable, the signal is still emitted at low conf.
_TECH_KEYWORDS = frozenset([
    "rust", "go", "golang", "python", "typescript", "javascript",
    "react", "vue", "angular", "svelte",
    "kubernetes", "k8s", "terraform", "pulumi", "ansible", "helm",
    "kafka", "rabbitmq", "redis", "postgres", "mongodb",
    "graphql", "grpc", "openapi",
    "mlops", "llm", "ai", "ml", "data", "analytics",
    "platform", "infra", "infrastructure", "devops", "sre",
    "microservice", "monorepo", "sdk", "api", "backend", "frontend",
    "mobile", "ios", "android", "flutter",
    "security", "auth", "identity",
])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hours_ago(hours: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


def _days_ago(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _name_to_slug(name: str) -> str:
    """Convert a company name to a likely GitHub org slug."""
    slug = name.lower()
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug.strip())
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug


def _domain_stem(domain: str | None) -> str | None:
    """Extract the stem from a domain: 'stripe.com' → 'stripe'."""
    if not domain:
        return None
    # Strip www. prefix
    d = re.sub(r"^www\.", "", domain.lower())
    # Take the part before the first dot
    stem = d.split(".")[0]
    return stem if stem else None


class GitHubMonitor:
    """Monitor GitHub org activity for companies in the DB.

    Called once per orchestrator cycle; enforces its own 24h poll cadence
    internally via the ``github_events_cursor`` table so it is safe to call
    on every cycle.
    """

    def __init__(
        self,
        config: "AppConfig",
        db: "DatabaseTracker",
        credentials: "CredentialsStore | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._creds = credentials

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self) -> dict:
        """Run the monitor.  Never raises — all exceptions are caught and logged.

        Returns a summary dict with keys:
            orgs_polled, signals_added, org_discoveries, errors
        """
        summary = {"orgs_polled": 0, "signals_added": 0, "org_discoveries": 0, "errors": 0}

        if not self._is_enabled():
            return summary

        token = self._get_token()
        if not token:
            logger.warning(
                "GitHub monitor enabled but github_token not set in credentials — skipping",
                extra={"phase": "github_monitor", "action": "no_token"},
            )
            return summary

        # Load candidate skills for relevance scoring
        candidate_skills: list[str] = self._load_candidate_skills()

        # Fetch companies ordered by score descending — highest-value first
        rows = self._db._conn.execute(
            """
            SELECT id, name, domain, github_org, github_org_checked_at
            FROM companies
            WHERE blacklisted = 0
            ORDER BY company_match_score DESC NULLS LAST
            LIMIT ?
            """,
            (self._config.github_monitor.max_orgs_per_run * 2,),
        ).fetchall()

        cfg = self._config.github_monitor
        orgs_checked = 0

        for row in rows:
            if orgs_checked >= cfg.max_orgs_per_run:
                break

            company_id = row["id"]
            try:
                org = self._resolve_org(row, token)
                if not org:
                    continue

                if not self._needs_poll(org, cfg.poll_interval_hours):
                    continue

                orgs_checked += 1
                events = self._poll_org(token, org)
                signals = self._classify_events(events, candidate_skills)
                n = self._merge_github_signals(company_id, signals)
                summary["signals_added"] += n

                self._db.log_enrichment_run(
                    company_id,
                    provider="github_monitor",
                    success=True,
                    signals_found=n,
                    fields_updated=["risk_signals"] if n else [],
                )

            except Exception as exc:
                summary["errors"] += 1
                logger.warning(
                    "GitHub monitor error for company %d: %s",
                    company_id,
                    exc,
                    extra={"phase": "github_monitor", "action": "company_error"},
                )

        summary["orgs_polled"] = orgs_checked
        logger.info(
            "GitHub monitor finished",
            extra={"phase": "github_monitor", "action": "run_complete", **summary},
        )
        return summary

    # ------------------------------------------------------------------
    # Org resolution
    # ------------------------------------------------------------------

    def _resolve_org(self, row: object, token: str) -> str | None:
        """Return the cached org slug, or discover it if needed."""
        cached = row["github_org"]
        checked_at = _parse_iso(row["github_org_checked_at"])
        retry_cutoff = _days_ago(self._config.github_monitor.org_retry_days)

        if cached is None:
            # Never attempted — try now
            pass
        elif cached == "":
            # Attempted before, not found — retry only after org_retry_days
            if checked_at and checked_at > retry_cutoff:
                return None
        else:
            # Found previously — use cached value
            return cached

        # Discover
        org = self._discover_org(row["id"], row["name"], row["domain"], token)
        return org

    def _discover_org(
        self,
        company_id: int,
        name: str,
        domain: str | None,
        token: str,
    ) -> str | None:
        """Attempt to map a company to its GitHub org slug.

        Strategy:
        1. Probe github.com/users/{slug} for ≤3 candidate slugs
        2. Fall back to GitHub Search API
        3. Store result (org slug or "" sentinel) in the DB
        """
        candidates = self._candidate_slugs(name, domain)
        org = self._probe_org_by_slug(token, candidates)

        if not org:
            org = self._search_org(token, name)

        # Cache result
        self._db._conn.execute(
            "UPDATE companies SET github_org = ?, github_org_checked_at = ? WHERE id = ?",
            (org or "", _now_iso(), company_id),
        )
        self._db._conn.commit()

        if org:
            logger.info(
                "Discovered GitHub org %r for company %d (%s)",
                org,
                company_id,
                name,
                extra={"phase": "github_monitor", "action": "org_discovered"},
            )

        return org

    def _candidate_slugs(self, name: str, domain: str | None) -> list[str]:
        """Build ≤3 ordered slug candidates to probe on github.com."""
        seen: set[str] = set()
        result: list[str] = []

        def _add(slug: str | None) -> None:
            if slug and len(slug) >= 2 and slug not in seen:
                seen.add(slug)
                result.append(slug)

        _add(_domain_stem(domain))
        _add(_name_to_slug(name))

        # Abbreviated slug: first letter of each word if multi-word name
        words = re.findall(r"[a-z0-9]+", name.lower())
        if len(words) >= 2:
            _add("".join(w[0] for w in words))

        return result[:3]

    def _probe_org_by_slug(self, token: str, slugs: list[str]) -> str | None:
        """Call GET /users/{slug} for each candidate; accept if type == Organization."""
        headers = self._headers(token)
        for slug in slugs:
            try:
                resp = httpx.get(
                    f"{_GITHUB_API}/users/{slug}",
                    headers=headers,
                    timeout=_REQUEST_TIMEOUT,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("type") == "Organization":
                        return slug
                elif resp.status_code == 404:
                    continue
                else:
                    logger.debug("Probe %s returned %d", slug, resp.status_code)
            except Exception as exc:
                logger.debug("Probe %s failed: %s", slug, exc)
        return None

    def _search_org(self, token: str, company_name: str) -> str | None:
        """Search GitHub for an org matching the company name."""
        try:
            resp = httpx.get(
                f"{_GITHUB_API}/search/users",
                params={"q": f"{company_name} type:org", "per_page": 5},
                headers=self._headers(token),
                timeout=_REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                return None

            items = resp.json().get("items", [])
            if not items:
                return None

            # Accept first result only if the login overlaps significantly with the name
            login = items[0].get("login", "").lower()
            name_slug = _name_to_slug(company_name)

            # Check for meaningful overlap: login contains name stem or vice versa
            stem = _domain_stem(None) or name_slug[:4]
            if name_slug[:4] and (name_slug[:4] in login or login[:4] in name_slug):
                return items[0]["login"]

        except Exception as exc:
            logger.debug("GitHub search for %r failed: %s", company_name, exc)

        return None

    # ------------------------------------------------------------------
    # Event polling
    # ------------------------------------------------------------------

    def _needs_poll(self, org: str, interval_hours: int) -> bool:
        """True if this org has never been polled or its last poll is stale."""
        row = self._db._conn.execute(
            "SELECT last_polled_at FROM github_events_cursor WHERE github_org = ?",
            (org,),
        ).fetchone()
        if not row:
            return True
        last = _parse_iso(row["last_polled_at"])
        if not last:
            return True
        return last < _hours_ago(interval_hours)

    def _poll_org(self, token: str, org: str) -> list[dict]:
        """Fetch new events for an org using ETag-based caching.

        Returns only events newer than what was last seen.  Updates the cursor
        table with the new ETag and newest event ID.
        """
        cursor_row = self._db._conn.execute(
            "SELECT etag, last_event_id FROM github_events_cursor WHERE github_org = ?",
            (org,),
        ).fetchone()

        headers = self._headers(token)
        if cursor_row and cursor_row["etag"]:
            headers["If-None-Match"] = cursor_row["etag"]

        last_event_id = cursor_row["last_event_id"] if cursor_row else None

        try:
            resp = httpx.get(
                f"{_GITHUB_API}/orgs/{org}/events",
                params={"per_page": 100},
                headers=headers,
                timeout=_REQUEST_TIMEOUT,
            )
        except Exception as exc:
            logger.warning(
                "Failed to fetch events for org %r: %s",
                org,
                exc,
                extra={"phase": "github_monitor", "action": "poll_error"},
            )
            return []

        now_iso = _now_iso()

        if resp.status_code == 304:
            # Nothing new — update last_polled_at only
            self._upsert_cursor(org, cursor_row["etag"] if cursor_row else None, last_event_id, now_iso)
            return []

        if resp.status_code == 404:
            logger.info(
                "Org %r not found on GitHub — clearing cached org",
                org,
                extra={"phase": "github_monitor", "action": "org_not_found"},
            )
            # Clear the cached org so it gets re-probed after retry_days
            self._db._conn.execute(
                "UPDATE companies SET github_org = '', github_org_checked_at = ? WHERE github_org = ?",
                (now_iso, org),
            )
            self._db._conn.commit()
            return []

        if resp.status_code != 200:
            logger.warning(
                "Unexpected status %d polling org %r",
                resp.status_code,
                org,
                extra={"phase": "github_monitor", "action": "poll_error"},
            )
            return []

        events: list[dict] = resp.json()
        new_etag = resp.headers.get("ETag")

        # Stop at the last seen event ID to avoid reprocessing on subsequent calls
        new_events: list[dict] = []
        newest_id: str | None = None
        for event in events:
            event_id = str(event.get("id", ""))
            if not newest_id:
                newest_id = event_id
            if last_event_id and event_id <= last_event_id:
                break
            new_events.append(event)

        self._upsert_cursor(org, new_etag, newest_id or last_event_id, now_iso)
        return new_events

    def _upsert_cursor(
        self,
        org: str,
        etag: str | None,
        last_event_id: str | None,
        last_polled_at: str,
    ) -> None:
        self._db._conn.execute(
            """
            INSERT INTO github_events_cursor (github_org, etag, last_event_id, last_polled_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(github_org) DO UPDATE SET
                etag           = excluded.etag,
                last_event_id  = excluded.last_event_id,
                last_polled_at = excluded.last_polled_at
            """,
            (org, etag, last_event_id, last_polled_at),
        )
        self._db._conn.commit()

    # ------------------------------------------------------------------
    # Signal classification
    # ------------------------------------------------------------------

    def _classify_events(
        self,
        events: list[dict],
        candidate_skills: list[str],
    ) -> list[dict]:
        """Map raw GitHub events to risk_signal dicts tagged source='github'."""
        signals: list[dict] = []
        skill_set = {s.lower() for s in candidate_skills}

        for event in events:
            signal = self._classify_event(event, skill_set)
            if signal:
                signals.append(signal)

        return signals

    def _classify_event(self, event: dict, skill_set: set[str]) -> dict | None:
        """Classify a single GitHub event into a signal dict, or None if not useful."""
        etype = event.get("type", "")
        payload = event.get("payload", {})
        repo_name = (event.get("repo") or {}).get("name", "").split("/")[-1]
        event_date = (event.get("created_at") or "")[:10]  # YYYY-MM-DD

        if etype == "MemberEvent":
            action = payload.get("action", "")
            if action == "added":
                return {
                    "label": "Engineering team member added",
                    "valence": "positive",
                    "severity": "low",
                    "date": event_date,
                    "confidence": 0.75,
                    "source": "github",
                }
            elif action == "removed":
                return {
                    "label": "Engineering team member removed",
                    "valence": "negative",
                    "severity": "low",
                    "date": event_date,
                    "confidence": 0.70,
                    "source": "github",
                }

        elif etype == "CreateEvent" and payload.get("ref_type") == "repository":
            desc = (payload.get("description") or "").lower()
            name_lower = repo_name.lower()
            combined = f"{name_lower} {desc}"

            # Check candidate skill match first
            matched_skill = next(
                (s for s in skill_set if s and s in combined),
                None,
            )
            if matched_skill:
                return {
                    "label": f"New {matched_skill} repo created: {repo_name}",
                    "valence": "positive",
                    "severity": "medium",
                    "date": event_date,
                    "confidence": 0.85,
                    "source": "github",
                }

            # Fall back to generic tech keyword match
            matched_tech = next(
                (kw for kw in _TECH_KEYWORDS if kw in combined),
                None,
            )
            if matched_tech:
                return {
                    "label": f"New tech repo created: {repo_name}",
                    "valence": "positive",
                    "severity": "low",
                    "date": event_date,
                    "confidence": 0.72,
                    "source": "github",
                }

        elif etype == "PublicEvent":
            return {
                "label": f"Repository made public: {repo_name}",
                "valence": "positive",
                "severity": "low",
                "date": event_date,
                "confidence": 0.70,
                "source": "github",
            }

        elif etype == "ReleaseEvent":
            tag = (payload.get("release") or {}).get("tag_name", "")
            label = f"Release published: {tag}" if tag else f"Software release published"
            return {
                "label": label,
                "valence": "positive",
                "severity": "low",
                "date": event_date,
                "confidence": 0.65,
                "source": "github",
            }

        return None

    # ------------------------------------------------------------------
    # Signal storage
    # ------------------------------------------------------------------

    def _merge_github_signals(self, company_id: int, new_signals: list[dict]) -> int:
        """Replace all source='github' signals with new_signals; preserve others.

        Uses a targeted SQL UPDATE rather than upsert_company to avoid
        clobbering other fields being concurrently enriched.
        """
        row = self._db._conn.execute(
            "SELECT risk_signals FROM companies WHERE id = ?",
            (company_id,),
        ).fetchone()

        existing: list[dict] = []
        if row and row["risk_signals"]:
            try:
                existing = json.loads(row["risk_signals"])
            except (json.JSONDecodeError, TypeError):
                existing = []

        kept = [s for s in existing if s.get("source") != "github"]
        merged = kept + new_signals

        self._db._conn.execute(
            "UPDATE companies SET risk_signals = ? WHERE id = ?",
            (json.dumps(merged), company_id),
        )
        self._db._conn.commit()
        return len(new_signals)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _is_enabled(self) -> bool:
        return self._config.github_monitor.enabled

    def _get_token(self) -> str | None:
        if not self._creds:
            return None
        try:
            return self._creds.get("github_token") or None
        except Exception:
            return None

    def _load_candidate_skills(self) -> list[str]:
        try:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.skills:
                return profile.skills
        except Exception as exc:
            logger.debug("Could not load candidate skills: %s", exc)
        return []

    def _headers(self, token: str) -> dict:
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": _USER_AGENT,
        }
