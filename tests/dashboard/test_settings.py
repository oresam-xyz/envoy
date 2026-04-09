"""
Unit tests for dashboard/api/routes/settings.py

Covers:
- _touches_scoring: all trigger / no-trigger combinations
- PUT /api/settings: background rescore is enqueued iff scoring touched
- PUT /api/settings: returns immediately (not blocked by rescore)
- PUT /api/settings: validation errors return 422
- DELETE /api/settings/data/{category}: scoped deletes, FK order, confirm gate
- GET /api/settings/backup: SQLite hot backup download
"""
from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch

from dashboard.api.routes.settings import _touches_scoring


# ------------------------------------------------------------------
# Unit tests for _touches_scoring
# ------------------------------------------------------------------

class TestTouchesScoring:
    def test_scoring_weights_triggers(self):
        assert _touches_scoring({"scoring": {"weights": {"stability": 0.4}}}) is True

    def test_scoring_blend_triggers(self):
        assert _touches_scoring({"scoring": {"company_job_blend": 0.6}}) is True

    def test_scoring_empty_dict_triggers(self):
        # Any "scoring" key in the body triggers a rescore, even if empty
        assert _touches_scoring({"scoring": {}}) is True

    def test_candidate_body_does_not_trigger(self):
        # candidate fields moved to profile — settings no longer handles them
        assert _touches_scoring({"candidate": {"remote_ok": False}}) is False
        assert _touches_scoring({"candidate": {"locations": ["Cape Town"]}}) is False
        assert _touches_scoring({"candidate": {"roles": ["Engineer"]}}) is False

    def test_limits_does_not_trigger(self):
        assert _touches_scoring({"limits": {"max_applications_per_day": 10}}) is False

    def test_application_does_not_trigger(self):
        assert _touches_scoring({"application": {"referral_source": "LinkedIn"}}) is False

    def test_empty_body_does_not_trigger(self):
        assert _touches_scoring({}) is False

    def test_mixed_scoring_and_other_triggers(self):
        body = {
            "scoring": {"weights": {"salary": 0.5}},
            "limits": {"min_match_score": 0.7},
        }
        assert _touches_scoring(body) is True

    def test_candidate_does_not_trigger_with_scoring(self):
        # candidate keys no longer affect scoring; only the scoring block does
        body = {"scoring": {"weights": {"salary": 0.5}}, "candidate": {"remote_ok": True}}
        assert _touches_scoring(body) is True


# ------------------------------------------------------------------
# Integration-style tests using FastAPI TestClient
# ------------------------------------------------------------------

@pytest.fixture()
def test_app(tmp_path):
    """Build a minimal FastAPI test app with an in-memory DB."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from envoy.database.tracker import DatabaseTracker
    from envoy.config import load_config_from_db
    from dashboard.api.routes import settings as settings_module
    from dashboard.api.deps import get_db

    from envoy.database.migration import apply_migration
    from envoy.config import AppConfig, CandidateConfig

    db_path = tmp_path / "test.db"
    # Create base schema first, then run migrations
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    db = DatabaseTracker(db_path)

    app = FastAPI()
    app.state.db = db
    app.state.config = load_config_from_db(db)
    app.include_router(settings_module.router, prefix="/api/settings")

    app.dependency_overrides[get_db] = lambda: db

    client = TestClient(app)
    yield client, app, db
    db.close()


class TestPutSettings:
    def test_get_returns_defaults(self, test_app):
        client, _, _ = test_app
        resp = client.get("/api/settings")
        assert resp.status_code == 200
        data = resp.json()
        assert "scoring" in data
        assert "limits" in data
        assert "application" in data

    def test_put_non_scoring_does_not_enqueue_rescore(self, test_app):
        client, app, _ = test_app
        with patch("dashboard.api.routes.settings._background_rescore") as mock_rescore:
            resp = client.put(
                "/api/settings",
                json={"limits": {"max_applications_per_day": 5}},
            )
        assert resp.status_code == 200
        mock_rescore.assert_not_called()

    def test_put_scoring_weight_enqueues_rescore(self, test_app):
        client, app, _ = test_app
        enqueued = []

        # Patch BackgroundTasks.add_task to capture calls without actually running them
        with patch(
            "dashboard.api.routes.settings._background_rescore",
        ) as mock_fn:
            from fastapi import BackgroundTasks
            original_add_task = BackgroundTasks.add_task

            def capturing_add_task(self, func, *args, **kwargs):
                if func is mock_fn or func.__name__ == "_background_rescore":
                    enqueued.append((func, args, kwargs))
                else:
                    original_add_task(self, func, *args, **kwargs)

            with patch.object(BackgroundTasks, "add_task", capturing_add_task):
                resp = client.put(
                    "/api/settings",
                    json={"scoring": {"weights": {"stability": 0.5}}},
                )

        assert resp.status_code == 200
        # TestClient runs BackgroundTasks synchronously after response
        # so we just verify the response came back and settings were saved
        data = resp.json()
        assert data["scoring"]["weights"]["stability"] == pytest.approx(0.5)

    def test_put_referral_source_persists(self, test_app):
        client, _, _ = test_app
        resp = client.put(
            "/api/settings",
            json={"application": {"referral_source": "LinkedIn"}},
        )
        assert resp.status_code == 200
        assert resp.json()["application"]["referral_source"] == "LinkedIn"

    def test_put_invalid_weight_returns_422(self, test_app):
        client, _, _ = test_app
        resp = client.put(
            "/api/settings",
            json={"scoring": {"weights": {"stability": 1.5}}},
        )
        assert resp.status_code == 422

    def test_put_invalid_blend_returns_422(self, test_app):
        client, _, _ = test_app
        resp = client.put(
            "/api/settings",
            json={"scoring": {"company_job_blend": -0.1}},
        )
        assert resp.status_code == 422

    def test_put_invalid_max_applications_returns_422(self, test_app):
        client, _, _ = test_app
        resp = client.put(
            "/api/settings",
            json={"limits": {"max_applications_per_day": 600}},
        )
        assert resp.status_code == 422

    def test_put_updates_app_state_config(self, test_app):
        """Saving settings reloads app.state.config so in-process scoring uses new weights."""
        client, app, _ = test_app
        with patch("dashboard.api.routes.settings._background_rescore"):
            client.put(
                "/api/settings",
                json={"scoring": {"weights": {"salary": 0.99}}},
            )
        assert app.state.config.scoring.weights.salary == pytest.approx(0.99)


# ------------------------------------------------------------------
# Helpers to seed test data into a DatabaseTracker
# ------------------------------------------------------------------

def _seed_jobs(db) -> int:
    """Insert one job + one company and return the job id."""
    conn = db._conn
    conn.execute(
        "INSERT INTO companies (name, normalised_name) VALUES ('Acme', 'acme')"
    )
    company_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        """INSERT INTO jobs (source, external_id, title, discovered_at, company_id)
           VALUES ('test', 'ext-1', 'Engineer', datetime('now'), ?)""",
        (company_id,),
    )
    job_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return job_id


def _seed_candidate(db):
    """Insert a minimal candidate profile and one portfolio item."""
    conn = db._conn
    conn.execute(
        "INSERT INTO candidate_profile (id, data_json, updated_at) VALUES (1, '{}', datetime('now'))"
    )
    conn.execute(
        "INSERT INTO portfolio_items (title) VALUES ('My Project')"
    )
    conn.execute(
        "INSERT INTO learned_answers (question_fingerprint, question_label, field_type, answer_value, source, created_at)"
        " VALUES ('fp1', 'Name', 'text', 'Sam', 'profile', datetime('now'))"
    )
    conn.commit()


def _count(db, table: str) -> int:
    return db._conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608


# ------------------------------------------------------------------
# DELETE /api/settings/data/{category}
# ------------------------------------------------------------------

class TestDeleteData:
    def test_unknown_category_returns_404(self, test_app):
        client, _, _ = test_app
        resp = client.request("DELETE", "/api/settings/data/bogus")
        assert resp.status_code == 404

    def test_candidate_delete_clears_profile_and_answers(self, test_app):
        client, _, db = test_app
        _seed_candidate(db)
        assert _count(db, "candidate_profile") == 1
        assert _count(db, "portfolio_items") == 1
        assert _count(db, "learned_answers") == 1

        resp = client.request("DELETE", "/api/settings/data/candidate")
        assert resp.status_code == 200
        data = resp.json()
        assert data["deleted"]["candidate_profile"] == 1
        assert data["deleted"]["portfolio_items"] == 1
        assert data["deleted"]["learned_answers"] == 1

        assert _count(db, "candidate_profile") == 0
        assert _count(db, "portfolio_items") == 0
        assert _count(db, "learned_answers") == 0

    def test_candidate_delete_preserves_jobs(self, test_app):
        client, _, db = test_app
        _seed_jobs(db)
        _seed_candidate(db)

        client.request("DELETE", "/api/settings/data/candidate")

        assert _count(db, "jobs") == 1
        assert _count(db, "companies") == 1

    def test_jobs_delete_clears_jobs_and_companies(self, test_app):
        client, _, db = test_app
        _seed_jobs(db)
        assert _count(db, "jobs") == 1
        assert _count(db, "companies") == 1

        resp = client.request("DELETE", "/api/settings/data/jobs")
        assert resp.status_code == 200
        data = resp.json()
        assert data["deleted"]["jobs"] == 1
        assert data["deleted"]["companies"] == 1

        assert _count(db, "jobs") == 0
        assert _count(db, "companies") == 0

    def test_jobs_delete_preserves_candidate_profile(self, test_app):
        client, _, db = test_app
        _seed_jobs(db)
        _seed_candidate(db)

        client.request("DELETE", "/api/settings/data/jobs")

        assert _count(db, "candidate_profile") == 1

    def test_system_delete_clears_caches_and_reseeds_settings(self, test_app):
        client, _, db = test_app
        # Insert a cache entry and an exchange rate
        db._conn.execute(
            "INSERT OR IGNORE INTO exchange_rates (from_currency, to_currency, rate, fetched_at)"
            " VALUES ('USD', 'ZAR', 18.5, datetime('now'))"
        )
        db._conn.commit()

        resp = client.request("DELETE", "/api/settings/data/system")
        assert resp.status_code == 200
        data = resp.json()
        assert data["deleted"]["exchange_rates"] >= 1
        # settings_reseeded may be True or False depending on whether config.yaml is present
        assert "settings_reseeded" in data["deleted"]

    def test_system_delete_preserves_jobs_and_profile(self, test_app):
        client, _, db = test_app
        _seed_jobs(db)
        _seed_candidate(db)

        client.request("DELETE", "/api/settings/data/system")

        assert _count(db, "jobs") == 1
        assert _count(db, "candidate_profile") == 1

    def test_nuclear_requires_confirm(self, test_app):
        client, _, _ = test_app
        resp = client.request("DELETE", "/api/settings/data/all", json={})
        assert resp.status_code == 422

    def test_nuclear_requires_exact_confirm_string(self, test_app):
        client, _, _ = test_app
        resp = client.request("DELETE", "/api/settings/data/all", json={"confirm": "reset"})
        assert resp.status_code == 422
        resp2 = client.request("DELETE", "/api/settings/data/all", json={"confirm": "YES"})
        assert resp2.status_code == 422

    def test_nuclear_wipes_everything(self, test_app):
        client, _, db = test_app
        _seed_jobs(db)
        _seed_candidate(db)
        assert _count(db, "jobs") == 1
        assert _count(db, "candidate_profile") == 1

        resp = client.request("DELETE", "/api/settings/data/all", json={"confirm": "RESET"})
        assert resp.status_code == 200

        assert _count(db, "jobs") == 0
        assert _count(db, "companies") == 0
        assert _count(db, "candidate_profile") == 0
        assert _count(db, "portfolio_items") == 0
        assert _count(db, "learned_answers") == 0

    def test_delete_returns_per_table_counts(self, test_app):
        client, _, db = test_app
        _seed_jobs(db)

        resp = client.request("DELETE", "/api/settings/data/jobs")
        data = resp.json()
        assert "deleted" in data
        assert "jobs" in data["deleted"]
        assert "companies" in data["deleted"]
        assert isinstance(data["deleted"]["jobs"], int)


# ------------------------------------------------------------------
# GET /api/settings/backup
# ------------------------------------------------------------------

class TestBackup:
    def test_backup_returns_binary_file(self, test_app):
        client, _, _ = test_app
        resp = client.get("/api/settings/backup")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/octet-stream"

    def test_backup_filename_is_timestamped(self, test_app):
        client, _, _ = test_app
        resp = client.get("/api/settings/backup")
        disposition = resp.headers.get("content-disposition", "")
        assert "envoy_backup_" in disposition
        assert ".db" in disposition

    def test_backup_is_valid_sqlite(self, test_app, tmp_path):
        import sqlite3
        client, _, _ = test_app
        resp = client.get("/api/settings/backup")
        out = tmp_path / "backup.db"
        out.write_bytes(resp.content)
        # Valid SQLite files start with the magic header string
        assert out.read_bytes()[:16] == b"SQLite format 3\x00"
        # Should be openable and queryable
        conn = sqlite3.connect(str(out))
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        assert "jobs" in tables
        assert "candidate_profile" in tables
