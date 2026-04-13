"""Unit tests for the SmartRecruiters ATS adapter."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from envoy.ats.smartrecruiters import (
    SmartRecruitersATSAdapter,
    _parse_questions,
    _parse_sr_url,
)
from envoy.ats.schemas import FormSpec, FilledAnswer, FilledForm, FormQuestion, QuestionOption


# ── Helpers ──────────────────────────────────────────────────────────────────


def make_browser(context_json: str | None = None) -> MagicMock:
    """Return a mock BrowserManager whose get_page() returns a mock Page."""
    page = AsyncMock()
    page.url = "https://jobs.smartrecruiters.com/acme/123"  # plain string — not a coroutine
    page.title = AsyncMock(return_value="Apply — Acme")
    page.goto = AsyncMock()
    page.wait_for_function = AsyncMock()
    page.evaluate = AsyncMock(return_value=context_json or json.dumps({
        "publicationUuid": "pub-uuid-123",
        "companyIdentifier": "acme",
        "questions": [],
    }))
    browser = MagicMock()
    browser.get_page = AsyncMock(return_value=page)
    return browser


def make_oc_context(questions: list[dict] | None = None) -> str:
    return json.dumps({
        "publicationUuid": "pub-uuid-123",
        "companyIdentifier": "acme",
        "questions": questions or [],
    })


def make_job(apply_url: str = "https://jobs.smartrecruiters.com/acme/123") -> dict:
    return {"id": 42, "apply_url": apply_url, "title": "Engineer"}


# ── detect() ─────────────────────────────────────────────────────────────────


class TestDetect:
    def test_jobs_smartrecruiters(self):
        adapter = SmartRecruitersATSAdapter(MagicMock())
        assert adapter.detect("https://jobs.smartrecruiters.com/Acme/abc-123") is True

    def test_careers_smartrecruiters(self):
        adapter = SmartRecruitersATSAdapter(MagicMock())
        assert adapter.detect("https://careers.smartrecruiters.com/Acme/xyz") is True

    def test_case_insensitive(self):
        adapter = SmartRecruitersATSAdapter(MagicMock())
        assert adapter.detect("HTTPS://JOBS.SMARTRECRUITERS.COM/X/1") is True

    def test_greenhouse_not_detected(self):
        adapter = SmartRecruitersATSAdapter(MagicMock())
        assert adapter.detect("https://boards.greenhouse.io/acme/jobs/123") is False

    def test_empty_url(self):
        adapter = SmartRecruitersATSAdapter(MagicMock())
        assert adapter.detect("") is False


# ── _parse_sr_url() ───────────────────────────────────────────────────────────


class TestParseSrUrl:
    def test_standard_url(self):
        company, posting = _parse_sr_url("https://jobs.smartrecruiters.com/Acme/123456")
        assert company == "Acme"
        assert posting == "123456"

    def test_url_with_title_slug(self):
        company, posting = _parse_sr_url(
            "https://jobs.smartrecruiters.com/Stripe/744000118333897-senior-engineer"
        )
        assert company == "Stripe"
        assert posting == "744000118333897"

    def test_url_with_oga_param(self):
        company, posting = _parse_sr_url(
            "https://jobs.smartrecruiters.com/acme/123?oga=true"
        )
        assert company == "acme"
        assert posting == "123"

    def test_oneclick_ui_url(self):
        company, posting = _parse_sr_url(
            "https://jobs.smartrecruiters.com/oneclick-ui/company/acme/publication/pub-uuid"
        )
        assert company == "acme"
        assert posting == "pub-uuid"

    def test_raises_on_no_posting_id(self):
        with pytest.raises(ValueError):
            _parse_sr_url("https://jobs.smartrecruiters.com/acme")

    def test_raises_on_empty_url(self):
        with pytest.raises(ValueError):
            _parse_sr_url("")


# ── _parse_questions() ────────────────────────────────────────────────────────


class TestParseQuestions:
    def test_radio_question_yes_no(self):
        raw = [{"id": "q1", "type": "radio", "label": "Authorized to work?", "required": True}]
        qs = _parse_questions(raw)
        assert len(qs) == 1
        assert qs[0].field_type == "multi_value_single_select"
        assert len(qs[0].options) == 2
        labels = {o.label for o in qs[0].options}
        assert "Yes" in labels and "No" in labels

    def test_radio_with_explicit_options(self):
        raw = [{
            "id": "q1", "type": "radio", "label": "Level?", "required": False,
            "answerOptions": [
                {"id": "opt_a", "label": "Junior"},
                {"id": "opt_b", "label": "Senior"},
            ]
        }]
        qs = _parse_questions(raw)
        assert len(qs[0].options) == 2
        assert qs[0].options[0].value == "opt_a"
        assert qs[0].options[0].label == "Junior"

    def test_text_question(self):
        raw = [{"id": "q2", "type": "text", "label": "Start date?", "required": True}]
        qs = _parse_questions(raw)
        assert qs[0].field_type == "input_text"
        assert qs[0].options == []

    def test_currency_question(self):
        raw = [{"id": "q3", "type": "currency", "label": "Salary?", "required": False}]
        qs = _parse_questions(raw)
        assert qs[0].field_type == "input_text"

    def test_textarea_question(self):
        raw = [{"id": "q4", "type": "textarea", "label": "Cover letter?", "required": False}]
        qs = _parse_questions(raw)
        assert qs[0].field_type == "textarea"

    def test_multiselect_question(self):
        raw = [{
            "id": "q5", "type": "multiselect", "label": "Skills?", "required": False,
            "answerOptions": [
                {"id": "s1", "label": "Python"},
                {"id": "s2", "label": "Go"},
            ]
        }]
        qs = _parse_questions(raw)
        assert qs[0].field_type == "multi_value_multi_select"
        assert len(qs[0].options) == 2

    def test_unknown_type_defaults_to_input_text(self):
        raw = [{"id": "q6", "type": "date_picker", "label": "Birthday?", "required": False}]
        qs = _parse_questions(raw)
        assert qs[0].field_type == "input_text"

    def test_question_without_id_skipped(self):
        raw = [{"type": "text", "label": "No ID question"}]
        qs = _parse_questions(raw)
        assert qs == []

    def test_multiple_questions(self):
        raw = [
            {"id": "q1", "type": "radio", "label": "Auth?", "required": True},
            {"id": "q2", "type": "text",  "label": "Start?", "required": True},
            {"id": "q3", "type": "currency", "label": "Salary?", "required": False},
        ]
        qs = _parse_questions(raw)
        assert len(qs) == 3


# ── get_form() ────────────────────────────────────────────────────────────────


class TestGetForm:
    def test_get_form_no_screener_questions(self):
        context = make_oc_context(questions=[])
        browser = make_browser(context)
        adapter = SmartRecruitersATSAdapter(browser)

        spec = adapter.get_form(make_job())

        assert spec.ats_type == "smartrecruiters"
        # Only standard questions
        names = {q.name for q in spec.questions}
        assert "firstName" in names
        assert "lastName" in names
        assert "email" in names
        assert "resume" in names

    def test_get_form_with_screener_questions(self):
        context = make_oc_context(questions=[
            {"id": "q1", "type": "radio",  "label": "Authorized?", "required": True},
            {"id": "q2", "type": "text",   "label": "Start date?", "required": True},
        ])
        browser = make_browser(context)
        adapter = SmartRecruitersATSAdapter(browser)

        spec = adapter.get_form(make_job())

        names = {q.name for q in spec.questions}
        assert "q1" in names
        assert "q2" in names
        assert "firstName" in names  # standard questions still present

    def test_get_form_standard_questions_first(self):
        context = make_oc_context(questions=[
            {"id": "screener_q", "type": "radio", "label": "?", "required": False},
        ])
        browser = make_browser(context)
        adapter = SmartRecruitersATSAdapter(browser)

        spec = adapter.get_form(make_job())

        # Standard questions come before screener
        standard_names = {"firstName", "lastName", "email", "phoneNumber",
                          "web.linkedIn", "web.portfolio", "resume"}
        first_names = [q.name for q in spec.questions[:len(standard_names)]]
        for name in standard_names:
            assert name in first_names

    def test_get_form_board_token_includes_pub_uuid(self):
        context = make_oc_context()
        browser = make_browser(context)
        adapter = SmartRecruitersATSAdapter(browser)

        spec = adapter.get_form(make_job())

        assert "pub-uuid-123" in spec.board_token

    def test_get_form_falls_back_on_context_timeout(self):
        """If __OC_CONTEXT__ never appears, return standard questions only."""
        page = AsyncMock()
        page.url = "https://jobs.smartrecruiters.com/acme/123"
        page.title = AsyncMock(return_value="Apply — Acme")
        page.goto = AsyncMock()
        page.wait_for_function = AsyncMock(side_effect=Exception("timeout"))
        browser = MagicMock()
        browser.get_page = AsyncMock(return_value=page)
        adapter = SmartRecruitersATSAdapter(browser)

        spec = adapter.get_form(make_job())

        names = {q.name for q in spec.questions}
        assert "firstName" in names
        assert "resume" in names

    def test_get_form_navigates_to_apply_url(self):
        browser = make_browser()
        adapter = SmartRecruitersATSAdapter(browser)

        adapter.get_form(make_job("https://jobs.smartrecruiters.com/Acme/555"))

        # Verify page.goto was called with the apply URL
        page = asyncio.run(browser.get_page())
        page.goto.assert_called_once_with(
            "https://jobs.smartrecruiters.com/Acme/555",
            wait_until="domcontentloaded",
            timeout=30_000,
        )


# ── submit() ─────────────────────────────────────────────────────────────────


class TestSubmit:
    def test_can_auto_submit_enabled(self):
        assert SmartRecruitersATSAdapter.can_auto_submit is True

    def test_submit_blocks_when_spa_does_not_hydrate(self):
        """submit() raises ATSBlockedError if the SPA never renders spl-input."""
        from unittest.mock import AsyncMock, patch
        from envoy.ats.base import ATSBlockedError

        page = AsyncMock()
        page.url = "https://jobs.smartrecruiters.com/Acme/555"
        page.title = AsyncMock(return_value="Apply — Acme")
        page.goto = AsyncMock()
        page.wait_for_selector = AsyncMock(side_effect=Exception("timeout"))

        browser = MagicMock()
        browser.get_page = AsyncMock(return_value=page)

        adapter = SmartRecruitersATSAdapter(browser)
        spec = FormSpec(job_id=1, ats_type="smartrecruiters", board_token="acme/123", questions=[])
        filled = FilledForm(form_spec=spec, answers=[], resume_path="", cover_letter=None)

        with pytest.raises(ATSBlockedError, match="did not hydrate"):
            adapter.submit(make_job(), filled)


# ── ATS classifier integration ───────────────────────────────────────────────


class TestClassifier:
    def test_classify_jobs_smartrecruiters(self):
        from envoy.discovery.ats_classifier import classify_ats
        assert classify_ats("https://jobs.smartrecruiters.com/Acme/abc-123") == "smartrecruiters"

    def test_classify_careers_smartrecruiters(self):
        from envoy.discovery.ats_classifier import classify_ats
        assert classify_ats("https://careers.smartrecruiters.com/Acme/xyz") == "smartrecruiters"

    def test_extract_board_token_standard_url(self):
        from envoy.discovery.ats_classifier import extract_board_token
        token = extract_board_token(
            "https://jobs.smartrecruiters.com/Stripe/744000118333897-engineer",
            "smartrecruiters"
        )
        assert token == "Stripe"

    def test_extract_board_token_no_title_slug(self):
        from envoy.discovery.ats_classifier import extract_board_token
        token = extract_board_token(
            "https://jobs.smartrecruiters.com/Acme/123456",
            "smartrecruiters"
        )
        assert token == "Acme"

    def test_extract_board_token_oneclick_ui(self):
        from envoy.discovery.ats_classifier import extract_board_token
        token = extract_board_token(
            "https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/uuid-here",
            "smartrecruiters"
        )
        assert token == "Acme"
