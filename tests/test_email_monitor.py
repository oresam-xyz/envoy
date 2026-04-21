"""Unit tests for Phase 5a email monitor — no live Gmail API calls."""

from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock, patch

import pytest

from envoy.email.monitor import (
    EmailMonitor,
    EmailMonitorError,
    _app_alias_tag,
    _extract_body,
    _parse_message,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_db(
    *,
    email_log_row=None,
    application_row=MagicMock(),
    all_applications=None,
) -> MagicMock:
    db = MagicMock()
    db.get_email_log_by_message_id.return_value = email_log_row
    db.get_application.return_value = application_row
    db.get_application_by_thread_id.return_value = None
    db.get_all_applications.return_value = all_applications if all_applications is not None else []
    db.get_settings.return_value = {"email.gmail_history_id": "h1"}
    db.log_email.return_value = 1
    db.get_outreach_by_thread_id.return_value = None
    db.get_outreach_by_sender.return_value = None
    return db


def _make_credentials(
    *,
    client_id="cid",
    client_secret="csecret",
    refresh_token="rtoken",
) -> MagicMock:
    store = MagicMock()
    store.get.side_effect = lambda k: {
        "gmail_client_id": client_id,
        "gmail_client_secret": client_secret,
        "gmail_refresh_token": refresh_token,
    }.get(k)
    return store


def _make_monitor(db=None, credentials_store=None) -> EmailMonitor:
    """Build an EmailMonitor with a mocked GmailClient."""
    db = db or _make_db()
    credentials_store = credentials_store or _make_credentials()
    with patch("envoy.email.monitor.GmailClient") as mock_client_cls:
        mock_client_cls.return_value = MagicMock()
        monitor = EmailMonitor(db, credentials_store, "user@gmail.com")
    return monitor


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _raw_message(
    *,
    msg_id="msg1",
    thread_id="thread1",
    from_="recruiter@company.com",
    to="user+app42@gmail.com",
    subject="Your application",
    date="Mon, 01 Apr 2024 10:00:00 +0000",
    body="Congratulations!",
) -> dict:
    return {
        "id": msg_id,
        "threadId": thread_id,
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": from_},
                {"name": "To", "value": to},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": date},
            ],
            "body": {"data": _b64(body)},
        },
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_poll_skips_already_logged_message():
    """Messages already in email_log are skipped."""
    db = _make_db(email_log_row={"id": 99, "message_id": "msg1"})
    monitor = _make_monitor(db=db)
    monitor._client.list_message_ids_since.return_value = (["msg1"], "h2")

    results = monitor.poll()

    assert results == []
    monitor._client.get_message.assert_not_called()


def test_poll_continues_on_message_failure():
    """A failure on one message does not prevent others from being processed."""
    db = _make_db()
    monitor = _make_monitor(db=db)
    monitor._client.list_message_ids_since.return_value = (["fail_msg", "ok_msg"], "h2")
    monitor._client.get_message.side_effect = [
        RuntimeError("network error"),
        _raw_message(msg_id="ok_msg", to="user@gmail.com"),
    ]

    results = monitor.poll()

    assert len(results) == 1
    assert results[0]["message_id"] == "ok_msg"


def test_link_application_via_app_tag():
    """A +app{id} tag in the To header resolves to the correct application id."""
    db = _make_db(application_row={"id": 42, "job_id": 7})
    monitor = _make_monitor(db=db)

    email = {"to": "user+app42@gmail.com", "message_id": "x", "thread_id": "t"}
    result = monitor._link_application(email)

    assert result == 42
    db.get_application.assert_called_once_with(42)


def test_link_application_missing_app_row(caplog):
    """Tag found but no matching application row → returns None and logs a warning."""
    db = _make_db(application_row=None)
    monitor = _make_monitor(db=db)

    email = {"to": "user+app99@gmail.com", "message_id": "x", "thread_id": "t"}
    with caplog.at_level("WARNING"):
        result = monitor._link_application(email)

    assert result is None
    assert any("app_id" in r.message or "+app tag" in r.message for r in caplog.records)


def test_link_application_via_hash_tag():
    """A +{8hex} alias in the To header resolves via hash-matching all app_ids."""
    tag = _app_alias_tag(42)
    app_row = {"id": 42}
    db = _make_db(all_applications=[app_row])
    monitor = _make_monitor(db=db)

    email = {"to": f"user+{tag}@gmail.com", "message_id": "x", "thread_id": "t"}
    result = monitor._link_application(email)

    assert result == 42
    db.get_all_applications.assert_called_once()


def test_link_application_hash_tag_not_found(caplog):
    """8-hex tag found but no app_id hashes to it → returns None and logs warning."""
    db = _make_db(all_applications=[{"id": 1}, {"id": 2}])
    monitor = _make_monitor(db=db)

    email = {"to": "user+deadbeef@gmail.com", "message_id": "x", "thread_id": "t"}
    with caplog.at_level("WARNING"):
        result = monitor._link_application(email)

    assert result is None
    assert any("hashed alias" in r.message for r in caplog.records)


def test_link_application_no_tag():
    """No alias in To header → returns None without querying the DB."""
    db = _make_db()
    monitor = _make_monitor(db=db)

    email = {"to": "user@gmail.com", "message_id": "x", "thread_id": "t"}
    result = monitor._link_application(email)

    assert result is None
    db.get_application.assert_not_called()


def test_parse_message_extracts_text_plain():
    """_parse_message decodes a text/plain payload correctly."""
    raw = _raw_message(body="Hello from recruiter", subject="Test subject")
    parsed = _parse_message(raw)

    assert parsed["message_id"] == "msg1"
    assert parsed["thread_id"] == "thread1"
    assert parsed["sender"] == "recruiter@company.com"
    assert parsed["to"] == "user+app42@gmail.com"
    assert parsed["subject"] == "Test subject"
    assert "Hello from recruiter" in parsed["body"]
    assert parsed["received_at"]  # non-empty ISO datetime


def test_invalid_email_raises():
    """Passing a non-Gmail address to EmailMonitor.__init__ raises EmailMonitorError."""
    db = _make_db()
    credentials_store = _make_credentials()

    with pytest.raises(EmailMonitorError, match="Gmail address"):
        with patch("envoy.email.monitor.GmailClient"):
            EmailMonitor(db, credentials_store, "user@outlook.com")


def test_missing_credentials_raises():
    """All credential keys returning None raises EmailMonitorError naming the missing keys."""
    db = _make_db()
    store = MagicMock()
    store.get.return_value = None  # all keys missing

    with pytest.raises(EmailMonitorError) as exc_info:
        with patch("envoy.email.monitor.GmailClient"):
            EmailMonitor(db, store, "user@gmail.com")

    msg = str(exc_info.value)
    assert "gmail_client_id" in msg
    assert "gmail_client_secret" in msg
    assert "gmail_refresh_token" in msg


# ---------------------------------------------------------------------------
# Phase 5e: job alert adapter hook tests
# ---------------------------------------------------------------------------


def _make_fake_alert_adapter(*, detect_result=True, parse_result=None):
    """Return a mock BaseJobAlertAdapter for use in monitor tests."""
    adapter = MagicMock()
    adapter.name = "fake_alert"
    adapter.detect.return_value = detect_result
    adapter.parse.return_value = parse_result
    # parse_all() is what the monitor calls — return a list or empty list
    adapter.parse_all.return_value = [parse_result] if parse_result is not None else []
    return adapter


def _make_fake_job():
    """Return a minimal mock Job object."""
    job = MagicMock()
    job.title = "Test Engineer"
    job.company_name = "Acme Corp"
    return job


def test_process_message_routes_job_alert_to_handler():
    """When an alert adapter matches and parses, handler.process() is called and classifier is skipped."""
    db = _make_db()
    monitor = _make_monitor(db=db)

    fake_job = _make_fake_job()
    adapter = _make_fake_alert_adapter(detect_result=True, parse_result=fake_job)
    monitor._alert_adapters = [adapter]

    handler = MagicMock()
    monitor._discovery_handler = handler

    raw = _raw_message(
        from_="info@comms.careerjunction.co.za",
        subject="Test Engineer",
        body="Instant Job Alert\nJob 99999 - REF\nSome description",
    )
    monitor._client.get_message.return_value = raw

    monitor._classifier.classify = MagicMock()

    result = monitor._process_message("msg1")

    handler.process.assert_called_once()
    call_args = handler.process.call_args
    assert call_args[0][0] == [fake_job]  # positional: list of jobs
    db.update_email_log_category.assert_called_with("msg1", "job_alert")
    monitor._classifier.classify.assert_not_called()
    assert result is not None
    assert result["application_id"] is None


def test_process_message_alert_parse_failure_falls_through():
    """When detect() matches but parse() returns None, classifier runs normally."""
    db = _make_db()
    monitor = _make_monitor(db=db)

    adapter = _make_fake_alert_adapter(detect_result=True, parse_result=None)
    monitor._alert_adapters = [adapter]

    raw = _raw_message(subject="Some Job", body="Instant Job Alert\nBody here")
    monitor._client.get_message.return_value = raw

    monitor._classifier.classify = MagicMock(return_value=("unknown", 0.5))

    monitor._process_message("msg1")

    monitor._classifier.classify.assert_called_once()


def test_process_message_no_alert_adapters_runs_classifier():
    """With no alert adapters registered, the classification pipeline runs unchanged."""
    db = _make_db()
    monitor = _make_monitor(db=db)
    monitor._alert_adapters = []

    raw = _raw_message(subject="Interview tomorrow", body="We'd like to schedule an interview.")
    monitor._client.get_message.return_value = raw

    monitor._classifier.classify = MagicMock(return_value=("interview_invite", 0.9))

    monitor._process_message("msg1")

    monitor._classifier.classify.assert_called_once()


def test_process_message_no_discovery_handler_still_logs_job_alert():
    """When discovery_handler is None, a matched alert is still logged as job_alert and returns early."""
    db = _make_db()
    monitor = _make_monitor(db=db)

    fake_job = _make_fake_job()
    adapter = _make_fake_alert_adapter(detect_result=True, parse_result=fake_job)
    monitor._alert_adapters = [adapter]
    monitor._discovery_handler = None  # explicitly no handler

    raw = _raw_message(
        from_="info@comms.careerjunction.co.za",
        subject="Test Engineer",
        body="Instant Job Alert\nJob 99999\nDescription",
    )
    monitor._client.get_message.return_value = raw
    monitor._classifier.classify = MagicMock()

    result = monitor._process_message("msg1")

    db.update_email_log_category.assert_called_with("msg1", "job_alert")
    monitor._classifier.classify.assert_not_called()
    assert result is not None
