"""Salary period detection and annualisation.

salary_floor on CandidateProfile is always annual. Job salary values may be
quoted as hourly, daily, weekly, or monthly. This module normalises them to
annual before any floor comparison.
"""
from __future__ import annotations

import re

_PERIOD_RE = {
    "hourly":  re.compile(r"\bper\s+hour\b|\bhourly\b|/h(?:r|our)\b", re.I),
    "daily":   re.compile(r"\bper\s+day\b|\bdaily\b|/day\b|\bp/d\b", re.I),
    "weekly":  re.compile(r"\bper\s+week\b|\bweekly\b|/week\b", re.I),
    "monthly": re.compile(r"\bper\s+month\b|\bmonthly\b|/month\b|p\.?m\b", re.I),
    "annual":  re.compile(r"\bper\s+(?:year|annum)\b|\bannual(?:ly)?\b|p\.?a\b", re.I),
}

_ANNUAL_MULTIPLIER: dict[str, int] = {
    "hourly":  2080,   # 52 weeks × 40 hours
    "daily":   260,    # 52 weeks × 5 days
    "weekly":  52,
    "monthly": 12,
    "annual":  1,
}


def detect_salary_period(text: str) -> str:
    """Return the salary period detected in *text*.

    Returns one of: ``'hourly'``, ``'daily'``, ``'weekly'``, ``'monthly'``,
    ``'annual'``. Defaults to ``'annual'`` when no marker is found — most job
    postings quote annual figures unless stated otherwise.
    """
    for period, pattern in _PERIOD_RE.items():
        if pattern.search(text):
            return period
    return "annual"


def to_annual(value: int | float, period: str | None) -> float:
    """Convert *value* to its annual equivalent given *period*."""
    multiplier = _ANNUAL_MULTIPLIER.get(period or "annual", 1)
    return value * multiplier
