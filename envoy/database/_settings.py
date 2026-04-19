from __future__ import annotations
import json
import sqlite3
from typing import TYPE_CHECKING

from envoy.database._utils import _now

if TYPE_CHECKING:
    pass


class _SettingsMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    def get_settings(self) -> dict:
        """Return all settings as {key: parsed_value}."""
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        result = {}
        for row in rows:
            if not row["value"]:
                continue
            try:
                result[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                pass  # corrupt row — skip rather than crash the whole pipeline
        return result

    def get_setting(self, key: str, default=None):
        """Return a single setting value (JSON-decoded), or *default* if not found."""
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if not row or not row["value"]:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return default

    def set_setting(self, key: str, value) -> None:
        """Upsert a single setting. value is JSON-encoded before storage."""
        now = _now()
        self._conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps(value), now),
        )
        self._conn.commit()

    def seed_settings_from_config(self, config: "AppConfig") -> None:  # type: ignore[name-defined]
        """Seed dashboard-tunable settings to DB using INSERT OR IGNORE.

        Only seeds the keys that the dashboard Settings UI can read and write:
        scoring weights, limits, and source toggles. Everything else (board
        operational params, LLM, browser, enrichment, etc.) lives in config.yaml
        and is never stored in the DB.

        Existing user-changed values are never overwritten.
        """
        now = _now()
        seeds: list[tuple[str, str]] = []

        def _add(key: str, value) -> None:
            seeds.append((key, json.dumps(value)))

        # Scoring
        _add("scoring.company_job_blend",    config.scoring.company_job_blend)
        _add("scoring.weights.stability",    config.scoring.weights.stability)
        _add("scoring.weights.culture",      config.scoring.weights.culture)
        _add("scoring.weights.compensation", config.scoring.weights.compensation)
        _add("scoring.weights.funding",      config.scoring.weights.funding)
        _add("scoring.weights.salary",       config.scoring.weights.salary)
        _add("scoring.weights.recency",      config.scoring.weights.recency)
        _add("scoring.weights.remote",           config.scoring.weights.remote)
        _add("scoring.weights.interview_weight", config.scoring.weights.interview_weight)
        _add("scoring.weights.role_fit",         config.scoring.weights.role_fit)
        _add("scoring.weights.rate_vs_market",       config.scoring.weights.rate_vs_market)
        _add("scoring.weights.contract_length_score", config.scoring.weights.contract_length_score)
        _add("scoring.weights.extension_likelihood",  config.scoring.weights.extension_likelihood)
        _add("scoring.weights.ir35_penalty",          config.scoring.weights.ir35_penalty)
        _add("scoring.weights.client_type",           config.scoring.weights.client_type)
        _add("scoring.weights.interview_weight",      config.scoring.weights.interview_weight)

        # Limits
        _add("limits.max_applications_per_day",    config.limits.max_applications_per_day)
        _add("limits.min_match_score",             config.limits.min_match_score)
        _add("limits.max_per_company",             config.limits.max_per_company)
        _add("limits.submission_delay_min_seconds", config.limits.submission_delay_min_seconds)
        _add("limits.submission_delay_max_seconds", config.limits.submission_delay_max_seconds)
        _add("limits.auto_submit_enabled",          config.limits.auto_submit_enabled)

        # Source toggles
        _add("discovery.sources.remotive",            config.discovery.sources.remotive)
        _add("discovery.sources.hn_who_is_hiring",    config.discovery.sources.hn_who_is_hiring)
        _add("discovery.sources.greenhouse",          config.discovery.sources.greenhouse)
        _add("discovery.sources.lever",               config.discovery.sources.lever)
        _add("discovery.sources.mock_board",          config.discovery.sources.mock_board)
        _add("discovery.sources.smartrecruiters",     config.discovery.sources.smartrecruiters)
        _add("discovery.sources.careerjunction",      config.discovery.sources.careerjunction)
        _add("discovery.sources.pnet",                config.discovery.sources.pnet)
        _add("discovery.sources.executive_placements", config.discovery.sources.executive_placements)
        _add("discovery.sources.emerge",              config.discovery.sources.emerge)
        _add("discovery.sources.hire_resolve",        config.discovery.sources.hire_resolve)
        _add("discovery.sources.jobspresso",          config.discovery.sources.jobspresso)
        _add("discovery.sources.peopleperhour",       config.discovery.sources.peopleperhour)
        _add("discovery.sources.freelancer",          config.discovery.sources.freelancer)
        _add("discovery.sources.twine",               config.discovery.sources.twine)
        _add("discovery.sources.truelancer",          config.discovery.sources.truelancer)
        _add("discovery.sources.upwork",              config.discovery.sources.upwork)
        _add("discovery.sources.jobicy",              config.discovery.sources.jobicy)
        _add("discovery.sources.working_nomads",      config.discovery.sources.working_nomads)
        _add("discovery.sources.arc_dev",             config.discovery.sources.arc_dev)
        _add("discovery.sources.indeed",              config.discovery.sources.indeed)
        _add("discovery.sources.hitmarker",           config.discovery.sources.hitmarker)

        # Email alert adapter toggles + classifier settings
        _add("email.alert_adapters.careerjunction_alert",    config.email.alert_adapters_careerjunction_alert)
        _add("email.alert_adapters.executiveplacements_alert", config.email.alert_adapters_executiveplacements_alert)
        _add("email.alert_adapters.fiverr_alert",            config.email.alert_adapters_fiverr_alert)
        _add("email.alert_adapters.freelancer_alert",        config.email.alert_adapters_freelancer_alert)
        _add("email.alert_adapters.twine_alert",             config.email.alert_adapters_twine_alert)
        _add("email.alert_adapters.generic_alert",           config.email.alert_adapters_generic_alert)
        _add("email.classifier.confidence_threshold",        config.email.classifier_confidence_threshold)
        _add("email.classifier.llm_fallback",                config.email.classifier_llm_fallback)

        # GitHub monitor
        _add("github_monitor.enabled",                       config.github_monitor.enabled)
        _add("github_monitor.seed_enabled",                  config.github_monitor.seed_enabled)

        # GitLab monitor
        _add("gitlab_monitor.enabled",                       config.gitlab_monitor.enabled)
        _add("gitlab_monitor.seed_enabled",                  config.gitlab_monitor.seed_enabled)

        # Proactive outreach
        _add("outreach.enabled",                             config.outreach.enabled)
        _add("outreach.collaboration_enabled",               config.outreach.collaboration_enabled)

        # Source health auto-suppression
        _add("scoring.source_auto_disable",                  config.scoring.source_auto_disable)

        # LLM business hours
        _add("llm.business_hours_suppress",      config.llm.business_hours_suppress)
        _add("llm.business_hours_start",         config.llm.business_hours_start)
        _add("llm.business_hours_end",           config.llm.business_hours_end)
        _add("llm.business_hours_weekdays_only", config.llm.business_hours_weekdays_only)

        self._conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            [(k, v, now) for k, v in seeds],
        )
        self._conn.commit()
