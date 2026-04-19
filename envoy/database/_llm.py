from __future__ import annotations
import sqlite3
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
