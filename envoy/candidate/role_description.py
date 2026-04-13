"""LLM-powered role description review — Phase: role description.

Takes a free-text candidate role description and extracts structured fields
(search terms, remote preference, employment types, salary expectations, etc.)
plus a list of follow-up questions for anything missing or ambiguous.

Only search_terms and remote_preference are flagged as required — all other
fields (salary, day rate, IR35, etc.) are optional and left null if not mentioned.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient

_SYSTEM_PROMPT = """You are reviewing a candidate's role description before it is saved to a job application agent.

Your job: extract structured job search preferences from the natural language description.

Rules:
- Only flag a field as MISSING if it is genuinely absent and the system hard-requires it.
  The ONLY hard-required fields are: search_terms (can't query job boards without them) and remote_preference (needed for location filtering).
  NEVER flag salary_floor, day_rate_min, ir35_preference, or employment_types as missing — they are always optional.
- Only flag a field as AMBIGUOUS when you genuinely cannot determine the value — not to seek confirmation of something clear.
- day_rate_min: ALWAYS return null. The system derives daily rate from salary_floor automatically. Never ask about it.
- salary_floor: optional. If not mentioned, return null. Never flag as missing.
- search_terms: Job title queries ONLY — NOT technologies, NOT skills. These are the titles that will be typed into job board search boxes.
  Step 1: Find every role title the candidate explicitly names — if they say "Business Analyst", "Product Manager", "Project Manager", those words must appear verbatim in the list.
  Step 2: Add inferred engineering titles based on their stack and experience (e.g. "software engineer", "backend developer", "java developer").
  Aim for 6-14 terms total. Each 1-4 words.
  Example — if description says "open to software engineering roles as well as Business Analyst, Product Manager, or Project Manager":
    search_terms: ["software engineer", "backend developer", "java developer", "business analyst", "product manager", "project manager"]
  NEVER include AWS, Kafka, Python, or any other technology name — those go in skills.
- remote_preference values: remote_only, remote_first, hybrid, on_site, flexible.
- employment_types values: permanent, contract, contract_to_hire, freelance. Return empty list if not mentioned.
- ir35_preference values: outside_only, either, null.
- seniority: free text extracted from description (e.g. "senior", "mid-to-senior", "junior"). Null if not mentioned.
- skills: every technology, language, framework, tool, and platform explicitly mentioned in the description.
- Missing questions must feel like a smart assistant asking — conversational, not form-like. One sentence each."""

_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "extracted": {
            "type": "object",
            "properties": {
                "search_terms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "1-4 word job board query terms covering role and adjacent titles",
                },
                "employment_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "permanent, contract, contract_to_hire — empty if not mentioned",
                },
                "remote_preference": {
                    "type": ["string", "null"],
                    "description": "remote_only | remote_first | hybrid | on_site | flexible | null",
                },
                "locations": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "City or region names mentioned as preferred locations",
                },
                "salary_floor": {
                    "type": ["integer", "null"],
                    "description": "Annual salary floor in the candidate's currency. Null if not mentioned.",
                },
                "day_rate_min": {
                    "type": ["integer", "null"],
                    "description": "Minimum acceptable daily rate in the candidate's currency. Null if not mentioned.",
                },
                "ir35_preference": {
                    "type": ["string", "null"],
                    "description": "outside_only | either | null",
                },
                "seniority": {
                    "type": ["string", "null"],
                    "description": "Seniority level as described (e.g. 'senior', 'mid-to-senior'). Null if not mentioned.",
                },
                "skills": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tech stack or skills explicitly mentioned in the description",
                },
            },
            "required": [
                "search_terms", "employment_types", "remote_preference",
                "locations", "salary_floor", "day_rate_min",
                "ir35_preference", "seniority", "skills",
            ],
        },
        "missing": {
            "type": "array",
            "description": "Hard-required fields the system could not determine",
            "items": {
                "type": "object",
                "properties": {
                    "field":      {"type": "string"},
                    "question":   {"type": "string", "description": "Conversational question to ask the candidate"},
                    "why_needed": {"type": "string", "description": "One short phrase — what breaks without this"},
                },
                "required": ["field", "question", "why_needed"],
            },
        },
        "ambiguous": {
            "type": "array",
            "description": "Fields where something was mentioned but is genuinely unclear",
            "items": {
                "type": "object",
                "properties": {
                    "field":    {"type": "string"},
                    "inferred": {"type": "string", "description": "What the system inferred"},
                    "question": {"type": "string", "description": "Conversational clarification question"},
                },
                "required": ["field", "inferred", "question"],
            },
        },
    },
    "required": ["extracted", "missing", "ambiguous"],
}


def review_role_description(description: str, llm: "GroqClient") -> dict:
    """Extract structured preferences from a free-text role description.

    Returns a dict with keys:
        extracted  — structured fields (search_terms, employment_types, etc.)
        missing    — list of {field, question, why_needed} for hard-required gaps
        ambiguous  — list of {field, inferred, question} for uncertain inferences

    Raises ValueError if the LLM returns unparseable output.
    """
    import json

    system = (
        _SYSTEM_PROMPT
        + "\n\nRespond ONLY with valid JSON matching this schema:\n"
        + json.dumps(_SCHEMA, indent=2)
        + "\nDo not include any text outside the JSON object."
    )
    prompt = f"Review this candidate role description and extract structured job search preferences:\n\n{description}"
    raw = llm.complete(prompt, system=system).strip()

    # Strip markdown fences if present
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()

    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"LLM returned non-JSON response: {raw[:200]!r}") from exc

    # Enforce: only search_terms and remote_preference are hard-required.
    # The LLM sometimes flags optional fields (seniority, salary, etc.) as missing
    # despite prompt instructions — strip them out here.
    _HARD_REQUIRED = {"search_terms", "remote_preference"}
    if "missing" in result:
        result["missing"] = [m for m in result["missing"] if m.get("field") in _HARD_REQUIRED]

    return result
