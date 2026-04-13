"""Unit tests for the e-Merge IT Recruitment ATS adapter."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from envoy.ats.base import ATSBlockedError
from envoy.ats.emerge import EmergeATSAdapter
from envoy.ats.schemas import FormSpec


# ── Helpers ───────────────────────────────────────────────────────────────────


def _html_with_cf7(fields: dict) -> str:
    """Build a minimal HTML page containing CF7 hidden inputs."""
    inputs = ""
    for name, value in fields.items():
        if value is not None:
            inputs += f'<input type="hidden" name="{name}" value="{value}">\n'
    return f"<html><body><form>{inputs}</form></body></html>"


def make_adapter() -> EmergeATSAdapter:
    return EmergeATSAdapter()


def make_job(apply_url: str = "https://e-merge.co.za/senior-java-developer/") -> dict:
    return {"id": 42, "apply_url": apply_url, "title": "Senior Java Developer"}


def _mock_http_response(html: str, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = html
    resp.raise_for_status = MagicMock()
    return resp


# ── detect() ──────────────────────────────────────────────────────────────────


class TestDetect:
    def test_emerge_url(self):
        assert make_adapter().detect("https://e-merge.co.za/senior-java-developer/") is True

    def test_www_emerge_url(self):
        assert make_adapter().detect("https://www.e-merge.co.za/cloud-jobs/123/") is True

    def test_other_url(self):
        assert make_adapter().detect("https://boards.greenhouse.io/acme/jobs/123") is False

    def test_empty_url(self):
        assert make_adapter().detect("") is False


# ── get_form() ─────────────────────────────────────────────────────────────────


class TestGetForm:
    _CF7_FIELDS = {
        "_wpcf7": "42",
        "_wpcf7_container_post": "99001",
        "_wpcf7_unit_tag": "wpcf7-f42-p99001-o1",
    }

    def test_returns_empty_questions(self):
        html = _html_with_cf7(self._CF7_FIELDS)
        with patch("httpx.get", return_value=_mock_http_response(html)):
            spec = make_adapter().get_form(make_job())
        assert spec.questions == []

    def test_ats_type(self):
        html = _html_with_cf7(self._CF7_FIELDS)
        with patch("httpx.get", return_value=_mock_http_response(html)):
            spec = make_adapter().get_form(make_job())
        assert spec.ats_type == "emerge"

    def test_job_id_propagated(self):
        html = _html_with_cf7(self._CF7_FIELDS)
        with patch("httpx.get", return_value=_mock_http_response(html)):
            spec = make_adapter().get_form({"id": 77, "apply_url": "https://e-merge.co.za/job/"})
        assert spec.job_id == 77

    def test_board_token_contains_post_id(self):
        html = _html_with_cf7(self._CF7_FIELDS)
        with patch("httpx.get", return_value=_mock_http_response(html)):
            spec = make_adapter().get_form(make_job())
        assert spec.board_token is not None
        data = json.loads(spec.board_token)
        assert data["container_post"] == "99001"

    def test_board_token_none_when_no_cf7(self):
        # Page exists but has no CF7 hidden fields → board_token is None
        html = "<html><body><p>No form here.</p></body></html>"
        with patch("httpx.get", return_value=_mock_http_response(html)):
            spec = make_adapter().get_form(make_job())
        assert spec.board_token is None
