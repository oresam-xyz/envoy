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
    from job_agent.llm.client import LLMClient

logger = logging.getLogger("job_agent.resume.extractor")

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
- Copy text verbatim — preserve the candidate's exact phrasing for dates, job titles, and bullet points.
- Do NOT invent information that is not present in the text.
- Split bullet points into individual strings in the bullets array.
- If no summary paragraph exists, synthesise a single professional sentence summarising
  the candidate's role and primary skills based only on what is present.
- phone, location, portfolio_url, end (for current roles), and context are nullable.
- Return ONLY the JSON object.

Resume text:
---
{resume_text}
---"""

    return llm.complete_structured(prompt, _SCHEMA)
