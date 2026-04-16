"""
Unit tests for the Hire Resolve ATS adapter (Simplify HR).

All HTTP calls are mocked — no real network access.
"""

from __future__ import annotations

from unittest.mock import MagicMock, mock_open, patch

import pytest

from envoy.ats.base import ATSBlockedError
from envoy.ats.hire_resolve import (
    HireResolveATSAdapter,
    _extract_csrf_token,
    _extract_vacancy_code,
    _is_success_response,
    _resolve_gender,
    _resolve_nationality,
    _resolve_work_eligibility,
)
from envoy.ats.schemas import FilledAnswer, FilledForm, FormSpec


# ── HTML fixtures ─────────────────────────────────────────────────────────────

APPLY_PAGE_HTML = """<!DOCTYPE html>
<html>
<head><title>Apply for Senior Python Developer at Hire Resolve</title></head>
<body>
<form action="/Vacancy/Apply/abc123" method="post">
  <input type="hidden" name="__RequestVerificationToken" value="TEST_CSRF_TOKEN_12345" />
  <input type="text" name="ApplicationForm.FirstName" />
  <input type="text" name="ApplicationForm.LastName" />
  <input type="text" name="ApplicationForm.Email" />
  <input type="file" name="cvUpload" />
</form>
<h1>Apply for this job</h1>
</body>
</html>"""

SUCCESS_HTML = """<!DOCTYPE html>
<html><body>
<h1>Your application has been submitted successfully!</h1>
<p>Thank you for applying to Hire Resolve.</p>
</body></html>"""

ERROR_HTML = """<!DOCTYPE html>
<html><body>
<form action="/Vacancy/Apply/abc123" method="post">
  <span class="field-validation-error">First name is required.</span>
</form>
</body></html>"""


def _make_form_spec(code: str = "abc123") -> FormSpec:
    from envoy.ats.hire_resolve import _STANDARD_QUESTIONS
    return FormSpec(
        job_id=1,
        ats_type="hire_resolve",
        board_token=code,
        questions=list(_STANDARD_QUESTIONS),
    )


def _make_filled_form(code: str = "abc123") -> FilledForm:
    return FilledForm(
        form_spec=_make_form_spec(code),
        answers=[
            FilledAnswer(name="ApplicationForm.FirstName", value="John", source="profile"),
            FilledAnswer(name="ApplicationForm.LastName", value="Smith", source="profile"),
            FilledAnswer(name="ApplicationForm.Email", value="john@example.com", source="profile"),
            FilledAnswer(name="ApplicationForm.Phone", value="+27821234567", source="profile"),
            FilledAnswer(name="ApplicationForm.GenderId", value="Male", source="profile"),
            FilledAnswer(name="ApplicationForm.NationalityId", value="1", source="profile"),
            FilledAnswer(name="ApplicationForm.WorkEligibilityId", value="1", source="profile"),
        ],
        resume_path="/tmp/cv.pdf",
        cover_letter=None,
    )


def _mock_http_response(status_code: int, text: str, url: str = "", json_data: dict | None = None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.url = url
    resp.cookies = {}
    resp.headers = {"content-type": "text/html"}
    if json_data is not None:
        resp.headers["content-type"] = "application/json; charset=utf-8"
        resp.json.return_value = json_data
    return resp


# ── detect() ─────────────────────────────────────────────────────────────────

class TestDetect:
    def test_detect_true_for_simplify_hr(self):
        adapter = HireResolveATSAdapter()
        assert adapter.detect("https://hireresolve.simplify.hr/vacancy/abc123") is True

    def test_detect_true_for_apply_url(self):
        adapter = HireResolveATSAdapter()
        assert adapter.detect("https://hireresolve.simplify.hr/Vacancy/Apply/abc123") is True

    def test_detect_false_for_other_domains(self):
        adapter = HireResolveATSAdapter()
        assert adapter.detect("https://hireresolve.co.za/job/engineer/") is False
        assert adapter.detect("https://simplify.hr/vacancy/xyz") is False
        assert adapter.detect("https://greenhouse.io/jobs/123") is False
        assert adapter.detect("") is False


# ── get_form() ────────────────────────────────────────────────────────────────

class TestGetForm:
    def test_returns_standard_questions(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/abc123"}

        with patch("httpx.get", return_value=_mock_http_response(200, APPLY_PAGE_HTML)):
            spec = adapter.get_form(job)

        assert spec.ats_type == "hire_resolve"
        assert spec.board_token == "abc123"
        assert len(spec.questions) > 0
        names = [q.name for q in spec.questions]
        assert "ApplicationForm.FirstName" in names
        assert "ApplicationForm.LastName" in names
        assert "ApplicationForm.Email" in names
        assert "cvUpload" in names

    def test_vacancy_code_stored_in_board_token(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/abc123"}

        with patch("httpx.get", return_value=_mock_http_response(200, APPLY_PAGE_HTML)):
            spec = adapter.get_form(job)

        assert spec.board_token == "abc123"

    def test_raises_blocked_when_http_error(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/abc123"}

        with patch("httpx.get", return_value=_mock_http_response(404, "Not Found")):
            with pytest.raises(ATSBlockedError):
                adapter.get_form(job)

    def test_raises_blocked_when_no_vacancy_code(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": ""}

        with pytest.raises(ATSBlockedError):
            adapter.get_form(job)

    def test_raises_blocked_when_page_not_an_apply_form(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/expired"}

        # Home page redirect — no "apply for" in title
        with patch("httpx.get", return_value=_mock_http_response(200, "<html><body>Jobs at Hire Resolve</body></html>")):
            with pytest.raises(ATSBlockedError):
                adapter.get_form(job)


# ── submit() ─────────────────────────────────────────────────────────────────

class TestSubmit:
    def test_successful_submission(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/abc123"}
        filled = _make_filled_form()

        upload_resp = _mock_http_response(200, "", json_data={"fileId": 79811607, "fileName": "cv.pdf"})
        upload_resp.headers["content-type"] = "application/json; charset=utf-8"
        upload_resp.url = "https://hireresolve.simplify.hr/File/UploadCv"

        success_resp = _mock_http_response(200, SUCCESS_HTML, url="https://hireresolve.simplify.hr/Vacancy/ApplicationSuccess/abc123")

        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        mock_client.get.return_value = _mock_http_response(200, APPLY_PAGE_HTML)
        mock_client.post.side_effect = [upload_resp, success_resp]

        with patch("httpx.Client", return_value=mock_client):
            with patch("pathlib.Path.exists", return_value=True):
                with patch("builtins.open", mock_open(read_data=b"%PDF-1.4")):
                    result = adapter.submit(job, filled)

        assert result.success is True
        assert result.adapter == "hire_resolve"
        assert result.external_id == "abc123"

    def test_fails_when_no_resume_path(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/abc123"}
        filled = FilledForm(
            form_spec=_make_form_spec(),
            answers=[],
            resume_path="",
            cover_letter=None,
        )

        with patch("httpx.get", return_value=_mock_http_response(200, APPLY_PAGE_HTML)):
            result = adapter.submit(job, filled)

        assert result.success is False
        assert "resume_path" in result.notes.lower() or "no resume" in result.notes.lower()

    def test_fails_when_no_vacancy_code(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": ""}
        filled = FilledForm(
            form_spec=FormSpec(job_id=1, ats_type="hire_resolve", board_token=None),
            answers=[],
            resume_path="/tmp/cv.pdf",
            cover_letter=None,
        )

        result = adapter.submit(job, filled)
        assert result.success is False

    def test_returns_form_errors_on_failure(self):
        adapter = HireResolveATSAdapter()
        job = {"id": 1, "apply_url": "https://hireresolve.simplify.hr/vacancy/abc123"}
        filled = _make_filled_form()

        upload_resp = _mock_http_response(200, "", json_data={"fileId": 99, "fileName": "cv.pdf"})
        upload_resp.headers["content-type"] = "application/json; charset=utf-8"

        error_resp = _mock_http_response(200, ERROR_HTML, url="https://hireresolve.simplify.hr/Vacancy/Apply/abc123")

        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        mock_client.get.return_value = _mock_http_response(200, APPLY_PAGE_HTML)
        mock_client.post.side_effect = [upload_resp, error_resp]

        with patch("httpx.Client", return_value=mock_client):
            with patch("pathlib.Path.exists", return_value=True):
                with patch("builtins.open", mock_open(read_data=b"%PDF-1.4")):
                    result = adapter.submit(job, filled)

        assert result.success is False


# ── Helper functions ──────────────────────────────────────────────────────────

class TestHelpers:
    def test_extract_vacancy_code_from_vacancy_url(self):
        assert _extract_vacancy_code("https://hireresolve.simplify.hr/vacancy/abc123") == "abc123"

    def test_extract_vacancy_code_from_apply_url(self):
        assert _extract_vacancy_code("https://hireresolve.simplify.hr/Vacancy/Apply/abc123") == "abc123"

    def test_extract_vacancy_code_empty(self):
        assert _extract_vacancy_code("") is None

    def test_extract_csrf_token(self):
        token = _extract_csrf_token(APPLY_PAGE_HTML)
        assert token == "TEST_CSRF_TOKEN_12345"

    def test_extract_csrf_token_not_found(self):
        assert _extract_csrf_token("<html></html>") is None

    def test_resolve_gender_male_string(self):
        assert _resolve_gender("Male") == "1"
        assert _resolve_gender("male") == "1"
        assert _resolve_gender("m") == "1"
        assert _resolve_gender("1") == "1"

    def test_resolve_gender_female_string(self):
        assert _resolve_gender("Female") == "2"
        assert _resolve_gender("female") == "2"
        assert _resolve_gender("2") == "2"

    def test_resolve_gender_unknown(self):
        assert _resolve_gender("Prefer not to say") == ""

    def test_resolve_nationality_default_south_africa(self):
        assert _resolve_nationality("") == "1"
        assert _resolve_nationality("South Africa") == "1"

    def test_resolve_nationality_numeric_passthrough(self):
        assert _resolve_nationality("201") == "201"

    def test_resolve_work_eligibility_citizen_default(self):
        assert _resolve_work_eligibility("") == "1"
        assert _resolve_work_eligibility("citizen") == "1"

    def test_resolve_work_eligibility_sponsorship(self):
        assert _resolve_work_eligibility("sponsor") == "3"
        assert _resolve_work_eligibility("requires sponsorship") == "3"
        assert _resolve_work_eligibility("3") == "3"

    def test_resolve_work_eligibility_visa(self):
        assert _resolve_work_eligibility("work visa") == "2"
        assert _resolve_work_eligibility("2") == "2"

    def test_is_success_response_by_url(self):
        resp = MagicMock()
        resp.url = "https://hireresolve.simplify.hr/Vacancy/ApplicationSuccess/abc123"
        resp.text = ""
        assert _is_success_response(resp) is True

    def test_is_success_response_by_body(self):
        resp = MagicMock()
        resp.url = "https://hireresolve.simplify.hr/Vacancy/Apply/abc123"
        resp.text = "Your application has been submitted successfully."
        assert _is_success_response(resp) is True

    def test_is_not_success_response(self):
        resp = MagicMock()
        resp.url = "https://hireresolve.simplify.hr/Vacancy/Apply/abc123"
        resp.text = ERROR_HTML
        assert _is_success_response(resp) is False


# ── Integration smoke test ────────────────────────────────────────────────────

@pytest.mark.integration
def test_live_get_form():
    """Smoke test: get_form() against a real Hire Resolve vacancy."""
    adapter = HireResolveATSAdapter()
    # Use a known vacancy that should be long-lived
    job = {
        "id": 1,
        "apply_url": "https://hireresolve.simplify.hr/vacancy/ndvtnr",
    }

    spec = adapter.get_form(job)

    assert spec.ats_type == "hire_resolve"
    assert spec.board_token == "ndvtnr"
    assert len(spec.questions) > 0
    names = [q.name for q in spec.questions]
    assert "ApplicationForm.FirstName" in names
    assert "ApplicationForm.Email" in names
