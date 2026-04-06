"""
ATS URL classifier.

Given a job application URL, determines which Applicant Tracking System (ATS)
will handle it. Used by the discovery handler to tag jobs before storage so the
correct apply adapter is selected in Phase 3+.

Also extracts the board token/slug for Greenhouse and Lever URLs so the company
pool for those adapters can grow organically without seed data.
"""

from __future__ import annotations

from urllib.parse import urlparse


def classify_ats(apply_url: str) -> str:
    """Return the ATS type for *apply_url*.

    Precedence (first match wins):
      boards.greenhouse.io  → "greenhouse"
      jobs.lever.co         → "lever"
      *.workday.com         → "workday"
      *.greenhouse.io       → "greenhouse"
      *.lever.co            → "lever"
      mailto:               → "email"
      anything else         → "unknown"
    """
    if not apply_url:
        return "unknown"

    lower = apply_url.strip().lower()

    # mailto — check before URL parsing to avoid scheme confusion
    if lower.startswith("mailto:"):
        return "email"

    try:
        parsed = urlparse(apply_url)
    except Exception:
        return "unknown"

    host = parsed.netloc.lower().lstrip("www.")

    if host == "boards.greenhouse.io":
        return "greenhouse"
    if host == "jobs.lever.co":
        return "lever"
    if host.endswith(".workday.com") or host.endswith(".myworkdayjobs.com"):
        return "workday"
    if host == "greenhouse.io" or host.endswith(".greenhouse.io"):
        return "greenhouse"
    if host == "lever.co" or host.endswith(".lever.co"):
        return "lever"

    # Indeed — direct job listings and smartapply
    if "indeed.com" in host:
        return "indeed"

    # Mock board (local testing) — check host:port
    if parsed.netloc.startswith("localhost:8889") or parsed.netloc.startswith("127.0.0.1:8889"):
        return "mock_board"

    return "unknown"


def extract_board_token(apply_url: str, ats_type: str) -> str | None:
    """Return the board slug/token for Greenhouse or Lever URLs, else None.

    Greenhouse patterns:
      https://boards.greenhouse.io/<slug>/jobs/...   → "<slug>"
      https://<slug>.greenhouse.io/...               → "<slug>"

    Lever patterns:
      https://jobs.lever.co/<slug>/...               → "<slug>"
    """
    if ats_type == "mock_board":
        return "mock"

    if ats_type not in ("greenhouse", "lever"):
        return None
    if not apply_url:
        return None

    try:
        parsed = urlparse(apply_url)
    except Exception:
        return None

    host = parsed.netloc.lower().lstrip("www.")
    # Split path into non-empty segments
    segments = [s for s in parsed.path.split("/") if s]

    if ats_type == "greenhouse":
        if host == "boards.greenhouse.io":
            # /stripe/jobs/123 → "stripe"
            return segments[0] if segments else None
        # <slug>.greenhouse.io
        subdomain = host.removesuffix(".greenhouse.io")
        if subdomain and subdomain != "greenhouse.io":
            return subdomain
        return None

    if ats_type == "lever":
        if host == "jobs.lever.co":
            # /airbnb/abc-123 → "airbnb"
            return segments[0] if segments else None
        return None

    return None
