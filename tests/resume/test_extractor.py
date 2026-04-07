"""Unit tests for map_to_profile_fields() in envoy/resume/extractor.py."""

from __future__ import annotations

import pytest

from envoy.resume.extractor import map_to_profile_fields


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _full_structured() -> dict:
    return {
        "name": "Jane Doe",
        "title": "Senior Engineer",
        "email": "jane@example.com",
        "phone": "+27821234567",
        "location": "Cape Town, Western Cape, South Africa",
        "portfolio_url": "https://jane.dev",
        "experience": [
            {"company": "Acme Corp", "role": "Lead Engineer", "start": "Jan 2022", "end": None, "bullets": []},
            {"company": "OldCo", "role": "Engineer", "start": "Jan 2020", "end": "Dec 2021", "bullets": []},
        ],
        "education": [
            {"degree": "BSc Computer Science", "institution": "University of Cape Town", "year": "2019"},
            {"degree": "AWS Certification", "institution": "Amazon", "year": "2021"},
        ],
    }


# ---------------------------------------------------------------------------
# Full extraction
# ---------------------------------------------------------------------------


def test_full_structured_populates_all_extractable_fields():
    result = map_to_profile_fields(_full_structured())

    assert result["first_name"] == "Jane"
    assert result["last_name"] == "Doe"
    assert result["email"] == "jane@example.com"
    assert result["phone"] == "+27821234567"
    assert result["city"] == "Cape Town"
    assert result["country"] == "ZA"
    assert result["work_authorizations"] == ["ZA"]
    assert result["portfolio_url"] == "https://jane.dev"
    assert result["current_title"] == "Senior Engineer"
    assert result["current_company"] == "Acme Corp"
    assert result["currently_employed"] is True  # end is None
    assert result["notice_period"] == "1 month"
    assert result["roles"] == ["Lead Engineer", "Engineer"]
    assert result["school"] == "University of Cape Town"
    assert result["degree"] == "BSc Computer Science"


def test_portfolio_url_label_not_mapped():
    structured = {**_full_structured(), "portfolio_url": "Gitlab portfolio"}
    result = map_to_profile_fields(structured)
    assert "portfolio_url" not in result


def test_portfolio_url_www_prefix_mapped():
    structured = {**_full_structured(), "portfolio_url": "www.jane.dev"}
    result = map_to_profile_fields(structured)
    assert result["portfolio_url"] == "www.jane.dev"


def test_roles_title_cased_from_all_caps():
    structured = {**_full_structured()}
    structured["experience"] = [
        {"company": "Acme", "role": "SOFTWARE ENGINEER", "start": "Jan 2022", "end": None, "bullets": []},
        {"company": "OldCo", "role": "SOFTWARE DEVELOPER", "start": "Jan 2020", "end": "Dec 2021", "bullets": []},
    ]
    result = map_to_profile_fields(structured)
    assert result["roles"] == ["Software Engineer", "Software Developer"]


def test_currently_employed_forced_false_even_when_existing_true():
    """Unemployed (end set) always overwrites a stale currently_employed=True."""
    structured = {**_full_structured()}
    structured["experience"][0]["end"] = "Nov 2025"
    existing = {"currently_employed": True}
    result = map_to_profile_fields(structured, existing_profile=existing)
    assert result["currently_employed"] is False


def test_country_inferred_from_phone_when_location_has_no_country():
    structured = {**_full_structured(), "location": "Constantia, Cape Town", "phone": "+27821234567"}
    result = map_to_profile_fields(structured)
    assert result["country"] == "ZA"
    assert result["work_authorizations"] == ["ZA"]


# ---------------------------------------------------------------------------
# Non-overwrite behaviour
# ---------------------------------------------------------------------------


def test_existing_non_blank_fields_not_overwritten():
    existing = {
        "first_name": "Existing",
        "last_name": "Name",
        "email": "old@example.com",
        "city": "Johannesburg",
        "current_title": "Junior Dev",
        "current_company": "StartupX",
        "school": "Old University",
        "degree": "BA",
    }
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)

    assert "first_name" not in result
    assert "last_name" not in result
    assert "email" not in result
    assert "city" not in result
    assert "current_title" not in result
    assert "current_company" not in result
    assert "school" not in result
    assert "degree" not in result


def test_blank_string_counts_as_blank():
    existing = {"first_name": "", "email": ""}
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)

    assert result["first_name"] == "Jane"
    assert result["email"] == "jane@example.com"


# ---------------------------------------------------------------------------
# Missing / null structured values
# ---------------------------------------------------------------------------


def test_null_optional_fields_produce_no_key():
    structured = {
        "name": "Jane Doe",
        "title": "Engineer",
        "email": "jane@example.com",
        "phone": None,
        "location": None,
        "portfolio_url": None,
        "experience": [],
        "education": [],
    }
    result = map_to_profile_fields(structured)

    assert "phone" not in result
    assert "city" not in result
    assert "portfolio_url" not in result
    assert "current_company" not in result
    assert "school" not in result
    assert "degree" not in result


def test_empty_experience_produces_no_company_or_employed():
    structured = {**_full_structured(), "experience": []}
    result = map_to_profile_fields(structured)

    assert "current_company" not in result
    assert "currently_employed" not in result


def test_empty_education_produces_no_school_or_degree():
    structured = {**_full_structured(), "education": []}
    result = map_to_profile_fields(structured)

    assert "school" not in result
    assert "degree" not in result


# ---------------------------------------------------------------------------
# Location parsing → city / country / work_authorizations
# ---------------------------------------------------------------------------


def test_location_with_province_and_country_splits_correctly():
    structured = {**_full_structured(), "location": "Cape Town, Western Cape, South Africa"}
    result = map_to_profile_fields(structured)
    assert result["city"] == "Cape Town"
    assert result["country"] == "ZA"
    assert result["work_authorizations"] == ["ZA"]


def test_location_city_country_only():
    structured = {**_full_structured(), "location": "Dublin, Ireland"}
    result = map_to_profile_fields(structured)
    assert result["city"] == "Dublin"
    assert result["country"] == "IE"


def test_location_city_only_no_country():
    # No country in location, and phone has no known prefix → no country inferred
    structured = {**_full_structured(), "location": "SomeCity", "phone": "+999123"}
    result = map_to_profile_fields(structured)
    assert result["city"] == "SomeCity"
    assert "country" not in result
    assert "work_authorizations" not in result


def test_existing_work_authorizations_not_overwritten():
    existing = {"work_authorizations": ["ZA", "GB"]}
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)
    assert "work_authorizations" not in result


# ---------------------------------------------------------------------------
# notice_period inference
# ---------------------------------------------------------------------------


def test_notice_period_immediate_when_unemployed():
    structured = {**_full_structured()}
    structured["experience"][0]["end"] = "March 2025"
    result = map_to_profile_fields(structured)
    assert result["notice_period"] == "Immediate"
    assert result["currently_employed"] is False


def test_notice_period_one_month_when_employed():
    result = map_to_profile_fields(_full_structured())
    assert result["notice_period"] == "1 month"
    assert result["currently_employed"] is True


def test_notice_period_not_overwritten_when_existing():
    existing = {"notice_period": "3 months"}
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)
    assert "notice_period" not in result


# ---------------------------------------------------------------------------
# current_company suppressed when unemployed
# ---------------------------------------------------------------------------


def test_current_company_not_set_when_unemployed():
    structured = {**_full_structured()}
    structured["experience"][0]["end"] = "March 2025"
    result = map_to_profile_fields(structured)
    assert "current_company" not in result


# ---------------------------------------------------------------------------
# roles seeded from experience titles
# ---------------------------------------------------------------------------


def test_roles_seeded_from_experience():
    result = map_to_profile_fields(_full_structured())
    assert result["roles"] == ["Lead Engineer", "Engineer"]


def test_roles_deduplicated():
    structured = {**_full_structured()}
    structured["experience"] = [
        {"company": "A", "role": "Engineer", "start": "Jan 2023", "end": None, "bullets": []},
        {"company": "B", "role": "Engineer", "start": "Jan 2021", "end": "Dec 2022", "bullets": []},
    ]
    result = map_to_profile_fields(structured)
    assert result["roles"] == ["Engineer"]


def test_roles_not_overwritten_when_existing():
    existing = {"roles": ["Backend Dev"]}
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)
    assert "roles" not in result


# ---------------------------------------------------------------------------
# currently_employed logic
# ---------------------------------------------------------------------------


def test_currently_employed_true_when_end_is_none():
    structured = {**_full_structured()}
    structured["experience"][0]["end"] = None
    result = map_to_profile_fields(structured)

    assert result["currently_employed"] is True


def test_currently_employed_false_when_end_is_set():
    structured = {**_full_structured()}
    structured["experience"][0]["end"] = "Dec 2023"
    result = map_to_profile_fields(structured)

    assert result["currently_employed"] is False


def test_currently_employed_not_overwritten_when_key_already_present():
    existing = {"currently_employed": False}
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)

    assert "currently_employed" not in result


def test_currently_employed_not_overwritten_when_key_is_true():
    existing = {"currently_employed": True}
    result = map_to_profile_fields(_full_structured(), existing_profile=existing)

    assert "currently_employed" not in result


# ---------------------------------------------------------------------------
# Name splitting edge cases
# ---------------------------------------------------------------------------


def test_name_with_no_space_only_first_name():
    structured = {**_full_structured(), "name": "Mononym"}
    result = map_to_profile_fields(structured)

    assert result["first_name"] == "Mononym"
    assert "last_name" not in result


def test_name_with_multiple_spaces_last_name_is_remainder():
    structured = {**_full_structured(), "name": "Mary Jane Watson"}
    result = map_to_profile_fields(structured)

    assert result["first_name"] == "Mary"
    assert result["last_name"] == "Jane Watson"


def test_empty_name_produces_no_name_fields():
    structured = {**_full_structured(), "name": ""}
    result = map_to_profile_fields(structured)

    assert "first_name" not in result
    assert "last_name" not in result


# ---------------------------------------------------------------------------
# resume_path
# ---------------------------------------------------------------------------


def test_resume_path_written_when_provided_and_blank():
    result = map_to_profile_fields(_full_structured(), resume_path="/home/user/cv.pdf")

    assert result["resume_path"] == "/home/user/cv.pdf"


def test_resume_path_not_overwritten_when_existing_is_set():
    existing = {"resume_path": "/old/path.pdf"}
    result = map_to_profile_fields(
        _full_structured(), existing_profile=existing, resume_path="/new/path.pdf"
    )

    assert "resume_path" not in result


def test_no_resume_path_arg_produces_no_key():
    result = map_to_profile_fields(_full_structured())

    assert "resume_path" not in result


# ---------------------------------------------------------------------------
# Empty / None inputs
# ---------------------------------------------------------------------------


def test_empty_structured_dict_returns_empty_result():
    result = map_to_profile_fields({})

    assert result == {}


def test_none_existing_profile_treated_as_blank():
    result = map_to_profile_fields(_full_structured(), existing_profile=None)

    assert result["first_name"] == "Jane"
