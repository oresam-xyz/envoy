"""
Cover letter generation — Phase 10b.

Single public function:
    generate_cover_letter(job, company_data, profile, projects, tailored_cv, llm) -> str

Raises RuntimeError on LLM failure (caller should catch and fall back gracefully).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from job_agent.candidate.profile import CandidateProfile
    from job_agent.llm.client import LLMClient

logger = logging.getLogger("job_agent.resume.cover_letter")


def generate_cover_letter(
    job: dict,
    company_data: dict | None,
    profile: "CandidateProfile",
    projects: list[dict],
    tailored_cv: dict | None,
    llm: "LLMClient",
) -> str:
    """Generate a tailored cover letter for a specific job application.

    Args:
        job: Job row dict (title, description, company_name, …)
        company_data: Enrichment dict with glassdoor_rating, funding_stage, size, etc. (optional)
        profile: CandidateProfile with name, email, experience, etc.
        projects: Selected portfolio projects [{name, description, …}]
        tailored_cv: Already-tailored structured CV dict from tailor() — or None if
                     resume tailoring was skipped/failed. Contains summary + experience entries.
        llm: LLMClient instance

    Returns:
        Cover letter text (250–320 words, ready to paste into a form field).

    Raises:
        RuntimeError: On LLM call failure or empty result.
    """
    job_title = job.get("title", "")
    company_name = job.get("company") or job.get("company_name") or ""
    job_desc_excerpt = (job.get("description") or "")[:800]

    # Candidate basics from profile
    first_name = profile.preferred_name or profile.first_name or "Candidate"
    candidate_name = f"{profile.first_name} {profile.last_name}".strip() or first_name

    # Build experience context from tailored CV if available, else from profile basics
    experience_lines: list[str] = []
    if tailored_cv:
        summary = tailored_cv.get("summary", "")
        if summary:
            experience_lines.append(f"Summary: {summary}")
        for entry in tailored_cv.get("experience", [])[:3]:
            role = entry.get("role", "")
            company = entry.get("company", "")
            bullets = entry.get("bullets", [])[:3]
            bullet_text = "; ".join(bullets)
            experience_lines.append(f"{company}: {role} — {bullet_text}")
    else:
        if profile.current_company:
            experience_lines.append(f"Currently at: {profile.current_company}")
        if profile.years_of_experience:
            experience_lines.append(f"Years of experience: {profile.years_of_experience}")

    experience_text = "\n".join(experience_lines) if experience_lines else "(not provided)"

    # Projects context
    project_lines = []
    for p in projects:
        name = p.get("name", "")
        desc = (p.get("description") or "")[:150]
        project_lines.append(f"- {name}: {desc}")
    projects_text = "\n".join(project_lines) if project_lines else "(none)"

    # Company enrichment context
    company_context_lines = []
    if company_data:
        if company_data.get("glassdoor_rating"):
            company_context_lines.append(f"Glassdoor rating: {company_data['glassdoor_rating']}/5")
        if company_data.get("funding_stage"):
            company_context_lines.append(f"Funding stage: {company_data['funding_stage']}")
        if company_data.get("size"):
            company_context_lines.append(f"Company size: {company_data['size']}")
    company_context = "\n".join(company_context_lines) if company_context_lines else "(not available)"

    prompt = (
        f"Write a cover letter for the following job application.\n\n"
        f"JOB TITLE: {job_title}\n"
        f"COMPANY: {company_name}\n"
        f"JOB DESCRIPTION EXCERPT:\n{job_desc_excerpt}\n\n"
        f"CANDIDATE NAME: {candidate_name}\n"
        f"WORK EXPERIENCE (roles held at employers):\n{experience_text}\n\n"
        f"PERSONAL PORTFOLIO PROJECTS (independent projects, NOT done at any employer):\n"
        f"{projects_text}\n\n"
        f"COMPANY DATA:\n{company_context}\n\n"
        "LETTER STRUCTURE (follow exactly):\n"
        f"0. Header: Dear Hiring Manager,\n\n"
        "1. Opening paragraph: a specific hook referencing something concrete from the job "
        "description or company data — not generic enthusiasm.\n"
        "2. Middle paragraph: 2–3 concrete highlights drawn ONLY from WORK EXPERIENCE and "
        "PERSONAL PORTFOLIO PROJECTS above. Keep them clearly separate — do NOT attribute "
        "a portfolio project to an employer, and do NOT attribute employer work to a project. "
        "Do NOT borrow language or responsibilities from the job description — the JD is "
        "context only, not a source of experience to claim.\n"
        "3. Closing paragraph: why this role is a strong mutual fit; clear call to action.\n"
        f"4. Sign-off: Regards,\\n{first_name}\n\n"
        "HARD CONSTRAINTS:\n"
        "- MUST be 250–320 words total. Each paragraph must have at least 3 sentences. "
        "Count your words before finishing — do not stop short.\n"
        "- Do NOT start with 'I am writing to apply for...'\n"
        "- Do NOT use the words: passionate, team player, fast learner, excited, thrilled, "
        "dynamic, synergy, leverage, eager, or similar hollow filler phrases\n"
        "- Do NOT associate a PERSONAL PORTFOLIO PROJECT with any employer — "
        "they are independent projects built outside of work\n"
        "- Do NOT claim experience with specific tools, technologies, or responsibilities "
        "(e.g. runbooks, Kubernetes, incident response) unless they are explicitly mentioned "
        "in EXPERIENCE AND BACKGROUND or SELECTED PORTFOLIO PROJECTS\n"
        "- Do NOT use vague back-references like 'in previous roles I have...' unless the "
        "specific role/company is provided in EXPERIENCE AND BACKGROUND\n"
        "- Do NOT use placeholder brackets like [Company Name] or [Previous Company]\n"
        f"- Sign-off MUST be exactly: Regards,\\n{first_name}  (first name only, no surname)\n"
        "- Write in first person, professional but natural tone\n"
    )

    system = (
        "You are a professional cover letter writer. "
        "Output only the cover letter text — no preamble, no commentary, no JSON. "
        "Start with 'Dear Hiring Manager,' then the body paragraphs."
    )

    try:
        text = llm.complete(prompt, system=system)
    except Exception as exc:
        raise RuntimeError(f"LLM call failed during cover letter generation: {exc}") from exc

    text = text.strip()
    if not text:
        raise RuntimeError("LLM returned empty cover letter")

    return text
