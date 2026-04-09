"""Unit tests for the Executive Placements ATS adapter."""

from __future__ import annotations

import pytest

from envoy.ats.executive_placements import ExecutivePlacementsATSAdapter
from envoy.ats.schemas import FormSpec


def make_adapter() -> ExecutivePlacementsATSAdapter:
    return ExecutivePlacementsATSAdapter()


def make_job(apply_url: str = "https://www.executiveplacements.com/cvs.asp?jobID=1277574") -> dict:
    return {"id": 42, "apply_url": apply_url, "title": "Python Developer"}


# ── detect() ─────────────────────────────────────────────────────────────────


class TestDetect:
    def test_ep_url(self):
        assert make_adapter().detect("https://www.executiveplacements.com/cvs.asp?jobID=123") is True

    def test_jp_url(self):
        assert make_adapter().detect("https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=123") is True

    def test_ep_subdomain_url(self):
        assert make_adapter().detect("https://executiveplacements.com/login2.asp") is True

    def test_other_url_not_detected(self):
        assert make_adapter().detect("https://boards.greenhouse.io/acme/jobs/123") is False

    def test_empty_url(self):
        assert make_adapter().detect("") is False


# ── get_form() ────────────────────────────────────────────────────────────────


class TestGetForm:
    def test_returns_empty_spec(self):
        spec = make_adapter().get_form(make_job())
        assert isinstance(spec, FormSpec)
        assert spec.questions == []

    def test_ats_type_is_executive_placements(self):
        spec = make_adapter().get_form(make_job())
        assert spec.ats_type == "executive_placements"

    def test_job_id_propagated(self):
        spec = make_adapter().get_form({"id": 99, "apply_url": "https://www.executiveplacements.com/cvs.asp?jobID=777"})
        assert spec.job_id == 99

    def test_board_token_is_none(self):
        spec = make_adapter().get_form(make_job())
        assert spec.board_token is None
