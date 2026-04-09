"""
Cover letter generation — Phase 10b.

Single public function:
    generate_cover_letter(job, company_data, profile, projects, tailored_cv, llm) -> str

Raises RuntimeError on LLM failure (caller should catch and fall back gracefully).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.llm.client import LLMClient

logger = logging.getLogger("envoy.resume.cover_letter")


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
            if not bullets:
                continue  # skip entries with no detail — prevents model filling gaps with invented content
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
        "BEFORE WRITING ANYTHING, read all constraints below. Violating any one of them "
        "makes the entire letter wrong.\n\n"
        "CONSTRAINT 1 — OPENING: The very first word of the letter body (after "
        "'Dear Hiring Manager,') must NOT be 'I'. Do not begin with any variant of "
        "'I am [emotion/action] to apply', 'I would like', 'I am writing', etc. "
        "Start with a sentence about the role, the company, or a concrete observation.\n\n"
        "CONSTRAINT 2 — BANNED WORDS: The following words must not appear anywhere "
        "in the letter — not even once: passionate, excited, thrilled, eager, delighted, "
        "honoured, dynamic, synergy, leverage, spearheaded, team player, fast learner. "
        "This includes ALL forms: 'excite', 'exciting', 'excitement', 'eagerly', etc. "
        "Check every sentence for these before finishing.\n\n"
        "CONSTRAINT 3b — PORTFOLIO ≠ EMPLOYER WORK: PERSONAL PORTFOLIO PROJECTS were "
        "built independently, outside of any employment. You must NEVER write phrases like "
        "'At [Employer], I built [Portfolio Project]' or attribute a portfolio project to "
        "an employer. Employer work and portfolio projects are completely separate and must "
        "be described as such.\n\n"
        "CONSTRAINT 3 — NO INVENTED FACTS: Do NOT invent metrics, percentages, "
        "quantities, outcomes, or technical work not explicitly stated in the sources. "
        "Examples of what is WRONG: '30% reduction in testing time'; "
        "'created a distributed cache layer'; 'led the migration'. "
        "If a bullet says 'Migrated services to AWS', you may say that — but you may NOT "
        "infer or embellish any outcome, method, or result beyond what is literally written.\n\n"
        "CONSTRAINT 4 — EXACT COMPANY NAMES: Use company names exactly as written in "
        "WORK EXPERIENCE. Do not alter, abbreviate, or rename any company.\n\n"
        "CONSTRAINT 5 — NO OVERCLAIMING: Do not claim more years of experience than "
        "stated in WORK EXPERIENCE. Do not claim skills or tools not present in "
        "WORK EXPERIENCE or PORTFOLIO PROJECTS.\n\n"
        "---\n\n"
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
        "description or company data — not generic enthusiasm. Remember: first word is NOT 'I'.\n"
        "2. Middle paragraph: 2–3 concrete highlights drawn ONLY from WORK EXPERIENCE and "
        "PERSONAL PORTFOLIO PROJECTS above. Keep them clearly separate — do NOT attribute "
        "a portfolio project to an employer, and do NOT attribute employer work to a project.\n"
        "3. Closing paragraph: why this role is a strong mutual fit; clear call to action.\n"
        f"4. Sign-off exactly: Regards,\\n{first_name}\n\n"
        "OTHER CONSTRAINTS:\n"
        "- 250–320 words total. Each paragraph must have at least 3 sentences.\n"
        "- Do NOT associate a portfolio project with any employer.\n"
        "- Do NOT use placeholder brackets like [Company Name].\n"
        "- Write in first person, professional but natural tone.\n"
    )

    system = (
        "You are a professional cover letter writer. "
        "Output only the cover letter text — no preamble, no commentary, no JSON. "
        "Start with 'Dear Hiring Manager,' then the body paragraphs."
    )

    _BANNED = [
        "passionate", "excited", "excitement", "exciting",
        "thrilled", "eager", "eagerly", "eagerness",
        "enthusiastic", "enthusiasm",
        "delighted", "honoured", "honored",
        "dynamic", "synergy", "leverage", "leveraging", "leveraged",
        "spearheaded", "team player", "fast learner",
    ]

    def _check_banned(t: str) -> list[str]:
        t_lower = t.lower()
        return [w for w in _BANNED if re.search(r'\b' + re.escape(w) + r'\b', t_lower)]

    def _check_opener(t: str) -> bool:
        """True if letter body starts with 'I' (bad)."""
        body = t.split("Dear Hiring Manager,")[-1].strip()
        return body.startswith("I ")

    def _check_signoff(t: str, name: str) -> bool:
        """True if sign-off is correct."""
        return f"Regards,\n{name}" in t or f"Regards,\n {name}" in t

    for attempt in range(2):
        try:
            text = llm.complete(prompt, system=system)
        except Exception as exc:
            raise RuntimeError(f"LLM call failed during cover letter generation: {exc}") from exc

        text = text.strip()
        if not text:
            raise RuntimeError("LLM returned empty cover letter")

        violations = _check_banned(text)
        bad_opener = _check_opener(text)
        bad_signoff = not _check_signoff(text, first_name)

        if not violations and not bad_opener and not bad_signoff:
            break

        if attempt == 0:
            feedback_parts = []
            if violations:
                feedback_parts.append(
                    f"BANNED WORDS FOUND — remove every instance of: {', '.join(violations)}"
                )
            if bad_opener:
                feedback_parts.append(
                    "OPENER VIOLATION — the letter body must not begin with 'I'. "
                    "Rewrite the opening sentence to start with something other than 'I'."
                )
            if bad_signoff:
                feedback_parts.append(
                    f"SIGN-OFF WRONG — it must be exactly: Regards,\\n{first_name}  "
                    f"(first name '{first_name}' only, no surname, no title)"
                )
            retry_prompt = (
                f"The cover letter below has the following violations that MUST be fixed:\n"
                f"{chr(10).join('- ' + p for p in feedback_parts)}\n\n"
                f"Rewrite the letter fixing ONLY these violations. "
                f"Do not change anything else.\n\n"
                f"ORIGINAL LETTER:\n{text}"
            )
            prompt = retry_prompt
            logger.warning(
                "Cover letter violations on attempt %d: %s",
                attempt + 1,
                ", ".join(violations + (["bad_opener"] if bad_opener else []) + (["bad_signoff"] if bad_signoff else [])),
            )
        else:
            logger.warning("Cover letter still has violations after retry — applying surgical replacements")
            # Fall back to surgical replacements rather than returning bad output
            replacements = {
                r'\bexcited\b': 'ready',
                r'\bexcitement\b': 'anticipation',
                r'\bexciting\b': 'compelling',
                r'\beach\b': 'each',
                r'\beager\b': 'keen',
                r'\beagerly\b': 'readily',
                r'\beagerness\b': 'readiness',
                r'\benthusiastic\b': 'keen',
                r'\benthusiasm\b': 'interest',
                r'\bthrilled\b': 'pleased',
                r'\bpassionate\b': 'committed',
                r'\bdelighted\b': 'glad',
                r'\bhonoured\b': 'glad',
                r'\bhonored\b': 'glad',
                r'\bdynamic\b': 'strong',
                r'\bsynergy\b': 'alignment',
                r'\bleverag(e|ing|ed)\b': r'appl\1' if False else 'applying',
                r'\bspearheaded\b': 'led',
            }
            for pattern, replacement in replacements.items():
                text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)

    # Deterministically enforce sign-off
    text = re.sub(r'Regards,\s*\n\s*.+', f'Regards,\n{first_name}', text, flags=re.IGNORECASE)

    # Deterministically fix corrupted company names using fuzzy replacement.
    # The model frequently mutates proper nouns — we know the correct names from the CV.
    if tailored_cv:
        from difflib import SequenceMatcher
        known_companies = [
            e.get("company", "") for e in tailored_cv.get("experience", [])
            if e.get("company")
        ]
        words = re.split(r'(\s+)', text)
        # Rebuild word by word; for each N-gram that roughly matches a known name, replace it
        for company in known_companies:
            company_words = company.split()
            n = len(company_words)
            for i in range(len(words) - n * 2 + 1):
                # Build candidate from every other token (words split preserves whitespace tokens)
                chunk_tokens = words[i:i + n * 2 - 1:2]
                candidate = " ".join(chunk_tokens)
                ratio = SequenceMatcher(None, candidate.lower(), company.lower()).ratio()
                if ratio >= 0.75 and candidate.lower() != company.lower():
                    logger.debug("Correcting company name: %r → %r (ratio=%.2f)", candidate, company, ratio)
                    words[i] = company
                    for j in range(1, n * 2 - 1):
                        words[i + j] = ""
        text = "".join(words)
        text = re.sub(r' {2,}', ' ', text)

    return text
