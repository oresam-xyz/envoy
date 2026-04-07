"""Unit tests for the e-Merge IT Recruitment ATS adapter."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from envoy.ats.base import ATSBlockedError
from envoy.ats.emerge import EmergeATSAdapter, _extract_post_id
from envoy.ats.schemas import ApplicationResult, FilledForm, FilledAnswer, FormSpec


# ── Helpers ───────────────────────────────────────────────────────────────────


def make_adapter(
    cf7_fields: dict | None = None,
    file_input_present: bool = True,
    submit_button_present: bool = True,
    success_visible: bool = True,
    error_visible: bool = False,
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
    page.wait_for_selector = AsyncMock(return_value=MagicMock())

    # CF7 hidden fields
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
        if selector == 'input[type="file"]':
            if file_input_present:
                file_el = AsyncMock()
                file_el.set_input_files = AsyncMock()
                return file_el
            return None
        if selector in ('input[type="submit"].wpcf7-submit, button[type="submit"]',):
            if submit_button_present:
                btn = AsyncMock()
                btn.click = AsyncMock()
                return btn
            return None
        if selector == ".wpcf7-form":
            return MagicMock()
        if selector == ".wpcf7-mail-sent-ok":
            if success_visible:
                el = AsyncMock()
                el.is_visible = AsyncMock(return_value=True)
                return el
            return None
        if selector in (".wpcf7-mail-sent-ng, .wpcf7-spam-blocked, .wpcf7-validation-errors",):
            if error_visible:
                el = AsyncMock()
                el.is_visible = AsyncMock(return_value=True)
                el.inner_text = AsyncMock(return_value="Spam detected")
                return el
            return None
        return None

    page.query_selector = AsyncMock(side_effect=query_selector_side_effect)

    browser = MagicMock()
    browser.get_page = AsyncMock(return_value=page)

    adapter = EmergeATSAdapter(browser=browser)
    return adapter, page


def make_job(apply_url: str = "https://e-merge.co.za/senior-java-developer/") -> dict:
    return {"id": 42, "apply_url": apply_url, "title": "Senior Java Developer"}


def make_filled_form(board_token: str | None = None) -> FilledForm:
    if board_token is None:
        board_token = json.dumps({
            "wpcf7_id": "42",
            "container_post": "99001",
            "unit_tag": "wpcf7-f42-p99001-o1",
        })
    spec = FormSpec(
        job_id=42,
        ats_type="emerge",
        board_token=board_token,
        questions=[],
    )
    return FilledForm(form_spec=spec, answers=[], resume_path="/tmp/cv.pdf", cover_letter=None)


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
        """If no CF7 fields found, board_token should be None."""
        adapter, _ = make_adapter(cf7_fields={
            "_wpcf7": None,
            "_wpcf7_container_post": None,
            "_wpcf7_unit_tag": None,
        })
        spec = adapter.get_form(make_job())
        assert spec.board_token is None


# ── _extract_post_id() ─────────────────────────────────────────────────────────


class TestExtractPostId:
    def test_from_board_token(self):
        token = json.dumps({"container_post": "99001"})
        assert _extract_post_id("https://e-merge.co.za/job/", token) == "99001"

    def test_none_token_falls_back_to_url(self):
        # URL has no numeric ID in these paths — returns None
        result = _extract_post_id("https://e-merge.co.za/senior-java-developer/", None)
        assert result is None

    def test_invalid_json_token(self):
        result = _extract_post_id("https://e-merge.co.za/job/", "not-json")
        assert result is None


# ── submit() ──────────────────────────────────────────────────────────────────


class TestSubmit:
    def test_success_on_cf7_mail_sent(self):
        adapter, page = make_adapter(success_visible=True)

        async def fake_sleep(t):
            pass

        with patch("envoy.ats.emerge.asyncio.sleep", fake_sleep):
            result = adapter.submit(make_job(), make_filled_form())

        assert result.success is True
        assert result.adapter == "emerge"
        assert result.external_id == "99001"

    def test_raises_blocked_when_file_input_absent(self):
        adapter, _ = make_adapter(file_input_present=False)

        with pytest.raises(ATSBlockedError, match="file input not found"):
            adapter.submit(make_job(), make_filled_form())

    def test_raises_blocked_when_submit_button_absent(self):
        adapter, _ = make_adapter(submit_button_present=False)

        with pytest.raises(ATSBlockedError, match="submit button not found"):
            adapter.submit(make_job(), make_filled_form())

    def test_raises_blocked_on_cf7_error(self):
        adapter, _ = make_adapter(success_visible=False, error_visible=True)

        async def fake_sleep(t):
            pass

        with patch("envoy.ats.emerge.asyncio.sleep", fake_sleep):
            with pytest.raises(ATSBlockedError, match="CF7 submission failed"):
                adapter.submit(make_job(), make_filled_form())

    def test_raises_blocked_on_timeout(self):
        adapter, _ = make_adapter(success_visible=False, error_visible=False)

        async def fake_sleep(t):
            pass

        with patch("envoy.ats.emerge.asyncio.sleep", fake_sleep):
            with patch("envoy.ats.emerge._SUBMIT_TIMEOUT", 0):
                with pytest.raises(ATSBlockedError, match="timed out"):
                    adapter.submit(make_job(), make_filled_form())

    def test_returns_failure_when_no_resume(self):
        adapter, _ = make_adapter()
        spec = FormSpec(job_id=1, ats_type="emerge", board_token=None, questions=[])
        filled = FilledForm(form_spec=spec, answers=[], resume_path="", cover_letter=None)

        result = adapter.submit(make_job(), filled)
        assert result.success is False
        assert "resume" in result.notes.lower() or "No resume" in result.notes

    def test_raises_blocked_when_page_404(self):
        adapter, _ = make_adapter(page_title="404 Not Found")

        with pytest.raises(ATSBlockedError, match="404"):
            adapter.submit(make_job(), make_filled_form())
