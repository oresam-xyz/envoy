"""
Integration test for the JobSpy adapter — requires network access.

Run with:
    pytest tests/test_jobspy_integration.py -m integration

Results may be empty (South Africa coverage varies by site) — the test
validates the pipeline and schema, not specific job counts.
"""

from __future__ import annotations

import pytest

from job_agent.config import AppConfig, CandidateConfig, DiscoveryConfig, JobSpyConfig
from job_agent.discovery.adapters.jobspy import JobSpyAdapter
from job_agent.discovery.schemas import Job


@pytest.mark.integration
def test_jobspy_live_fetch():
    pytest.importorskip("jobspy")

    config = AppConfig(
        candidate=CandidateConfig(roles=["software engineer"]),
        discovery=DiscoveryConfig(
            jobspy=JobSpyConfig(
                search_terms=["software engineer"],
                location="South Africa",
                results_wanted=5,
                hours_old=168,
            )
        ),
    )

    adapter = JobSpyAdapter(config)
    results = adapter.fetch()

    # May be empty — SA coverage varies
    assert isinstance(results, list)

    for job in results:
        assert isinstance(job, Job)
        assert job.title, "title should be non-empty"
        assert job.company_name, "company_name should be non-empty"
        assert job.apply_url, "apply_url should be non-empty"
        assert job.source.startswith("jobspy_"), f"source should start with jobspy_, got {job.source!r}"
        assert job.raw, "raw dict should be non-empty"
