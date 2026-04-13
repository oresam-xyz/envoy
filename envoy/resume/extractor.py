"""
Resume structure extractor — Phase 4a.1

Parses unstructured resume text (PDF-extracted) into a canonical JSON schema
via LLM. Result is stored in candidate_profile.resume_structured_json.

Schema:
    name, title, email, phone|null, location|null, portfolio_url|null,
    summary, experience[], education[]

No 'projects' key — injected at tailor time from portfolio_items.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.resume.extractor")

_SCHEMA = {
    "name": "string",
    "title": "string",
    "email": "string",
    "phone": "string|null",
    "location": "string|null",
    "portfolio_url": "string|null",
    "summary": "string",
    "experience": [
        {
            "company": "string",
            "role": "string",
            "start": "string",
            "end": "string|null",
            "context": "string|null",
            "bullets": ["string"],
        }
    ],
    "education": [
        {
            "degree": "string",
            "institution": "string",
            "year": "string|null",
        }
    ],
}


def extract_structure(resume_text: str, llm: "GroqClient") -> dict:
    """Parse resume_text into structured JSON via LLM.

    Raises ValueError if the LLM returns unparseable output.
    """
    prompt = f"""Extract structured data from the following resume text.

Rules:
- Copy text verbatim — preserve the candidate's exact phrasing for job titles and bullet points.
- Do NOT invent information that is not present in the text.
- Split bullet points into individual strings in the bullets array.
- If no summary paragraph exists, synthesise a single professional sentence summarising
  the candidate's role and primary skills based only on what is present.
- phone, location, portfolio_url, and context are nullable.
- location must be the city name only (e.g. "Cape Town"), never a suburb, neighbourhood,
  or street address. If the text shows a suburb (e.g. "Constantia"), use the parent city
  instead. Append ", {{country}}" only if the country is present in the text.
- For experience dates: "start" must be ONLY the start month/year (e.g. "March 2023").
  "end" must be ONLY the end month/year (e.g. "July 2025"), or null if the role is
  explicitly stated as current/ongoing (e.g. "present", "current", "–"). Never put the
  full date range into the "start" field.
- education must contain ONLY formal qualifications: degrees, diplomas, certificates from
  a real school, university, college, or accredited certification body (e.g. AWS, Google,
  Microsoft, Coursera, CompTIA). Extract ALL such entries — do not stop after the first.
- The institution field must be the name of the school or accredited body — NEVER a
  company name, project name, or anything from the Projects section.
- If an entry has no degree/qualification name, omit it from education entirely.
- Return ONLY the JSON object.

Resume text:
---
{resume_text}
---"""

    result = llm.complete_structured(prompt, _SCHEMA)

    _QUAL_KEYWORDS = (
        "certificate", "certification", "diploma", "degree", "bachelor", "master",
        "honours", "phd", "doctorate", "matric", "bsc", "ba ", "bcom", "beng",
    )
    _INSTITUTION_KEYWORDS = (
        "university", "college", "institute", "academy", "school",
        "microsoft", "google", "aws", "coursera", "comptia", "think 360",
    )

    education = result.get("education") or []
    cleaned = []
    for entry in education:
        degree = (entry.get("degree") or "").strip()
        institution = (entry.get("institution") or "").strip()

        # Promote institution → degree when institution looks like a qualification name
        if not degree and institution:
            if any(k in institution.lower() for k in _QUAL_KEYWORDS):
                degree = institution
                institution = ""
                entry["degree"] = degree
                entry["institution"] = institution

        # Drop entries that are clearly projects, not qualifications:
        # 1. Degree starts with a year in parentheses, e.g. "(2026) Monster Hunt"
        if degree and degree.startswith("("):
            continue
        # 2. Institution is a URL
        if institution and ("." in institution and " " not in institution.split(".")[0]):
            continue
        # 3. No recognisable qualification name and no recognisable institution
        has_qual = any(k in degree.lower() for k in _QUAL_KEYWORDS)
        has_inst = any(k in institution.lower() for k in _INSTITUTION_KEYWORDS)
        if not degree or (not has_qual and not has_inst):
            continue

        cleaned.append(entry)

    result["education"] = cleaned
    return result


# Phone country-code prefix → ISO 3166-1 alpha-2 (for country inference fallback)
_PHONE_PREFIX_MAP: dict[str, str] = {
    "+27": "ZA",
    "+44": "GB",
    "+1":  "US",
    "+61": "AU",
    "+353": "IE",
    "+64": "NZ",
    "+49": "DE",
    "+31": "NL",
    "+33": "FR",
    "+351": "PT",
    "+34": "ES",
    "+48": "PL",
    "+91": "IN",
    "+234": "NG",
    "+254": "KE",
    "+263": "ZW",
}

# Country name fragments → ISO 3166-1 alpha-2
_COUNTRY_MAP: dict[str, str] = {
    "south africa": "ZA",
    "united kingdom": "GB",
    "uk": "GB",
    "united states": "US",
    "usa": "US",
    "australia": "AU",
    "canada": "CA",
    "ireland": "IE",
    "new zealand": "NZ",
    "germany": "DE",
    "netherlands": "NL",
    "france": "FR",
    "portugal": "PT",
    "spain": "ES",
    "poland": "PL",
    "india": "IN",
    "nigeria": "NG",
    "kenya": "KE",
    "zimbabwe": "ZW",
}


def _parse_location(location: str) -> tuple[str, str | None]:
    """Split 'Cape Town, Western Cape, South Africa' → ('Cape Town', 'ZA').

    Returns (city, country_code_or_None).
    """
    parts = [p.strip() for p in location.split(",") if p.strip()]
    city = parts[0] if parts else location.strip()
    country_code: str | None = None
    # Walk from end, first match wins
    for part in reversed(parts):
        key = part.lower()
        for fragment, code in _COUNTRY_MAP.items():
            if fragment in key:
                country_code = code
                break
        if country_code:
            break
    return city, country_code


def map_to_profile_fields(
    structured: dict,
    existing_profile: dict | None = None,
    resume_path: str | None = None,
) -> dict:
    """Map LLM-extracted resume fields to CandidateProfile field names.

    Only populates fields that are currently blank in existing_profile.
    Returns a partial dict suitable for merging into the stored profile dict.

    Inferred fields (not directly in the LLM schema):
    - city / country / work_authorizations  — parsed from location string
    - currently_employed / notice_period    — from experience[0].end presence
    - current_company                       — omitted when not currently employed
    - roles                                 — seeded from experience job titles
    """
    existing = existing_profile or {}

    def _is_blank(field: str) -> bool:
        v = existing.get(field)
        if v is None or v == "":
            return True
        if isinstance(v, list) and len(v) == 0:
            return True
        return False

    result: dict = {}

    # name → first_name / last_name (split on first space)
    name = (structured.get("name") or "").strip()
    if name:
        parts = name.split(" ", 1)
        if _is_blank("first_name"):
            result["first_name"] = parts[0]
        if len(parts) > 1 and _is_blank("last_name"):
            result["last_name"] = parts[1]

    # scalar mappings (direct)
    for src, dst in [
        ("email",        "email"),
        ("phone",        "phone"),
        ("title",        "current_title"),
    ]:
        val = structured.get(src)
        if val and isinstance(val, str):
            val = val.strip()
        if val and _is_blank(dst):
            result[dst] = val

    # portfolio_url — only map if it actually looks like a URL
    portfolio_raw = (structured.get("portfolio_url") or "").strip()
    if portfolio_raw and _is_blank("portfolio_url"):
        if "://" in portfolio_raw or portfolio_raw.startswith("www."):
            result["portfolio_url"] = portfolio_raw

    # location → city + country + work_authorizations
    location_raw = (structured.get("location") or "").strip()
    country_code: str | None = None
    if location_raw:
        city, country_code = _parse_location(location_raw)
        if city and _is_blank("city"):
            result["city"] = city
        if country_code and _is_blank("country"):
            result["country"] = country_code

    # Country fallback: infer from phone prefix when location had no country
    if country_code is None and _is_blank("country"):
        phone_val = (structured.get("phone") or result.get("phone") or "").strip()
        # Try longest prefix first (e.g. +353 before +1)
        for prefix, code in sorted(_PHONE_PREFIX_MAP.items(), key=lambda x: -len(x[0])):
            if phone_val.startswith(prefix):
                country_code = code
                result["country"] = code
                break

    # work_authorizations: seed with home country if blank
    if country_code and _is_blank("work_authorizations"):
        result["work_authorizations"] = [country_code]

    # experience → current_company, currently_employed, notice_period, roles
    experience = structured.get("experience") or []
    if experience:
        exp0 = experience[0]
        still_employed = exp0.get("end") is None

        # currently_employed:
        # - unemployed (end is set) → always force False; this is a CV fact
        # - employed (no end date)  → only write when key absent (user may have set it)
        if not still_employed:
            result["currently_employed"] = False
        elif "currently_employed" not in existing:
            result["currently_employed"] = True

        if _is_blank("notice_period"):
            result["notice_period"] = "1 month" if still_employed else "Immediate"

        # current_company — only if still employed (avoids stale entries)
        if still_employed and exp0.get("company") and _is_blank("current_company"):
            result["current_company"] = exp0["company"]

        # roles — seed from unique job titles; normalise ALL-CAPS to Title Case
        if _is_blank("roles"):
            seen: list[str] = []
            for entry in experience:
                role = (entry.get("role") or "").strip()
                if role.isupper():
                    role = role.title()
                if role and role not in seen:
                    seen.append(role)
            if seen:
                result["roles"] = seen

    # education[0] → school + degree
    education = structured.get("education") or []
    if education:
        edu0 = education[0]
        if edu0.get("institution") and _is_blank("school"):
            result["school"] = edu0["institution"]
        if edu0.get("degree") and _is_blank("degree"):
            result["degree"] = edu0["degree"]

    # resume_path — caller-supplied, not from LLM
    if resume_path and _is_blank("resume_path"):
        result["resume_path"] = resume_path

    return result


def extract_photo_from_pdf(pdf_path: str) -> str | None:
    """Extract the largest embedded image from a PDF and save it alongside the PDF.

    Returns the absolute path to the saved image, or None if no image found
    or extraction fails.  Requires pdfplumber and Pillow.
    """
    try:
        import io
        from pathlib import Path
        import pdfplumber
        from PIL import Image
    except ImportError:
        logger.debug("pdfplumber or Pillow not available — skipping photo extraction")
        return None

    try:
        best: tuple[int, bytes, str] | None = None  # (area, data, ext)
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                for img in page.images:
                    try:
                        # pdfplumber image dicts have 'stream' (PDF stream object)
                        stream = img.get("stream")
                        if stream is None:
                            continue
                        data = stream.get_data()
                        area = int(img.get("width", 0)) * int(img.get("height", 0))
                        if best is None or area > best[0]:
                            best = (area, data, "jpg")
                    except Exception:
                        continue

        if best is None:
            return None

        _, data, _ = best
        # Validate it's actually an image and normalise to JPEG
        img_obj = Image.open(io.BytesIO(data)).convert("RGB")
        # Sanity check: skip tiny icons (< 50×50)
        if img_obj.width < 50 or img_obj.height < 50:
            return None

        out_path = str(Path(pdf_path).with_suffix(".photo.jpg"))
        img_obj.save(out_path, "JPEG", quality=90)
        logger.info("Extracted photo from PDF → %s (%dx%d)", out_path, img_obj.width, img_obj.height)
        return out_path

    except Exception as exc:
        logger.debug("Photo extraction failed: %s", exc)
        return None
