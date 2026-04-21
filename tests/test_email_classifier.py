"""
Unit tests for EmailClassifier (Phase 5b).

All tests are pure-unit — no network, no DB, no @pytest.mark.integration.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from envoy.email.classifier import EmailClassifier, VALID_CATEGORIES


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _email(subject: str = "", body: str = "", sender: str = "hr@company.com") -> dict:
    return {"subject": subject, "body": body, "sender": sender, "thread_id": "t1"}


# ---------------------------------------------------------------------------
# Keyword heuristics
# ---------------------------------------------------------------------------


def test_keyword_rejection():
    email = _email(
        subject="Update on your application",
        body="Unfortunately, we will not be moving forward with your application.",
    )
    category, conf = EmailClassifier().classify(email)
    assert category == "rejection"
    assert conf >= 0.7


def test_keyword_interview_invite():
    email = _email(subject="Interview invitation — Senior Engineer role")
    category, conf = EmailClassifier().classify(email)
    assert category == "interview_invite"
    assert conf >= 0.7


def test_keyword_automated_ack():
    email = _email(
        subject="Application received",
        body="Do not reply to this email. Your application has been received.",
    )
    category, conf = EmailClassifier().classify(email)
    assert category == "automated_ack"
    assert conf >= 0.7


def test_keyword_offer():
    email = _email(
        subject="Offer letter",
        body="We are pleased to offer you the position.",
    )
    category, conf = EmailClassifier().classify(email)
    assert category == "offer"
    assert conf >= 0.7


def test_keyword_assessment():
    email = _email(
        subject="Your coding challenge",
        body="Please complete the HackerRank assessment within 48 hours.",
    )
    category, conf = EmailClassifier().classify(email)
    assert category == "assessment"
    assert conf >= 0.7


# ---------------------------------------------------------------------------
# LLM fallback
# ---------------------------------------------------------------------------


def test_low_confidence_falls_back_to_llm():
    """No keyword match triggers LLM; LLM result is used when it returns valid category."""
    mock_llm = MagicMock()
    mock_llm.complete_structured.return_value = {
        "category": "interview_invite",
        "confidence": 0.9,
        "reasoning": "invite language detected",
    }
    email = _email(subject="", body="We would love to connect with you soon.")
    category, conf = EmailClassifier(llm_client=mock_llm).classify(email)
    assert category == "interview_invite"
    assert conf == 0.9
    mock_llm.complete_structured.assert_called_once()


def test_no_llm_returns_unknown():
    """No keyword match + no LLM → ('unknown', 0.0)."""
    email = _email(subject="Hello", body="Just a random unrelated email.")
    category, conf = EmailClassifier(llm_client=None).classify(email)
    assert category == "unknown"
    assert conf == 0.0


def test_llm_invalid_category_falls_back():
    """LLM returning an invalid category string → ('unknown', 0.5)."""
    mock_llm = MagicMock()
    mock_llm.complete_structured.return_value = {
        "category": "definitely_not_a_valid_category",
        "confidence": 0.95,
    }
    email = _email(subject="", body="Some ambiguous email text here.")
    category, conf = EmailClassifier(llm_client=mock_llm).classify(email)
    assert category == "unknown"
    assert conf == 0.5


def test_llm_exception_falls_back_to_keyword_result():
    """LLM raising an exception → falls back to keyword result (or unknown)."""
    mock_llm = MagicMock()
    mock_llm.complete_structured.side_effect = RuntimeError("Ollama unreachable")
    # Body has a low-confidence keyword match (below 0.7 would trigger LLM)
    # Use an email with no keyword match so result is ("unknown", 0.0)
    email = _email(subject="", body="Random text.")
    category, conf = EmailClassifier(llm_client=mock_llm).classify(email)
    assert category == "unknown"
    assert conf == 0.0


# ---------------------------------------------------------------------------
# Monitor integration (patched DB)
# ---------------------------------------------------------------------------


def test_classify_updates_email_log():
    """_process_message() must call update_email_log_category after logging."""
    from envoy.email.monitor import EmailMonitor

    mock_db = MagicMock()
    mock_db.get_email_log_by_message_id.return_value = None
    mock_db.get_application.return_value = None
    mock_db.get_application_by_thread_id.return_value = None
    mock_db.get_outreach_by_thread_id.return_value = None
    mock_db.get_outreach_by_sender.return_value = None

    mock_creds = MagicMock()
    mock_creds.get.side_effect = lambda k: f"dummy_{k}"

    mock_gmail = MagicMock()
    raw_msg = {
        "id": "msg001",
        "threadId": "thread001",
        "payload": {
            "headers": [
                {"name": "From", "value": "hr@example.com"},
                {"name": "To", "value": "candidate@gmail.com"},
                {"name": "Subject", "value": "Update on your application"},
                {"name": "Date", "value": "Mon, 1 Jan 2024 10:00:00 +0000"},
            ],
            "mimeType": "text/plain",
            "body": {
                "data": __import__("base64").urlsafe_b64encode(
                    b"Unfortunately we will not be moving forward."
                ).decode()
            },
        },
    }
    mock_db.get_settings.return_value = {"email.gmail_history_id": "h1"}
    mock_gmail.list_message_ids_since.return_value = (["msg001"], "h2")
    mock_gmail.get_message.return_value = raw_msg

    with patch("envoy.email.monitor.GmailClient", return_value=mock_gmail):
        monitor = EmailMonitor(mock_db, mock_creds, "candidate@gmail.com")
        monitor.poll()

    mock_db.update_email_log_category.assert_called_once_with("msg001", "rejection")


def test_low_confidence_skips_state_update():
    """When classifier confidence < 0.7, update_application_email_status must NOT be called."""
    from envoy.email.monitor import EmailMonitor

    mock_llm = MagicMock()
    mock_llm.complete_structured.return_value = {
        "category": "unknown",
        "confidence": 0.5,
    }

    mock_db = MagicMock()
    mock_db.get_email_log_by_message_id.return_value = None
    # Return an application so that app_id is not None
    mock_app_row = MagicMock()
    mock_app_row.__getitem__ = MagicMock(return_value=42)
    mock_db.get_application_by_thread_id.return_value = None
    mock_db.get_outreach_by_thread_id.return_value = None
    mock_db.get_outreach_by_sender.return_value = None

    mock_creds = MagicMock()
    mock_creds.get.side_effect = lambda k: f"dummy_{k}"

    mock_gmail = MagicMock()
    raw_msg = {
        "id": "msg002",
        "threadId": "thread_xyz",
        "payload": {
            "headers": [
                {"name": "From", "value": "recruiter@example.com"},
                {"name": "To", "value": "candidate+app42@gmail.com"},
                {"name": "Subject", "value": "Random ambiguous email"},
                {"name": "Date", "value": "Mon, 1 Jan 2024 11:00:00 +0000"},
            ],
            "mimeType": "text/plain",
            "body": {
                "data": __import__("base64").urlsafe_b64encode(
                    b"Some totally ambiguous content with no clear signal."
                ).decode()
            },
        },
    }
    mock_db.get_settings.return_value = {"email.gmail_history_id": "h1"}
    mock_gmail.list_message_ids_since.return_value = (["msg002"], "h2")
    mock_gmail.get_message.return_value = raw_msg

    # Return a valid application row for the +app42 tag lookup
    mock_app_row2 = MagicMock()
    mock_app_row2.__getitem__ = lambda self, k: 42 if k == "id" else None
    mock_db.get_application.return_value = mock_app_row2

    with patch("envoy.email.monitor.GmailClient", return_value=mock_gmail):
        monitor = EmailMonitor(mock_db, mock_creds, "candidate@gmail.com", llm_client=mock_llm)
        monitor.poll()

    # category still written to email_log
    mock_db.update_email_log_category.assert_called_once_with("msg002", "unknown")
    # but application state NOT updated because confidence < 0.7
    mock_db.update_application_email_status.assert_not_called()


# ---------------------------------------------------------------------------
# VALID_CATEGORIES completeness
# ---------------------------------------------------------------------------


def test_all_valid_categories_present():
    """Ensure the VALID_CATEGORIES set contains the expected values."""
    expected = {
        "automated_ack",
        "rejection",
        "interview_invite",
        "assessment",
        "offer",
        "follow_up_needed",
        "unknown",
        "job_alert",
        "inbound_outreach",  # Phase 11a
    }
    assert VALID_CATEGORIES == expected
