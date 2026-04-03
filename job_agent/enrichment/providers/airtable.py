"""
Airtable-backed enrichment providers.

AirtableProvider — generic base for any provider backed by a public Airtable base.
LayoffsFyiProvider — enriches layoff_flag, layoff_date, layoff_size from layoffs.fyi.

# SETUP — LAYOFFS.FYI AIRTABLE CREDENTIALS
#
# layoffs.fyi stores its data in a public Airtable base. The Airtable API key and
# table name are embedded in the layoffs.fyi frontend JavaScript and visible in
# browser devtools. To extract them:
#
#   1. Open https://layoffs.fyi in Chrome/Firefox with DevTools open
#   2. Go to the Network tab, filter by "airtable.com"
#   3. Reload the page and wait for Airtable API requests to appear
#   4. Click any request to https://api.airtable.com/v0/...
#   5. Copy the "Authorization: Bearer <KEY>" header value — that is the API key
#   6. Note the URL path: /v0/<BASE_ID>/<TABLE_NAME>
#      BASE_ID is typically "appJHkuLqnlUDYDJl" (verify in your devtools)
#      TABLE_NAME is URL-encoded; decode it and set LAYOFFS_TABLE_NAME below
#   7. Store the key: credentials_store.set("airtable_layoffs_api_key", "<key>")
#
# The API key rotates occasionally. If you get 401/403 errors, re-extract the key.
# Field names in the table (e.g. "Company", "Date Added", "# Laid Off") must also
# be verified at setup time — they may differ from display names.
"""

from __future__ import annotations

import difflib
import logging
import time
import urllib.parse
from datetime import date
from typing import Any, ClassVar, TYPE_CHECKING

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from job_agent.enrichment.base import BaseEnrichmentProvider, EnrichmentResult

if TYPE_CHECKING:
    from job_agent.credentials.store import CredentialsStore
    from job_agent.discovery.schemas import Company

logger = logging.getLogger("job_agent.enrichment.providers.airtable")

# ---------------------------------------------------------------------------
# Known layoffs.fyi Airtable configuration
# Verify these via devtools on layoffs.fyi before first use.
# ---------------------------------------------------------------------------
LAYOFFS_BASE_ID = "appJHkuLqnlUDYDJl"

# Table name as it appears in the Airtable API URL (URL-decoded).
# Common observed values: "Layoffs" or the table display name. Verify via devtools.
LAYOFFS_TABLE_NAME = "Layoffs"

# Airtable field names — verify against actual API response field names.
# These are the snake_case-mapped names; Airtable returns them as-is from the table.
FIELD_COMPANY = "Company"
FIELD_DATE = "Date Added"
FIELD_LAID_OFF_COUNT = "# Laid Off"
FIELD_PERCENTAGE = "Percentage"
FIELD_SOURCE = "Source"
FIELD_NOTES = "Notes"


# ---------------------------------------------------------------------------
# AirtableProvider — generic Airtable public API client
# ---------------------------------------------------------------------------

class AirtableProvider(BaseEnrichmentProvider):
    """
    Generic base for enrichment providers backed by an Airtable public base.

    Subclasses must set:
        base_id       — Airtable base ID (e.g. "appJHkuLqnlUDYDJl")
        table_name    — Table name (URL-encoded if it contains spaces/special chars)
        api_key_cred  — credential store key for the Airtable Bearer token

    Provides:
        _query_records(filter_formula)  — returns all matching records (paginated)

    Airtable rate limit: 5 req/s on free tier. A 0.25s sleep between pages is
    sufficient to stay well under the limit.
    """

    base_id: ClassVar[str] = ""
    table_name: ClassVar[str] = ""
    api_key_cred: ClassVar[str] = ""

    _BASE_URL: ClassVar[str] = "https://api.airtable.com/v0"
    _PAGE_SIZE: ClassVar[int] = 100
    _RATE_LIMIT_SLEEP: ClassVar[float] = 0.25

    def __init__(self, credentials: "CredentialsStore") -> None:
        self._creds = credentials

    def requires_credentials(self) -> bool:
        return True

    def _check_credentials(self) -> bool:
        return self._creds.get(self.api_key_cred) is not None

    def _get_api_key(self) -> str:
        key = self._creds.get(self.api_key_cred)
        if not key:
            raise ValueError(
                f"Airtable API key not found in credentials store (key: {self.api_key_cred!r}). "
                "Extract it from browser devtools on layoffs.fyi — see module docstring."
            )
        return key

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=20),
        reraise=True,
    )
    def _fetch_page(
        self, api_key: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Fetch a single page from the Airtable API."""
        url = f"{self._BASE_URL}/{self.base_id}/{urllib.parse.quote(self.table_name)}"
        response = httpx.get(
            url,
            params=params,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        if response.status_code in (401, 403):
            raise ValueError(
                f"Airtable API key rejected (HTTP {response.status_code}). "
                "Extract a fresh key from layoffs.fyi devtools — see module docstring."
            )
        response.raise_for_status()
        return response.json()

    def _query_records(self, filter_formula: str) -> list[dict[str, Any]]:
        """
        Fetch all records matching filter_formula (paginated).

        filter_formula is an Airtable formula string, e.g.:
            SEARCH("stripe", LOWER({Company}))
        """
        api_key = self._get_api_key()
        records: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "filterByFormula": filter_formula,
            "pageSize": self._PAGE_SIZE,
        }

        while True:
            data = self._fetch_page(api_key, params)
            page_records = data.get("records", [])
            records.extend(page_records)

            offset = data.get("offset")
            if not offset:
                break

            params["offset"] = offset
            time.sleep(self._RATE_LIMIT_SLEEP)

        return records


# ---------------------------------------------------------------------------
# LayoffsFyiProvider
# ---------------------------------------------------------------------------

class LayoffsFyiProvider(AirtableProvider):
    """
    Enriches layoff_flag, layoff_date, and layoff_size from the layoffs.fyi dataset.

    Company name matching strategy:
    1. Server-side pre-filter: Airtable SEARCH() formula — broad substring match
    2. Client-side exact match: compare normalised names
    3. Client-side fuzzy match: difflib.get_close_matches(cutoff=0.85)

    If multiple records exist (company had multiple layoff events), the most
    recent by layoff_date is used. layoff_flag is True whenever any record matches.

    If no match is found, layoff_flag is left at its current value (False by
    default on new Company records). Absence of data is meaningful here.

    # IMPORTANT: Verify field names
    # The Airtable field names (FIELD_COMPANY, FIELD_DATE, etc.) defined at the
    # top of this module must match the actual column names in the layoffs.fyi
    # Airtable table. Check the "fields" dict in any record from the API response.
    """

    name = "layoffs_fyi"
    fields = ["layoff_flag", "layoff_date", "layoff_size"]
    base_id = LAYOFFS_BASE_ID
    table_name = LAYOFFS_TABLE_NAME
    api_key_cred = "airtable_layoffs_api_key"

    def enrich(self, company: "Company") -> EnrichmentResult:
        import time as _time
        start = _time.monotonic()

        # Lazy import to avoid circular dependency at module load
        from job_agent.discovery.company import normalise_company_name

        normalised = normalise_company_name(company.name)

        try:
            # Broad server-side pre-filter — returns records whose Company field
            # contains any part of our normalised name. Client-side fuzzy matching
            # then narrows to the best candidate.
            safe_name = normalised.replace('"', "")  # protect formula from injection
            formula = f'SEARCH("{safe_name}", LOWER({{{FIELD_COMPANY}}}))'
            records = self._query_records(formula)
        except Exception as exc:
            elapsed_ms = int((_time.monotonic() - start) * 1000)
            logger.warning(
                "LayoffsFyi query failed for %r: %s",
                company.name,
                exc,
                extra={"phase": "enrichment", "action": "provider_error"},
            )
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=False,
                error=str(exc),
                duration_ms=elapsed_ms,
            )

        elapsed_ms = int((_time.monotonic() - start) * 1000)

        if not records:
            logger.debug(
                "LayoffsFyi: no records found for %r",
                company.name,
                extra={"phase": "enrichment", "action": "provider_ok"},
            )
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=True,
                fields_updated=[],
                duration_ms=elapsed_ms,
                raw={"query": normalised, "records_found": 0},
            )

        # Client-side matching
        from job_agent.discovery.company import normalise_company_name as _norm

        record_names = [
            _norm(str(r.get("fields", {}).get(FIELD_COMPANY, "") or ""))
            for r in records
        ]
        best = self._match_company(record_names, normalised)

        if best is None:
            logger.debug(
                "LayoffsFyi: no fuzzy match for %r (candidates: %r)",
                company.name,
                record_names[:5],
                extra={"phase": "enrichment", "action": "provider_ok"},
            )
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=True,
                fields_updated=[],
                duration_ms=elapsed_ms,
                raw={"query": normalised, "records_found": len(records), "matched": False},
            )

        # Collect all matching records and pick the most recent
        matching_records = [
            records[i]
            for i, name in enumerate(record_names)
            if name == best
        ]

        layoff_date, layoff_size = self._pick_most_recent(matching_records)

        company.layoff_flag = True
        fields_updated = ["layoff_flag"]

        if layoff_date is not None:
            company.layoff_date = layoff_date
            fields_updated.append("layoff_date")

        if layoff_size is not None:
            company.layoff_size = layoff_size
            fields_updated.append("layoff_size")

        logger.info(
            "LayoffsFyi: matched %r → layoff_flag=True, date=%s, size=%s",
            company.name,
            layoff_date,
            layoff_size,
            extra={"phase": "enrichment", "action": "provider_ok"},
        )

        return EnrichmentResult(
            provider=self.name,
            company_id=company.id,
            success=True,
            fields_updated=fields_updated,
            duration_ms=elapsed_ms,
            raw={
                "query": normalised,
                "matched_name": best,
                "records_found": len(records),
                "matching_records": len(matching_records),
            },
        )

    def _match_company(
        self, record_names: list[str], normalised: str
    ) -> str | None:
        """
        Find the best-matching record name for normalised company name.

        Returns the matched normalised name, or None if no match exceeds threshold.
        """
        # Exact match first
        if normalised in record_names:
            return normalised

        # Fuzzy match
        matches = difflib.get_close_matches(normalised, record_names, n=1, cutoff=0.85)
        return matches[0] if matches else None

    def _pick_most_recent(
        self, records: list[dict[str, Any]]
    ) -> tuple[date | None, int | None]:
        """
        From a list of matching records, return the date and size of the most
        recent layoff event.
        """
        best_date: date | None = None
        best_size: int | None = None

        for record in records:
            fields = record.get("fields", {})
            parsed_date = self._parse_date(fields.get(FIELD_DATE))
            parsed_size = self._parse_size(fields.get(FIELD_LAID_OFF_COUNT))

            if parsed_date is None:
                continue

            if best_date is None or parsed_date > best_date:
                best_date = parsed_date
                best_size = parsed_size

        # If we have records but no parseable dates, still report the size from first record
        if best_date is None and records:
            fields = records[0].get("fields", {})
            best_size = self._parse_size(fields.get(FIELD_LAID_OFF_COUNT))

        return best_date, best_size

    def _parse_date(self, value: Any) -> date | None:
        """Parse a date value from an Airtable field. Returns None on failure."""
        if value is None:
            return None
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            # Airtable returns dates as ISO 8601 strings: "2024-01-15"
            try:
                return date.fromisoformat(value[:10])
            except (ValueError, TypeError):
                return None
        return None

    def _parse_size(self, value: Any) -> int | None:
        """Parse a layoff count from an Airtable field. Returns None on failure."""
        if value is None:
            return None
        try:
            return int(float(str(value).replace(",", "")))
        except (ValueError, TypeError):
            return None
