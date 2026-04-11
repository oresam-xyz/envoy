"""
GitLab Org Monitor.

Polls two GitLab API endpoints per company org:
  - /api/v4/groups/{group}/events  (member join/leave, ETag-cached)
  - /api/v4/groups/{group}/projects (new repos, cursor by project ID)

Signals are tagged ``"source": "gitlab"`` and merge cleanly with
``"source": "github"`` and ``"source": "web_search"`` signals in the same
company.risk_signals JSON list.  The LLM scorer reads risk_signals without
any changes required.

Extends BaseVCSMonitor (envoy/vcs/base.py) with GitLab-specific API calls.

Credential: CredentialsStore key ``gitlab_token``
(PAT with read_api scope — https://gitlab.com/-/profile/personal_access_tokens).
If absent the monitor exits immediately as a no-op.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from envoy.vcs.base import (
    BaseVCSMonitor,
    _TECH_KEYWORDS,
    _now_iso,
    _name_to_slug,
    _parse_iso,
)

logger = logging.getLogger("envoy.gitlab.monitor")

_GITLAB_API = "https://gitlab.com/api/v4"
_REQUEST_TIMEOUT = 15
_USER_AGENT = "envoy-job-agent/1.0"


class GitLabMonitor(BaseVCSMonitor):
    """Monitor GitLab group activity for companies in the DB.

    Called once per orchestrator cycle; enforces its own 24h poll cadence
    internally via the ``gitlab_events_cursor`` table so it is safe to call
    on every cycle.
    """

    source_name = "gitlab"
    org_col = "gitlab_org"
    org_checked_col = "gitlab_org_checked_at"
    cursor_table = "gitlab_events_cursor"

    # ------------------------------------------------------------------
    # Org discovery
    # ------------------------------------------------------------------

    def _probe_org_by_slug(self, token: str, slugs: list[str]) -> str | None:
        """GET /api/v4/groups/{slug} — accept if the response has an id field."""
        headers = self._headers(token)
        for slug in slugs:
            try:
                resp = httpx.get(
                    f"{_GITLAB_API}/groups/{slug}",
                    headers=headers,
                    timeout=_REQUEST_TIMEOUT,
                )
                if resp.status_code == 200 and resp.json().get("id"):
                    return slug
                elif resp.status_code == 404:
                    continue
                else:
                    logger.debug("GitLab probe %s returned %d", slug, resp.status_code)
            except Exception as exc:
                logger.debug("GitLab probe %s failed: %s", slug, exc)
        return None

    def _search_org(self, token: str, company_name: str) -> str | None:
        """GET /api/v4/groups?search={name} — accept first result with path overlap."""
        try:
            resp = httpx.get(
                f"{_GITLAB_API}/groups",
                params={
                    "search": company_name,
                    "top_level_only": "true",
                    "per_page": 5,
                },
                headers=self._headers(token),
                timeout=_REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                return None

            items = resp.json()
            if not items:
                return None

            name_slug = _name_to_slug(company_name)
            for item in items:
                path = (item.get("path") or "").lower()
                if len(name_slug) >= 4 and (name_slug[:4] in path or path[:4] in name_slug):
                    return item["path"]

        except Exception as exc:
            logger.debug("GitLab search for %r failed: %s", company_name, exc)

        return None

    # ------------------------------------------------------------------
    # Event polling
    # ------------------------------------------------------------------

    def _poll_org(self, token: str, org: str) -> list[dict]:
        """Fetch member events + new projects; return normalised event dicts.

        Returns a mixed list of dicts:
          - {"_gl_event": <raw event dict>}   — from the events endpoint
          - {"_gl_project": <raw project dict>} — from the projects endpoint
        """
        cursor_row = self._db._conn.execute(
            "SELECT etag, last_event_id, last_project_id "
            "FROM gitlab_events_cursor WHERE gitlab_org = ?",
            (org,),
        ).fetchone()

        now_iso = _now_iso()
        results: list[dict] = []

        # --- Events endpoint (member join / leave) ---
        event_headers = self._headers(token)
        if cursor_row and cursor_row["etag"]:
            event_headers["If-None-Match"] = cursor_row["etag"]

        last_event_id = cursor_row["last_event_id"] if cursor_row else None
        new_etag: str | None = None
        newest_event_id: str | None = None

        try:
            resp = httpx.get(
                f"{_GITLAB_API}/groups/{org}/events",
                params={"per_page": 100},
                headers=event_headers,
                timeout=_REQUEST_TIMEOUT,
            )
            if resp.status_code == 200:
                new_etag = resp.headers.get("ETag")
                for event in resp.json():
                    event_id = str(event.get("id", ""))
                    if not newest_event_id:
                        newest_event_id = event_id
                    if last_event_id and event_id <= last_event_id:
                        break
                    results.append({"_gl_event": event})
            elif resp.status_code == 304:
                pass  # Nothing new on the events endpoint; still poll projects
            elif resp.status_code == 404:
                logger.info(
                    "GitLab group %r not found — clearing cached org", org,
                    extra={"phase": "gitlab_monitor", "action": "org_not_found"},
                )
                self._db._conn.execute(
                    "UPDATE companies SET gitlab_org = '', gitlab_org_checked_at = ? "
                    "WHERE gitlab_org = ?",
                    (now_iso, org),
                )
                self._db._conn.commit()
                return []
            else:
                logger.warning(
                    "Unexpected status %d polling GitLab group %r", resp.status_code, org,
                    extra={"phase": "gitlab_monitor", "action": "poll_error"},
                )
        except Exception as exc:
            logger.warning(
                "Failed to fetch GitLab events for group %r: %s", org, exc,
                extra={"phase": "gitlab_monitor", "action": "poll_error"},
            )

        # --- Projects endpoint (new repos, ordered by ID desc) ---
        last_project_id = cursor_row["last_project_id"] if cursor_row else None
        newest_project_id: int | None = None

        try:
            resp = httpx.get(
                f"{_GITLAB_API}/groups/{org}/projects",
                params={"order_by": "id", "sort": "desc", "per_page": 20},
                headers=self._headers(token),
                timeout=_REQUEST_TIMEOUT,
            )
            if resp.status_code == 200:
                for project in resp.json():
                    pid = project.get("id")
                    if pid is None:
                        continue
                    if newest_project_id is None:
                        newest_project_id = pid
                    if last_project_id and pid <= last_project_id:
                        break
                    results.append({"_gl_project": project})
        except Exception as exc:
            logger.debug("GitLab projects fetch for group %r failed: %s", org, exc)

        # Update cursor (overriding base to handle last_project_id)
        self._upsert_cursor(
            org,
            new_etag or (cursor_row["etag"] if cursor_row else None),
            newest_event_id or last_event_id,
            now_iso,
            newest_project_id or last_project_id,
        )
        return results

    def _upsert_cursor(
        self,
        org: str,
        etag: str | None,
        last_event_id: str | None,
        last_polled_at: str,
        last_project_id: int | None = None,
    ) -> None:
        """Override base to also persist last_project_id in gitlab_events_cursor."""
        self._db._conn.execute(
            """
            INSERT INTO gitlab_events_cursor
                (gitlab_org, etag, last_event_id, last_project_id, last_polled_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(gitlab_org) DO UPDATE SET
                etag            = excluded.etag,
                last_event_id   = excluded.last_event_id,
                last_project_id = excluded.last_project_id,
                last_polled_at  = excluded.last_polled_at
            """,
            (org, etag, last_event_id, last_project_id, last_polled_at),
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
        """Map normalised GitLab event dicts to risk_signal dicts tagged source='gitlab'."""
        skill_set = {s.lower() for s in candidate_skills}
        signals: list[dict] = []
        for item in events:
            if "_gl_event" in item:
                sig = self._classify_member_event(item["_gl_event"])
            else:
                sig = self._classify_project(item["_gl_project"], skill_set)
            if sig:
                signals.append(sig)
        return signals

    def _classify_member_event(self, event: dict) -> dict | None:
        action = event.get("action_name", "")
        date = (event.get("created_at") or "")[:10]

        if action == "joined":
            return {
                "label": "Engineering team member added",
                "valence": "positive",
                "severity": "low",
                "date": date,
                "confidence": 0.75,
                "source": "gitlab",
            }
        elif action in ("left", "expired"):
            return {
                "label": "Engineering team member removed",
                "valence": "negative",
                "severity": "low",
                "date": date,
                "confidence": 0.70,
                "source": "gitlab",
            }
        return None

    def _classify_project(self, project: dict, skill_set: set[str]) -> dict | None:
        name = (project.get("name") or "").lower()
        desc = (project.get("description") or "").lower()
        topics = " ".join(project.get("topics") or []).lower()
        combined = f"{name} {desc} {topics}"
        date = (project.get("created_at") or "")[:10]
        display_name = project.get("name") or project.get("path", "")

        matched_skill = next((s for s in skill_set if s and s in combined), None)
        if matched_skill:
            return {
                "label": f"New {matched_skill} project created: {display_name}",
                "valence": "positive",
                "severity": "medium",
                "date": date,
                "confidence": 0.85,
                "source": "gitlab",
            }

        matched_tech = next((kw for kw in _TECH_KEYWORDS if kw in combined), None)
        if matched_tech:
            return {
                "label": f"New tech project created: {display_name}",
                "valence": "positive",
                "severity": "low",
                "date": date,
                "confidence": 0.72,
                "source": "gitlab",
            }

        return None

    # ------------------------------------------------------------------
    # Org metadata backfill
    # ------------------------------------------------------------------

    def _on_org_discovered(self, company_id: int, org: str, token: str) -> None:
        """Fetch group metadata and backfill description/domain if currently unset."""
        try:
            resp = httpx.get(
                f"{_GITLAB_API}/groups/{org}",
                headers=self._headers(token),
                timeout=_REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                return
            data = resp.json()
        except Exception as exc:
            logger.debug("GitLab metadata fetch for %r failed: %s", org, exc)
            return

        row = self._db._conn.execute(
            "SELECT description, domain FROM companies WHERE id = ?", (company_id,)
        ).fetchone()
        if not row:
            return

        updates: dict[str, str] = {}

        # Backfill description if the company has none.
        # (web_url is always https://gitlab.com/path — not useful for domain backfill)
        gl_desc = (data.get("description") or "").strip()
        if gl_desc and not (row["description"] or "").strip():
            updates["description"] = gl_desc

        if updates:
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            self._db._conn.execute(
                f"UPDATE companies SET {set_clause} WHERE id = ?",
                (*updates.values(), company_id),
            )
            self._db._conn.commit()
            logger.debug(
                "Backfilled company %d from GitLab org %r: %s",
                company_id, org, list(updates.keys()),
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _headers(self, token: str) -> dict:
        return {
            "Authorization": f"Bearer {token}",
            "User-Agent": _USER_AGENT,
        }

    # ------------------------------------------------------------------
    # Org search seeding
    # ------------------------------------------------------------------

    # Map candidate skill names to GitLab's programming_language filter values.
    _SKILL_TO_GL_LANGUAGE: dict[str, str] = {
        "python": "Python", "typescript": "TypeScript", "javascript": "JavaScript",
        "go": "Go", "golang": "Go", "rust": "Rust", "kotlin": "Kotlin",
        "java": "Java", "swift": "Swift", "ruby": "Ruby", "php": "PHP",
        "scala": "Scala", "elixir": "Elixir", "dart": "Dart",
        "flutter": "Dart", "haskell": "Haskell", "c#": "C#", "dotnet": "C#",
    }

    def _seed_orgs_from_gitlab(self, token: str, candidate_skills: list[str]) -> int:
        """Discover new company orgs via GitLab project search and seed DB stubs.

        Queries projects by candidate tech stack languages, collects unique group
        namespaces, fetches group details, and creates company records with
        ``gitlab_org`` pre-set so they enter the polling loop without needing
        separate org discovery.

        Returns the count of new stubs created.  Respects ``seed_interval_days``
        gate stored in settings so it only runs once per week by default.
        """
        cfg = self._config.gitlab_monitor

        # Interval gate
        try:
            settings = self._db.get_settings()
            last_seeded_str = settings.get("gitlab_monitor.last_seeded_at")
            if last_seeded_str:
                last_seeded = _parse_iso(str(last_seeded_str))
                if last_seeded:
                    elapsed_days = (datetime.now(timezone.utc) - last_seeded).days
                    if elapsed_days < cfg.seed_interval_days:
                        logger.debug(
                            "GitLab org seeding: last run %d days ago (interval %d) — skipping",
                            elapsed_days, cfg.seed_interval_days,
                        )
                        return 0
        except Exception as exc:
            logger.debug("Could not read gitlab_monitor.last_seeded_at: %s", exc)

        # Map candidate skills to GitLab language filter values (top 5 unique)
        languages: list[str] = []
        seen_langs: set[str] = set()
        for skill in candidate_skills:
            lang = self._SKILL_TO_GL_LANGUAGE.get(skill.lower())
            if lang and lang not in seen_langs:
                seen_langs.add(lang)
                languages.append(lang)
            if len(languages) >= 5:
                break

        if not languages:
            logger.debug("GitLab org seeding: no candidate skills map to GitLab languages")
            self._db.set_setting("gitlab_monitor.last_seeded_at", _now_iso())
            return 0

        # Load existing tracked orgs to skip them
        try:
            existing_rows = self._db._conn.execute(
                "SELECT gitlab_org FROM companies WHERE gitlab_org IS NOT NULL AND gitlab_org != ''"
            ).fetchall()
            existing_orgs: set[str] = {r["gitlab_org"] for r in existing_rows}
        except Exception:
            existing_orgs = set()

        headers = self._headers(token)
        candidate_orgs: list[str] = []
        seen_candidates: set[str] = set()

        for language in languages:
            try:
                resp = httpx.get(
                    f"{_GITLAB_API}/projects",
                    params={
                        "with_programming_language": language,
                        "order_by": "last_activity_at",
                        "sort": "desc",
                        "per_page": 100,
                        "visibility": "public",
                    },
                    headers=headers,
                    timeout=_REQUEST_TIMEOUT,
                )
                if resp.status_code == 429:
                    logger.warning(
                        "GitLab search rate-limited during seeding — stopping early",
                        extra={"phase": "gitlab_monitor", "action": "seed_rate_limited"},
                    )
                    break
                if resp.status_code == 200:
                    for item in resp.json():
                        ns = item.get("namespace", {})
                        if ns.get("kind") == "group":
                            path = ns.get("full_path", "")
                            if path and path not in seen_candidates and path not in existing_orgs:
                                seen_candidates.add(path)
                                candidate_orgs.append(path)
            except Exception as exc:
                logger.debug("GitLab project search for language %r failed: %s", language, exc)

        if not candidate_orgs:
            logger.debug("GitLab org seeding: no new candidate orgs found")
            self._db.set_setting("gitlab_monitor.last_seeded_at", _now_iso())
            return 0

        try:
            from envoy.discovery.dedup import normalise_company_name
        except ImportError:
            import re
            def normalise_company_name(n: str) -> str:  # type: ignore[misc]
                return re.sub(r"\s+", " ", n.strip().lower())

        new_count = 0
        for org_path in candidate_orgs:
            if new_count >= cfg.seed_max_new_orgs:
                break
            try:
                resp = httpx.get(
                    f"{_GITLAB_API}/groups/{org_path}",
                    headers=headers,
                    timeout=_REQUEST_TIMEOUT,
                )
                if resp.status_code != 200:
                    continue
                org_data = resp.json()

                # Skip groups with too few projects.
                # GitLab embeds up to 100 projects inline in the group response;
                # projects_count is not returned without the &statistics=true param
                # which requires extra permissions.  Using the inline list is sufficient.
                project_count = len(org_data.get("projects") or [])
                if project_count < cfg.seed_min_repos:
                    continue

                name = org_data.get("name") or org_path
                description = (org_data.get("description") or "").strip() or None
                # web_url is always https://gitlab.com/path — not a useful company domain
                domain = None

                company_id = self._db.upsert_company({
                    "name": name,
                    "normalised_name": normalise_company_name(name),
                    "domain": domain,
                    "description": description,
                })
                self._db._conn.execute(
                    "UPDATE companies SET gitlab_org = ?, gitlab_org_checked_at = ? WHERE id = ?",
                    (org_path, _now_iso(), company_id),
                )
                self._db._conn.commit()

                new_count += 1
                logger.info(
                    "Seeded company stub from GitLab: %r (org=%r)",
                    name, org_path,
                    extra={"phase": "gitlab_monitor", "action": "org_seeded"},
                )
            except Exception as exc:
                logger.debug("Failed to seed GitLab org %r: %s", org_path, exc)

        try:
            self._db.set_setting("gitlab_monitor.last_seeded_at", _now_iso())
        except Exception as exc:
            logger.debug("Could not update gitlab_monitor.last_seeded_at: %s", exc)

        logger.info(
            "GitLab org seeding complete: %d new company stubs",
            new_count,
            extra={"phase": "gitlab_monitor", "action": "seeding_complete", "seeded": new_count},
        )
        return new_count

    def _seed_new_orgs(self, token: str, candidate_skills: list[str]) -> int:
        return self._seed_orgs_from_gitlab(token, candidate_skills)

    def _is_enabled(self) -> bool:
        return self._config.gitlab_monitor.enabled

    def _get_token(self) -> str | None:
        if not self._creds:
            return None
        try:
            return self._creds.get("gitlab_token") or None
        except Exception:
            return None
