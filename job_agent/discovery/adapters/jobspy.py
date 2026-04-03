"""
JobSpy discovery adapter — Phase 2.3.

Aggregates job listings from Indeed, LinkedIn, Glassdoor, ZipRecruiter, and
Google Jobs via the python-jobspy library. Runs one scrape_jobs() call per
configured search_term and deduplicates within the adapter before returning.

Config path: config.discovery.jobspy
IP rotation: config.discovery.ip_rotation (optional, adapter-agnostic)
"""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from job_agent.config import AppConfig
from job_agent.discovery.base import BaseDiscoveryAdapter, register
from job_agent.discovery.schemas import Job
from job_agent.utils.ip_rotator import IPRotator

logger = logging.getLogger("job_agent.discovery.adapters.jobspy")

_INTER_TERM_DELAY_SECONDS = 2


@register
class JobSpyAdapter(BaseDiscoveryAdapter):
    name = "jobspy"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        """Scrape jobs for all configured search terms and return deduplicated results."""
        try:
            from jobspy import scrape_jobs  # type: ignore[import]
        except ImportError:
            logger.error(
                "python-jobspy is not installed — run: pip install python-jobspy",
                extra={"phase": "discovery", "action": "import_error"},
            )
            return []

        cfg = self._config.discovery.jobspy
        rot_cfg = self._config.discovery.ip_rotation

        if not cfg.search_terms:
            logger.debug(
                "No search_terms configured for JobSpy — returning empty",
                extra={"phase": "discovery", "action": "no_search_terms"},
            )
            return []

        rotator: IPRotator | None = None
        if rot_cfg.enabled:
            rotator = IPRotator(rot_cfg.command, rot_cfg.wait_seconds)

        seen_ids: set[str] = set()
        all_jobs: list[Job] = []

        for i, term in enumerate(cfg.search_terms):
            if i > 0:
                if rotator is not None:
                    rotator.rotate()
                else:
                    time.sleep(_INTER_TERM_DELAY_SECONDS)

            logger.debug(
                "JobSpy scraping: term=%r location=%r results_wanted=%d hours_old=%d",
                term,
                cfg.location,
                cfg.results_wanted,
                cfg.hours_old,
                extra={"phase": "discovery", "action": "scrape_start"},
            )

            try:
                # Indeed only: LinkedIn returns no job descriptions (nan) for
                # unauthenticated scraping, making it useless for JD-based matching.
                # Glassdoor raises for unsupported regions (incl. ZA).
                # Google Jobs rate-limits aggressively (429).
                # ZipRecruiter has minimal ZA coverage.
                df = scrape_jobs(
                    site_name=["indeed"],
                    search_term=term,
                    location=cfg.location,
                    results_wanted=cfg.results_wanted,
                    hours_old=cfg.hours_old,
                    country_indeed="South Africa",
                )
            except Exception:
                logger.warning(
                    "JobSpy raised for search_term=%r — skipping",
                    term,
                    exc_info=True,
                    extra={"phase": "discovery", "action": "scrape_error"},
                )
                continue

            if df is None or df.empty:
                logger.debug(
                    "JobSpy returned empty DataFrame for term=%r",
                    term,
                    extra={"phase": "discovery", "action": "empty_results"},
                )
                continue

            for _, row in df.iterrows():
                try:
                    job = _row_to_job(row)
                except Exception:
                    logger.warning(
                        "Failed to normalise JobSpy row — skipping",
                        exc_info=True,
                        extra={"phase": "discovery", "action": "normalise_error"},
                    )
                    continue

                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    all_jobs.append(job)

            logger.debug(
                "JobSpy term=%r: %d unique jobs so far",
                term,
                len(all_jobs),
                extra={"phase": "discovery", "action": "term_complete"},
            )

        logger.info(
            "JobSpy fetch complete: %d unique jobs across %d term(s)",
            len(all_jobs),
            len(cfg.search_terms),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )
        return all_jobs


# ---------------------------------------------------------------------------
# Row normalisation
# ---------------------------------------------------------------------------


def _row_to_job(row: object) -> Job:
    """Map a pandas DataFrame row (Series) to a normalised Job."""

    def get(field: str, default=None):
        try:
            val = row[field]  # type: ignore[index]
            # pandas uses NaN for missing values; treat NaN as None
            if val is None:
                return default
            try:
                import math
                if isinstance(val, float) and math.isnan(val):
                    return default
            except Exception:
                pass
            return val
        except (KeyError, TypeError):
            return default

    site = str(get("site", "unknown"))
    title = str(get("title", ""))
    company = str(get("company", ""))

    # external_id: use provided id or generate from site+title+company
    raw_id = get("id")
    if raw_id is not None and str(raw_id).strip():
        external_id = str(raw_id)
    else:
        fingerprint = f"{site}\x00{title}\x00{company}"
        external_id = hashlib.sha256(fingerprint.encode()).hexdigest()[:16]

    source = f"jobspy_{site}"

    # Domain extraction from company_url
    company_domain: str | None = None
    company_url = get("company_url")
    if company_url:
        try:
            netloc = urlparse(str(company_url)).netloc
            if netloc:
                company_domain = netloc.lstrip("www.")
        except Exception:
            pass

    # Salary — JobSpy returns floats; cast to int if present
    salary_min: int | None = None
    salary_max: int | None = None
    raw_min = get("min_amount")
    raw_max = get("max_amount")
    if raw_min is not None:
        try:
            salary_min = int(float(raw_min))
        except (ValueError, TypeError):
            pass
    if raw_max is not None:
        try:
            salary_max = int(float(raw_max))
        except (ValueError, TypeError):
            pass

    # posted_at: parse to datetime if it's a string or date
    posted_at: datetime | None = None
    raw_posted = get("date_posted")
    if raw_posted is not None:
        try:
            if isinstance(raw_posted, datetime):
                posted_at = raw_posted if raw_posted.tzinfo else raw_posted.replace(tzinfo=timezone.utc)
            elif hasattr(raw_posted, "isoformat"):
                # date object
                posted_at = datetime(
                    raw_posted.year,
                    raw_posted.month,
                    raw_posted.day,
                    tzinfo=timezone.utc,
                )
            else:
                from datetime import date
                parsed = datetime.fromisoformat(str(raw_posted))
                posted_at = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except Exception:
            pass

    apply_url = get("job_url_direct") or get("job_url") or ""
    url = get("job_url") or apply_url

    # raw: full row as dict, serialisable values only
    try:
        raw_dict = {k: _safe_value(v) for k, v in dict(row).items()}  # type: ignore[call-overload]
    except Exception:
        raw_dict = {}

    return Job(
        external_id=external_id,
        source=source,
        title=title,
        company_name=company,
        company_domain=company_domain,
        location=get("location"),
        remote=bool(get("is_remote", False)),
        salary_min=salary_min,
        salary_max=salary_max,
        currency=get("currency"),
        description=str(get("description", "")),
        apply_url=str(apply_url),
        url=str(url),
        tags=[],
        posted_at=posted_at,
        discovered_at=datetime.now(timezone.utc),
        raw=raw_dict,
    )


def _safe_value(val: object) -> object:
    """Convert a pandas value to a JSON-serialisable Python type."""
    if val is None:
        return None
    try:
        import math
        if isinstance(val, float) and math.isnan(val):
            return None
    except Exception:
        pass
    if hasattr(val, "isoformat"):
        return val.isoformat()
    if hasattr(val, "item"):
        # numpy scalar
        return val.item()  # type: ignore[union-attr]
    return val
