"""
Resume tailoring — Phase 4a.1

Two public functions:
    select_projects(portfolio_items, job, llm) -> list[dict]
    tailor(structured, job, company_data, projects, llm) -> dict
"""

from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from job_agent.llm.client import LLMClient

logger = logging.getLogger("job_agent.resume.tailor")


def select_projects(
    portfolio_items: list[dict],
    job: dict,
    llm: "LLMClient",
) -> list[dict]:
    """Select the ≤3 most relevant portfolio projects for a given job.

    Returns render-ready dicts: {year, name, url, description}.
    Returns [] on LLM failure or empty portfolio.
    """
    if not portfolio_items:
        return []

    lines = []
    for idx, item in enumerate(portfolio_items):
        tech = item.get("tech_stack") or ""
        if isinstance(tech, list):
            tech = ", ".join(tech)
        favourite = " [FAVOURITE]" if item.get("favorite") else ""
        desc = (item.get("description") or "")[:150]
        lines.append(
            f"{idx}. {item.get('title', 'Untitled')}{favourite}\n"
            f"   Tech: {tech}\n"
            f"   {desc}"
        )
    projects_text = "\n".join(lines)

    job_title = job.get("title", "")
    job_desc = (job.get("description") or "")[:500]

    prompt = (
        f"Job title: {job_title}\n"
        f"Job description excerpt:\n{job_desc}\n\n"
        f"Portfolio projects (numbered 0..{len(portfolio_items) - 1}):\n"
        f"{projects_text}\n\n"
        "Select the indices of the ≤3 projects MOST relevant to this specific job.\n"
        "Use SEMANTIC relevance — consider the domain, problem space, and skills "
        "required by the job, not just keyword overlap.\n"
        "Example: if the job is about AI/LLM products, prefer projects involving "
        "language models, RAG, or AI research over projects that merely happen to use Python.\n"
        "Prefer FAVOURITE-marked projects on ties.\n"
        "Return fewer than 3 indices if fewer are genuinely relevant."
    )

    schema = {"selected_indices": [0]}

    try:
        result = llm.complete_structured(prompt, schema)
        indices = result.get("selected_indices", [])
        if not isinstance(indices, list):
            return []
        indices = [
            i for i in indices
            if isinstance(i, int) and 0 <= i < len(portfolio_items)
        ]
        indices = indices[:3]
    except Exception:
        logger.warning("select_projects LLM call failed", exc_info=True)
        return []

    render_items = []
    for i in indices:
        item = portfolio_items[i]
        year = ""
        if item.get("start_date"):
            year = str(item["start_date"])[:4]
        render_items.append({
            "year": year,
            "name": item.get("title", ""),
            "url": item.get("url") or "",
            "description": (item.get("description") or "")[:200],
        })

    return render_items


def tailor(
    structured: dict,
    job: dict,
    company_data: dict | None,
    projects: list[dict],
    llm: "LLMClient",
) -> dict:
    """Rewrite summary and experience bullets to target the specific role.

    Returns a deep copy of structured with modified summary, bullets, and
    injected projects key.
    """
    result = copy.deepcopy(structured)

    job_title = job.get("title", "")
    job_desc = (job.get("description") or "")[:800]

    # LLM call 1: rewrite summary
    summary_prompt = (
        f"Job title: {job_title}\n"
        f"Job description excerpt:\n{job_desc}\n\n"
        f"Current resume summary:\n{result.get('summary', '')}\n\n"
        "Rewrite the summary to target this specific role.\n"
        "Rules:\n"
        "- 1–3 sentences, ≤60 words total\n"
        "- Do NOT mention any company name\n"
        "- Do NOT invent skills or experience not present in the original\n"
        "- Use keywords from the job description where genuinely applicable\n"
        "- Maintain the candidate's voice"
    )
    try:
        summary_result = llm.complete_structured(summary_prompt, {"summary": "string"})
        if summary_result.get("summary"):
            result["summary"] = summary_result["summary"]
    except Exception:
        logger.warning("Failed to rewrite summary, keeping original", exc_info=True)

    # LLM calls 2..n: per experience entry, rewrite and reorder bullets
    for entry in result.get("experience", []):
        bullets = entry.get("bullets", [])
        if not bullets:
            continue

        numbered = "\n".join(f"{i+1}. {b}" for i, b in enumerate(bullets))
        bullets_prompt = (
            f"Job: {job_title}\n"
            f"Job description excerpt:\n{job_desc}\n\n"
            f"Role: {entry.get('role', '')} at {entry.get('company', '')}\n\n"
            f"SOURCE BULLETS (these are the ONLY bullets you may use — do not add any others):\n"
            f"{numbered}\n\n"
            "Task: reorder and lightly rephrase the SOURCE BULLETS above to emphasise "
            "whichever are most relevant to the job. Drop the least relevant if there are >6.\n\n"
            "HARD RULES — violating any of these is wrong:\n"
            "1. Every output bullet must map directly to one of the numbered source bullets above.\n"
            "2. Do NOT add bullets that have no corresponding source bullet.\n"
            "3. Do NOT add technologies, tools, or responsibilities not mentioned in the source.\n"
            "4. Keep all facts, metrics, and numbers exactly as written.\n"
            "5. Output at most 6 bullets.\n\n"
            "Return a JSON object: {\"bullets\": [\"...\", \"...\"]}"
        )
        try:
            bullets_result = llm.complete_structured(
                bullets_prompt, {"bullets": ["string"]}
            )
            # LLM occasionally returns a bare list instead of {"bullets": [...]}
            if isinstance(bullets_result, list):
                new_bullets = bullets_result
            else:
                new_bullets = bullets_result.get("bullets")
            if isinstance(new_bullets, list) and new_bullets:
                entry["bullets"] = new_bullets[:6]
        except Exception:
            logger.warning(
                "Failed to rewrite bullets for %s, keeping original",
                entry.get("company"),
                exc_info=True,
            )

    result["projects"] = projects
    return result
