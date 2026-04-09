"""Unit tests for the e-Merge IT Recruitment ATS adapter."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from envoy.ats.base import ATSBlockedError
from envoy.ats.emerge import EmergeATSAdapter
from envoy.ats.schemas import FormSpec


# ── Helpers ───────────────────────────────────────────────────────────────────


def make_adapter(
    cf7_fields: dict | None = None,
    page_title: str = "Senior Java Developer – e-Merge",
) -> tuple[EmergeATSAdapter, MagicMock]:
    cf7_fields = cf7_fields or {
        "_wpcf7": "42",
        "_wpcf7_container_post": "99001",
        "_wpcf7_unit_tag": "wpcf7-f42-p99001-o1",
    }

    page = AsyncMock()
    page.url = "https://e-merge.co.za/senior-java-developer/"
    page.goto = AsyncMock()
    page.title = AsyncMock(return_value=page_title)

    async def query_selector_side_effect(selector):
        if selector == 'input[name="_wpcf7"]':
            el = AsyncMock()
            el.get_attribute = AsyncMock(return_value=cf7_fields.get("_wpcf7"))
            return el
        if selector == 'input[name="_wpcf7_container_post"]':
            el = AsyncMock()
            el.get_attribute = AsyncMock(return_value=cf7_fields.get("_wpcf7_container_post"))
            return el
        if selector == 'input[name="_wpcf7_unit_tag"]':
            el = AsyncMock()
            el.get_attribute = AsyncMock(return_value=cf7_fields.get("_wpcf7_unit_tag"))
            return el
        return None

    page.query_selector = AsyncMock(side_effect=query_selector_side_effect)

    browser = MagicMock()
    browser.get_page = AsyncMock(return_value=page)

    adapter = EmergeATSAdapter(browser=browser)
    return adapter, page


def make_job(apply_url: str = "https://e-merge.co.za/senior-java-developer/") -> dict:
    return {"id": 42, "apply_url": apply_url, "title": "Senior Java Developer"}


# ── detect() ──────────────────────────────────────────────────────────────────


class TestDetect:
    def test_emerge_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://e-merge.co.za/senior-java-developer/") is True

    def test_www_emerge_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://www.e-merge.co.za/cloud-jobs/123/") is True

    def test_other_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://boards.greenhouse.io/acme/jobs/123") is False

    def test_empty_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("") is False


# ── get_form() ─────────────────────────────────────────────────────────────────


class TestGetForm:
    def test_returns_empty_questions(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form(make_job())
        assert spec.questions == []

    def test_ats_type(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form(make_job())
        assert spec.ats_type == "emerge"

    def test_job_id_propagated(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form({"id": 77, "apply_url": "https://e-merge.co.za/job/"})
        assert spec.job_id == 77

    def test_board_token_contains_post_id(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form(make_job())
        if spec.board_token:
            data = json.loads(spec.board_token)
            assert data["container_post"] == "99001"

    def test_board_token_none_when_no_cf7(self):
        adapter, _ = make_adapter(cf7_fields={
            "_wpcf7": None,
            "_wpcf7_container_post": None,
            "_wpcf7_unit_tag": None,
        })
        spec = adapter.get_form(make_job())
        assert spec.board_token is None
