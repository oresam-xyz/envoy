"""
Tests for the target_companies feature.

Covers:
  - _TargetCompaniesMixin DB methods (in-memory SQLite)
  - GreenhouseAdapter._get_slugs() merging organic + pinned tokens
  - GreenhouseAdapter.fetch() producing correct external_ids for Anthropic + Mozilla
  - /api/target-companies CRUD endpoints
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig, DiscoverySourcesConfig
from envoy.discovery.adapters.greenhouse import GreenhouseAdapter


# ── Fixtures / helpers ────────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path):
    from envoy.database.migration import apply_migration, apply_llm_queue_migration
    from envoy.database.tracker import DatabaseTracker

    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path=db_path).close()  # create base _DDL schema
    apply_migration(db_path)
    apply_llm_queue_migration(db_path)        # chains → apply_target_companies_migration
    tracker = DatabaseTracker(db_path=db_path)
    yield tracker
    tracker.close()


def make_config() -> AppConfig:
    return AppConfig(
        candidate=CandidateConfig(role_types=["Engineer"], locations=["Remote"]),
        discovery=DiscoveryConfig(sources=DiscoverySourcesConfig(greenhouse=True)),
    )


def make_mock_db(organic: list[dict], pinned: list[dict]) -> MagicMock:
    """Return a mock DatabaseTracker pre-configured with organic + pinned token lists."""
    db = MagicMock()
    db.get_companies_with_board_token.return_value = organic
    db.get_target_company_tokens.return_value = pinned
    # Fingerprint check: return None so the adapter always processes jobs
    db.get_setting.return_value = None
    return db


def make_greenhouse_job(job_id: int = 1, title: str = "Engineer") -> dict:
    return {
        "id": job_id,
        "title": title,
        "location": {"name": "Remote"},
        "updated_at": "2026-04-01T00:00:00Z",
        "departments": [],
        "absolute_url": f"https://boards.greenhouse.io/test/jobs/{job_id}",
        "content": "",
    }


def make_gh_response(jobs: list[dict]) -> dict:
    return {"jobs": jobs, "meta": {"total": len(jobs)}}


# ── _TargetCompaniesMixin tests ───────────────────────────────────────────────


class TestTargetCompaniesMixin:

    def test_create_returns_id(self, db):
        company_id = db.create_target_company("Anthropic", domain="anthropic.com")
        assert isinstance(company_id, int)
        assert company_id > 0

    def test_get_returns_row(self, db):
        cid = db.create_target_company(
            "Anthropic",
            domain="anthropic.com",
            ats_type="greenhouse",
            ats_token="anthropic",
        )
        row = db.get_target_company(cid)
        assert row is not None
        assert row["name"] == "Anthropic"
        assert row["domain"] == "anthropic.com"
        assert row["ats_type"] == "greenhouse"
        assert row["ats_token"] == "anthropic"
        assert row["enabled"] == 1

    def test_get_missing_returns_none(self, db):
        assert db.get_target_company(9999) is None

    def test_get_all_returns_sorted(self, db):
        db.create_target_company("Mozilla", ats_type="greenhouse", ats_token="mozilla")
        db.create_target_company("Anthropic", ats_type="greenhouse", ats_token="anthropic")
        rows = db.get_target_companies()
        assert [r["name"] for r in rows] == ["Anthropic", "Mozilla"]

    def test_update_changes_fields(self, db):
        cid = db.create_target_company("Acme")
        changed = db.update_target_company(cid, ats_type="lever", ats_token="acme-co")
        assert changed is True
        row = db.get_target_company(cid)
        assert row["ats_type"] == "lever"
        assert row["ats_token"] == "acme-co"

    def test_update_missing_returns_false(self, db):
        assert db.update_target_company(9999, ats_type="greenhouse") is False

    def test_delete_existing_returns_true(self, db):
        cid = db.create_target_company("To Delete")
        assert db.delete_target_company(cid) is True
        assert db.get_target_company(cid) is None

    def test_delete_missing_returns_false(self, db):
        assert db.delete_target_company(9999) is False

    def test_get_target_company_tokens_filters_by_ats_type(self, db):
        db.create_target_company("Anthropic", ats_type="greenhouse", ats_token="anthropic")
        db.create_target_company("Mozilla", ats_type="greenhouse", ats_token="mozilla")
        db.create_target_company("Sourcegraph", ats_type="lever", ats_token="sourcegraph")

        gh_tokens = db.get_target_company_tokens("greenhouse")
        lv_tokens = db.get_target_company_tokens("lever")

        assert len(gh_tokens) == 2
        assert {t["board_token"] for t in gh_tokens} == {"anthropic", "mozilla"}
        assert len(lv_tokens) == 1
        assert lv_tokens[0]["board_token"] == "sourcegraph"

    def test_get_target_company_tokens_excludes_disabled(self, db):
        db.create_target_company("Anthropic", ats_type="greenhouse", ats_token="anthropic", enabled=True)
        db.create_target_company("Mozilla", ats_type="greenhouse", ats_token="mozilla", enabled=False)

        tokens = db.get_target_company_tokens("greenhouse")
        assert len(tokens) == 1
        assert tokens[0]["board_token"] == "anthropic"

    def test_get_target_company_tokens_excludes_null_token(self, db):
        db.create_target_company("Unresolved", ats_type="greenhouse", ats_token=None)
        tokens = db.get_target_company_tokens("greenhouse")
        assert tokens == []

    def test_get_target_company_tokens_dict_shape(self, db):
        db.create_target_company("Anthropic", ats_type="greenhouse", ats_token="anthropic")
        tokens = db.get_target_company_tokens("greenhouse")
        assert set(tokens[0].keys()) == {"name", "board_token"}
        assert tokens[0]["name"] == "Anthropic"
        assert tokens[0]["board_token"] == "anthropic"


# ── GreenhouseAdapter._get_slugs() tests ─────────────────────────────────────


class TestGreenhouseAdapterGetSlugs:

    def test_no_organic_no_pinned_returns_empty(self):
        adapter = GreenhouseAdapter(make_config(), make_mock_db([], []))
        assert adapter._get_slugs() == []

    def test_pinned_only_returns_pinned(self):
        pinned = [{"name": "Anthropic", "board_token": "anthropic"}]
        adapter = GreenhouseAdapter(make_config(), make_mock_db([], pinned))
        slugs = adapter._get_slugs()
        assert len(slugs) == 1
        assert slugs[0]["board_token"] == "anthropic"

    def test_organic_only_returns_organic(self):
        organic = [{"name": "Stripe", "board_token": "stripe"}]
        adapter = GreenhouseAdapter(make_config(), make_mock_db(organic, []))
        slugs = adapter._get_slugs()
        assert len(slugs) == 1
        assert slugs[0]["board_token"] == "stripe"

    def test_merges_organic_and_pinned(self):
        organic = [{"name": "Stripe", "board_token": "stripe"}]
        pinned = [{"name": "Anthropic", "board_token": "anthropic"}]
        adapter = GreenhouseAdapter(make_config(), make_mock_db(organic, pinned))
        slugs = adapter._get_slugs()
        tokens = {s["board_token"] for s in slugs}
        assert tokens == {"stripe", "anthropic"}

    def test_dedup_organic_wins_over_pinned(self):
        """Same slug in both sources — organic entry must be kept, pinned discarded."""
        organic = [{"name": "Stripe (organic)", "board_token": "stripe"}]
        pinned = [{"name": "Stripe (pinned)", "board_token": "stripe"}]
        adapter = GreenhouseAdapter(make_config(), make_mock_db(organic, pinned))
        slugs = adapter._get_slugs()
        assert len(slugs) == 1
        assert slugs[0]["name"] == "Stripe (organic)"

    def test_calls_db_with_correct_ats_types(self):
        db = make_mock_db([], [])
        adapter = GreenhouseAdapter(make_config(), db)
        adapter._get_slugs()
        db.get_companies_with_board_token.assert_called_once_with("greenhouse")
        db.get_target_company_tokens.assert_called_once_with("greenhouse")


# ── GreenhouseAdapter.fetch() — Anthropic + Mozilla as fixtures ───────────────


class TestGreenhouseAdapterPinnedFetch:

    def _fetch_with_pinned(self, pinned: list[dict], jobs_payload: list[dict]) -> list:
        db = make_mock_db([], pinned)
        adapter = GreenhouseAdapter(make_config(), db)
        response = make_gh_response(jobs_payload)
        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200,
                json=lambda: response,
            )
            mock_get.return_value.raise_for_status = MagicMock()
            return adapter.fetch()

    def test_anthropic_external_id_format(self):
        pinned = [{"name": "Anthropic", "board_token": "anthropic"}]
        jobs = self._fetch_with_pinned(pinned, [make_greenhouse_job(job_id=123456)])
        assert len(jobs) == 1
        assert jobs[0].external_id == "greenhouse_anthropic_123456"
        assert jobs[0].source == "greenhouse"

    def test_mozilla_external_id_format(self):
        pinned = [{"name": "Mozilla", "board_token": "mozilla"}]
        jobs = self._fetch_with_pinned(pinned, [make_greenhouse_job(job_id=789)])
        assert len(jobs) == 1
        assert jobs[0].external_id == "greenhouse_mozilla_789"
        assert jobs[0].source == "greenhouse"

    def test_anthropic_company_name_propagated(self):
        pinned = [{"name": "Anthropic", "board_token": "anthropic"}]
        jobs = self._fetch_with_pinned(pinned, [make_greenhouse_job()])
        assert jobs[0].company_name == "Anthropic"

    def test_fetch_returns_empty_when_no_slugs(self):
        jobs = self._fetch_with_pinned([], [])
        assert jobs == []

    def test_fetch_multiple_pinned_companies(self):
        pinned = [
            {"name": "Anthropic", "board_token": "anthropic"},
            {"name": "Mozilla", "board_token": "mozilla"},
        ]
        db = make_mock_db([], pinned)
        adapter = GreenhouseAdapter(make_config(), db)
        response = make_gh_response([make_greenhouse_job(1), make_greenhouse_job(2)])
        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200,
                json=lambda: response,
            )
            mock_get.return_value.raise_for_status = MagicMock()
            jobs = adapter.fetch()
        # 2 slugs × 2 jobs each = 4 jobs
        assert len(jobs) == 4

    def test_secondary_flag_is_true(self):
        assert GreenhouseAdapter.secondary is True


# ── /api/target-companies endpoint tests ─────────────────────────────────────


class TestTargetCompaniesAPI:

    @pytest.fixture
    def client(self, tmp_path):
        """FastAPI TestClient wired to a fresh in-memory DB."""
        from fastapi.testclient import TestClient
        from fastapi import FastAPI
        from envoy.database.migration import apply_migration, apply_llm_queue_migration
        from envoy.database.tracker import DatabaseTracker
        from dashboard.api.routes.target_companies import router

        db_path = tmp_path / "api_test.db"
        DatabaseTracker(db_path=db_path).close()
        apply_migration(db_path)
        apply_llm_queue_migration(db_path)
        tracker = DatabaseTracker(db_path=db_path)

        app = FastAPI()

        def get_db_override():
            return tracker

        from dashboard.api.deps import get_db
        app.dependency_overrides[get_db] = get_db_override
        app.include_router(router, prefix="/tc")

        with TestClient(app) as c:
            yield c

        tracker.close()

    def test_list_empty(self, client):
        res = client.get("/tc")
        assert res.status_code == 200
        assert res.json() == []

    def test_create_and_list(self, client):
        res = client.post("/tc", json={"name": "Anthropic", "domain": "anthropic.com"})
        assert res.status_code == 201
        data = res.json()
        assert data["name"] == "Anthropic"
        assert data["domain"] == "anthropic.com"
        assert data["id"] is not None

        list_res = client.get("/tc")
        assert len(list_res.json()) == 1

    def test_create_missing_name_returns_422(self, client):
        res = client.post("/tc", json={"domain": "example.com"})
        assert res.status_code == 422

    def test_create_empty_name_returns_422(self, client):
        res = client.post("/tc", json={"name": "   "})
        assert res.status_code == 422

    def test_update_fields(self, client):
        create_res = client.post("/tc", json={"name": "Acme"})
        cid = create_res.json()["id"]

        update_res = client.put(f"/tc/{cid}", json={"ats_type": "greenhouse", "ats_token": "acme"})
        assert update_res.status_code == 200
        data = update_res.json()
        assert data["ats_type"] == "greenhouse"
        assert data["ats_token"] == "acme"

    def test_update_missing_returns_404(self, client):
        res = client.put("/tc/9999", json={"ats_type": "greenhouse"})
        assert res.status_code == 404

    def test_delete_existing(self, client):
        create_res = client.post("/tc", json={"name": "To Delete"})
        cid = create_res.json()["id"]

        del_res = client.delete(f"/tc/{cid}")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True

        list_res = client.get("/tc")
        assert list_res.json() == []

    def test_delete_missing_returns_404(self, client):
        res = client.delete("/tc/9999")
        assert res.status_code == 404

    def test_detect_missing_company_returns_404(self, client):
        res = client.post("/tc/9999/detect")
        assert res.status_code == 404

    def test_detect_no_careers_url_uses_name_probe(self, client):
        """Detect without careers_url falls back to name probe — returns 200, not 422."""
        create_res = client.post("/tc", json={"name": "No URL Company"})
        cid = create_res.json()["id"]

        null_result = {"ats_type": None, "ats_token": None}
        with patch(
            "dashboard.api.routes.target_companies._probe_by_name",
            return_value=null_result,
        ):
            res = client.post(f"/tc/{cid}/detect")

        assert res.status_code == 200
        assert res.json()["ats_type"] is None

    def test_detect_no_careers_url_probe_finds_match(self, client):
        """Detect without careers_url resolves ats_type when probe succeeds."""
        create_res = client.post("/tc", json={"name": "Mozilla"})
        cid = create_res.json()["id"]

        match_result = {"ats_type": "greenhouse", "ats_token": "mozilla"}
        with patch(
            "dashboard.api.routes.target_companies._probe_by_name",
            return_value=match_result,
        ):
            res = client.post(f"/tc/{cid}/detect")

        assert res.status_code == 200
        data = res.json()
        assert data["ats_type"] == "greenhouse"
        assert data["ats_token"] == "mozilla"
