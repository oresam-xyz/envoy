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
    from envoy.llm.client import LLMClient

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


def extract_structure(resume_text: str, llm: "LLMClient") -> dict:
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
- For experience dates: "start" must be ONLY the start month/year (e.g. "March 2023").
  "end" must be ONLY the end month/year (e.g. "July 2025"), or null if the role is
  explicitly stated as current/ongoing (e.g. "present", "current", "–"). Never put the
  full date range into the "start" field.
- education must contain ONLY formal qualifications where the institution is a real school,
  university, college, or accredited certification body (e.g. AWS, Google, Microsoft, Coursera,
  CompTIA). The institution field must be the name of that school or accredited body — NEVER a
  company name, project name, game title, or personal/side project.
- Do NOT include portfolio projects, side projects, open-source work, or self-taught skills
  as education entries, even if the resume mentions them alongside a technology name.
- If the institution is not a recognisable educational institution or accredited body, omit
  the entry entirely.
- If an entry has no degree/qualification name, omit it from education entirely.
- Return ONLY the JSON object.

Resume text:
---
{resume_text}
---"""

    result = llm.complete_structured(prompt, _SCHEMA)

    # Post-process: if degree is null but institution looks like a qualification
    # (common LLM mix-up when degree and institution appear on adjacent lines),
    # promote institution → degree and leave institution blank.
    _QUAL_KEYWORDS = (
        "certificate", "diploma", "degree", "bachelor", "master", "honours",
        "phd", "doctorate", "matric", "bsc", "ba ", "bcom", "beng",
    )
    education = result.get("education") or []
    for entry in education:
        if not entry.get("degree") and entry.get("institution"):
            inst_lower = entry["institution"].lower()
            if any(k in inst_lower for k in _QUAL_KEYWORDS):
                entry["degree"] = entry["institution"]
                entry["institution"] = None

    result["education"] = education
    return result
