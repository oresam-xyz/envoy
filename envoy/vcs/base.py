"""
Base class for VCS organisation monitors (GitHub, GitLab, …).

Shared logic:
- Company iteration loop with rate budget
- Org slug discovery and caching
- ETag-based incremental polling cursor
- risk_signals merge (replace-by-source)
- Candidate skill loading

Each subclass must define four class-level strings:
    source_name:     e.g. "github" | "gitlab"
    org_col:         e.g. "github_org" | "gitlab_org"
    org_checked_col: e.g. "github_org_checked_at" | "gitlab_org_checked_at"
    cursor_table:    e.g. "github_events_cursor" | "gitlab_events_cursor"

...and implement all abstract methods.
"""

from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.credentials.store import CredentialsStore
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger(__name__)

# Tech keywords used for repo/project classification.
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
    """Convert a company name to a likely VCS org slug."""
    slug = name.lower()
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug.strip())
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug


def _domain_stem(domain: str | None) -> str | None:
    """Extract the stem from a domain: 'stripe.com' → 'stripe'."""
    if not domain:
        return None
    d = re.sub(r"^www\.", "", domain.lower())
    stem = d.split(".")[0]
    return stem if stem else None


class BaseVCSMonitor(ABC):
    """Abstract base for GitHub/GitLab-style org activity monitors.

    Subclasses must:
    - Set class attributes: source_name, org_col, org_checked_col, cursor_table
    - Implement all abstract methods
    """

    source_name: str       # "github" | "gitlab"
    org_col: str           # "github_org" | "gitlab_org"
    org_checked_col: str   # "github_org_checked_at" | "gitlab_org_checked_at"
    cursor_table: str      # "github_events_cursor" | "gitlab_events_cursor"

    def __init__(
        self,
        config: "AppConfig",
        db: "DatabaseTracker",
        credentials: "CredentialsStore | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._creds = credentials

    # ------------------------------------------------------------------ #
    # Public entry point                                                   #
    # ------------------------------------------------------------------ #

    def run(self) -> dict:
        """Run the monitor. Never raises. Returns summary dict."""
        summary = {"orgs_polled": 0, "signals_added": 0, "org_discoveries": 0,
                   "seeded_new_orgs": 0, "errors": 0}

        if not self._is_enabled():
            return summary

        token = self._get_token()
        if not token:
            logger.warning(
                "%s monitor enabled but %s_token not set in credentials — skipping",
                self.source_name, self.source_name,
                extra={"phase": f"{self.source_name}_monitor", "action": "no_token"},
            )
            return summary

        candidate_skills: list[str] = self._load_candidate_skills()
        cfg = self._monitor_config()

        # Seeding hook — subclasses override _seed_new_orgs() to populate the DB
        # with new company stubs before the main polling loop runs.
        if getattr(cfg, "seed_enabled", False):
            try:
                summary["seeded_new_orgs"] = self._seed_new_orgs(token, candidate_skills)
            except Exception as exc:
                logger.warning(
                    "%s org seeding failed: %s", self.source_name, exc,
                    extra={"phase": f"{self.source_name}_monitor", "action": "seed_error"},
                )

        rows = self._db._conn.execute(
            f"""
            SELECT id, name, domain, {self.org_col}, {self.org_checked_col}
            FROM companies
            WHERE blacklisted = 0
              AND id IN (
                SELECT MIN(id)
                FROM companies
                WHERE blacklisted = 0
                GROUP BY normalised_name
              )
            ORDER BY
                -- Companies with a known org slug first so seeded stubs
                -- are never pushed past the LIMIT by undiscovered companies.
                CASE WHEN {self.org_col} IS NOT NULL AND {self.org_col} != '' THEN 0 ELSE 1 END ASC,
                company_match_score DESC NULLS LAST
            LIMIT ?
            """,
            (cfg.max_orgs_per_run * 2,),
        ).fetchall()

        attempts = 0
        orgs_polled = 0

        for row in rows:
            if attempts >= cfg.max_orgs_per_run:
                break
            company_id = row["id"]
            attempts += 1
            try:
                org = self._resolve_org(row, token)
                if not org:
                    continue

                if not self._needs_poll(org, cfg.poll_interval_hours):
                    continue

                orgs_polled += 1
                events = self._poll_org(token, org)
                signals = self._classify_events(events, candidate_skills)
                n = self._merge_source_signals(company_id, signals)
                summary["signals_added"] += n

                self._db.log_enrichment_run(
                    company_id,
                    provider=f"{self.source_name}_monitor",
                    success=True,
                    signals_found=n,
                    fields_updated=["risk_signals"] if n else [],
                )

            except Exception as exc:
                summary["errors"] += 1
                logger.warning(
                    "%s monitor error for company %d: %s",
                    self.source_name, company_id, exc,
                    extra={"phase": f"{self.source_name}_monitor", "action": "company_error"},
                )

        summary["orgs_polled"] = orgs_polled
        logger.info(
            "%s monitor finished",
            self.source_name,
            extra={"phase": f"{self.source_name}_monitor", "action": "run_complete", **summary},
        )
        return summary

    # ------------------------------------------------------------------ #
    # Org resolution (shared)                                             #
    # ------------------------------------------------------------------ #

    def _resolve_org(self, row: object, token: str) -> str | None:
        """Return the cached org slug, or discover it if needed."""
        cached = row[self.org_col]
        checked_at = _parse_iso(row[self.org_checked_col])
        retry_cutoff = _days_ago(self._monitor_config().org_retry_days)

        if cached is None:
            pass  # Never attempted — try now
        elif cached == "":
            # Attempted before, not found — retry only after org_retry_days
            if checked_at and checked_at > retry_cutoff:
                return None
        else:
            return cached

        return self._discover_org(row["id"], row["name"], row["domain"], token)

    def _discover_org(
        self,
        company_id: int,
        name: str,
        domain: str | None,
        token: str,
    ) -> str | None:
        """Map a company to its VCS org slug via probe then search."""
        candidates = self._candidate_slugs(name, domain)
        org = self._probe_org_by_slug(token, candidates)

        if not org:
            org = self._search_org(token, name)

        self._db._conn.execute(
            f"UPDATE companies SET {self.org_col} = ?, {self.org_checked_col} = ? WHERE id = ?",
            (org or "", _now_iso(), company_id),
        )
        self._db._conn.commit()

        if org:
            logger.info(
                "Discovered %s org %r for company %d (%s)",
                self.source_name, org, company_id, name,
                extra={"phase": f"{self.source_name}_monitor", "action": "org_discovered"},
            )
            self._on_org_discovered(company_id, org, token)

        return org

    def _on_org_discovered(self, company_id: int, org: str, token: str) -> None:
        """Called once when an org is newly discovered. Override to backfill company fields."""

    def _candidate_slugs(self, name: str, domain: str | None) -> list[str]:
        """Build ≤3 ordered slug candidates to probe."""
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

    # ------------------------------------------------------------------ #
    # Cursor management (shared)                                          #
    # ------------------------------------------------------------------ #

    @property
    def _cursor_org_col(self) -> str:
        """PK column name in the cursor table, e.g. 'github_org'."""
        return f"{self.source_name}_org"

    def _needs_poll(self, org: str, interval_hours: int) -> bool:
        """True if this org has never been polled or its last poll is stale."""
        row = self._db._conn.execute(
            f"SELECT last_polled_at FROM {self.cursor_table} WHERE {self._cursor_org_col} = ?",
            (org,),
        ).fetchone()
        if not row:
            return True
        last = _parse_iso(row["last_polled_at"])
        if not last:
            return True
        return last < _hours_ago(interval_hours)

    def _upsert_cursor(
        self,
        org: str,
        etag: str | None,
        last_event_id: str | None,
        last_polled_at: str,
    ) -> None:
        """Upsert the poll cursor for this org (common columns only).

        Subclasses with extra cursor columns (e.g. GitLabMonitor.last_project_id)
        should override this method.
        """
        col = self._cursor_org_col
        self._db._conn.execute(
            f"""
            INSERT INTO {self.cursor_table} ({col}, etag, last_event_id, last_polled_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT({col}) DO UPDATE SET
                etag           = excluded.etag,
                last_event_id  = excluded.last_event_id,
                last_polled_at = excluded.last_polled_at
            """,
            (org, etag, last_event_id, last_polled_at),
        )
        self._db._conn.commit()

    # ------------------------------------------------------------------ #
    # Signal storage (shared)                                             #
    # ------------------------------------------------------------------ #

    def _merge_source_signals(self, company_id: int, new_signals: list[dict]) -> int:
        """Replace all signals for this source; preserve signals from other sources."""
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

        kept = [s for s in existing if s.get("source") != self.source_name]
        merged = kept + new_signals

        self._db._conn.execute(
            "UPDATE companies SET risk_signals = ? WHERE id = ?",
            (json.dumps(merged), company_id),
        )
        self._db._conn.commit()
        return len(new_signals)

    # ------------------------------------------------------------------ #
    # Shared helpers                                                       #
    # ------------------------------------------------------------------ #

    def _load_candidate_skills(self) -> list[str]:
        try:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.skills:
                return profile.skills
        except Exception as exc:
            logger.debug("Could not load candidate skills: %s", exc)
        return []

    def _monitor_config(self):
        """Return the monitor-specific config block (e.g. config.github_monitor)."""
        return getattr(self._config, f"{self.source_name}_monitor")

    def _seed_new_orgs(self, token: str, candidate_skills: list[str]) -> int:
        """Discover and seed new company stubs from VCS search. Override in subclasses.

        Default is a no-op — returns 0.  Subclasses that implement seeding
        (GitLabMonitor._seed_orgs_from_gitlab, etc.) override this.
        """
        return 0

    # ------------------------------------------------------------------ #
    # Abstract — VCS-specific implementations required                    #
    # ------------------------------------------------------------------ #

    @abstractmethod
    def _probe_org_by_slug(self, token: str, slugs: list[str]) -> str | None:
        """Probe candidate slugs against the VCS API. Return the matching slug or None."""

    @abstractmethod
    def _search_org(self, token: str, company_name: str) -> str | None:
        """Search the VCS API for an org matching company_name. Return slug or None."""

    @abstractmethod
    def _poll_org(self, token: str, org: str) -> list[dict]:
        """Fetch new activity for the org. Update the cursor. Return raw event dicts."""

    @abstractmethod
    def _classify_events(self, events: list[dict], candidate_skills: list[str]) -> list[dict]:
        """Map raw events to risk_signal dicts. All signals must include source=self.source_name."""

    @abstractmethod
    def _headers(self, token: str) -> dict:
        """Return HTTP headers for authenticated API calls."""

    @abstractmethod
    def _is_enabled(self) -> bool:
        """Return True if this monitor is enabled in config."""

    @abstractmethod
    def _get_token(self) -> str | None:
        """Return the API token from CredentialsStore, or None if not set."""
