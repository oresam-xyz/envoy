"""Tests for the configuration loader and pydantic models."""

import textwrap
from pathlib import Path

import pytest
from pydantic import ValidationError

from envoy.config import load_config, AppConfig, CandidateConfig, DiscoveryConfig, ScoringWeightsConfig


@pytest.fixture
def config_file(tmp_path):
    def _write(content: str) -> Path:
        p = tmp_path / "config.yaml"
        p.write_text(textwrap.dedent(content))
        return p
    return _write


def test_valid_config_loads(config_file):
    path = config_file("""
        candidate:
          roles: ["Software Engineer"]
          locations: ["Remote"]
          remote_ok: true
        limits:
          max_applications_per_day: 10
          min_match_score: 0.5
        polling:
          discovery_interval_seconds: 1800
          email_poll_interval_seconds: 120
        email:
          dedicated_inbox: "jobs@example.com"
          forward_to: "me@example.com"
    """)
    cfg = load_config(path)
    assert cfg.candidate.role_types == ["Software Engineer"]
    assert cfg.limits.max_applications_per_day == 10
    assert cfg.limits.min_match_score == 0.5
    assert cfg.polling.discovery_interval_seconds == 1800
    assert cfg.email.dedicated_inbox == "jobs@example.com"


def test_defaults_applied_when_sections_absent(config_file):
    path = config_file("""
        candidate:
          roles: ["Backend Engineer"]
    """)
    cfg = load_config(path)
    assert cfg.limits.max_applications_per_day == 20
    assert cfg.limits.min_match_score == 0.6
    assert cfg.polling.discovery_interval_seconds == 3600
    assert cfg.email.dedicated_inbox == ""


def test_missing_candidate_section_uses_defaults(config_file):
    # candidate section is now optional; roles/locations/remote_ok live in CandidateProfile
    path = config_file("""
        limits:
          max_applications_per_day: 5
    """)
    cfg = load_config(path)
    assert cfg.candidate.role_types == []
    assert cfg.candidate.remote_ok is True


def test_empty_roles_is_valid():
    # roles moved to CandidateProfile; CandidateConfig allows empty list
    cfg = CandidateConfig(role_types=[], locations=[])
    assert cfg.role_types == []


def test_empty_locations_is_valid():
    # locations is optional — empty list is fine
    cfg = CandidateConfig(role_types=["SWE"], locations=[])
    assert cfg.locations == []


def test_min_match_score_out_of_range_raises():
    with pytest.raises(ValidationError):
        AppConfig(
            candidate=CandidateConfig(role_types=["SWE"]),
            limits={"max_applications_per_day": 10, "min_match_score": 1.5},
        )


def test_file_not_found_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nonexistent.yaml")


def test_config_is_app_config_instance(config_file):
    path = config_file("""
        candidate:
          roles: ["SWE"]
    """)
    cfg = load_config(path)
    assert isinstance(cfg, AppConfig)


def test_role_fit_weight_default():
    assert ScoringWeightsConfig().role_fit == pytest.approx(0.30)


def test_discovery_max_workers_default():
    assert DiscoveryConfig().max_workers == 4


def test_max_workers_ge_1_validation():
    with pytest.raises(ValidationError):
        DiscoveryConfig(max_workers=0)
