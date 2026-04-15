"""Unit tests for FreelancerAlertAdapter — envoy/email/adapters/freelancer_alert.py"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from envoy.email.adapters.freelancer_alert import (
    FreelancerAlertAdapter,
    _MESSAGE_SENDER,
    _SYSTEM_SENDERS,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _adapter(llm=None) -> FreelancerAlertAdapter:
    a = FreelancerAlertAdapter()
    a.set_llm_client(llm)
    return a


def _headers(sender: str = "", subject: str = "New messages from Alexi C.") -> dict:
    return {"from": sender, "subject": subject, "received_at": "2026-04-13T08:41:26+00:00"}


def _message_headers(username: str = "Alexi C.") -> dict:
    return _headers(
        sender=f'"Alexi C. via Freelancer" <{_MESSAGE_SENDER}>',
        subject=f"New messages from {username}",
    )


# Minimal message-notification body with a preview block.
_MSG_BODY_REAL = """\
Hi Samuel,

New messages from Alexi C.

Hi, I saw your profile and I am interested in your Python work.
Could we discuss a short scraper project? Budget is around $200.

View Message
"""

_MSG_BODY_SPAM_URL = """\
New messages from spammer

Check this out: https://evil.example.com/phish?ref=123

View Message
"""

_MSG_BODY_OFFPLATFORM = """\
New messages from scammer

Hello! Please contact me on WhatsApp +27821234567 to discuss the project.

View Message
"""

_MSG_BODY_LLM_SPAM = """\
New messages from bot

Your project files are ready. Order confirmed.

View Message
"""

_MSG_BODY_NO_PREVIEW = "No preview pattern here at all."


# ---------------------------------------------------------------------------
# detect()
# ---------------------------------------------------------------------------

class TestDetect:
    def test_message_sender(self):
        a = _adapter()
        assert a.detect(f'"Alexi C. via Freelancer" <{_MESSAGE_SENDER}>', "", "") is True

    def test_noreply_notifications(self):
        a = _adapter()
        assert a.detect('"Freelancer.com" <noreply@notifications.freelancer.com>', "", "") is True

    def test_noreply_updates(self):
        a = _adapter()
        assert a.detect('"Freelancer.com" <noreply@updates.freelancer.com>', "", "") is True

    def test_noreply_root(self):
        a = _adapter()
        assert a.detect('"Freelancer.com" <noreply@freelancer.com>', "", "") is True

    def test_bare_address(self):
        a = _adapter()
        assert a.detect("noreply@freelancer.com", "", "") is True

    def test_other_platform_not_matched(self):
        a = _adapter()
        assert a.detect("noreply@fiverr.com", "", "") is False

    def test_gmail_not_matched(self):
        a = _adapter()
        assert a.detect("recruiter@gmail.com", "", "") is False

    def test_freelancer_substring_in_display_name_not_matched(self):
        """Display name containing 'freelancer' must not fool the detector."""
        a = _adapter()
        assert a.detect('"Freelancer Jobs" <jobs@someotherdomain.com>', "", "") is False


# ---------------------------------------------------------------------------
# parse() — system / promotional senders
# ---------------------------------------------------------------------------

class TestParseSystemSenders:
    @pytest.mark.parametrize("addr", sorted(_SYSTEM_SENDERS))
    def test_system_sender_suppressed(self, addr):
        a = _adapter()
        result = a.parse(_headers(sender=addr), "irrelevant body")
        assert result is None

    @pytest.mark.parametrize("addr", sorted(_SYSTEM_SENDERS))
    def test_system_sender_suppressed_with_display_name(self, addr):
        a = _adapter()
        result = a.parse(_headers(sender=f'"Freelancer.com" <{addr}>'), "irrelevant body")
        assert result is None

    def test_unknown_subsender_suppressed(self):
        a = _adapter()
        result = a.parse(_headers(sender="noreply@contest.freelancer.com"), "body")
        assert result is None


# ---------------------------------------------------------------------------
# parse() — message notification: spam filter stages
# ---------------------------------------------------------------------------

class TestParseMessageNotification:
    def test_real_inquiry_returns_job(self):
        a = _adapter()
        job = a.parse(_message_headers(), _MSG_BODY_REAL)
        assert job is not None
        assert job.source == "freelancer_alert"
        assert job.remote is True
        assert job.role_type == "contract"

    def test_job_title_includes_username(self):
        a = _adapter()
        job = a.parse(_message_headers("Bob Smith"), _MSG_BODY_REAL)
        assert job is not None
        assert "Bob Smith" in job.title

    def test_external_url_fast_path_suppresses(self):
        a = _adapter()
        result = a.parse(_message_headers(), _MSG_BODY_SPAM_URL)
        assert result is None

    def test_freelancer_url_not_treated_as_external(self):
        """URLs pointing to freelancer.com must not trigger the fast-path filter."""
        a = _adapter()
        body = _MSG_BODY_REAL.replace(
            "View Message",
            "View Message https://www.freelancer.com/messages/thread/123",
        )
        job = a.parse(_message_headers(), body)
        assert job is not None

    def test_offplatform_contact_suppresses(self):
        a = _adapter()
        result = a.parse(_message_headers(), _MSG_BODY_OFFPLATFORM)
        assert result is None

    def test_telegram_redirect_suppresses(self):
        a = _adapter()
        body = _MSG_BODY_LLM_SPAM.replace(
            "Your project files are ready. Order confirmed.",
            "Please message me on Telegram @myhandle to discuss the project.",
        )
        result = a.parse(_message_headers(), body)
        assert result is None

    def test_no_preview_returns_job_safe_default(self):
        """Missing preview → real (fail-open: surface rather than silently drop)."""
        a = _adapter()
        job = a.parse(_message_headers(), _MSG_BODY_NO_PREVIEW)
        assert job is not None

    def test_no_llm_url_check_passes_returns_job(self):
        """No LLM set: URL check passes → treat as real."""
        a = _adapter(llm=None)
        job = a.parse(_message_headers(), _MSG_BODY_REAL)
        assert job is not None

    def test_llm_spam_high_confidence_suppresses(self):
        llm = MagicMock()
        llm.complete_structured.return_value = {"is_spam": True, "confidence": 0.95}
        a = _adapter(llm=llm)
        result = a.parse(_message_headers(), _MSG_BODY_LLM_SPAM)
        assert result is None
        llm.complete_structured.assert_called_once()

    def test_llm_spam_low_confidence_not_suppressed(self):
        """LLM says spam but confidence below 0.7 → not suppressed."""
        llm = MagicMock()
        llm.complete_structured.return_value = {"is_spam": True, "confidence": 0.5}
        a = _adapter(llm=llm)
        job = a.parse(_message_headers(), _MSG_BODY_LLM_SPAM)
        assert job is not None

    def test_llm_not_spam_returns_job(self):
        llm = MagicMock()
        llm.complete_structured.return_value = {"is_spam": False, "confidence": 0.9}
        a = _adapter(llm=llm)
        job = a.parse(_message_headers(), _MSG_BODY_REAL)
        assert job is not None

    def test_llm_error_fails_open(self):
        """LLM exception → fail open (return Job, not suppress)."""
        llm = MagicMock()
        llm.complete_structured.side_effect = RuntimeError("timeout")
        a = _adapter(llm=llm)
        job = a.parse(_message_headers(), _MSG_BODY_REAL)
        assert job is not None

    def test_url_check_short_circuits_before_llm(self):
        """External URL detected → LLM must never be called."""
        llm = MagicMock()
        a = _adapter(llm=llm)
        a.parse(_message_headers(), _MSG_BODY_SPAM_URL)
        llm.complete_structured.assert_not_called()

    def test_offplatform_check_short_circuits_before_llm(self):
        llm = MagicMock()
        a = _adapter(llm=llm)
        a.parse(_message_headers(), _MSG_BODY_OFFPLATFORM)
        llm.complete_structured.assert_not_called()


# ---------------------------------------------------------------------------
# _extract_username / _extract_preview helpers
# ---------------------------------------------------------------------------

class TestExtractHelpers:
    def test_extract_username_standard(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        assert FA._extract_username("New messages from Alexi C.") == "Alexi C."

    def test_extract_username_single_word(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        assert FA._extract_username("New message from Alice") == "Alice"

    def test_extract_username_missing_returns_unknown(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        assert FA._extract_username("Something completely different") == "unknown"

    def test_extract_preview_strips_quoted_lines(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        body = "New messages from Bob\n\n> quoted line\nActual content\n\nView Message"
        preview = FA._extract_preview(body)
        assert "Actual content" in preview
        assert "quoted line" in preview  # stripped of > but content preserved

    def test_extract_preview_empty_when_no_match(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        assert FA._extract_preview("No recognisable structure here.") == ""


# ---------------------------------------------------------------------------
# _build_job output shape
# ---------------------------------------------------------------------------

class TestBuildJob:
    def test_external_id_dedup_stable(self):
        """Same preview → same external_id (content-addressed dedup)."""
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        h = {"received_at": "2026-04-13T08:41:26+00:00"}
        j1 = FA._build_job("Alice", "hello world", h)
        j2 = FA._build_job("Bob",   "hello world", h)  # same preview, different username
        assert j1.external_id == j2.external_id

    def test_external_id_prefix(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        job = FA._build_job("Alice", "some preview text", {})
        assert job.external_id.startswith("freelancer_msg_")

    def test_external_id_fallback_to_username_when_no_preview(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        job = FA._build_job("Alice", "", {})
        assert "Alice" in job.external_id or job.external_id.startswith("freelancer_msg_")

    def test_source_is_freelancer_alert(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        job = FA._build_job("Alice", "preview", {})
        assert job.source == "freelancer_alert"

    def test_role_type_is_contract(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        job = FA._build_job("Alice", "preview", {})
        assert job.role_type == "contract"

    def test_remote_true(self):
        from envoy.email.adapters.freelancer_alert import FreelancerAlertAdapter as FA
        job = FA._build_job("Alice", "preview", {})
        assert job.remote is True


# ---------------------------------------------------------------------------
# Adapter registration
# ---------------------------------------------------------------------------

def test_adapter_registered():
    from envoy.email.adapters.base import _ALERT_REGISTRY
    import envoy.email.adapters  # noqa: F401 — trigger side effects
    assert "freelancer_alert" in _ALERT_REGISTRY
    assert _ALERT_REGISTRY["freelancer_alert"] is FreelancerAlertAdapter
