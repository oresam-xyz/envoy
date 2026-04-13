from __future__ import annotations
import json
import sqlite3
from typing import TYPE_CHECKING

from envoy.database._utils import _now


class _CandidateMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    def load_candidate_profile(self) -> dict | None:
        """Return the stored candidate profile as a dict, or None if not set."""
        row = self._conn.execute(
            "SELECT data_json FROM candidate_profile WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["data_json"])

    def save_candidate_profile(self, data: dict) -> None:
        """Upsert the single candidate profile row."""
        now = _now()
        self._conn.execute(
            """
            INSERT INTO candidate_profile (id, data_json, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json,
                                          updated_at = excluded.updated_at
            """,
            (json.dumps(data), now),
        )
        self._conn.commit()

    def load_resume_structured(self) -> dict | None:
        """Return the stored structured resume as a dict, or None if not extracted."""
        row = self._conn.execute(
            "SELECT resume_structured_json FROM candidate_profile WHERE id = 1"
        ).fetchone()
        if row is None or not row["resume_structured_json"]:
            return None
        return json.loads(row["resume_structured_json"])

    def save_resume_structured(self, data: dict) -> None:
        """Persist the structured resume JSON. Profile row must already exist."""
        self._conn.execute(
            "UPDATE candidate_profile SET resume_structured_json = ?, updated_at = ? WHERE id = 1",
            (json.dumps(data), _now()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Phase 3b: Portfolio items
    # ------------------------------------------------------------------

    def get_portfolio_items(self) -> list[sqlite3.Row]:
        """Return all portfolio items ordered by display_order, then id."""
        return self._conn.execute(
            "SELECT * FROM portfolio_items ORDER BY display_order ASC, id ASC"
        ).fetchall()

    def upsert_portfolio_item(self, item: dict) -> int:
        """Insert or update a portfolio item. Returns the row id."""
        now = _now()
        data = dict(item)
        # JSON-encode list fields
        for field in ("tech_stack",):
            val = data.get(field)
            if val is not None and not isinstance(val, str):
                data[field] = json.dumps(val)

        if "id" in data and data["id"] is not None:
            item_id = data.pop("id")
            sets = ", ".join(f"{k} = ?" for k in data)
            self._conn.execute(
                f"UPDATE portfolio_items SET {sets}, updated_at = ? WHERE id = ?",
                list(data.values()) + [now, item_id],
            )
            self._conn.commit()
            return item_id
        else:
            data.pop("id", None)
            cols = list(data.keys())
            placeholders = ", ".join("?" for _ in cols)
            cur = self._conn.execute(
                f"INSERT INTO portfolio_items ({', '.join(cols)}) VALUES ({placeholders})",
                list(data.values()),
            )
            self._conn.commit()
            return cur.lastrowid

    def delete_portfolio_item(self, item_id: int) -> None:
        """Delete a portfolio item by id."""
        self._conn.execute("DELETE FROM portfolio_items WHERE id = ?", (item_id,))
        self._conn.commit()

    def reorder_portfolio_items(self, ordered_ids: list[int]) -> None:
        """Set display_order for each id based on its position in ordered_ids."""
        for pos, item_id in enumerate(ordered_ids):
            self._conn.execute(
                "UPDATE portfolio_items SET display_order = ? WHERE id = ?",
                (pos, item_id),
            )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Learned answers
    # ------------------------------------------------------------------

    def save_learned_answer(
        self,
        fingerprint: str,
        label: str,
        field_type: str,
        value: str,
        application_id: int | None,
        source: str,
    ) -> None:
        """Upsert a learned answer keyed by question fingerprint."""
        self._conn.execute(
            """
            INSERT INTO learned_answers
                (question_fingerprint, question_label, field_type,
                 answer_value, application_id, source)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(question_fingerprint) DO UPDATE SET
                question_label  = excluded.question_label,
                field_type      = excluded.field_type,
                answer_value    = excluded.answer_value,
                application_id  = excluded.application_id,
                source          = excluded.source,
                created_at      = datetime('now')
            """,
            (fingerprint, label, field_type, value, application_id, source),
        )
        self._conn.commit()

    def get_learned_answer(self, fingerprint: str) -> dict | None:
        """Return the learned answer row for a fingerprint, or None."""
        row = self._conn.execute(
            "SELECT * FROM learned_answers WHERE question_fingerprint = ?",
            (fingerprint,),
        ).fetchone()
        return dict(row) if row else None
