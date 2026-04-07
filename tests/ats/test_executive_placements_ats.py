"""Unit tests for the Executive Placements ATS adapter."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from envoy.ats.base import ATSBlockedError
from envoy.ats.executive_placements import ExecutivePlacementsATSAdapter, _extract_job_id
from envoy.ats.schemas import ApplicationResult, FilledForm, FilledAnswer, FormSpec


# ── Helpers ───────────────────────────────────────────────────────────────────


def make_adapter(
    logout_visible: bool = True,
    login_succeeds: bool = True,
    apply_button_present: bool = True,
    final_url: str = "https://www.jobplacements.com/joblistI.asp?applied=1277574",
) -> tuple[ExecutivePlacementsATSAdapter, MagicMock]:
    """Build an adapter with a fully mocked browser and credentials store."""
    page = AsyncMock()
    page.url = "https://www.jobplacements.com/liHomeC.asp"
    page.goto = AsyncMock()
    page.click = AsyncMock()
    page.fill = AsyncMock()
    page.title = AsyncMock(return_value="My Jobs")

    # Session check — logout element found or not
    logout_el = MagicMock() if logout_visible else None
    page.query_selector = AsyncMock(return_value=logout_el if logout_visible else None)

    # Apply button presence
    if apply_button_present:
        page.wait_for_selector = AsyncMock(return_value=MagicMock())
    else:
        page.wait_for_selector = AsyncMock(side_effect=Exception("Timeout"))

    # Simulate URL changes: stays on dashboard initially, then changes to success URL
    _url_calls = [0]

    async def _dynamic_url():
        _url_calls[0] += 1
        if _url_calls[0] > 2:
            return final_url
        return "https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=1277574"

    # page.url is a property — we use a simple attribute and update it
    # We'll control it via the polling in _async_submit by patching asyncio.sleep

    browser = MagicMock()
    browser.get_page = AsyncMock(return_value=page)

    credentials = MagicMock()
    credentials.get = MagicMock(side_effect=lambda key: {
        "executive_placements_username": "user@example.com",
        "executive_placements_password": "secret123",
    }.get(key, ""))

    adapter = ExecutivePlacementsATSAdapter(browser=browser, credentials=credentials)
    return adapter, page


def make_job(apply_url: str = "https://www.executiveplacements.com/cvs.asp?jobID=1277574") -> dict:
    return {"id": 42, "apply_url": apply_url, "title": "Python Developer"}


def make_filled_form() -> FilledForm:
    spec = FormSpec(
        job_id=42,
        ats_type="executive_placements",
        board_token=None,
        questions=[],
    )
    return FilledForm(form_spec=spec, answers=[], resume_path="", cover_letter=None)


# ── detect() ─────────────────────────────────────────────────────────────────


class TestDetect:
    def test_ep_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://www.executiveplacements.com/cvs.asp?jobID=123") is True

    def test_jp_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=123") is True

    def test_ep_subdomain_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://executiveplacements.com/login2.asp") is True

    def test_other_url_not_detected(self):
        adapter, _ = make_adapter()
        assert adapter.detect("https://boards.greenhouse.io/acme/jobs/123") is False

    def test_empty_url(self):
        adapter, _ = make_adapter()
        assert adapter.detect("") is False


# ── get_form() ────────────────────────────────────────────────────────────────


class TestGetForm:
    def test_returns_empty_spec(self):
        adapter, _ = make_adapter()
        job = make_job()
        spec = adapter.get_form(job)
        assert isinstance(spec, FormSpec)
        assert spec.questions == []

    def test_ats_type_is_executive_placements(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form(make_job())
        assert spec.ats_type == "executive_placements"

    def test_job_id_propagated(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form({"id": 99, "apply_url": "https://www.executiveplacements.com/cvs.asp?jobID=777"})
        assert spec.job_id == 99

    def test_board_token_is_none(self):
        adapter, _ = make_adapter()
        spec = adapter.get_form(make_job())
        assert spec.board_token is None


# ── _extract_job_id() ─────────────────────────────────────────────────────────


class TestExtractJobId:
    def test_ep_apply_url(self):
        assert _extract_job_id("https://www.executiveplacements.com/cvs.asp?jobID=1277942") == "1277942"

    def test_jp_detail_url(self):
        assert _extract_job_id("https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=1277942") == "1277942"

    def test_lowercase_jobid(self):
        assert _extract_job_id("https://example.com/job?jobid=555") == "555"

    def test_mixed_case_jobId(self):
        assert _extract_job_id("https://example.com/job?jobId=888") == "888"

    def test_empty_url_returns_none(self):
        assert _extract_job_id("") is None

    def test_url_without_jobid_param_returns_none(self):
        assert _extract_job_id("https://example.com/jobs/123") is None


# ── submit() — session handling ───────────────────────────────────────────────


class TestSubmitSession:
    def test_skips_login_when_session_active(self):
        """If logout link found, no POST to login URL."""
        adapter, page = make_adapter(logout_visible=True)

        # Simulate success URL after click
        page.url = "https://www.jobplacements.com/joblistI.asp?applied=1277574"

        async def run():
            return await adapter._ensure_logged_in(page)

        asyncio.run(run())

        # goto called only for dashboard check, not login page
        calls = [str(c.args[0]) for c in page.goto.call_args_list]
        assert not any("login2.asp" in c for c in calls)

    def test_logs_in_when_no_session(self):
        """When no logout link, credentials are filled and login submitted."""
        adapter, page = make_adapter(logout_visible=False)

        # After login, query_selector returns logout element
        call_count = [0]

        async def query_selector_side_effect(sel):
            call_count[0] += 1
            if call_count[0] == 1:
                return None  # first check: no session
            return MagicMock()  # second check (post-login): session active

        page.query_selector = AsyncMock(side_effect=query_selector_side_effect)
        page.url = "https://www.executiveplacements.com/dashboard"  # after login

        async def run():
            return await adapter._ensure_logged_in(page)

        asyncio.run(run())

        # fill called with username and password
        fill_calls = [c.args for c in page.fill.call_args_list]
        filled_values = [v for _, v in fill_calls]
        assert "user@example.com" in filled_values
        assert "secret123" in filled_values

    def test_raises_blocked_when_login_fails(self):
        """If login page still shows after submit, raise ATSBlockedError."""
        adapter, page = make_adapter(logout_visible=False)

        # query_selector always returns None (never logs in)
        page.query_selector = AsyncMock(return_value=None)
        page.url = "https://www.executiveplacements.com/login2.asp"

        async def run():
            await adapter._ensure_logged_in(page)

        with pytest.raises(ATSBlockedError, match="login failed"):
            asyncio.run(run())

    def test_raises_blocked_when_no_credentials(self):
        """If credentials are not set, raise ATSBlockedError."""
        adapter, page = make_adapter(logout_visible=False)
        adapter._credentials.get = MagicMock(return_value="")

        page.query_selector = AsyncMock(return_value=None)

        async def run():
            await adapter._ensure_logged_in(page)

        with pytest.raises(ATSBlockedError, match="credentials not configured"):
            asyncio.run(run())


# ── submit() — apply flow ─────────────────────────────────────────────────────


class TestSubmitApplyFlow:
    def test_returns_success_on_redirect(self):
        """Full submit: button found, clicked, URL changes to success."""
        adapter, page = make_adapter(logout_visible=True, apply_button_present=True)
        job = make_job()
        filled = make_filled_form()

        # Start on job detail page; after first sleep change to success URL.
        page.url = "https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=1277574"

        async def fake_sleep(t):
            page.url = "https://www.jobplacements.com/joblistI.asp?applied=1277574"

        with patch("envoy.ats.executive_placements.asyncio.sleep", fake_sleep):
            result = adapter.submit(job, filled)

        assert result.success is True
        assert result.adapter == "executive_placements"
        assert result.external_id == "1277574"

    def test_raises_blocked_when_apply_button_absent(self):
        """If .btn-orange not found, raise ATSBlockedError."""
        adapter, page = make_adapter(logout_visible=True, apply_button_present=False)
        job = make_job()
        filled = make_filled_form()

        with pytest.raises(ATSBlockedError, match="Apply button not found"):
            adapter.submit(job, filled)

    def test_raises_blocked_on_timeout(self):
        """If success URL never appears within timeout, raise ATSBlockedError."""
        adapter, page = make_adapter(logout_visible=True, apply_button_present=True)
        job = make_job()
        filled = make_filled_form()

        # page.url stays on job detail — never redirects to success
        page.url = "https://www.jobplacements.com/Display_Job_Details_Full.asp?jobid=1277574"

        with patch("envoy.ats.executive_placements.asyncio.sleep", AsyncMock()):
            with pytest.raises(ATSBlockedError, match="no success redirect"):
                adapter.submit(job, filled)

    def test_returns_failure_for_missing_job_id(self):
        """If jobID cannot be extracted from apply_url, return failed result."""
        adapter, _ = make_adapter()
        job = {"id": 1, "apply_url": "https://www.executiveplacements.com/jobs/", "title": "Dev"}
        filled = make_filled_form()

        result = adapter.submit(job, filled)
        assert result.success is False
        assert "jobID" in result.notes or "Cannot extract" in result.notes
