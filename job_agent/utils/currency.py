"""
Currency conversion utility — Phase 2.2b extension.

Uses the Frankfurter API (https://frankfurter.app) which is free, requires no
API key, and is backed by ECB exchange rate data.

Rates are cached in the exchange_rates DB table with a 24-hour TTL, so the
API is called at most once per currency pair per day (write-once, read-many).

Usage:
    from job_agent.utils.currency import CurrencyConverter

    converter = CurrencyConverter(db)
    usd_salary = converter.convert(600_000, from_currency="ZAR", to_currency="USD")
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from job_agent.database.tracker import DatabaseTracker

logger = logging.getLogger("job_agent.utils.currency")

_TTL_SECONDS = 7 * 24 * 3600  # weekly — rates only fetched during floor conversion refreshes
_FRANKFURTER_URL = "https://api.frankfurter.app/latest"


class CurrencyConverter:
    """Convert between currencies using cached Frankfurter exchange rates.

    All lookups hit the DB cache first. The API is only called on a cache miss
    or when the cached rate is older than 24 hours. If the API call fails for
    any reason, the original amount is returned unchanged so scoring degrades
    gracefully.
    """

    def __init__(self, db: "DatabaseTracker") -> None:
        self._db = db

    def convert(self, amount: float, from_currency: str, to_currency: str) -> float:
        """Return *amount* converted from *from_currency* to *to_currency*.

        Returns *amount* unchanged if:
        - currencies are the same
        - either currency is None / empty
        - the exchange rate lookup fails
        """
        if not from_currency or not to_currency:
            return amount
        fc = from_currency.upper()
        tc = to_currency.upper()
        if fc == tc:
            return amount
        rate = self._get_rate(fc, tc)
        if rate is None:
            return amount
        return amount * rate

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _get_rate(self, from_currency: str, to_currency: str) -> float | None:
        cached = self._db.get_exchange_rate(from_currency, to_currency)
        if cached is not None:
            rate, fetched_at_str = cached
            fetched_at = datetime.fromisoformat(fetched_at_str)
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - fetched_at).total_seconds()
            if age < _TTL_SECONDS:
                logger.debug(
                    "Exchange rate cache hit: %s→%s = %.4f (age %.0fs)",
                    from_currency, to_currency, rate, age,
                )
                return rate
        return self._fetch_and_cache(from_currency, to_currency)

    def _fetch_and_cache(self, from_currency: str, to_currency: str) -> float | None:
        try:
            import httpx
            resp = httpx.get(
                _FRANKFURTER_URL,
                params={"from": from_currency, "to": to_currency},
                timeout=5.0,
                follow_redirects=True,
            )
            resp.raise_for_status()
            rate = resp.json()["rates"][to_currency]
            self._db.save_exchange_rate(from_currency, to_currency, rate)
            logger.info(
                "Exchange rate fetched and cached: %s→%s = %.4f",
                from_currency, to_currency, rate,
            )
            return rate
        except Exception:
            logger.warning(
                "Exchange rate lookup failed: %s→%s — salary comparison will use raw values",
                from_currency, to_currency,
            )
            return None
