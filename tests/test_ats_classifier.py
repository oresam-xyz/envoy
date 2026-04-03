"""Tests for the ATS URL classifier."""

from __future__ import annotations

import pytest

from job_agent.discovery.ats_classifier import classify_ats, extract_board_token


# ---------------------------------------------------------------------------
# classify_ats
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        # Greenhouse
        ("https://boards.greenhouse.io/stripe/jobs/123", "greenhouse"),
        ("https://stripe.greenhouse.io/jobs/456", "greenhouse"),
        ("https://acme.greenhouse.io/", "greenhouse"),
        # Lever
        ("https://jobs.lever.co/airbnb/abc-123", "lever"),
        ("https://airbnb.lever.co/apply", "lever"),
        # Workday
        ("https://acme.workday.com/en-US/d/jobs", "workday"),
        ("https://meta.wd5.myworkdayjobs.com/jobs", "workday"),
        # Email
        ("mailto:jobs@example.com", "email"),
        ("MAILTO:JOBS@EXAMPLE.COM", "email"),
        # Unknown
        ("https://example.com/careers/123", "unknown"),
        ("https://careers.example.com/jobs/456", "unknown"),
        ("", "unknown"),
    ],
)
def test_classify_ats(url: str, expected: str) -> None:
    assert classify_ats(url) == expected


# ---------------------------------------------------------------------------
# extract_board_token
# ---------------------------------------------------------------------------


def test_greenhouse_boards_slug() -> None:
    url = "https://boards.greenhouse.io/stripe/jobs/123456"
    assert extract_board_token(url, "greenhouse") == "stripe"


def test_greenhouse_subdomain_slug() -> None:
    url = "https://stripe.greenhouse.io/jobs/abc"
    assert extract_board_token(url, "greenhouse") == "stripe"


def test_lever_slug() -> None:
    url = "https://jobs.lever.co/airbnb/abc-123-def"
    assert extract_board_token(url, "lever") == "airbnb"


def test_unknown_url_returns_none() -> None:
    assert extract_board_token("https://example.com/careers", "unknown") is None


def test_workday_returns_none() -> None:
    assert extract_board_token("https://meta.workday.com/jobs", "workday") is None


def test_email_returns_none() -> None:
    assert extract_board_token("mailto:jobs@co.com", "email") is None


def test_empty_url_returns_none() -> None:
    assert extract_board_token("", "greenhouse") is None


def test_greenhouse_no_path_returns_none() -> None:
    # boards.greenhouse.io with no path segments
    url = "https://boards.greenhouse.io/"
    assert extract_board_token(url, "greenhouse") is None


def test_lever_no_path_returns_none() -> None:
    url = "https://jobs.lever.co/"
    assert extract_board_token(url, "lever") is None
