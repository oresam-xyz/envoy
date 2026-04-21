"""Unit tests for EmailATSAdapter and GmailClient.send_message()."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from envoy.ats.email import EmailATSAdapter, _extract_email
from envoy.ats.schemas import FilledForm, FormSpec
from envoy.email.monitor import _app_alias_tag


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_filled_form(
    cover_letter: str | None = "Dear Hiring Team, I am excited to apply.",
    resume_path: str = "",
    app_id: int | None = None,
) -> FilledForm:
    spec = FormSpec(job_id=1, ats_type="email", board_token=None, questions=[])
    return FilledForm(
        form_spec=spec,
        answers=[],
        resume_path=resume_path,
        cover_letter=cover_letter,
        app_id=app_id,
    )


def _email_job(apply_url: str = "mailto:recruiter@acme.com") -> dict:
    return {
        "id": 42,
        "title": "Backend Engineer",
        "company": "Acme Corp",
        "apply_url": apply_url,
    }


# ---------------------------------------------------------------------------
# _extract_email
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        ("mailto:recruiter@acme.com", "recruiter@acme.com"),
        ("mailto:recruiter@acme.com?subject=Job+Application", "recruiter@acme.com"),
        ("mailto:recruiter@acme.com?subject=Hi&cc=other@acme.com", "recruiter@acme.com"),
        ("MAILTO:RECRUITER@ACME.COM", "RECRUITER@ACME.COM"),
        # Plain email addresses (no mailto: scheme)
        ("recruiter@acme.com", "recruiter@acme.com"),
        ("apply+jobs@corp.co.za", "apply+jobs@corp.co.za"),
    ],
)
def test_extract_email(url: str, expected: str) -> None:
    assert _extract_email(url) == expected


# ---------------------------------------------------------------------------
# detect()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        ("mailto:recruiter@acme.com", True),
        ("mailto:recruiter@acme.com?subject=Job", True),
        ("MAILTO:recruiter@acme.com", True),
        # Plain email addresses
        ("recruiter@acme.com", True),
        ("apply+jobs@corp.co.za", True),
        ("hr@company.io", True),
        # Non-email URLs
        ("https://boards.greenhouse.io/acme/jobs/1", False),
        ("http://localhost:8889/v1/boards/mock/jobs/1001", False),
        ("", False),
    ],
)
def test_detect(url: str, expected: bool) -> None:
    adapter = EmailATSAdapter(gmail_client=None)
    assert adapter.detect(url) is expected


# ---------------------------------------------------------------------------
# get_form()
# ---------------------------------------------------------------------------


def test_get_form_returns_empty_form_spec() -> None:
    adapter = EmailATSAdapter(gmail_client=None)
    spec = adapter.get_form(_email_job())
    assert spec.ats_type == "email"
    assert spec.job_id == 42
    assert spec.questions == []
    assert spec.board_token is None


# ---------------------------------------------------------------------------
# submit() — failure paths
# ---------------------------------------------------------------------------


def test_submit_without_gmail_client_returns_failure() -> None:
    adapter = EmailATSAdapter(gmail_client=None)
    result = adapter.submit(_email_job(), _make_filled_form(app_id=1))
    assert result.success is False
    assert result.adapter == "email"
    assert "gmail" in (result.notes or "").lower()


def test_submit_invalid_email_in_apply_url_returns_failure() -> None:
    adapter = EmailATSAdapter(gmail_client=MagicMock())
    result = adapter.submit(_email_job("mailto:"), _make_filled_form())
    assert result.success is False
    assert result.adapter == "email"


# ---------------------------------------------------------------------------
# submit() — success paths
# ---------------------------------------------------------------------------


def test_submit_sends_email_with_resume(tmp_path: Path) -> None:
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF-1.4 fake content")

    mock_gmail = MagicMock()
    mock_gmail.get_profile.return_value = {"emailAddress": "user@gmail.com"}
    mock_gmail.send_message.return_value = ("msg_abc123", "thread_abc123")

    adapter = EmailATSAdapter(gmail_client=mock_gmail)
    filled = _make_filled_form(
        cover_letter="Dear Hiring Team, I am excited to apply.",
        resume_path=str(resume),
        app_id=7,
    )
    result = adapter.submit(_email_job(), filled)

    assert result.success is True
    assert result.adapter == "email"
    assert result.external_id == "msg_abc123"

    mock_gmail.send_message.assert_called_once_with(
        to="recruiter@acme.com",
        subject="Application for Backend Engineer at Acme Corp",
        body="Dear Hiring Team, I am excited to apply.",
        from_address=f"user+{_app_alias_tag(7)}@gmail.com",
        resume_path=str(resume),
        attachment_filename=None,
    )


def test_submit_uses_fallback_body_when_no_cover_letter() -> None:
    mock_gmail = MagicMock()
    mock_gmail.get_profile.return_value = {"emailAddress": "user@gmail.com"}
    mock_gmail.send_message.return_value = ("msg_xyz", "thread_xyz")

    adapter = EmailATSAdapter(gmail_client=mock_gmail)
    result = adapter.submit(_email_job(), _make_filled_form(cover_letter=None, app_id=3))

    assert result.success is True
    _, kwargs = mock_gmail.send_message.call_args
    assert kwargs["body"]
    assert "application" in kwargs["body"].lower()


def test_submit_no_alias_when_app_id_is_none() -> None:
    mock_gmail = MagicMock()
    mock_gmail.get_profile.return_value = {"emailAddress": "user@gmail.com"}
    mock_gmail.send_message.return_value = ("msg_001", "thread_001")

    adapter = EmailATSAdapter(gmail_client=mock_gmail)
    result = adapter.submit(_email_job(), _make_filled_form(app_id=None))

    assert result.success is True
    _, kwargs = mock_gmail.send_message.call_args
    assert kwargs["from_address"] is None


def test_submit_handles_send_failure_gracefully() -> None:
    mock_gmail = MagicMock()
    mock_gmail.get_profile.return_value = {"emailAddress": "user@gmail.com"}
    mock_gmail.send_message.side_effect = Exception("network timeout")

    adapter = EmailATSAdapter(gmail_client=mock_gmail)
    result = adapter.submit(_email_job(), _make_filled_form(app_id=5))

    assert result.success is False
    assert result.adapter == "email"
    assert "timeout" in (result.notes or "").lower()


def test_submit_caches_sender_email() -> None:
    """get_profile() is called at most once per adapter instance."""
    mock_gmail = MagicMock()
    mock_gmail.get_profile.return_value = {"emailAddress": "user@gmail.com"}
    mock_gmail.send_message.return_value = ("msg_001", "thread_001")

    adapter = EmailATSAdapter(gmail_client=mock_gmail)
    adapter.submit(_email_job(), _make_filled_form(app_id=1))
    adapter.submit(_email_job(), _make_filled_form(app_id=2))

    mock_gmail.get_profile.assert_called_once()


def test_submit_uses_company_name_field() -> None:
    """company_name field takes priority over company for the subject line."""
    mock_gmail = MagicMock()
    mock_gmail.get_profile.return_value = {"emailAddress": "user@gmail.com"}
    mock_gmail.send_message.return_value = ("msg_002", "thread_002")

    job = {
        "id": 1,
        "title": "Staff Eng",
        "company_name": "Acme Corp (canonical)",
        "company": "acme",
        "apply_url": "mailto:hr@acme.com",
    }
    adapter = EmailATSAdapter(gmail_client=mock_gmail)
    adapter.submit(job, _make_filled_form(app_id=1))

    _, kwargs = mock_gmail.send_message.call_args
    assert "Acme Corp (canonical)" in kwargs["subject"]


# ---------------------------------------------------------------------------
# GmailClient.send_message() — unit tests with mocked _service
# ---------------------------------------------------------------------------


def test_gmail_send_message_plain_text() -> None:
    from envoy.email.gmail_client import GmailClient

    mock_service = MagicMock()
    mock_service.users().messages().send().execute.return_value = {"id": "sent_001"}

    client = object.__new__(GmailClient)
    client._service = mock_service

    msg_id, _thread_id = client.send_message(
        to="recruiter@acme.com",
        subject="Application for Eng at Acme",
        body="Dear Team,",
    )
    assert msg_id == "sent_001"
    send_call_kwargs = mock_service.users().messages().send.call_args[1]
    assert "raw" in send_call_kwargs["body"]


def test_gmail_send_message_with_attachment(tmp_path: Path) -> None:
    from envoy.email.gmail_client import GmailClient

    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(b"%PDF fake content")

    mock_service = MagicMock()
    mock_service.users().messages().send().execute.return_value = {"id": "sent_002"}

    client = object.__new__(GmailClient)
    client._service = mock_service

    msg_id, _thread_id = client.send_message(
        to="hr@co.com",
        subject="Subj",
        body="Body",
        resume_path=str(pdf),
    )
    assert msg_id == "sent_002"


def test_gmail_send_message_skips_attachment_for_missing_file(tmp_path: Path) -> None:
    from envoy.email.gmail_client import GmailClient

    mock_service = MagicMock()
    mock_service.users().messages().send().execute.return_value = {"id": "sent_003"}

    client = object.__new__(GmailClient)
    client._service = mock_service

    # Path does not exist — should not raise, just send without attachment
    result, _thread_id = client.send_message(
        to="hr@co.com",
        subject="Subj",
        body="Body",
        resume_path=str(tmp_path / "nonexistent.pdf"),
    )
    assert result == "sent_003"


def test_gmail_send_message_raises_on_api_failure() -> None:
    from envoy.email.gmail_client import GmailClient, GmailClientError

    mock_service = MagicMock()
    mock_service.users().messages().send().execute.side_effect = Exception("API down")

    client = object.__new__(GmailClient)
    client._service = mock_service

    with pytest.raises(GmailClientError, match="send_message failed"):
        client.send_message(to="hr@co.com", subject="S", body="B")
