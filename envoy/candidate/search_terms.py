"""LLM-powered search term generation from full candidate context.

Generates job board search terms (role titles) by analysing the candidate's
role description, resume, portfolio, and profile together — producing richer
and more accurate terms than the description alone.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.candidate.search_terms")

_SYSTEM_PROMPT = """You are generating job board search terms for a candidate's automated job search agent.

Your job: produce a COMPREHENSIVE list of 10-25 search terms that will be typed into job board search boxes.
More terms = more jobs discovered. Cast a wide net.

Strategy — work through these layers in order:
1. EXPLICIT roles: every role title the candidate names in their description — include verbatim.
2. RESUME titles: every distinct job title from their work history.
3. SYNONYM expansion: for each role above, add the common synonyms and alternate titles that job boards use.
   e.g. "Software Engineer" → also "Software Developer", "Backend Engineer", "Backend Developer"
   e.g. "Business Analyst" → also "BA", "Business Systems Analyst", "Requirements Analyst"
   e.g. "Project Manager" → also "Delivery Manager", "Technical Project Manager"
4. SPECIALIST titles: infer from their skills and portfolio.
   e.g. strong Python + data projects → "Python Developer", "Automation Engineer"
   e.g. Vue/React portfolio → "Frontend Developer", "Frontend Engineer"
   e.g. DevOps/infra skills → "DevOps Engineer", "Platform Engineer", "SRE"
5. CROSS-DOMAIN roles: if the candidate has a non-technical degree or cross-functional experience,
   include titles that bridge domains (e.g. BA in Communications + tech → "Technical Writer", "Scrum Master").
6. SENIORITY variants: if the candidate has 3+ years experience, include both base and senior variants
   for their primary roles (e.g. "Software Engineer" AND "Senior Software Engineer").

Rules:
- Each term must be a JOB TITLE (1-4 words). NOT technologies, NOT skills, NOT company names.
- Prefer titles commonly used on job boards (e.g. "Software Engineer" not "Software Development Professional").
- Do not repeat near-identical terms (e.g. don't include both "Backend Developer" and "Back End Developer").
- Aim for 15-20 terms. Below 10 is too few — you're probably missing synonyms or specialist titles.

Respond ONLY with valid JSON matching this schema:
{
  "search_terms": ["term1", "term2", ...]
}
Do not include any text outside the JSON object."""


def generate_search_terms(
    role_description: str,
    resume_structured: dict | None,
    portfolio_items: list[dict],
    profile: "CandidateProfile",
    llm: "GroqClient",
) -> list[str]:
    """Generate search terms from the candidate's full context.

    Returns a list of 6-14 job title strings suitable for job board queries.
    Raises ValueError if the LLM returns unparseable output.
    """
    from envoy.candidate.profile import _format_structured_resume
    from envoy.llm.answer import _build_portfolio_section

    # Build context sections
    sections: list[str] = []

    sections.append(f"ROLE DESCRIPTION:\n{role_description}")

    if resume_structured:
        resume_text = _format_structured_resume(resume_structured)
        if resume_text.strip():
            sections.append(f"RESUME:\n{resume_text}")

    portfolio_section = _build_portfolio_section(portfolio_items)
    if portfolio_section.strip():
        sections.append(portfolio_section.strip())

    # Profile summary
    profile_lines: list[str] = []
    if profile.current_title:
        profile_lines.append(f"Current/most recent title: {profile.current_title}")
    if profile.years_of_experience:
        profile_lines.append(f"Years of experience: {profile.years_of_experience}")
    if profile.skills:
        profile_lines.append(f"Skills: {', '.join(profile.skills)}")
    if profile.degree:
        profile_lines.append(f"Degree: {profile.degree}")
    if profile_lines:
        sections.append("PROFILE:\n" + "\n".join(profile_lines))

    prompt = "Generate job board search terms for this candidate:\n\n" + "\n\n".join(sections)

    raw = llm.complete(prompt, system=_SYSTEM_PROMPT).strip()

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

    terms = result.get("search_terms", [])
    if not isinstance(terms, list):
        raise ValueError(f"Expected search_terms list, got {type(terms).__name__}")

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for t in terms:
        key = str(t).strip().lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(str(t).strip())

    return unique
