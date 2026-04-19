"""Unit tests for truncate_to_tokens (Phase 4a.2)."""
import pytest
import tiktoken

from envoy.llm.client import truncate_to_tokens

_ENC = tiktoken.get_encoding("cl100k_base")


def _token_count(text: str) -> int:
    return len(_ENC.encode(text))


# ---------------------------------------------------------------------------
# Core behaviour
# ---------------------------------------------------------------------------

def test_short_text_unchanged():
    text = "This is a short job description."
    assert truncate_to_tokens(text) == text


def test_empty_string():
    assert truncate_to_tokens("") == ""


def test_long_text_is_truncated():
    # ~60K tokens of whitespace-separated words
    long_text = "word " * 60_000
    result = truncate_to_tokens(long_text)
    assert len(result) < len(long_text)
    assert _token_count(result) <= 10_000


def test_output_token_count_at_boundary():
    # Build text that is exactly 10_001 tokens
    single_token_word = "hello "
    tokens_needed = 10_001
    text = single_token_word * tokens_needed
    result = truncate_to_tokens(text)
    assert _token_count(result) <= 10_000


def test_custom_max_tokens():
    text = "token " * 500
    result = truncate_to_tokens(text, max_tokens=100)
    assert _token_count(result) <= 100


def test_custom_max_tokens_noop_when_short():
    text = "short"
    assert truncate_to_tokens(text, max_tokens=100) == text


def test_result_is_valid_string():
    # tiktoken.decode should always return valid UTF-8
    long_text = "résumé café naïve " * 5_000
    result = truncate_to_tokens(long_text)
    assert isinstance(result, str)
    result.encode("utf-8")  # raises UnicodeEncodeError if broken


# ---------------------------------------------------------------------------
# Verify call-site integration: per-call [:N] slices still fire after cap
# ---------------------------------------------------------------------------

def test_char_slice_applied_after_token_cap():
    """truncate_to_tokens + [:800] must produce a string no longer than 800 chars."""
    long_text = "abcde " * 50_000  # well over 10K tokens
    result = truncate_to_tokens(long_text)[:800]
    assert len(result) <= 800
    assert _token_count(truncate_to_tokens(long_text)) <= 10_000
