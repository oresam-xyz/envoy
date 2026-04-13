from __future__ import annotations
import json
import sqlite3
from typing import TYPE_CHECKING

from envoy.database._utils import _now


class _PlatformMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    # ------------------------------------------------------------------
    # Platform slug resolver
    # ------------------------------------------------------------------

    def get_platform_categories(self, platform: str) -> list[dict]:
        """Return all cached categories for a platform, or [] if none."""
        rows = self._conn.execute(
            "SELECT slug, label, category, fetched_at FROM platform_categories WHERE platform = ?",
            (platform,),
        ).fetchall()
        return [
            {
                "slug": row["slug"],
                "label": row["label"],
                "category": row["category"],
                "fetched_at": row["fetched_at"],
            }
            for row in rows
        ]

    def save_platform_categories(self, platform: str, categories: list[dict]) -> None:
        """Replace all cached categories for a platform atomically."""
        now = _now()
        self._conn.execute(
            "DELETE FROM platform_categories WHERE platform = ?", (platform,)
        )
        self._conn.executemany(
            "INSERT INTO platform_categories (platform, slug, label, category, fetched_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (platform, c["slug"], c["label"], c.get("category"), now)
                for c in categories
            ],
        )
        self._conn.commit()

    def get_slug_selection(self, platform: str, candidate_hash: str) -> list[str] | None:
        """Return cached selected slugs for (platform, candidate_hash), or None."""
        row = self._conn.execute(
            "SELECT slugs_json FROM platform_slug_selections "
            "WHERE platform = ? AND candidate_hash = ?",
            (platform, candidate_hash),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["slugs_json"])

    def save_slug_selection(
        self, platform: str, candidate_hash: str, slugs: list[str]
    ) -> None:
        """Persist the LLM-selected slugs for (platform, candidate_hash)."""
        self._conn.execute(
            "INSERT OR REPLACE INTO platform_slug_selections "
            "(platform, candidate_hash, slugs_json, cached_at) VALUES (?, ?, ?, ?)",
            (platform, candidate_hash, json.dumps(slugs), _now()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Freelance platform bid budgets
    # ------------------------------------------------------------------

    def get_bid_budget(self, platform: str) -> dict | None:
        """Return the current bid budget for a freelance platform.

        Auto-resets the period if ``period_start + period_days <= today`` so
        the orchestrator always sees a fresh count at the start of a new cycle.

        Returns None if the platform has no budget row (not bid-limited or
        migration not yet applied).
        """
        import datetime as _dt

        row = self._conn.execute(
            "SELECT * FROM platform_bid_budgets WHERE platform = ?",
            (platform,),
        ).fetchone()
        if row is None:
            return None

        row = dict(row)
        period_start = _dt.date.fromisoformat(row["period_start"])
        today = _dt.date.today()
        if (today - period_start).days >= row["period_days"]:
            # Period has rolled over — refill the budget.
            new_remaining = row["proposals_per_period"]
            new_start = today.isoformat()
            self._conn.execute(
                "UPDATE platform_bid_budgets "
                "SET proposals_remaining = ?, period_start = ?, updated_at = ? "
                "WHERE platform = ?",
                (new_remaining, new_start, _now(), platform),
            )
            self._conn.commit()
            row["proposals_remaining"] = new_remaining
            row["period_start"] = new_start

        return row

    def set_bid_budget(
        self,
        platform: str,
        *,
        proposals_remaining: int | None = None,
        proposals_per_period: int | None = None,
        period_days: int | None = None,
        reset_period: bool = False,
    ) -> None:
        """Upsert a platform's bid budget. Called from the settings API.

        Only the supplied keyword arguments are updated; others are left
        unchanged. ``reset_period=True`` sets ``period_start`` to today so the
        countdown restarts.
        """
        import datetime as _dt

        existing = self._conn.execute(
            "SELECT * FROM platform_bid_budgets WHERE platform = ?",
            (platform,),
        ).fetchone()

        today = _dt.date.today().isoformat()
        now = _now()

        if existing is None:
            from envoy.database.migration import _PLATFORM_BID_DEFAULTS
            defaults = _PLATFORM_BID_DEFAULTS.get(platform, {"proposals_per_period": 5, "period_days": 30})
            self._conn.execute(
                "INSERT INTO platform_bid_budgets "
                "(platform, proposals_remaining, proposals_per_period, period_days, period_start, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    platform,
                    proposals_remaining if proposals_remaining is not None else defaults["proposals_per_period"],
                    proposals_per_period if proposals_per_period is not None else defaults["proposals_per_period"],
                    period_days if period_days is not None else defaults["period_days"],
                    today,
                    now,
                ),
            )
        else:
            row = dict(existing)
            new_remaining = proposals_remaining if proposals_remaining is not None else row["proposals_remaining"]
            new_per_period = proposals_per_period if proposals_per_period is not None else row["proposals_per_period"]
            new_days = period_days if period_days is not None else row["period_days"]
            new_start = today if reset_period else row["period_start"]
            self._conn.execute(
                "UPDATE platform_bid_budgets "
                "SET proposals_remaining = ?, proposals_per_period = ?, "
                "period_days = ?, period_start = ?, updated_at = ? "
                "WHERE platform = ?",
                (new_remaining, new_per_period, new_days, new_start, now, platform),
            )

        self._conn.commit()

    def decrement_bid(self, platform: str) -> None:
        """Subtract one proposal from the remaining count for a platform.

        The count floors at 0 — never goes negative.
        """
        self._conn.execute(
            "UPDATE platform_bid_budgets "
            "SET proposals_remaining = MAX(0, proposals_remaining - 1), "
            "updated_at = ? "
            "WHERE platform = ?",
            (_now(), platform),
        )
        self._conn.commit()

    def get_all_bid_budgets(self) -> list[dict]:
        """Return all platform bid budget rows ordered by platform name."""
        rows = self._conn.execute(
            "SELECT * FROM platform_bid_budgets ORDER BY platform"
        ).fetchall()
        return [dict(r) for r in rows]
