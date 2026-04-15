"""Per-key sliding-window rate limiter. Thread-safe.

Used by DiscoveryOrchestrator to space out adapter fetches and to suppress
adapters that returned HTTP 429/503 for a configurable cooldown period.
"""

from __future__ import annotations

import threading
import time


class RateLimiter:
    """Enforce minimum intervals between fetches for named keys (adapter names).

    Two distinct concerns handled together:
    - **Rate limiting**: minimum seconds between consecutive `wait_for(key)` calls
      for the same key.  Configured per adapter via `min_intervals`.  Keys with no
      entry (or 0.0) pass through immediately.
    - **Back-off**: after a 429/503 response, `back_off(key, seconds)` suppresses
      that key for the given duration.  Callers should check `is_backed_off(key)`
      before attempting a fetch and skip entirely rather than sleeping a long time.
    """

    def __init__(self, min_intervals: dict[str, float]) -> None:
        # min_intervals: {"pnet": 1.5, "careerjunction": 2.0, ...} — seconds between fetches
        self._intervals = min_intervals
        self._last_fetch: dict[str, float] = {}
        self._backed_off_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait_for(self, key: str) -> None:
        """Block until the minimum interval since the last fetch has elapsed.

        Also updates the last-fetch timestamp so subsequent calls are correctly spaced.
        No-op when the key has no configured interval (or interval == 0).
        """
        interval = self._intervals.get(key, 0.0)
        if not interval:
            return
        with self._lock:
            now = time.monotonic()
            last = self._last_fetch.get(key, 0.0)
            wait = (last + interval) - now
            if wait > 0:
                time.sleep(wait)
            self._last_fetch[key] = time.monotonic()

    def back_off(self, key: str, seconds: float) -> None:
        """Mark *key* as backed off for *seconds*.

        Subsequent `is_backed_off(key)` calls return True until the cooldown expires.
        """
        with self._lock:
            self._backed_off_until[key] = time.monotonic() + seconds

    def is_backed_off(self, key: str) -> bool:
        """Return True if *key* is currently in a backoff period."""
        with self._lock:
            return time.monotonic() < self._backed_off_until.get(key, 0.0)
