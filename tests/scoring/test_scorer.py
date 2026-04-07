"""Unit tests for JobScorer — no DB, no network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from envoy.candidate.profile import CandidateProfile
from envoy.config import ScoringConfig
from envoy.discovery.schemas import Company, HeadcountTrend, Job
from envoy.scoring.scorer import JobScorer


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def config():
    return ScoringConfig()


@pytest.fixture
def scorer(config):
    return JobScorer(config)


@pytest.fixture
def candidate():
    return CandidateProfile(
        first_name="Test", last_name="User", email="t@t.com",
        salary_floor=100_000, remote_ok=True,
    )


@pytest.fixture
def base_company():
    return Company(name="Acme", domain="acme.com")


def _make_job(**kwargs) -> Job:
    defaults = dict(
        external_id="j1",
        source="test",
        title="Software Engineer",
        company_name="Acme",
        description="A great job",
        apply_url="https://acme.com/apply",
        url="https://acme.com/job",
        remote=True,
    )
    defaults.update(kwargs)
    return Job(**defaults)


def _hours_ago(h: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=h)


# ------------------------------------------------------------------
# Hard disqualifiers
# ------------------------------------------------------------------


def test_blacklisted_company_disqualifies(scorer, candidate):
    company = Company(name="BadCo", blacklisted=True, blacklist_reason="fraud")
    job = _make_job()
    result = scorer.score(job, company, candidate)
    assert result.status == "disqualified"
    assert result.final_score == 0.0
    assert "company_blacklisted" in result.disqualify_reason


def test_previously_applied_rejected_disqualifies(scorer, candidate):
    company = Company(
        name="Acme",
        previously_applied=True,
        previous_application_outcome="rejected",
    )
    result = scorer.score(_make_job(), company, candidate)
    assert result.status == "disqualified"
    assert "previously_applied" in result.disqualify_reason
    assert "rejected" in result.disqualify_reason


def test_previously_applied_interviewed_not_disqualified(scorer, candidate):
    company = Company(
        name="Acme",
        previously_applied=True,
        previous_application_outcome="interviewed",
    )
    result = scorer.score(_make_job(), company, candidate)
    assert result.status == "active"


def test_salary_below_floor_disqualifies(scorer):
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=100_000)
    job = _make_job(salary_max=80_000)
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert result.status == "disqualified"
    assert result.disqualify_reason == "salary_below_floor"


def test_salary_at_floor_not_disqualified(scorer):
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=100_000)
    job = _make_job(salary_max=100_000)
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert result.status == "active"


def test_location_mismatch_disqualifies(scorer):
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        salary_floor=0,
        remote_ok=True,
        locations=["Cape Town"],
    )
    job = _make_job(remote=False, location="London")
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert result.status == "disqualified"
    assert result.disqualify_reason == "location_mismatch"


def test_location_substring_match_not_disqualified(scorer):
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        salary_floor=0,
        remote_ok=True,
        locations=["Cape Town"],
    )
    job = _make_job(remote=False, location="cape town, SA")
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert result.status == "active"


def test_location_country_not_disqualified_when_city_in_country(scorer):
    """'South Africa' job location should not disqualify a Cape Town candidate.

    Bidirectional check: 'cape town' in 'south africa' is False, but
    'south africa' in 'cape town' is also False — this case needs the LLM
    resolver. At scorer level, we only disqualify when neither direction
    matches. 'South Africa' doesn't match via substring, so it IS disqualified
    here — the LLM resolver in rescore_all() handles it.

    But 'Cape Town, South Africa' ↔ 'Cape Town' DOES match (bidirectional).
    """
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        salary_floor=0, remote_ok=True, locations=["Cape Town"],
    )
    # "Cape Town, South Africa" contains "Cape Town" → not disqualified
    job = _make_job(remote=False, location="Cape Town, South Africa")
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert result.status == "active"

    # "South Africa" alone — neither is substring of the other, so disqualified
    # at scorer level (LLM resolver in rescore_all handles this case)
    job2 = _make_job(remote=False, location="South Africa")
    result2 = scorer.score(job2, Company(name="Acme"), candidate)
    assert result2.status == "disqualified"
    assert result2.disqualify_reason == "location_mismatch"


# ------------------------------------------------------------------
# Stability signal
# ------------------------------------------------------------------


def _get_signal(result, name: str):
    return next(s for s in result.signals if s.name == name)


def test_stability_growing_no_layoff(scorer, candidate):
    company = Company(name="Acme", layoff_flag=False, headcount_trend=HeadcountTrend.GROWING)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "stability")
    assert sig.contributed
    assert sig.value == pytest.approx(1.0)


def test_stability_layoff_under_12mo(scorer, candidate):
    from datetime import date
    layoff_date = (datetime.now(timezone.utc) - timedelta(days=11 * 30)).date()
    company = Company(name="Acme", layoff_flag=True, layoff_date=layoff_date)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "stability")
    assert sig.contributed
    assert sig.value == pytest.approx(0.05)


def test_stability_layoff_25mo_ago(scorer, candidate):
    from datetime import date
    layoff_date = (datetime.now(timezone.utc) - timedelta(days=25 * 30)).date()
    company = Company(name="Acme", layoff_flag=True, layoff_date=layoff_date)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "stability")
    assert sig.value == pytest.approx(0.40)


def test_stability_layoff_date_unknown(scorer, candidate):
    company = Company(name="Acme", layoff_flag=True, layoff_date=None)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "stability")
    assert sig.value == pytest.approx(0.15)


def test_stability_shrinking_modifier(scorer, candidate):
    company = Company(
        name="Acme", layoff_flag=False, headcount_trend=HeadcountTrend.SHRINKING
    )
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "stability")
    # STABLE base is 0.75; shrinking * 0.7 = 0.525 (but no-layoff + SHRINKING uses base)
    # With no layoff info + SHRINKING: base starts at 1.0 (no layoff), then *0.7
    assert sig.contributed
    assert sig.value < 0.75


def test_stability_no_data_not_contributed(scorer, candidate):
    company = Company(name="Acme", layoff_flag=False, headcount_trend=HeadcountTrend.UNKNOWN)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "stability")
    assert not sig.contributed


# ------------------------------------------------------------------
# Culture signal
# ------------------------------------------------------------------


def test_culture_high_rating_many_reviews(scorer, candidate):
    company = Company(name="Acme", glassdoor_rating=4.5, glassdoor_review_count=200)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "culture")
    assert sig.contributed
    assert sig.value == pytest.approx(0.9, abs=0.02)


def test_culture_high_rating_few_reviews(scorer, candidate):
    company = Company(name="Acme", glassdoor_rating=4.5, glassdoor_review_count=4)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "culture")
    assert sig.contributed
    # Confidence = sqrt(4)/10 = 0.2; value = 0.9*0.2 + 0.5*0.8 = 0.18+0.40 = 0.58
    assert sig.value == pytest.approx(0.58, abs=0.02)
    # Lower than with many reviews
    company2 = Company(name="Acme", glassdoor_rating=4.5, glassdoor_review_count=200)
    result2 = scorer.score(_make_job(), company2, candidate)
    sig2 = _get_signal(result2, "culture")
    assert sig.value < sig2.value


def test_culture_no_rating_not_contributed(scorer, candidate):
    company = Company(name="Acme")
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "culture")
    assert not sig.contributed


def test_culture_low_rating(scorer, candidate):
    company = Company(name="Acme", glassdoor_rating=2.0, glassdoor_review_count=500)
    result = scorer.score(_make_job(), company, candidate)
    sig = _get_signal(result, "culture")
    assert sig.contributed
    assert sig.value < 0.5


# ------------------------------------------------------------------
# Salary signal (job-level)
# ------------------------------------------------------------------


def test_salary_above_floor_120pct(scorer, candidate):
    job = _make_job(salary_min=125_000)
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "salary")
    assert sig.contributed
    assert sig.value == pytest.approx(1.0)


def test_salary_at_floor(scorer, candidate):
    job = _make_job(salary_min=100_000)
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "salary")
    assert sig.value == pytest.approx(0.7)


def test_salary_max_at_floor(scorer, candidate):
    job = _make_job(salary_min=80_000, salary_max=100_000)
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "salary")
    assert sig.value == pytest.approx(0.4)


def test_salary_no_data_not_contributed(scorer, candidate):
    job = _make_job()  # no salary fields
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "salary")
    assert not sig.contributed


def test_salary_floor_zero_not_contributed(scorer):
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=0)
    job = _make_job(salary_min=100_000)
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "salary")
    assert not sig.contributed


# ------------------------------------------------------------------
# Recency signal
# ------------------------------------------------------------------


def test_recency_12h(scorer, candidate):
    job = _make_job(posted_at=_hours_ago(12))
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "recency")
    assert sig.contributed
    assert sig.value == pytest.approx(1.0)


def test_recency_36h(scorer, candidate):
    job = _make_job(posted_at=_hours_ago(36))
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert _get_signal(result, "recency").value == pytest.approx(0.8)


def test_recency_60h(scorer, candidate):
    job = _make_job(posted_at=_hours_ago(60))
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert _get_signal(result, "recency").value == pytest.approx(0.6)


def test_recency_5_days(scorer, candidate):
    job = _make_job(posted_at=_hours_ago(5 * 24))
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert _get_signal(result, "recency").value == pytest.approx(0.4)


def test_recency_10_days(scorer, candidate):
    job = _make_job(posted_at=_hours_ago(10 * 24))
    result = scorer.score(job, Company(name="Acme"), candidate)
    assert _get_signal(result, "recency").value == pytest.approx(0.2)


def test_recency_none_not_contributed(scorer, candidate):
    job = _make_job(posted_at=None)
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "recency")
    assert not sig.contributed


# ------------------------------------------------------------------
# Weighted average helper
# ------------------------------------------------------------------


def test_weighted_average_all_contributed(scorer):
    from envoy.scoring.schemas import SignalResult
    signals = [
        SignalResult("a", 1.0, 0.5, True),
        SignalResult("b", 0.0, 0.5, True),
    ]
    assert scorer._weighted_average(signals) == pytest.approx(0.5)


def test_weighted_average_one_missing(scorer):
    from envoy.scoring.schemas import SignalResult
    signals = [
        SignalResult("a", 1.0, 0.4, True),
        SignalResult("b", None, 0.6, False),
    ]
    # Only "a" contributes; renormalised weight = 1.0 → value = 1.0
    assert scorer._weighted_average(signals) == pytest.approx(1.0)


def test_weighted_average_all_missing(scorer):
    from envoy.scoring.schemas import SignalResult
    signals = [
        SignalResult("a", None, 0.5, False),
        SignalResult("b", None, 0.5, False),
    ]
    assert scorer._weighted_average(signals) == pytest.approx(0.5)


# ------------------------------------------------------------------
# End-to-end
# ------------------------------------------------------------------


def test_strong_job_scores_high(scorer):
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=100_000, remote_ok=True)
    company = Company(
        name="Acme",
        glassdoor_rating=4.5,
        glassdoor_review_count=200,
        layoff_flag=False,
        headcount_trend=HeadcountTrend.GROWING,
    )
    job = _make_job(
        remote=True,
        salary_min=130_000,
        posted_at=_hours_ago(12),
    )
    result = scorer.score(job, company, candidate)
    assert result.final_score > 0.8


def test_weak_job_scores_low(scorer):
    from datetime import date
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=100_000, remote_ok=True)
    layoff_date = (datetime.now(timezone.utc) - timedelta(days=8 * 30)).date()
    company = Company(
        name="BadCo",
        layoff_flag=True,
        layoff_date=layoff_date,
    )
    job = _make_job(
        salary_min=100_000,
        salary_max=100_000,
        posted_at=_hours_ago(8 * 24),
    )
    result = scorer.score(job, company, candidate)
    assert result.final_score < 0.4


def test_fresher_job_scores_higher(scorer):
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=0, remote_ok=True)
    company = Company(name="Acme")
    fresh = _make_job(posted_at=_hours_ago(6))
    stale = _make_job(posted_at=_hours_ago(10 * 24))
    r_fresh = scorer.score(fresh, company, candidate)
    r_stale = scorer.score(stale, company, candidate)
    assert r_fresh.final_score > r_stale.final_score


def test_higher_glassdoor_scores_higher(scorer):
    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=0, remote_ok=True)
    good_co = Company(name="Good", glassdoor_rating=4.5, glassdoor_review_count=200)
    bad_co  = Company(name="Bad",  glassdoor_rating=2.0, glassdoor_review_count=200)
    job = _make_job()
    assert scorer.score(job, good_co, candidate).final_score > \
           scorer.score(job, bad_co, candidate).final_score


def test_recency_weight_changes_rank(scorer):
    """Doubling the recency weight should make the fresher job rank even higher."""
    from envoy.config import ScoringConfig, ScoringWeightsConfig
    heavy_recency = ScoringConfig(
        weights=ScoringWeightsConfig(salary=0.15, recency=0.60, remote=0.25)
    )
    light_recency = ScoringConfig(
        weights=ScoringWeightsConfig(salary=0.40, recency=0.10, remote=0.50)
    )
    s_heavy = JobScorer(heavy_recency)
    s_light = JobScorer(light_recency)

    candidate = CandidateProfile(first_name="T", last_name="U", email="t@t.com", salary_floor=0, remote_ok=True)
    company = Company(name="Acme")
    fresh = _make_job(posted_at=_hours_ago(6))
    stale = _make_job(posted_at=_hours_ago(9 * 24))

    gap_heavy = (
        s_heavy.score(fresh, company, candidate).final_score
        - s_heavy.score(stale, company, candidate).final_score
    )
    gap_light = (
        s_light.score(fresh, company, candidate).final_score
        - s_light.score(stale, company, candidate).final_score
    )
    assert gap_heavy > gap_light


# ------------------------------------------------------------------
# Role fit signal
# ------------------------------------------------------------------


def test_role_fit_domain_match_scores_1(scorer):
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=["Software Engineer"],
    )
    job = _make_job(title="Senior Software Engineer")
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "role_fit")
    assert sig.contributed
    assert sig.value == pytest.approx(1.0)


def test_role_fit_domain_mismatch_penalised(scorer):
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=["Software Engineer"],
    )
    job = _make_job(title="Project Manager")
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "role_fit")
    assert sig.contributed
    assert sig.value == pytest.approx(0.1)


def test_role_fit_ambiguous_title_not_contributed(scorer):
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=["Software Engineer"],
    )
    job = _make_job(title="Operations Associate")
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "role_fit")
    assert not sig.contributed


def test_role_fit_no_roles_configured_not_contributed(scorer):
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=[],
    )
    job = _make_job(title="Senior Software Engineer")
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "role_fit")
    assert not sig.contributed


def test_role_fit_present_in_result_signals(scorer, candidate):
    result = scorer.score(_make_job(), Company(name="Acme"), candidate)
    names = [s.name for s in result.signals]
    assert "role_fit" in names


def test_role_fit_match_raises_final_score(scorer):
    """Domain-matching candidate scores higher than one with mismatched roles."""
    company = Company(name="Acme")
    job = _make_job(title="Senior Software Engineer")

    candidate_match = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=["Software Engineer"],
    )
    candidate_mismatch = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=["Business Analyst"],  # wrong domain → role_fit=0.1
    )
    score_match = scorer.score(job, company, candidate_match).final_score
    score_mismatch = scorer.score(job, company, candidate_mismatch).final_score
    assert score_match > score_mismatch


def test_role_fit_multi_domain_candidate(scorer):
    """Candidate with both swe and ba roles — ba job should match."""
    candidate = CandidateProfile(
        first_name="T", last_name="U", email="t@t.com",
        roles=["Software Engineer", "Business Analyst"],
    )
    job = _make_job(title="Business Analyst")
    result = scorer.score(job, Company(name="Acme"), candidate)
    sig = _get_signal(result, "role_fit")
    assert sig.contributed
    assert sig.value == pytest.approx(1.0)
