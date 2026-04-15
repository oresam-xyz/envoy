"""Unit tests for envoy.utils.rate_limiter.RateLimiter."""

from __future__ import annotations

import threading
import time

import pytest

from envoy.utils.rate_limiter import RateLimiter


# ---------------------------------------------------------------------------
# wait_for
# ---------------------------------------------------------------------------


def test_wait_for_unknown_key_passes_immediately():
    rl = RateLimiter({"pnet": 2.0})
    start = time.monotonic()
    rl.wait_for("careerjunction")  # no entry — should not block
    assert time.monotonic() - start < 0.1


def test_wait_for_zero_interval_passes_immediately():
    rl = RateLimiter({"pnet": 0.0})
    start = time.monotonic()
    rl.wait_for("pnet")
    assert time.monotonic() - start < 0.1


def test_wait_for_enforces_minimum_interval():
    rl = RateLimiter({"board": 0.15})
    rl.wait_for("board")           # first call — sets last_fetch
    start = time.monotonic()
    rl.wait_for("board")           # second call — must wait ~0.15s
    elapsed = time.monotonic() - start
    assert elapsed >= 0.12, f"Expected >= 0.12s, got {elapsed:.3f}s"


def test_wait_for_does_not_over_sleep():
    """If enough time has already passed, wait_for should not add extra delay."""
    rl = RateLimiter({"board": 0.05})
    rl.wait_for("board")
    time.sleep(0.12)  # wait longer than the interval
    start = time.monotonic()
    rl.wait_for("board")
    assert time.monotonic() - start < 0.05


# ---------------------------------------------------------------------------
# back_off / is_backed_off
# ---------------------------------------------------------------------------


def test_is_backed_off_false_by_default():
    rl = RateLimiter({})
    assert not rl.is_backed_off("pnet")


def test_back_off_sets_backed_off():
    rl = RateLimiter({})
    rl.back_off("pnet", 60)
    assert rl.is_backed_off("pnet")


def test_back_off_does_not_affect_other_keys():
    rl = RateLimiter({})
    rl.back_off("pnet", 60)
    assert not rl.is_backed_off("careerjunction")


def test_back_off_expires():
    rl = RateLimiter({})
    rl.back_off("pnet", 0.05)
    assert rl.is_backed_off("pnet")
    time.sleep(0.10)
    assert not rl.is_backed_off("pnet")


def test_back_off_can_be_extended():
    rl = RateLimiter({})
    rl.back_off("pnet", 0.05)
    rl.back_off("pnet", 60)  # extend before first expires
    assert rl.is_backed_off("pnet")


# ---------------------------------------------------------------------------
# Thread safety — concurrent wait_for calls must not interleave incorrectly
# ---------------------------------------------------------------------------


def test_wait_for_thread_safe():
    """Multiple threads calling wait_for on different keys must not raise."""
    rl = RateLimiter({"a": 0.01, "b": 0.01})
    errors: list[Exception] = []

    def worker(key: str) -> None:
        try:
            for _ in range(5):
                rl.wait_for(key)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in ("a", "b", "a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert not errors
