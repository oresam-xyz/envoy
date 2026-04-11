"""
ATS URL classifier.

Given a job application URL, determines which Applicant Tracking System (ATS)
will handle it. Used by the discovery handler to tag jobs before storage so the
correct apply adapter is selected in Phase 3+.

Also extracts the board token/slug for Greenhouse and Lever URLs so the company
pool for those adapters can grow organically without seed data.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# Matches a bare email address used directly as an apply_url (no mailto: scheme).
# e.g. "jobs@company.com" or "apply+role@corp.co.za"
_PLAIN_EMAIL_RE = re.compile(r'^[\w.+-]+@[\w-]+(\.[\w-]+)+$', re.IGNORECASE)


def classify_ats(apply_url: str) -> str:
    """Return the ATS type for *apply_url*.

    Precedence (first match wins):
      boards.greenhouse.io  → "greenhouse"
      jobs.lever.co         → "lever"
      *.workday.com         → "workday"
      *.greenhouse.io       → "greenhouse"
      *.lever.co            → "lever"
      mailto:               → "email"
      plain email address   → "email"
      anything else         → domain name (e.g. "jobs.ashbyhq.com")
    """
    if not apply_url:
        return "unknown"

    lower = apply_url.strip().lower()

    # mailto: or plain email address — check before URL parsing
    if lower.startswith("mailto:") or _PLAIN_EMAIL_RE.match(apply_url.strip()):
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

    # SmartRecruiters
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
        return "smartrecruiters"

    # Executive Placements / JobPlacements (same platform)
    if "executiveplacements.com" in host or "jobplacements.com" in host:
        return "executive_placements"

    # PNet (pnet.co.za) — native apply requires a logged-in PNet account
    if "pnet.co.za" in host:
        return "pnet"

    # Career Junction — apply-link always stays on the CJ domain
    if "careerjunction.co.za" in host and "/application/apply-link/" in apply_url:
        return "careerjunction"

    # e-Merge IT Recruitment (WordPress + CF7)
    if "e-merge.co.za" in host:
        return "emerge"

    # Hire Resolve — Simplify HR ATS instance (hireresolve.simplify.hr)
    if "hireresolve.simplify.hr" in host:
        return "hire_resolve"

    # Freelancer.com — project page IS the apply URL
    if "freelancer.com/projects/" in apply_url:
        return "freelancer"

    # PeoplePerHour — job detail page IS the apply URL
    if "peopleperhour.com/freelance-jobs/" in apply_url:
        return "peopleperhour"

    # Twine.net — native apply uses /ats/{slug} path
    if "twine.net/ats/" in apply_url:
        return "twine"

    # Truelancer — project detail page IS the apply URL
    if "truelancer.com/freelance-project/" in apply_url:
        return "truelancer"

    # Upwork — job listing page IS the apply URL
    if "upwork.com/jobs/" in apply_url:
        return "upwork"

    # Indeed ZA — viewjob and search pages
    if "indeed.com" in host:
        return "indeed"

    # Jobicy — aggregator, reveals real ATS URL only via browser "Continue as Guest" flow
    if "jobicy.com" in host:
        return "jobicy"


    # Mock board (local testing) — check host:port
    if parsed.netloc.startswith("localhost:8889") or parsed.netloc.startswith("127.0.0.1:8889"):
        return "mock_board"

    # Fall back to the domain as the ATS type so the distribution chart is meaningful
    return host if host else "unknown"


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

    if ats_type == "smartrecruiters":
        if not apply_url:
            return None
        try:
            parsed = urlparse(apply_url)
            segments = [s for s in parsed.path.split("/") if s]
            # Board token is the company identifier only (first path segment).
            # e.g. https://jobs.smartrecruiters.com/Stripe/123-... → "Stripe"
            # The secondary adapter uses this to list all jobs from that company.
            # Oneclick-ui URLs: /oneclick-ui/company/{id}/... → segments[2]
            if segments and segments[0] == "oneclick-ui":
                try:
                    co_idx = segments.index("company")
                    return segments[co_idx + 1]
                except (ValueError, IndexError):
                    return None
            return segments[0] if segments else None
        except Exception:
            return None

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
