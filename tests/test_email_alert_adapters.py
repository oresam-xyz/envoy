"""Unit tests for the job alert email adapter pattern — Phase 5e."""

from __future__ import annotations

import pytest

from envoy.email.adapters.base import (
    BaseJobAlertAdapter,
    _ALERT_REGISTRY,
    get_alert_adapters,
    register_alert,
)
from envoy.email.adapters.careerjunction import CareerJunctionAlertAdapter


# ---------------------------------------------------------------------------
# Real CJ alert email body (stripped from the live Psybergate email, Apr 2026)
# ---------------------------------------------------------------------------

_CJ_BODY = """\
Job Agent Express
View in browser
http://media.careerjunction.co.za/o-lwiLKzHJJTOKrqeX
----------------
Instant Job Alert
----------------
Dear SAMUEL, a job has just been posted which we think you might be interested in, based on other jobs you have viewed or applied for on the site.


South Africa

Posted 07 Apr 2026 by Psybergate Pty Ltd

R Undisclosed

Contract Senior position

Expires in 2 days

Job 2635013 - PR000737


Psybergate is an IT company that builds bespoke software solutions and provides highly skilled resources to its clients.

We are looking for a JAVA Developer to join our client based in Sandton on a contract hybrid role.
What you will be doing:

 - Take full end-to-end accountability for software deliverables
 - Develop high-quality, scalable Java applications

What we are looking for:

 - 5+ years hands-on Java development experience
 - Strong Spring Boot, Micronaut, Hibernate experience

Desired Skills:

 - Spring Framework
 - Spring Boot
 - REST
 - SOAP API Development
 - CI/CD
 - DevOps
 - Azure DevOps


Apply: http://media.careerjunction.co.za/o-YwSqHWzteFLBm
"""

_CJ_SENDER = "CareerJunction Instant Job Alert <info@comms.careerjunction.co.za>"
_CJ_SUBJECT = "JAVA Developer"


# ---------------------------------------------------------------------------
# Registry tests
# ---------------------------------------------------------------------------


def test_register_alert_adds_to_registry():
    """@register_alert populates _ALERT_REGISTRY under the adapter's name."""
    # CareerJunction adapter is registered on import; verify it's there.
    assert "careerjunction_alert" in _ALERT_REGISTRY
    assert _ALERT_REGISTRY["careerjunction_alert"] is CareerJunctionAlertAdapter


def test_register_alert_rejects_empty_name():
    with pytest.raises(ValueError, match="non-empty"):
        @register_alert
        class _Bad(BaseJobAlertAdapter):
            name = ""
            def detect(self, s, sub, b): return False
            def parse(self, h, b): return None


def test_register_alert_rejects_duplicate_name():
    # Register once with a unique temp name
    @register_alert
    class _Temp(BaseJobAlertAdapter):
        name = "_test_duplicate_guard"
        def detect(self, s, sub, b): return False
        def parse(self, h, b): return None

    with pytest.raises(ValueError, match="Duplicate"):
        @register_alert
        class _TempDup(BaseJobAlertAdapter):
            name = "_test_duplicate_guard"
            def detect(self, s, sub, b): return False
            def parse(self, h, b): return None

    # Clean up so we don't pollute other tests
    _ALERT_REGISTRY.pop("_test_duplicate_guard", None)


def test_get_alert_adapters_returns_instances():
    adapters = get_alert_adapters()
    assert len(adapters) >= 1
    assert all(isinstance(a, BaseJobAlertAdapter) for a in adapters)
    names = {a.name for a in adapters}
    assert "careerjunction_alert" in names


# ---------------------------------------------------------------------------
# CareerJunctionAlertAdapter.detect() tests
# ---------------------------------------------------------------------------


def test_detect_positive():
    adapter = CareerJunctionAlertAdapter()
    assert adapter.detect(_CJ_SENDER, _CJ_SUBJECT, _CJ_BODY) is True


def test_detect_wrong_sender_returns_false():
    adapter = CareerJunctionAlertAdapter()
    assert adapter.detect("noreply@gmail.com", _CJ_SUBJECT, _CJ_BODY) is False


def test_detect_body_fingerprint_used_when_subject_lacks_keyword():
    """detect() should succeed on sender domain + body fingerprint even if subject doesn't say 'instant job alert'."""
    adapter = CareerJunctionAlertAdapter()
    assert adapter.detect(_CJ_SENDER, "JAVA Developer", _CJ_BODY) is True


def test_detect_correct_domain_but_unrelated_body_returns_false():
    """A CJ transactional email that isn't a job alert should not match."""
    adapter = CareerJunctionAlertAdapter()
    assert adapter.detect(
        "noreply@comms.careerjunction.co.za",
        "Password reset",
        "Click here to reset your password.",
    ) is False


# ---------------------------------------------------------------------------
# CareerJunctionAlertAdapter.parse() tests
# ---------------------------------------------------------------------------


def test_parse_full_example():
    adapter = CareerJunctionAlertAdapter()
    headers = {"subject": _CJ_SUBJECT, "received_at": "2026-04-07T09:39:26+00:00"}
    job = adapter.parse(headers, _CJ_BODY)

    assert job is not None
    assert job.external_id == "careerjunction_2635013"
    assert job.source == "careerjunction_alert"
    assert job.title == "JAVA Developer"
    assert job.company_name == "Psybergate Pty Ltd"
    assert job.location == "South Africa"
    assert job.apply_url == "https://www.careerjunction.co.za/application/apply-link/2635013"
    assert job.url == "https://www.careerjunction.co.za/job-2635013.aspx"
    assert job.currency == "ZAR"
    assert job.salary_min is None  # "R Undisclosed"
    assert job.salary_max is None
    assert job.posted_at is not None
    assert job.posted_at.year == 2026
    assert job.posted_at.month == 4
    assert job.posted_at.day == 7
    assert "Spring Framework" in job.tags
    assert "Spring Boot" in job.tags
    assert "REST" in job.tags


def test_parse_returns_none_when_no_job_id():
    adapter = CareerJunctionAlertAdapter()
    body_no_id = _CJ_BODY.replace("Job 2635013 - PR000737", "")
    job = adapter.parse({"subject": "JAVA Developer", "received_at": ""}, body_no_id)
    assert job is None


def test_parse_fallback_company_name_when_regex_misses():
    adapter = CareerJunctionAlertAdapter()
    body_no_company = _CJ_BODY.replace("Posted 07 Apr 2026 by Psybergate Pty Ltd", "Posted 07 Apr 2026 by ")
    job = adapter.parse({"subject": "JAVA Developer", "received_at": ""}, body_no_company)
    # Should still return a Job with fallback company name, not raise
    assert job is not None
    assert job.company_name in ("Unknown", "")


def test_parse_returns_none_when_subject_empty():
    adapter = CareerJunctionAlertAdapter()
    job = adapter.parse({"subject": "", "received_at": ""}, _CJ_BODY)
    assert job is None


def test_parse_description_excludes_skills_section():
    adapter = CareerJunctionAlertAdapter()
    job = adapter.parse({"subject": "JAVA Developer", "received_at": ""}, _CJ_BODY)
    assert job is not None
    assert "Spring Framework" not in job.description  # skills are in tags, not desc
    assert "Psybergate is an IT company" in job.description


def test_parse_salary_range():
    adapter = CareerJunctionAlertAdapter()
    body_with_salary = _CJ_BODY.replace("R Undisclosed", "R 800,000 - R 1,200,000")
    job = adapter.parse({"subject": "JAVA Developer", "received_at": ""}, body_with_salary)
    assert job is not None
    assert job.salary_min == 800000
    assert job.salary_max == 1200000
    assert job.currency == "ZAR"
