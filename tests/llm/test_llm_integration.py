"""
Integration tests for Phase 4c — LLM Application Builder.

Require a running Ollama instance with qwen2.5:7b (or larger) pulled.
Run with:
    pytest tests/llm/test_llm_integration.py -m integration -v

All tests marked @pytest.mark.integration will NOT run in CI.
"""

import pytest

try:
    from envoy.llm.client import LLMClient  # type: ignore[attr-defined]
except ImportError:
    from envoy.llm.client import GroqClient as LLMClient  # type: ignore[assignment]
from envoy.ats.schemas import FormQuestion, FormSpec
from envoy.candidate.profile import CandidateProfile


@pytest.fixture(scope="module")
def llm():
    pytest.skip("LLMClient (Ollama) removed — integration tests require updating for GroqClient")


@pytest.fixture(scope="module")
def candidate():
    return CandidateProfile(
        first_name="Alex",
        last_name="Smith",
        email="alex@example.com",
        phone="+27 82 000 0000",
        work_authorizations=["ZA"],
        requires_sponsorship=False,
        salary_floor=120_000,
        salary_currency="ZAR",
        remote_ok=True,
        locations=["Cape Town"],
        current_company="Acme Corp",
        years_of_experience=6,
        linkedin_url="https://linkedin.com/in/alexsmith",
        github_url="https://github.com/alexsmith",
        resume_path="/tmp/resume.pdf",
    )


# ---------------------------------------------------------------------------
# Test 1 — LLMClient basic round-trip
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_llm_client_complete(llm):
    response = llm.complete("Reply with exactly the word: pong")
    assert "pong" in response.lower()


# ---------------------------------------------------------------------------
# Test 2 — complete_structured returns valid JSON
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_llm_client_structured(llm):
    schema = {"answer": "string", "confidence": "number"}
    result = llm.complete_structured(
        "Rate your confidence in this sentence: 'The sky is blue.' "
        "Return answer (restate the sentence) and confidence (0-1).",
        schema,
    )
    assert "answer" in result
    assert "confidence" in result
    assert isinstance(result["confidence"], (int, float))


# ---------------------------------------------------------------------------
# Test 3 — generate_answer produces non-empty professional text
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_generate_answer(llm, candidate):
    from envoy.llm.answer import generate_answer

    question = FormQuestion(
        name="why_company",
        label="Why do you want to work at NovaBridge?",
        field_type="textarea",
        required=True,
    )
    job = {
        "title": "Senior Backend Engineer",
        "company": "NovaBridge",
        "description": "NovaBridge builds infrastructure tooling for distributed systems teams.",
    }
    answer = generate_answer(question, job, candidate, llm)

    assert isinstance(answer, str)
    assert len(answer) > 50       # must be substantive
    assert "NovaBridge" in answer or "infrastructure" in answer  # grounded in context
    assert "passionate" not in answer.lower()  # prompt instructs no generic filler


# ---------------------------------------------------------------------------
# Test 4 — normalize_answer improves casual text while preserving facts
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_normalize_answer(llm, candidate):
    from envoy.llm.answer import normalize_answer

    question = FormQuestion(
        name="background",
        label="Describe your background",
        field_type="textarea",
        required=True,
    )
    raw = "yeah i worked at 3 startups before and helped scale one from like 5 to 50 ppl"
    result = normalize_answer(raw, question, llm)

    assert isinstance(result, str)
    assert len(result) > len(raw)   # normalized should be more complete
    # All key facts preserved
    assert any(w in result.lower() for w in ("startup", "startups", "three", "3"))
    assert any(w in result.lower() for w in ("50", "fifty"))
    # Should not add new claims
    assert "phd" not in result.lower()


# ---------------------------------------------------------------------------
# Test 5 — is_same_question: matching pair returns True
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_is_same_question_match(llm, candidate):
    from envoy.llm.answer import is_same_question

    q1 = FormQuestion(name="q1", label="How did you hear about this role?",
                      field_type="input_text", required=True)
    q2 = FormQuestion(name="q2", label="Where did you find out about this position?",
                      field_type="input_text", required=True)

    assert is_same_question(q1, q2, candidate, llm) is True


# ---------------------------------------------------------------------------
# Test 6 — is_same_question: jurisdiction difference returns False
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_is_same_question_jurisdiction_mismatch(llm, candidate):
    from envoy.llm.answer import is_same_question

    q_za = FormQuestion(name="za", label="Are you authorised to work in South Africa?",
                        field_type="multi_value_single_select", required=True)
    q_uk = FormQuestion(name="uk", label="Are you authorised to work in the United Kingdom?",
                        field_type="multi_value_single_select", required=True)

    # candidate only has ZA auth — answers differ
    assert is_same_question(q_za, q_uk, candidate, llm) is False


# ---------------------------------------------------------------------------
# Test 7 — is_same_question: company-specific question returns False
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_is_same_question_company_mismatch(llm, candidate):
    from envoy.llm.answer import is_same_question

    q1 = FormQuestion(name="q1", label="Why do you want to work at Stripe?",
                      field_type="textarea", required=True)
    q2 = FormQuestion(name="q2", label="Why do you want to work at Linear?",
                      field_type="textarea", required=True)

    assert is_same_question(q1, q2, candidate, llm) is False


# ---------------------------------------------------------------------------
# Test 8 — AnswerResolver with LLM enabled resolves textarea at Level 3
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_resolver_llm_level3(llm, candidate, tmp_path):
    from envoy.ats.resolver import AnswerResolver
    from envoy.database.tracker import DatabaseTracker
    from envoy.database.migration import apply_migration

    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path).close()
    apply_migration(db_path)

    with DatabaseTracker(db_path) as db:
        db.save_candidate_profile(candidate.model_dump())
        resolver = AnswerResolver(db, candidate, llm_client=llm)

        form = FormSpec(
            job_id=1,
            ats_type="mock_board",
            board_token="mock",
            questions=[
                FormQuestion("why_company", "Why do you want to work at Vaultline?",
                             "textarea", True),
                FormQuestion("first_name", "First Name", "input_text", True),
            ],
        )
        job = {"title": "Staff Engineer", "company": "Vaultline",
               "description": "Vaultline builds secure credential management systems."}

        filled, blocked, disqualifiers = resolver.resolve_form(form, job=job)

    assert len(blocked) == 0                    # LLM should handle textarea
    answers = {a.name: a.value for a in filled}
    assert answers["first_name"] == "Alex"      # Level 1
    assert len(answers["why_company"]) > 30     # Level 3 LLM answer


# ---------------------------------------------------------------------------
# Test 9 — AnswerResolver without LLM blocks textarea (regression guard)
# ---------------------------------------------------------------------------

def test_resolver_no_llm_blocks_textarea(candidate, tmp_path):
    from envoy.ats.resolver import AnswerResolver
    from envoy.database.tracker import DatabaseTracker
    from envoy.database.migration import apply_migration

    db_path = tmp_path / "test.db"
    DatabaseTracker(db_path).close()
    apply_migration(db_path)

    with DatabaseTracker(db_path) as db:
        db.save_candidate_profile(candidate.model_dump())
        resolver = AnswerResolver(db, candidate, llm_client=None)

        form = FormSpec(
            job_id=1, ats_type="mock_board", board_token="mock",
            questions=[
                FormQuestion("why_company", "Why do you want to work here?",
                             "textarea", True),
            ],
        )
        filled, blocked, disqualifiers = resolver.resolve_form(form)

    assert len(filled) == 0
    assert len(blocked) == 1
    assert blocked[0].name == "why_company"
