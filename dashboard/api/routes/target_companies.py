"""CRUD endpoints for user-pinned target companies.

GET    /api/target-companies           — list all rows
POST   /api/target-companies           — create; auto-detects ATS by name probe or careers_url
PUT    /api/target-companies/{id}      — update fields
DELETE /api/target-companies/{id}      — delete
POST   /api/target-companies/{id}/detect — re-run ATS detection for a row
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from envoy.database.tracker import DatabaseTracker
from envoy.discovery.ats_classifier import classify_ats, extract_board_token
from ..deps import get_db

logger = logging.getLogger("envoy.dashboard.target_companies")

router = APIRouter()

_KNOWN_ATS_TYPES = frozenset({"greenhouse", "lever", "smartrecruiters"})
_PROBE_TIMEOUT = 8.0


# ── Helpers ───────────────────────────────────────────────────────────────────


def _row_to_dict(row) -> dict[str, Any]:
    return dict(row)


async def _run_detection(careers_url: str) -> dict[str, str | None]:
    """Fetch careers_url, classify ATS, extract board token.

    Returns {"ats_type": str|None, "ats_token": str|None}.
    Only stores ats_type values that secondary discovery adapters support.
    Failures are silent — caller stores NULLs.
    """
    try:
        async with httpx.AsyncClient(
            follow_redirects=True, timeout=15.0
        ) as client:
            resp = await client.get(careers_url)
        final_url = str(resp.url)
        ats_type = classify_ats(final_url)
        if ats_type not in _KNOWN_ATS_TYPES:
            ats_type = None
        ats_token = extract_board_token(final_url, ats_type) if ats_type else None
        return {"ats_type": ats_type, "ats_token": ats_token}
    except Exception:
        logger.debug("ATS detection failed for %s", careers_url, exc_info=True)
        return {"ats_type": None, "ats_token": None}


def _detect_background(db_path, company_id: int, careers_url: str) -> None:
    """Sync wrapper for FastAPI BackgroundTasks."""
    import asyncio
    from pathlib import Path

    result = asyncio.run(_run_detection(careers_url))
    with DatabaseTracker(Path(db_path)) as db:
        db.update_target_company(company_id, **result)
    logger.info(
        "ATS detection complete: company_id=%d ats_type=%s ats_token=%s",
        company_id,
        result.get("ats_type"),
        result.get("ats_token"),
    )


def _slugs_from_name(name: str) -> list[str]:
    """Derive ATS slug candidates from a company name.

    Examples:
        "Mozilla"            → ["mozilla"]
        "Mozilla Corporation"→ ["mozilla-corporation", "mozillacorporation"]
    """
    lower = name.lower().strip()
    hyphenated = re.sub(r"[^a-z0-9]+", "-", lower).strip("-")
    no_hyphens = re.sub(r"[^a-z0-9]+", "", lower)
    seen: set[str] = set()
    slugs: list[str] = []
    for s in [hyphenated, no_hyphens]:
        if s and s not in seen:
            seen.add(s)
            slugs.append(s)
    return slugs


async def _probe_by_name(name: str) -> dict[str, str | None]:
    """Probe Greenhouse / Lever / SmartRecruiters APIs using name-derived slugs.

    Tries each ATS for each slug candidate (Greenhouse first, then Lever, then
    SmartRecruiters).  Returns on the first 200 response.  Returns
    ``{"ats_type": None, "ats_token": None}`` if nothing matches.
    """
    slugs = _slugs_from_name(name)
    probes = [
        ("greenhouse", "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"),
        ("lever", "https://api.lever.co/v0/postings/{slug}?limit=1"),
        ("smartrecruiters", "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1"),
    ]

    async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT) as client:
        for slug in slugs:
            for ats_type, url_template in probes:
                url = url_template.format(slug=slug)
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        logger.info(
                            "Name probe matched: name=%r slug=%r ats_type=%s",
                            name, slug, ats_type,
                        )
                        return {"ats_type": ats_type, "ats_token": slug}
                except Exception:
                    pass  # network error — try next

    logger.debug("Name probe found no match for %r (slugs=%r)", name, slugs)
    return {"ats_type": None, "ats_token": None}


def _probe_background(db_path, company_id: int, name: str) -> None:
    """Sync wrapper for name-based ATS probe, used with FastAPI BackgroundTasks."""
    import asyncio
    from pathlib import Path

    result = asyncio.run(_probe_by_name(name))
    with DatabaseTracker(Path(db_path)) as db:
        db.update_target_company(company_id, **result)
    logger.info(
        "Name probe complete: company_id=%d name=%r ats_type=%s ats_token=%s",
        company_id,
        name,
        result.get("ats_type"),
        result.get("ats_token"),
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("")
async def list_target_companies(
    db: DatabaseTracker = Depends(get_db),
) -> list[dict[str, Any]]:
    return [_row_to_dict(r) for r in db.get_target_companies()]


@router.post("", status_code=201)
async def create_target_company(
    body: dict[str, Any],
    background_tasks: BackgroundTasks,
    db: DatabaseTracker = Depends(get_db),
) -> dict[str, Any]:
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="name is required")

    company_id = db.create_target_company(
        name=name,
        domain=body.get("domain") or None,
        careers_url=body.get("careers_url") or None,
        ats_type=body.get("ats_type") or None,
        ats_token=body.get("ats_token") or None,
        enabled=bool(body.get("enabled", True)),
    )

    careers_url = body.get("careers_url") or ""
    ats_type_given = body.get("ats_type") or ""

    if ats_type_given:
        pass  # user supplied ATS manually — no detection needed
    elif careers_url:
        background_tasks.add_task(_detect_background, db.path, company_id, careers_url)
    else:
        background_tasks.add_task(_probe_background, db.path, company_id, name)

    row = db.get_target_company(company_id)
    return _row_to_dict(row)  # type: ignore[arg-type]


@router.put("/{company_id}")
async def update_target_company(
    company_id: int,
    body: dict[str, Any],
    background_tasks: BackgroundTasks,
    db: DatabaseTracker = Depends(get_db),
) -> dict[str, Any]:
    if not db.get_target_company(company_id):
        raise HTTPException(status_code=404, detail="Not found")

    allowed_fields = {"name", "domain", "careers_url", "ats_type", "ats_token", "enabled"}
    updates = {k: v for k, v in body.items() if k in allowed_fields}
    if updates:
        db.update_target_company(company_id, **updates)

    # Re-detect if careers_url changed and ats_type not explicitly set
    if "careers_url" in updates and updates["careers_url"] and "ats_type" not in updates:
        background_tasks.add_task(
            _detect_background, db.path, company_id, updates["careers_url"]
        )

    row = db.get_target_company(company_id)
    return _row_to_dict(row)  # type: ignore[arg-type]


@router.delete("/{company_id}")
async def delete_target_company(
    company_id: int,
    db: DatabaseTracker = Depends(get_db),
) -> dict[str, Any]:
    if not db.delete_target_company(company_id):
        raise HTTPException(status_code=404, detail="Not found")
    return {"deleted": True, "id": company_id}


@router.post("/{company_id}/detect")
async def detect_ats_for_company(
    company_id: int,
    db: DatabaseTracker = Depends(get_db),
) -> dict[str, Any]:
    """Re-run ATS auto-detection for this company and update the row.

    Uses careers_url if set, otherwise falls back to probing by company name.
    """
    row = db.get_target_company(company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Not found")

    careers_url = row["careers_url"]
    if careers_url:
        result = await _run_detection(careers_url)
    else:
        result = await _probe_by_name(row["name"])

    db.update_target_company(company_id, **result)
    updated = db.get_target_company(company_id)
    return _row_to_dict(updated)  # type: ignore[arg-type]
