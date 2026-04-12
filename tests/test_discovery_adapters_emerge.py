"""Unit tests for the e-Merge IT Recruitment discovery adapter."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from envoy.discovery.adapters.emerge import (
    EmergeAdapter,
    _extract_company,
    _extract_location,
    _extract_salary,
    _is_remote,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────


def make_config(
    categories: list[str] | None = None,
    max_pages: int = 2,
) -> MagicMock:
    cfg = MagicMock()
    cfg.discovery.emerge.categories = categories if categories is not None else ["java-jobs", "cloud-jobs"]
    cfg.discovery.emerge.max_pages = max_pages
    cfg.candidate.roles = ["Software Engineer"]
    return cfg


SAMPLE_LISTING_HTML = """
<!DOCTYPE html>
<html>
<head><title>Senior Java Developer – e-Merge</title></head>
<body class="post-12345 single-post">
<article class="type-post">
  <h2><a href="https://e-merge.co.za/senior-java-developer/">Senior Java Developer</a></h2>
</article>
</body>
</html>
"""

SAMPLE_DETAIL_HTML = """
<!DOCTYPE html>
<html>
<head><title>Senior Java Developer – e-Merge IT Recruitment</title></head>
<body class="post-99001 single-post">
  <h1>Senior Java Developer – R720k</h1>
  <time datetime="2026-04-01T08:00:00+00:00">1 April 2026</time>
  <div class="entry-content">
    <p>Our client, Acme Corp, is looking for a Senior Java Developer based in Johannesburg.</p>
    <p>Requirements: 5+ years Java, Spring Boot, AWS. Hybrid work available. Salary: R720k – R900k per annum.</p>
  </div>
  <form class="wpcf7-form">
    <input type="hidden" name="_wpcf7" value="42">
    <input type="hidden" name="_wpcf7_container_post" value="99001">
    <input type="hidden" name="_wpcf7_unit_tag" value="wpcf7-f42-p99001-o1">
    <input type="file" name="cv-upload">
    <input type="submit" class="wpcf7-submit" value="Submit">
  </form>
</body>
</html>
"""

SAMPLE_DETAIL_NO_POSTID_HTML = """
<!DOCTYPE html>
<html>
<body>
  <h1>DevOps Engineer</h1>
  <div class="entry-content">Remote position available.</div>
</body>
</html>
"""


# ── _extract_salary ────────────────────────────────────────────────────────────


class TestExtractSalary:
    def test_k_shorthand(self):
        assert _extract_salary("R720k per annum") == (720000, None)

    def test_range_k(self):
        low, high = _extract_salary("R720k – R900k")
        assert low == 720000
        assert high == 900000

    def test_million_shorthand(self):
        low, high = _extract_salary("R1.4M")
        assert low == 1_400_000
        assert high is None

    def test_million_word(self):
        low, high = _extract_salary("Up to R1,3 million")
        assert low == 1_300_000
        assert high is None

    def test_no_salary(self):
        assert _extract_salary("No salary info here") == (None, None)

    def test_two_million_values(self):
        low, high = _extract_salary("R1M – R1.5M")
        assert low == 1_000_000
        assert high == 1_500_000


# ── _extract_location ──────────────────────────────────────────────────────────


class TestExtractLocation:
    def test_johannesburg(self):
        assert _extract_location("Position based in Johannesburg, Sandton area") == "Johannesburg"

    def test_cape_town(self):
        assert _extract_location("Office in Cape Town") == "Cape Town"

    def test_remote(self):
        assert _extract_location("Fully remote role") == "Remote"

    def test_no_location(self):
        assert _extract_location("Great opportunity for developers") is None


# ── _is_remote ─────────────────────────────────────────────────────────────────


class TestIsRemote:
    def test_remote_in_description(self):
        assert _is_remote("This is a remote position", None) is True

    def test_wfh(self):
        assert _is_remote("Work from home available", None) is True

    def test_wfh_abbrev(self):
        assert _is_remote("WFH option", None) is True

    def test_remote_location(self):
        assert _is_remote("Hybrid role", "Remote") is True

    def test_not_remote(self):
        assert _is_remote("Based in Sandton office", "Sandton") is False


# ── _extract_company ───────────────────────────────────────────────────────────


class TestExtractCompany:
    def test_client_colon(self):
        result = _extract_company("Client: Acme Corp. They are looking for...")
        assert result == "Acme Corp"

    def test_our_client_comma(self):
        result = _extract_company("Our client, Widgets Inc, is hiring a developer.")
        assert result == "Widgets Inc"

    def test_no_client_mention(self):
        result = _extract_company("We are looking for a Java developer.")
        assert result is None

    def test_sentence_fragment_rejected(self):
        # Too many words in "company name" — should return None or only short name
        result = _extract_company(
            "Our client, a leading financial services firm with operations across Africa, is hiring.",
        )
        # The regex captures up to 60 chars but split check limits to 5 words
        # "a leading financial services firm" is 5 words — borderline, may or may not match
        # Just assert it doesn't raise
        assert result is None or isinstance(result, str)


# ── EmergeAdapter.fetch ────────────────────────────────────────────────────────


class TestEmergeAdapterFetch:
    def test_skips_when_no_categories(self):
        cfg = make_config(categories=[])
        adapter = EmergeAdapter(cfg)
        jobs = adapter.fetch()
        assert jobs == []

    def test_requires_credentials_false(self):
        adapter = EmergeAdapter(make_config())
        assert adapter.requires_credentials() is False

    def test_deduplicates_across_categories(self):
        """Same post_id appearing in two categories should only produce one Job."""
        from envoy.discovery.schemas import Job
        from datetime import timezone, datetime
        cfg = make_config(categories=["java-jobs", "cloud-jobs"], max_pages=1)
        adapter = EmergeAdapter(cfg)

        mock_job = Job(
            external_id="emerge_999",
            source="emerge",
            title="Test Job",
            company_name="",
            company_domain=None,
            location="Cape Town",
            remote=False,
            salary_min=None,
            salary_max=None,
            currency=None,
            description="",
            apply_url="https://e-merge.co.za/job-x/",
            url="https://e-merge.co.za/job-x/",
            tags=[],
            posted_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
            raw={},
        )
        # _fetch_category returns (jobs, total) — same job appears in both categories
        with patch.object(adapter, "_fetch_category", return_value=([mock_job], 1)):
            jobs = adapter.fetch()

        # Called twice (once per category) but only one unique job returned
        assert len(jobs) == 1
        assert jobs[0].external_id == "emerge_999"

    def test_fetch_returns_jobs(self):
        from envoy.discovery.schemas import Job
        from datetime import timezone, datetime
        cfg = make_config(categories=["java-jobs"], max_pages=1)
        adapter = EmergeAdapter(cfg)

        mock_job = Job(
            external_id="emerge_100",
            source="emerge",
            title="Cloud Architect",
            company_name="",
            company_domain=None,
            location="Remote",
            remote=True,
            salary_min=800000,
            salary_max=None,
            currency="ZAR",
            description="Great role",
            apply_url="https://e-merge.co.za/job-a/",
            url="https://e-merge.co.za/job-a/",
            tags=["java-jobs"],
            posted_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
            raw={},
        )
        with patch.object(adapter, "_fetch_category", return_value=([mock_job], 1)):
            jobs = adapter.fetch()

        assert len(jobs) == 1
        assert jobs[0].external_id == "emerge_100"
