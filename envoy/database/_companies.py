from __future__ import annotations
import json
import sqlite3
from typing import TYPE_CHECKING


class _CompaniesMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    def upsert_company(self, company_data: dict) -> int:
        """Insert or update a company record. Returns the company id.

        company_data must include 'name' and 'normalised_name'. The 'id' key
        is ignored (caller should exclude it via model_dump(exclude={'id'})).

        When domain is not None, conflicts on the UNIQUE domain constraint
        trigger an update of all non-key fields.

        When domain is None but normalised_name is non-empty, we check for an
        existing row by normalised_name first and UPDATE it in-place rather than
        inserting. This prevents duplicate rows for recruiter placeholder companies
        (e.g. "Hire Resolve") that appear across many jobs with no discoverable domain.
        """
        data = {k: v for k, v in company_data.items() if k != "id"}

        # Serialise list/dict fields to JSON strings
        for key in ("aliases", "investors", "data_sources", "risk_signals"):
            val = data.get(key)
            if val is not None and not isinstance(val, str):
                data[key] = json.dumps(val)
        if "raw_json" in data and not isinstance(data["raw_json"], str):
            data["raw_json"] = json.dumps(data.get("raw_json") or {})

        # Coerce booleans to integers for SQLite
        for key in ("layoff_flag", "blacklisted", "previously_applied"):
            if key in data and isinstance(data[key], bool):
                data[key] = int(data[key])

        # When domain is absent, use normalised_name to prevent duplicate rows.
        # SQLite treats each NULL as distinct for UNIQUE constraints, so the
        # ON CONFLICT(domain) clause never fires — we must check manually.
        normalised = data.get("normalised_name")
        if not data.get("domain") and normalised:
            existing = self._conn.execute(
                "SELECT id FROM companies WHERE normalised_name = ? ORDER BY id ASC LIMIT 1",
                (normalised,),
            ).fetchone()
            if existing:
                update_cols = [c for c in data if c not in ("name", "normalised_name", "domain")]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    self._conn.execute(
                        f"UPDATE companies SET {set_clause} WHERE id = ?",
                        [data[c] for c in update_cols] + [existing["id"]],
                    )
                    self._conn.commit()
                return existing["id"]

        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in ("name", "normalised_name", "domain"))
        sql = (
            f"INSERT INTO companies ({', '.join(cols)}) VALUES ({placeholders})"
            f" ON CONFLICT(domain) DO UPDATE SET {updates}"
        )
        cur = self._conn.execute(sql, list(data.values()))
        self._conn.commit()
        if cur.lastrowid:
            return cur.lastrowid
        # lastrowid is 0 on a no-op upsert — fetch the existing id
        domain = data.get("domain")
        if domain:
            row = self._conn.execute(
                "SELECT id FROM companies WHERE domain = ?", (domain,)
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT id FROM companies WHERE normalised_name = ? ORDER BY id ASC LIMIT 1",
                (normalised,),
            ).fetchone()
        return row["id"]

    def get_company_by_domain(self, domain: str) -> sqlite3.Row | None:
        """Return the company row matching domain, or None."""
        return self._conn.execute(
            "SELECT * FROM companies WHERE domain = ?", (domain,)
        ).fetchone()

    def get_company_by_normalised_name(self, normalised_name: str) -> sqlite3.Row | None:
        """Return the first company row matching normalised_name, or None."""
        return self._conn.execute(
            "SELECT * FROM companies WHERE normalised_name = ? ORDER BY id ASC LIMIT 1",
            (normalised_name,),
        ).fetchone()

    def log_enrichment_run(
        self,
        company_id: int,
        provider: str,
        success: bool,
        signals_found: int | None = None,
        fields_updated: list[str] | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        """Append one row to company_enrichment_history for a completed provider run."""
        self._conn.execute(
            """
            INSERT INTO company_enrichment_history
                (company_id, provider, success, signals_found, fields_updated, error, duration_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                provider,
                int(success),
                signals_found,
                json.dumps(fields_updated) if fields_updated is not None else None,
                error,
                duration_ms,
            ),
        )
        self._conn.commit()

    def get_enrichment_history(self, company_id: int) -> list[sqlite3.Row]:
        """Return all enrichment history rows for a company, newest first."""
        return self._conn.execute(
            "SELECT * FROM company_enrichment_history "
            "WHERE company_id = ? ORDER BY ran_at DESC",
            (company_id,),
        ).fetchall()

    def get_companies_needing_contact(self, source: str) -> list[sqlite3.Row]:
        """Companies with ≥1 job from the given source but no recruiter_email set."""
        return self._conn.execute(
            """
            SELECT DISTINCT c.*
            FROM companies c
            JOIN jobs j ON j.company_id = c.id
            WHERE j.source = ?
              AND (c.recruiter_email IS NULL OR c.recruiter_email = '')
            """,
            (source,),
        ).fetchall()

    def get_companies_with_board_token(self, ats_type: str) -> list[dict]:
        """Return [{name, board_token}] for all companies with a stored board token.

        Board tokens are written by update_company_board_token() when any adapter
        surfaces a job whose apply_url is classified as Greenhouse or Lever.
        """
        key = f"{ats_type}_slug"
        rows = self._conn.execute(
            "SELECT name, raw_json FROM companies WHERE raw_json IS NOT NULL"
        ).fetchall()
        result: list[dict] = []
        for row in rows:
            try:
                raw = json.loads(row["raw_json"])
                token = raw.get(key)
                if token:
                    result.append({"name": row["name"], "board_token": token})
            except (ValueError, TypeError):
                pass
        return result

    def update_company_board_token(
        self, company_id: int, ats_type: str, board_token: str
    ) -> None:
        """Merge ``{ats_type}_slug`` into the company's raw_json field.

        For example, a Greenhouse URL with slug "stripe" results in
        ``raw_json["greenhouse_slug"] = "stripe"`` without touching other keys.
        """
        row = self._conn.execute(
            "SELECT raw_json FROM companies WHERE id = ?", (company_id,)
        ).fetchone()
        raw: dict = json.loads(row["raw_json"]) if row and row["raw_json"] else {}
        raw[f"{ats_type}_slug"] = board_token
        self._conn.execute(
            "UPDATE companies SET raw_json = ? WHERE id = ?",
            (json.dumps(raw), company_id),
        )
        self._conn.commit()

    def update_company_match_score(self, company_id: int, score: float) -> None:
        """Raise company_match_score to *score* if it is the highest seen so far."""
        self._conn.execute(
            "UPDATE companies SET company_match_score = MAX(COALESCE(company_match_score, 0.0), ?) WHERE id=?",
            (score, company_id),
        )
        self._conn.commit()

    def get_wellfound_slug(self, search_term: str) -> str | None:
        """Return the cached Wellfound role slug for a search term, or None."""
        try:
            row = self._conn.execute(
                "SELECT slug FROM wellfound_role_slugs WHERE search_term = ?",
                (search_term.lower(),),
            ).fetchone()
            return row["slug"] if row else None
        except Exception:
            return None

    def set_wellfound_slug(self, search_term: str, slug: str) -> None:
        """Cache a Wellfound role slug for a search term."""
        try:
            self._conn.execute(
                """INSERT INTO wellfound_role_slugs (search_term, slug, cached_at)
                   VALUES (?, ?, datetime('now'))
                   ON CONFLICT(search_term) DO UPDATE SET slug = excluded.slug,
                       cached_at = datetime('now')""",
                (search_term.lower(), slug),
            )
            self._conn.commit()
        except Exception:
            pass
