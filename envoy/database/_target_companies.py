"""DB mixin for the target_companies table.

target_companies stores user-pinned companies to monitor for open positions.
Each row has an ats_type ('greenhouse', 'lever', 'smartrecruiters') and an
ats_token (the board slug / org id) that secondary discovery adapters use to
fetch jobs from that ATS.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from envoy.database._utils import _now

if TYPE_CHECKING:
    pass  # _conn provided by DatabaseTracker at runtime


class _TargetCompaniesMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get_target_companies(self) -> list[sqlite3.Row]:
        """Return all target_companies rows ordered by name."""
        return self._conn.execute(
            "SELECT * FROM target_companies ORDER BY name ASC"
        ).fetchall()

    def get_target_company(self, company_id: int) -> sqlite3.Row | None:
        """Return a single row by id, or None if not found."""
        return self._conn.execute(
            "SELECT * FROM target_companies WHERE id = ?", (company_id,)
        ).fetchone()

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def create_target_company(
        self,
        name: str,
        domain: str | None = None,
        careers_url: str | None = None,
        ats_type: str | None = None,
        ats_token: str | None = None,
        enabled: bool = True,
    ) -> int:
        """Insert a new target company row. Returns the new row id."""
        cur = self._conn.execute(
            """
            INSERT INTO target_companies
                (name, domain, careers_url, ats_type, ats_token, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (name, domain, careers_url, ats_type, ats_token, int(enabled), _now()),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def update_target_company(self, company_id: int, **fields: object) -> bool:
        """Update one or more columns on a target company row.

        Accepted keyword arguments: name, domain, careers_url, ats_type,
        ats_token, enabled.  Returns True if the row existed, False otherwise.
        """
        allowed = {"name", "domain", "careers_url", "ats_type", "ats_token", "enabled"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return bool(self.get_target_company(company_id))

        # Coerce enabled to int if a bool was passed
        if "enabled" in updates:
            updates["enabled"] = int(bool(updates["enabled"]))

        set_clause = ", ".join(f"{col} = ?" for col in updates)
        values = list(updates.values()) + [company_id]
        cur = self._conn.execute(
            f"UPDATE target_companies SET {set_clause} WHERE id = ?", values
        )
        self._conn.commit()
        return cur.rowcount > 0

    def delete_target_company(self, company_id: int) -> bool:
        """Delete a target company row. Returns True if it existed."""
        cur = self._conn.execute(
            "DELETE FROM target_companies WHERE id = ?", (company_id,)
        )
        self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Adapter integration
    # ------------------------------------------------------------------

    def get_target_company_tokens(self, ats_type: str) -> list[dict]:
        """Return [{name, board_token}] for enabled rows matching ats_type.

        Mirrors the dict shape returned by get_companies_with_board_token() so
        secondary discovery adapters can merge both sources without special-casing.
        """
        rows = self._conn.execute(
            """
            SELECT name, ats_token AS board_token
            FROM target_companies
            WHERE ats_type = ?
              AND ats_token IS NOT NULL
              AND enabled = 1
            ORDER BY name ASC
            """,
            (ats_type,),
        ).fetchall()
        return [{"name": row["name"], "board_token": row["board_token"]} for row in rows]
