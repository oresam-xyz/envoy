"""
Unit tests for the Executive Placements discovery adapter.

All HTTP calls are mocked — no real network access.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from envoy.config import (
    AppConfig,
    CandidateConfig,
    DiscoveryConfig,
    DiscoverySourcesConfig,
    ExecutivePlacementsConfig,
)
from envoy.discovery.adapters.executive_placements import (
    ExecutivePlacementsAdapter,
    _is_remote,
    _parse_relative_date,
    _strip_html,
)


# ── HTML fixtures ─────────────────────────────────────────────────────────────

LISTING_HTML_ONE_ENTRY = """
<html><body>
  <div class="entry">
    <strong>Senior Python Developer</strong>
    Cape Town
    <span style="color:#888">3 days ago</span>
    <p>Build backend systems for fintech.</p>
    <a href="/Jobs/S/Senior-Python-Developer-1277574-Job-Search.asp">Details</a>
    <span data-jobid="1277574"></span>
  </div>
</body></html>
"""

LISTING_HTML_TWO_ENTRIES = """
<html><body>
  <div class="entry">
    <strong>Python Developer</strong>
    Johannesburg
    <span style="color:#888">today</span>
    <p>Python role at a fintech.</p>
    <a href="/Jobs/P/Python-Developer-111-Job-Search.asp">Details</a>
    <span data-jobid="111"></span>
  </div>
  <div class="entry">
    <strong>Java Engineer</strong>
    Remote
    <span style="color:#888">yesterday</span>
    <p>Build Java services.</p>
    <a href="/Jobs/J/Java-Engineer-222-Job-Search.asp">Details</a>
    <span data-jobid="222"></span>
  </div>
</body></html>
"""

LISTING_HTML_MISSING_JOBID = """
<html><body>
  <div class="entry">
    <strong>No ID Role</strong>
    Cape Town
    <p>Some description.</p>
  </div>
</body></html>
"""

LISTING_HTML_MISSING_TITLE = """
<html><body>
  <div class="entry">
    <p>Cape Town</p>
    <p>today</p>
    <p>Some description.</p>
    <span data-jobid="9999"></span>
  </div>
</body></html>
"""

LISTING_HTML_EMPTY = "<html><body></body></html>"

DESCRIPTION_HTML = "<p>We are looking for a <strong>Python Developer</strong> to join our team. " \
                   "You will work on distributed systems and lead a small engineering team.</p>"


# ── Helpers ───────────────────────────────────────────────────────────────────


def make_config(
    search_terms: list[str] | None = None,
    location: str = "",
    max_pages: int = 2,
    candidate_roles: list[str] | None = None,
    candidate_locations: list[str] | None = None,
) -> AppConfig:
    ep = ExecutivePlacementsConfig(
        search_terms=search_terms or [],
        location=location,
        max_pages=max_pages,
    )
    disc = DiscoveryConfig(
        sources=DiscoverySourcesConfig(executive_placements=True),
        executive_placements=ep,
    )
    return AppConfig(
        candidate=CandidateConfig(
            roles=candidate_roles if candidate_roles is not None else ["Engineer"],
            locations=candidate_locations if candidate_locations is not None else ["Cape Town"],
        ),
        discovery=disc,
    )


def mock_post_returns(listing_html: str, desc_html: str = DESCRIPTION_HTML):
    """Return a side_effect for httpx.post that returns listing_html for jobList
    and desc_html for getJobDescription."""
    def side_effect(url, data=None, **kwargs):
        mock = MagicMock()
        mock.status_code = 200
        if "jobList" in url:
            mock.text = listing_html
        else:
            mock.text = desc_html
        return mock
    return side_effect


# ── Config / skip behaviour ───────────────────────────────────────────────────


class TestConfig:
    def test_skips_when_no_search_terms_and_no_roles(self):
        cfg = make_config(search_terms=[], candidate_roles=[])
        adapter = ExecutivePlacementsAdapter(cfg)
        with patch("httpx.post") as mock_post:
            jobs = adapter.fetch()
        assert jobs == []
        mock_post.assert_not_called()

    def test_falls_back_to_candidate_roles(self):
        cfg = make_config(search_terms=[], candidate_roles=["Python Developer"])
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(LISTING_HTML_ONE_ENTRY)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert len(jobs) >= 1

    def test_uses_ep_search_terms_over_candidate_roles(self):
        cfg = make_config(search_terms=["Architect"], candidate_roles=["Engineer"])
        adapter = ExecutivePlacementsAdapter(cfg)

        calls = []

        def side_effect(url, data=None, **kwargs):
            calls.append(data)
            mock = MagicMock()
            mock.status_code = 200
            mock.text = LISTING_HTML_EMPTY
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                adapter.fetch()

        listing_calls = [d for d in calls if d.get("kwds")]
        assert any(d["kwds"] == "Architect" for d in listing_calls)
        assert not any(d["kwds"] == "Engineer" for d in listing_calls)

    def test_uses_ep_location_over_candidate_locations(self):
        cfg = make_config(
            search_terms=["Developer"],
            location="Durban",
            candidate_locations=["Cape Town"],
        )
        adapter = ExecutivePlacementsAdapter(cfg)

        calls = []

        def side_effect(url, data=None, **kwargs):
            calls.append(data)
            mock = MagicMock()
            mock.status_code = 200
            mock.text = LISTING_HTML_EMPTY
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                adapter.fetch()

        listing_calls = [d for d in calls if "city" in d]
        assert all(d["city"] == "Durban" for d in listing_calls)

    def test_falls_back_to_candidate_locations_when_ep_location_empty(self):
        cfg = make_config(
            search_terms=["Developer"],
            location="",
            candidate_locations=["Cape Town", "Johannesburg"],
        )
        adapter = ExecutivePlacementsAdapter(cfg)

        calls = []

        def side_effect(url, data=None, **kwargs):
            calls.append(data)
            mock = MagicMock()
            mock.status_code = 200
            mock.text = LISTING_HTML_EMPTY
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                adapter.fetch()

        listing_calls = [d for d in calls if "city" in d]
        cities = {d["city"] for d in listing_calls}
        assert "Cape Town" in cities
        assert "Johannesburg" in cities


# ── _parse_listing_html ───────────────────────────────────────────────────────


class TestParseListingHtml:
    def _get_adapter(self):
        return ExecutivePlacementsAdapter(make_config())

    def test_single_valid_entry(self):
        adapter = self._get_adapter()
        entries = adapter._parse_listing_html(LISTING_HTML_ONE_ENTRY, "python")
        assert len(entries) == 1
        e = entries[0]
        assert e["job_id"] == "1277574"
        assert e["title"] == "Senior Python Developer"
        assert e["location"] == "Cape Town"
        assert e["date_raw"] == "3 days ago"
        assert "fintech" in e["snippet"]
        assert e["apply_url"] == "https://www.executiveplacements.com/cvs.asp?jobID=1277574"

    def test_two_entries(self):
        adapter = self._get_adapter()
        entries = adapter._parse_listing_html(LISTING_HTML_TWO_ENTRIES, "dev")
        assert len(entries) == 2
        ids = {e["job_id"] for e in entries}
        assert {"111", "222"} == ids

    def test_missing_data_jobid_skipped(self):
        adapter = self._get_adapter()
        entries = adapter._parse_listing_html(LISTING_HTML_MISSING_JOBID, "dev")
        assert entries == []

    def test_missing_h2_skipped(self):
        adapter = self._get_adapter()
        entries = adapter._parse_listing_html(LISTING_HTML_MISSING_TITLE, "dev")
        assert entries == []

    def test_empty_page_returns_empty_list(self):
        adapter = self._get_adapter()
        entries = adapter._parse_listing_html(LISTING_HTML_EMPTY, "dev")
        assert entries == []

    def test_detail_url_constructed(self):
        adapter = self._get_adapter()
        entries = adapter._parse_listing_html(LISTING_HTML_ONE_ENTRY, "python")
        assert entries[0]["detail_url"] == (
            "https://www.executiveplacements.com"
            "/Jobs/S/Senior-Python-Developer-1277574-Job-Search.asp"
        )


# ── Description fetch ─────────────────────────────────────────────────────────


class TestDescriptionFetch:
    def test_fetches_and_strips_html(self):
        adapter = ExecutivePlacementsAdapter(make_config())

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = DESCRIPTION_HTML

        with patch("httpx.post", return_value=mock_resp):
            desc = adapter._fetch_description("1277574", "python")

        assert desc is not None
        assert "<" not in desc
        assert "Python Developer" in desc

    def test_falls_back_to_snippet_on_http_error(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        short_desc_html = "<p>short</p>"

        call_count = 0

        def side_effect(url, data=None, **kwargs):
            nonlocal call_count
            call_count += 1
            mock = MagicMock()
            if "getJobDescription" in url:
                mock.status_code = 500
                mock.text = ""
                return mock
            mock.status_code = 200
            mock.text = LISTING_HTML_ONE_ENTRY
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        # Job should still be returned — using snippet fallback
        assert len(jobs) >= 1
        # Description should be the snippet, not empty
        assert jobs[0].description  # non-empty

    def test_returns_none_on_empty_response(self):
        adapter = ExecutivePlacementsAdapter(make_config())

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "   "

        with patch("httpx.post", return_value=mock_resp):
            desc = adapter._fetch_description("1277574", "python")

        assert desc is None


# ── Normalisation ─────────────────────────────────────────────────────────────


class TestNormalisation:
    def test_external_id_prefixed(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(LISTING_HTML_ONE_ENTRY)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs[0].external_id == "ep_1277574"

    def test_source_is_executive_placements(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(LISTING_HTML_ONE_ENTRY)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs[0].source == "executive_placements"

    def test_apply_url_format(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(LISTING_HTML_ONE_ENTRY)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs[0].apply_url == "https://www.executiveplacements.com/cvs.asp?jobID=1277574"

    def test_currency_is_zar(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(LISTING_HTML_ONE_ENTRY)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs[0].currency == "ZAR"

    def test_remote_detected_from_location(self):
        remote_html = LISTING_HTML_TWO_ENTRIES  # "Remote" is in location of entry 2
        cfg = make_config(search_terms=["Java"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(remote_html)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        java_job = next(j for j in jobs if "Java" in j.title)
        assert java_job.remote is True

    def test_non_remote_not_flagged(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=mock_post_returns(LISTING_HTML_ONE_ENTRY)):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs[0].remote is False


# ── Pagination ────────────────────────────────────────────────────────────────


def _make_page_html(job_ids: list[str]) -> str:
    entries = ""
    for jid in job_ids:
        entries += f"""
  <div class="entry">
    <strong>Role {jid}</strong>
    Cape Town
    <span style="color:#888">today</span>
    <p>Description for role {jid}.</p>
    <a href="/Jobs/R/Role-{jid}-Job-Search.asp">Details</a>
    <span data-jobid="{jid}"></span>
  </div>
"""
    return f"<html><body>{entries}</body></html>"


class TestPagination:
    def test_stops_on_empty_page(self):
        """Stops fetching when a page returns no entries."""
        cfg = make_config(search_terms=["Dev"], max_pages=5)
        adapter = ExecutivePlacementsAdapter(cfg)

        page_call = 0

        def side_effect(url, data=None, **kwargs):
            nonlocal page_call
            mock = MagicMock()
            mock.status_code = 200
            if "jobList" in url:
                start = int((data or {}).get("start", 0))
                page_call += 1
                if start == 0:
                    mock.text = _make_page_html([str(i) for i in range(10)])
                else:
                    mock.text = LISTING_HTML_EMPTY
            else:
                mock.text = DESCRIPTION_HTML
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert len(jobs) == 10
        assert page_call == 2  # page 0 (10 results), page 1 (empty → stop)

    def test_stops_on_partial_page(self):
        """Stops fetching when a page returns fewer than PAGE_SIZE results."""
        cfg = make_config(search_terms=["Dev"], max_pages=5)
        adapter = ExecutivePlacementsAdapter(cfg)

        def side_effect(url, data=None, **kwargs):
            mock = MagicMock()
            mock.status_code = 200
            if "jobList" in url:
                start = int((data or {}).get("start", 0))
                if start == 0:
                    mock.text = _make_page_html([str(i) for i in range(10)])
                else:
                    mock.text = _make_page_html(["99", "100"])  # partial page
            else:
                mock.text = DESCRIPTION_HTML
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert len(jobs) == 12  # 10 + 2

    def test_respects_max_pages(self):
        cfg = make_config(search_terms=["Dev"], max_pages=2)
        adapter = ExecutivePlacementsAdapter(cfg)

        page_calls = 0

        def side_effect(url, data=None, **kwargs):
            nonlocal page_calls
            mock = MagicMock()
            mock.status_code = 200
            if "jobList" in url:
                page_calls += 1
                ids = [str(int((data or {}).get("start", 0)) + i) for i in range(10)]
                mock.text = _make_page_html(ids)
            else:
                mock.text = DESCRIPTION_HTML
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert page_calls == 2
        assert len(jobs) == 20


# ── Intra-adapter dedup ───────────────────────────────────────────────────────


class TestDedup:
    def test_same_job_id_across_terms_appears_once(self):
        cfg = make_config(search_terms=["Python", "Developer"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        def side_effect(url, data=None, **kwargs):
            mock = MagicMock()
            mock.status_code = 200
            if "jobList" in url:
                # Both terms return the same job ID
                mock.text = LISTING_HTML_ONE_ENTRY
            else:
                mock.text = DESCRIPTION_HTML
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        ids = [j.external_id for j in jobs]
        assert ids.count("ep_1277574") == 1


# ── Retry behaviour ───────────────────────────────────────────────────────────


class TestRetry:
    def test_recovers_after_transient_error(self):
        import httpx as _httpx

        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        call_count = 0

        def side_effect(url, data=None, **kwargs):
            nonlocal call_count
            call_count += 1
            if "jobList" in url and call_count == 1:
                raise _httpx.ConnectError("connection reset")
            mock = MagicMock()
            mock.status_code = 200
            mock.text = LISTING_HTML_ONE_ENTRY if "jobList" in url else DESCRIPTION_HTML
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert len(jobs) >= 1
        assert call_count >= 2

    def test_gives_up_after_all_retries(self):
        import httpx as _httpx

        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        with patch("httpx.post", side_effect=_httpx.ConnectError("timeout")):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs == []

    def test_no_retry_on_4xx(self):
        cfg = make_config(search_terms=["Python"], max_pages=1)
        adapter = ExecutivePlacementsAdapter(cfg)

        call_count = 0

        def side_effect(url, data=None, **kwargs):
            nonlocal call_count
            if "jobList" in url:
                call_count += 1
            mock = MagicMock()
            mock.status_code = 404
            mock.text = ""
            return mock

        with patch("httpx.post", side_effect=side_effect):
            with patch("time.sleep"):
                jobs = adapter.fetch()

        assert jobs == []
        assert call_count == 1  # no retry after 4xx


# ── _parse_relative_date ──────────────────────────────────────────────────────


class TestParseRelativeDate:
    def test_today(self):
        result = _parse_relative_date("today")
        assert result is not None
        assert (datetime.now(timezone.utc) - result).total_seconds() < 5

    def test_just_now(self):
        result = _parse_relative_date("just now")
        assert result is not None

    def test_yesterday(self):
        result = _parse_relative_date("yesterday")
        assert result is not None
        delta = datetime.now(timezone.utc) - result
        assert 23 * 3600 < delta.total_seconds() < 25 * 3600

    def test_n_days_ago(self):
        result = _parse_relative_date("3 days ago")
        assert result is not None
        delta = datetime.now(timezone.utc) - result
        assert abs(delta.total_seconds() - 3 * 86400) < 5

    def test_n_weeks_ago(self):
        result = _parse_relative_date("2 weeks ago")
        assert result is not None
        delta = datetime.now(timezone.utc) - result
        assert abs(delta.total_seconds() - 14 * 86400) < 5

    def test_n_months_ago(self):
        result = _parse_relative_date("1 month ago")
        assert result is not None
        delta = datetime.now(timezone.utc) - result
        assert abs(delta.total_seconds() - 30 * 86400) < 5

    def test_unparseable_returns_none(self):
        assert _parse_relative_date("sometime last year") is None
        assert _parse_relative_date("") is None
        assert _parse_relative_date(None) is None


# ── Module-level helpers ──────────────────────────────────────────────────────


class TestHelpers:
    def test_strip_html_removes_tags(self):
        assert _strip_html("<p>Hello <b>world</b></p>") == "Hello world"

    def test_strip_html_normalises_whitespace(self):
        assert _strip_html("  foo   bar  ") == "foo bar"

    def test_is_remote_remote_keyword(self):
        assert _is_remote("Remote Python Developer") is True

    def test_is_remote_wfh_keyword(self):
        assert _is_remote("Work from home opportunity") is True

    def test_is_remote_not_remote(self):
        assert _is_remote("Cape Town office role") is False


# ── Integration test ──────────────────────────────────────────────────────────


@pytest.mark.integration
def test_live_fetch_returns_jobs():
    """Smoke test: fetch one page of real EP listings."""
    cfg = make_config(
        search_terms=["Python Developer"],
        location="Cape Town",
        max_pages=1,
    )
    adapter = ExecutivePlacementsAdapter(cfg)
    jobs = adapter.fetch()
    assert isinstance(jobs, list)
    if jobs:
        job = jobs[0]
        assert job.source == "executive_placements"
        assert job.external_id.startswith("ep_")
        assert "executiveplacements.com" in job.apply_url
        assert job.currency == "ZAR"
