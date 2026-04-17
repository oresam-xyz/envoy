from __future__ import annotations
import json
import sqlite3
from typing import TYPE_CHECKING

from envoy.database._utils import _now


class _CacheMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    # ------------------------------------------------------------------
    # Location compatibility cache
    # ------------------------------------------------------------------

    def get_location_compat(self, job_location: str, candidate_hash: str) -> bool | None:
        """Return cached compatibility result, or None if not yet cached."""
        row = self._conn.execute(
            "SELECT compatible FROM location_compat_cache "
            "WHERE job_location = ? AND candidate_hash = ?",
            (job_location, candidate_hash),
        ).fetchone()
        return bool(row["compatible"]) if row is not None else None

    def save_location_compat(self, entries: list[tuple[str, str, bool]]) -> None:
        """Persist (job_location, candidate_hash, compatible) tuples."""
        now = _now()
        self._conn.executemany(
            "INSERT OR REPLACE INTO location_compat_cache "
            "(job_location, candidate_hash, compatible, cached_at) VALUES (?, ?, ?, ?)",
            [(loc, h, int(compat), now) for loc, h, compat in entries],
        )
        self._conn.commit()

    def clear_location_compat_cache(self) -> None:
        """Delete all cached LLM location compatibility results."""
        self._conn.execute("DELETE FROM location_compat_cache")
        self._conn.commit()

    # ------------------------------------------------------------------
    # Exchange rates
    # ------------------------------------------------------------------

    def get_exchange_rate(
        self, from_currency: str, to_currency: str
    ) -> tuple[float, str] | None:
        """Return (rate, fetched_at ISO string) or None if not cached."""
        row = self._conn.execute(
            "SELECT rate, fetched_at FROM exchange_rates "
            "WHERE from_currency = ? AND to_currency = ?",
            (from_currency.upper(), to_currency.upper()),
        ).fetchone()
        return (row["rate"], row["fetched_at"]) if row else None

    def save_exchange_rate(
        self, from_currency: str, to_currency: str, rate: float
    ) -> None:
        """Upsert an exchange rate, updating fetched_at to now."""
        self._conn.execute(
            """
            INSERT INTO exchange_rates (from_currency, to_currency, rate, fetched_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(from_currency, to_currency) DO UPDATE SET
                rate       = excluded.rate,
                fetched_at = excluded.fetched_at
            """,
            (from_currency.upper(), to_currency.upper(), rate, _now()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Salary floor conversions
    # ------------------------------------------------------------------

    def get_salary_floor_conversions(self) -> dict[str, tuple[float, str]]:
        """Return {target_currency: (converted_amount, computed_at ISO string)}."""
        rows = self._conn.execute(
            "SELECT target_currency, converted_amount, computed_at "
            "FROM salary_floor_conversions"
        ).fetchall()
        return {r["target_currency"]: (r["converted_amount"], r["computed_at"]) for r in rows}

    def save_salary_floor_conversions(self, conversions: dict[str, float]) -> None:
        """Upsert {target_currency: amount}, stamping computed_at to now."""
        now = _now()
        for currency, amount in conversions.items():
            self._conn.execute(
                """
                INSERT INTO salary_floor_conversions
                    (target_currency, converted_amount, computed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(target_currency) DO UPDATE SET
                    converted_amount = excluded.converted_amount,
                    computed_at      = excluded.computed_at
                """,
                (currency.upper(), amount, now),
            )
        self._conn.commit()

    def get_distinct_job_currencies(self) -> list[str]:
        """Return all distinct non-null currency codes found in the jobs table."""
        rows = self._conn.execute(
            "SELECT DISTINCT salary_currency FROM jobs WHERE salary_currency IS NOT NULL"
        ).fetchall()
        return [r["salary_currency"].upper() for r in rows if r["salary_currency"]]

    def clear_salary_floor_conversions(self) -> None:
        """Delete all stored floor conversions (called when salary_currency changes)."""
        self._conn.execute("DELETE FROM salary_floor_conversions")
        self._conn.commit()

    # ------------------------------------------------------------------
    # Orchestrator run status
    # ------------------------------------------------------------------

    def mark_interrupted_runs(self) -> int:
        """Mark any 'running' orchestrator_runs rows as 'interrupted'.

        Called at dashboard startup. Background tasks die with the uvicorn
        process, so any 'running' row left over from a previous process is
        guaranteed stale. For standalone daemon runs, the daemon will
        overwrite the row with 'completed'/'failed' when it finishes.

        Returns the number of rows updated.
        """
        try:
            cur = self._conn.execute(
                "UPDATE orchestrator_runs SET status='interrupted', completed_at=datetime('now') "
                "WHERE status='running'"
            )
            self._conn.commit()
            return cur.rowcount
        except Exception:
            return 0

    def get_orchestrator_status(self) -> dict:
        """Return current and recent orchestrator run info for the pipeline view."""
        def _parse(row) -> dict | None:
            if row is None:
                return None
            d = dict(row)
            for field in ("summary_json", "stage_timings_json", "errors_json", "steps_json"):
                raw = d.pop(field, None)
                key = field.replace("_json", "")
                if raw:
                    try:
                        d[key] = json.loads(raw)
                    except Exception:
                        d[key] = None
                else:
                    d[key] = None
            return d

        all_running = self._conn.execute(
            "SELECT * FROM orchestrator_runs WHERE status='running' "
            "ORDER BY started_at DESC"
        ).fetchall()
        current = all_running[0] if all_running else None

        last_done = self._conn.execute(
            "SELECT * FROM orchestrator_runs WHERE status IN ('completed','failed') "
            "ORDER BY completed_at DESC LIMIT 1"
        ).fetchone()

        recent = self._conn.execute(
            "SELECT id, started_at, completed_at, status, errors_json, summary_json, stage_timings_json "
            "FROM orchestrator_runs ORDER BY started_at DESC LIMIT 20"
        ).fetchall()

        parsed_current = _parse(current)

        # Live stats: count jobs actually written to DB since this run started
        live_stats: dict | None = None
        if parsed_current:
            run_start = parsed_current.get("started_at")
            if run_start:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM jobs WHERE discovered_at >= ?",
                    (run_start,),
                ).fetchone()
                if row:
                    live_stats = {
                        "discovered": row["cnt"],
                        "new": row["cnt"],
                    }

        return {
            "is_running": current is not None,
            "current": parsed_current,
            "active_runs": [_parse(dict(r)) for r in all_running],
            "last_completed": _parse(last_done),
            "recent_runs": [_parse(dict(r)) for r in recent],
            "live_stats": live_stats,
        }
