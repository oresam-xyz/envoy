"""
LLM-powered portfolio enrichment utilities.

extract_tech_stack() — infer a normalised tech stack list from a project
description or README, used as a background task when a portfolio item is
saved with a description but no tech_stack.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from job_agent.llm.client import LLMClient


def extract_tech_stack(description: str, llm: "LLMClient") -> list[str]:
    """Ask the LLM to extract a normalised tech stack list from a project description/README.

    Returns a list of short canonical names (e.g. ["Python", "FastAPI", "PostgreSQL"]).
    Returns an empty list if the LLM call fails or returns nothing useful.
    """
    schema = {"tech_stack": ["string"]}
    prompt = (
        "Extract the programming languages, frameworks, libraries, and tools mentioned in "
        "the following project description. Return only a JSON object with a \"tech_stack\" "
        "key containing a list of short, canonical names (e.g. \"Python\", \"FastAPI\", \"PostgreSQL\"). "
        "Exclude generic terms like \"REST\", \"API\", \"Git\". Return at most 10 items.\n\n"
        f"DESCRIPTION:\n{description[:3000]}"
    )
    try:
        result = llm.complete_structured(prompt, schema)
        tech = result.get("tech_stack") or []
        return [str(t) for t in tech if t]
    except Exception:
        return []
