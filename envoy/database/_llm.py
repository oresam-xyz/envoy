from __future__ import annotations
import json
import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from envoy.database._utils import _now


class _LLMMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    # ------------------------------------------------------------------
    # LLM score cache
    # ------------------------------------------------------------------

    def get_llm_score_cache(self, job_id: int, candidate_hash: str) -> tuple[float, str] | None:
        """Return (adjustment, reasoning) from cache, or None if not cached."""
        row = self._conn.execute(
            "SELECT adjustment, reasoning FROM llm_score_cache "
            "WHERE job_id = ? AND candidate_hash = ?",
            (job_id, candidate_hash),
        ).fetchone()
        return (row["adjustment"], row["reasoning"] or "") if row is not None else None

    def save_llm_score_cache(self, entries: list[tuple[int, str, float, str]]) -> None:
        """Persist (job_id, candidate_hash, adjustment, reasoning) tuples."""
        now = _now()
        self._conn.executemany(
            "INSERT OR REPLACE INTO llm_score_cache "
            "(job_id, candidate_hash, adjustment, reasoning, cached_at) VALUES (?, ?, ?, ?, ?)",
            [(job_id, h, adj, reason, now) for job_id, h, adj, reason in entries],
        )
        self._conn.commit()

    def clear_llm_score_cache(self) -> None:
        """Delete all cached LLM fit score results."""
        self._conn.execute("DELETE FROM llm_score_cache")
        self._conn.commit()

    # ------------------------------------------------------------------
    # LLM usage tracking
    # ------------------------------------------------------------------

    def record_llm_usage(self, model: str, input_tokens: int, output_tokens: int, calls: int) -> None:
        """Upsert today's token usage for the given model (accumulated, not reset)."""
        today = datetime.now(timezone.utc).date().isoformat()
        self._conn.execute(
            """
            INSERT INTO llm_usage_log (date, model, input_tokens, output_tokens, call_count, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, model) DO UPDATE SET
                input_tokens  = input_tokens  + excluded.input_tokens,
                output_tokens = output_tokens + excluded.output_tokens,
                call_count    = call_count    + excluded.call_count,
                updated_at    = excluded.updated_at
            """,
            (today, model, input_tokens, output_tokens, calls, _now()),
        )
        self._conn.commit()

    def get_llm_cost_summary(self) -> dict:
        """Return token usage aggregated as today / this month / all-time + last 30 days."""
        # Model-aware pricing ($ per token). Fallback to historical Claude Haiku rates
        # so existing rows in llm_usage_log still display a cost estimate.
        _MODEL_PRICES: dict[str, tuple[float, float]] = {
            "llama-3.3-70b-versatile": (0.59 / 1_000_000, 0.79 / 1_000_000),
        }
        _DEFAULT_IN  = 0.80 / 1_000_000  # Claude Haiku (historical rows)
        _DEFAULT_OUT = 4.00 / 1_000_000

        today = datetime.now(timezone.utc).date().isoformat()
        month = today[:7]  # "YYYY-MM"

        try:
            rows = self._conn.execute(
                "SELECT date, model, input_tokens, output_tokens, call_count "
                "FROM llm_usage_log ORDER BY date DESC"
            ).fetchall()
        except Exception:
            rows = []

        def _cost(i: int, o: int, model: str = "") -> float:
            in_price, out_price = _MODEL_PRICES.get(model, (_DEFAULT_IN, _DEFAULT_OUT))
            return round(i * in_price + o * out_price, 4)

        def _agg(subset) -> dict:
            i = sum(r["input_tokens"]  for r in subset)
            o = sum(r["output_tokens"] for r in subset)
            c = sum(r["call_count"]    for r in subset)
            cost = sum(_cost(r["input_tokens"], r["output_tokens"], r["model"] or "") for r in subset)
            return {"input_tokens": i, "output_tokens": o, "calls": c, "cost_usd": round(cost, 4)}

        return {
            "today":      _agg([r for r in rows if r["date"] == today]),
            "this_month": _agg([r for r in rows if r["date"].startswith(month)]),
            "all_time":   _agg(rows),
            "daily": [
                {
                    "date":     r["date"],
                    "calls":    r["call_count"],
                    "cost_usd": _cost(r["input_tokens"], r["output_tokens"], r["model"] or ""),
                }
                for r in rows[:30]
            ],
        }

    # ------------------------------------------------------------------
    # LLM task queue (credits exhaustion)
    # ------------------------------------------------------------------

    def enqueue_llm_task(
        self,
        task_type: str,
        job_id: int | None = None,
        application_id: int | None = None,
        error_message: str | None = None,
    ) -> int:
        """Record an LLM task that could not be completed due to credits exhaustion.

        task_type examples: 'llm_fit', 'cv_tailoring', 'cover_letter',
        'answer_generation', 'web_signals', 'outreach_draft'.

        Returns the new row id.
        """
        now = _now()
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO llm_task_queue
                (task_type, job_id, application_id, status, error_message, created_at)
            VALUES (?, ?, ?, 'pending', ?, ?)
            """,
            (task_type, job_id, application_id, error_message, now),
        )
        self._conn.commit()
        return cur.lastrowid

    def get_llm_queue(self, status: str = "pending") -> list[dict]:
        """Return queued LLM tasks, joined with job title/company for display."""
        rows = self._conn.execute(
            """
            SELECT q.*,
                   j.title       AS job_title,
                   j.company     AS job_company,
                   j.source      AS job_source
            FROM llm_task_queue q
            LEFT JOIN jobs j ON q.job_id = j.id
            WHERE q.status = ?
            ORDER BY q.created_at DESC
            LIMIT 200
            """,
            (status,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_llm_queue_count(self) -> int:
        """Return count of pending LLM queue items."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM llm_task_queue WHERE status = 'pending'"
        ).fetchone()
        return row["n"] if row else 0

    def mark_llm_task_completed(self, task_id: int) -> None:
        """Mark a single queue item as completed."""
        self._conn.execute(
            "UPDATE llm_task_queue SET status = 'completed', processed_at = ? WHERE id = ?",
            (_now(), task_id),
        )
        self._conn.commit()

    def clear_llm_queue(self) -> int:
        """Delete all pending queue items. Returns count deleted."""
        cur = self._conn.execute(
            "DELETE FROM llm_task_queue WHERE status = 'pending'"
        )
        self._conn.commit()
        return cur.rowcount
