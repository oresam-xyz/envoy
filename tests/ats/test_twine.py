"""Unit tests for TwineATSAdapter — all HTTP calls mocked."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from envoy.ats.base import ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import FilledAnswer, FilledForm, FormSpec
from envoy.ats.twine import TwineATSAdapter, _extract_collab_id, _fetch_collab


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_job(apply_url="https://www.twine.net/ats/abc123", salary_min=None, salary_max=None, raw=None):
    return {
        "id": 42,
        "apply_url": apply_url,
        "salary_min": salary_min,
        "salary_max": salary_max,
        "salary_currency": "USD",
        "raw": raw or {"num_of_pitches": 5, "no_pitch_limits": False},
    }


def _make_filled_form(proposal_text="Great proposal", board_token=None):
    spec = FormSpec(
        job_id=42,
        ats_type="twine",
        board_token=board_token or json.dumps({
            "collab_id": "abc123",
            "notice_id": 9001,
            "budget_min": 1000,
            "budget_max": 2000,
            "currency": "USD",
        }),
        content_type="proposal",
        questions=[],
    )
    answers = [FilledAnswer(name="proposal_text", value=proposal_text, source="llm", confidence=0.9)]
    return FilledForm(form_spec=spec, answers=answers, resume_path="/tmp/cv.pdf", cover_letter=None)


# ── _extract_collab_id ────────────────────────────────────────────────────────

def test_extract_collab_id_short():
    assert _extract_collab_id("https://www.twine.net/ats/WnAYzW") == "WnAYzW"


def test_extract_collab_id_with_slug():
    assert _extract_collab_id("https://www.twine.net/ats/b9fdv0-cl-full-stack-developer") == "b9fdv0"


def test_extract_collab_id_no_match():
    assert _extract_collab_id("https://greenhouse.io/jobs/123") is None


# ── _fetch_collab ─────────────────────────────────────────────────────────────

def test_fetch_collab_nested_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"collaboration": {"id": 144124, "num_of_pitches": 12}}
    with patch("httpx.get", return_value=mock_resp):
        result = _fetch_collab("abc123")
    assert result == {"notice_id": 144124, "num_of_pitches": 12}


def test_fetch_collab_flat_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"id": 5555, "num_of_pitches": 3}
    with patch("httpx.get", return_value=mock_resp):
        result = _fetch_collab("abc123")
    assert result == {"notice_id": 5555, "num_of_pitches": 3}


def test_fetch_collab_network_error():
    with patch("httpx.get", side_effect=Exception("timeout")):
        result = _fetch_collab("abc123")
    assert result == {"notice_id": None, "num_of_pitches": 0}


def test_fetch_collab_non_200():
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    with patch("httpx.get", return_value=mock_resp):
        result = _fetch_collab("abc123")
    assert result == {"notice_id": None, "num_of_pitches": 0}


# ── get_form ──────────────────────────────────────────────────────────────────

def test_get_form_returns_proposal_spec():
    adapter = TwineATSAdapter()
    collab_info = {"notice_id": 9001, "num_of_pitches": 5}
    with patch("envoy.ats.twine._fetch_collab", return_value=collab_info):
        spec = adapter.get_form(_make_job())
    assert spec.ats_type == "twine"
    assert spec.content_type == "proposal"
    assert len(spec.questions) == 1
    assert spec.questions[0].name == "proposal_text"
    token = json.loads(spec.board_token)
    assert token["collab_id"] == "abc123"
    assert token["notice_id"] == 9001


def test_get_form_no_bid_amount_question():
    adapter = TwineATSAdapter()
    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 1, "num_of_pitches": 0}):
        spec = adapter.get_form(_make_job())
    names = [q.name for q in spec.questions]
    assert "bid_amount" not in names


def test_get_form_pitch_cap_raises():
    adapter = TwineATSAdapter()
    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 1, "num_of_pitches": 25}):
        with pytest.raises(ATSBlockedError, match="pitch limit"):
            adapter.get_form(_make_job())


def test_get_form_no_limits_skips_cap_check():
    adapter = TwineATSAdapter()
    job = _make_job(raw={"num_of_pitches": 99, "no_pitch_limits": True})
    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 1, "num_of_pitches": 99}):
        spec = adapter.get_form(job)
    assert spec.ats_type == "twine"


def test_get_form_stores_budget_in_board_token():
    adapter = TwineATSAdapter()
    job = _make_job(salary_min=1000, salary_max=3000)
    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 42, "num_of_pitches": 2}):
        spec = adapter.get_form(job)
    token = json.loads(spec.board_token)
    assert token["budget_min"] == 1000
    assert token["budget_max"] == 3000


# ── submit ────────────────────────────────────────────────────────────────────

def _mock_creds(auth="test_auth", sid="test_sid"):
    store = MagicMock()
    store.get.side_effect = lambda key: {"twine_auth_cookie": auth, "twine_sid_cookie": sid}.get(key)
    return store


def test_submit_success():
    adapter = TwineATSAdapter()
    job = _make_job()
    filled = _make_filled_form()

    collab_info = {"notice_id": 9001, "num_of_pitches": 5}
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"message": {"id": 777}}

    with patch("envoy.ats.twine._fetch_collab", return_value=collab_info), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", return_value=mock_resp):
        result = adapter.submit(job, filled)

    assert result.success is True
    assert result.external_id == "777"
    assert result.adapter == "twine"


def test_submit_missing_credentials():
    adapter = TwineATSAdapter()
    no_creds_store = MagicMock()
    no_creds_store.get.return_value = None

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 5}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=no_creds_store):
        with pytest.raises(ATSSessionExpiredError, match="twine"):
            adapter.submit(_make_job(), _make_filled_form())


def test_submit_session_expired_401():
    adapter = TwineATSAdapter()
    mock_resp = MagicMock()
    mock_resp.status_code = 401

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 5}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", return_value=mock_resp):
        with pytest.raises(ATSSessionExpiredError, match="[Tt]wine"):
            adapter.submit(_make_job(), _make_filled_form())


def test_submit_blocked_403():
    adapter = TwineATSAdapter()
    mock_resp = MagicMock()
    mock_resp.status_code = 403

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 5}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", return_value=mock_resp):
        with pytest.raises(ATSBlockedError):
            adapter.submit(_make_job(), _make_filled_form())


def test_submit_blocked_429():
    adapter = TwineATSAdapter()
    mock_resp = MagicMock()
    mock_resp.status_code = 429

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 5}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", return_value=mock_resp):
        with pytest.raises(ATSBlockedError):
            adapter.submit(_make_job(), _make_filled_form())


def test_submit_validation_error_422():
    adapter = TwineATSAdapter()
    mock_resp = MagicMock()
    mock_resp.status_code = 422
    mock_resp.text = "field message is required"

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 5}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", return_value=mock_resp):
        result = adapter.submit(_make_job(), _make_filled_form())

    assert result.success is False
    assert "validation error" in result.notes


def test_submit_empty_proposal():
    adapter = TwineATSAdapter()
    filled = _make_filled_form(proposal_text="")

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 5}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()):
        result = adapter.submit(_make_job(), filled)

    assert result.success is False
    assert "empty" in result.notes


def test_submit_pitch_cap_exceeded_at_submit_time():
    adapter = TwineATSAdapter()

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 25}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()):
        with pytest.raises(ATSBlockedError, match="pitch limit"):
            adapter.submit(_make_job(), _make_filled_form())


def test_submit_amount_in_cents():
    """Verify bid amount is sent as cents (budget_max * 100)."""
    adapter = TwineATSAdapter()
    filled = _make_filled_form(board_token=json.dumps({
        "collab_id": "abc123",
        "notice_id": 9001,
        "budget_min": 1000,
        "budget_max": 2500,
        "currency": "USD",
    }))

    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"message": {"id": 1}}

    captured = {}

    def capture_post(url, data=None, **kwargs):
        captured["data"] = data
        return mock_resp

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 3}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", side_effect=capture_post):
        adapter.submit(_make_job(), filled)

    assert captured["data"]["amount"] == "250000"  # 2500 * 100


def test_submit_negotiable_when_no_budget():
    """Falls back to amount=0 (negotiable) when no budget in board_token."""
    adapter = TwineATSAdapter()
    filled = _make_filled_form(board_token=json.dumps({
        "collab_id": "abc123",
        "notice_id": 9001,
        "budget_min": None,
        "budget_max": None,
        "currency": "USD",
    }))

    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"message": {"id": 2}}

    captured = {}

    def capture_post(url, data=None, **kwargs):
        captured["data"] = data
        return mock_resp

    with patch("envoy.ats.twine._fetch_collab", return_value={"notice_id": 9001, "num_of_pitches": 0}), \
         patch("envoy.ats.twine.CredentialsStore", return_value=_mock_creds()), \
         patch("httpx.post", side_effect=capture_post):
        adapter.submit(_make_job(), filled)

    assert captured["data"]["amount"] == "0"


def test_can_auto_submit_flag():
    assert TwineATSAdapter.can_auto_submit is True


def test_source_name():
    assert TwineATSAdapter.source_name == "twine"
