"""
Unit tests for SmartRecruiters secondary discovery adapter.

All HTTP calls are mocked — no real network access.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from envoy.config import AppConfig, CandidateConfig, DiscoveryConfig, DiscoverySourcesConfig, SmartRecruitersConfig
from envoy.discovery.adapters.smartrecruiters import SmartRecruitersDiscoveryAdapter


# ── Helpers ──────────────────────────────────────────────────────────────────


def make_config(**kwargs) -> AppConfig:
    sr = SmartRecruitersConfig(**kwargs)
    disc = DiscoveryConfig(
        sources=DiscoverySourcesConfig(smartrecruiters=True),
        smartrecruiters=sr,
    )
    return AppConfig(
        candidate=CandidateConfig(role_types=["Engineer"], locations=["South Africa"]),
        discovery=disc,
    )


def make_db(tokens: list[dict]) -> MagicMock:
    db = MagicMock()
    db.get_companies_with_board_token.return_value = tokens
    db.get_target_company_tokens.return_value = []
    return db


def make_posting(idx: int = 1, company_id: str = "acme") -> dict:
    return {
        "id": f"posting_{idx}",
        "name": f"Engineer {idx}",
        "company": {"name": "Acme Corp", "identifier": company_id},
        "location": {"city": "Cape Town", "country": "za", "remote": False},
        "releasedDate": "2026-01-01T00:00:00Z",
        "jobAd": {"sections": {"jobDescription": {"text": "Do engineering."}}},
        "applyUrl": f"https://jobs.smartrecruiters.com/{company_id}/posting_{idx}",
        "postingUrl": f"https://jobs.smartrecruiters.com/{company_id}/posting_{idx}",
    }


def make_response(postings: list[dict], total: int | None = None) -> dict:
    return {
        "offset": 0,
        "limit": 100,
        "totalFound": total if total is not None else len(postings),
        "content": postings,
    }


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestSmartRecruitersDiscoveryAdapter:

    def test_skips_when_no_tokens_in_db(self):
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), make_db([]))
        jobs = adapter.fetch()
        assert jobs == []

    def test_fetches_jobs_for_single_company(self):
        db = make_db([{"board_token": "acme", "name": "Acme Corp"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)

        response = make_response([make_posting(1), make_posting(2)])
        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200, json=lambda: response)
            mock_get.return_value.raise_for_status = MagicMock()
            jobs = adapter.fetch()

        assert len(jobs) == 2
        assert jobs[0].external_id == "smartrecruiters_posting_1"
        assert jobs[0].source == "smartrecruiters"
        assert jobs[0].company_name == "Acme Corp"

    def test_fetches_jobs_for_multiple_companies(self):
        db = make_db([
            {"board_token": "acme", "name": "Acme Corp"},
            {"board_token": "globex", "name": "Globex"},
        ])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)

        def side_effect(url, **kwargs):
            mock = MagicMock()
            mock.raise_for_status = MagicMock()
            if "acme" in url:
                mock.json.return_value = make_response([make_posting(1, "acme")])
            else:
                mock.json.return_value = make_response([make_posting(2, "globex")])
            return mock

        with patch("httpx.get", side_effect=side_effect):
            jobs = adapter.fetch()

        assert len(jobs) == 2
        ids = {j.external_id for j in jobs}
        assert "smartrecruiters_posting_1" in ids
        assert "smartrecruiters_posting_2" in ids

    def test_pagination_fetches_all_pages(self):
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)

        call_count = 0

        def side_effect(url, params=None, **kwargs):
            nonlocal call_count
            call_count += 1
            mock = MagicMock()
            mock.raise_for_status = MagicMock()
            offset = (params or {}).get("offset", 0)
            if offset == 0:
                mock.json.return_value = {
                    "offset": 0, "limit": 100, "totalFound": 150,
                    "content": [make_posting(i) for i in range(100)],
                }
            else:
                mock.json.return_value = {
                    "offset": 100, "limit": 100, "totalFound": 150,
                    "content": [make_posting(i) for i in range(100, 150)],
                }
            return mock

        with patch("httpx.get", side_effect=side_effect):
            jobs = adapter.fetch()

        assert len(jobs) == 150
        assert call_count == 3  # probe + 2 pages

    def test_stops_pagination_on_empty_content(self):
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)

        call_count = 0

        def side_effect(url, params=None, **kwargs):
            nonlocal call_count
            call_count += 1
            mock = MagicMock()
            mock.raise_for_status = MagicMock()
            # call 1 = _probe_count (limit=1), call 2 = first page, call 3 = empty page
            if call_count <= 2:
                mock.json.return_value = {
                    "offset": 0, "limit": 100, "totalFound": 200,
                    "content": [make_posting(1)],
                }
            else:
                mock.json.return_value = {
                    "offset": 1, "limit": 100, "totalFound": 200,
                    "content": [],
                }
            return mock

        with patch("httpx.get", side_effect=side_effect):
            jobs = adapter.fetch()

        assert len(jobs) == 1

    def test_retries_on_transient_error(self):
        import httpx as _httpx
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)

        call_count = 0

        def side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise _httpx.RequestError("connection reset")
            mock = MagicMock()
            mock.raise_for_status = MagicMock()
            mock.json.return_value = make_response([make_posting(1)])
            return mock

        with patch("httpx.get", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert len(jobs) == 1
        assert call_count == 3  # probe (fail) + probe (retry success) + page 1

    def test_returns_empty_on_all_retries_exhausted(self):
        import httpx as _httpx
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)

        with patch("httpx.get", side_effect=_httpx.RequestError("timeout")):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs == []

    def test_normalise_uses_apply_url_from_posting(self):
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)
        posting = make_posting(1)
        posting["applyUrl"] = "https://jobs.smartrecruiters.com/acme/posting_1?oga=true"

        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200, json=lambda: make_response([posting])
            )
            mock_get.return_value.raise_for_status = MagicMock()
            jobs = adapter.fetch()

        assert jobs[0].apply_url == "https://jobs.smartrecruiters.com/acme/posting_1?oga=true"

    def test_normalise_falls_back_apply_url(self):
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)
        posting = make_posting(1)
        del posting["applyUrl"]

        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200, json=lambda: make_response([posting])
            )
            mock_get.return_value.raise_for_status = MagicMock()
            jobs = adapter.fetch()

        assert "posting_1" in jobs[0].apply_url
        assert "acme" in jobs[0].apply_url

    def test_remote_field_parsed(self):
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)
        posting = make_posting(1)
        posting["location"]["remote"] = True

        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200, json=lambda: make_response([posting])
            )
            mock_get.return_value.raise_for_status = MagicMock()
            jobs = adapter.fetch()

        assert jobs[0].remote is True

    def test_malformed_posting_skipped(self):
        db = make_db([{"board_token": "acme", "name": "Acme"}])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)
        bad_posting = {"no_id": True}  # missing required "id" and "name"

        with patch("httpx.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200, json=lambda: make_response([bad_posting, make_posting(1)])
            )
            mock_get.return_value.raise_for_status = MagicMock()
            jobs = adapter.fetch()

        assert len(jobs) == 1

    def test_secondary_flag_is_true(self):
        assert SmartRecruitersDiscoveryAdapter.secondary is True

    def test_calls_db_with_correct_ats_type(self):
        db = make_db([])
        adapter = SmartRecruitersDiscoveryAdapter(make_config(), db)
        adapter.fetch()
        db.get_companies_with_board_token.assert_called_once_with("smartrecruiters")
