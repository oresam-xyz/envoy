"""
Deterministic contract role classifier — Phase 2.3f.

Two responsibilities:
  1. classify_role_type() + extract_contract_fields() — pure regex, called in the
     discovery handler at ingest time.  No LLM, no network.
  2. classify_role_type_llm() — LLM fallback for listings that deterministic
     matching could not resolve.  Called in rescore_all() in run.py, following the
     same pattern as llm_fit and location compat pre-computation.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger("envoy.scoring.contract_classifier")

# Role type constants
PERMANENT = "permanent"
CONTRACT = "contract"
CONTRACT_TO_HIRE = "contract_to_hire"
UNKNOWN = "unknown"

# ── Regex patterns ────────────────────────────────────────────────────────────

# Contract-to-hire matched first — more specific (mentions both contract AND
# permanence in the same phrase).
_C2H_PATTERNS = re.compile(
    r"\b("
    r"contract[\s\-]to[\s\-]hire"
    r"|temp[\s\-]to[\s\-]perm"
    r"|view\s+to\s+(?:go\s+)?permanent"
    r"|possibility\s+of\s+(?:going\s+)?permanent"
    r"|potential\s+(?:to\s+go\s+)?permanent"
    r"|contract\s+with\s+(?:a\s+)?view\s+to\s+perm"
    r")\b",
    re.IGNORECASE,
)

_CONTRACT_PATTERNS = re.compile(
    r"\b("
    r"contract(?:or|ing|ed)?"
    r"|freelance(?:r)?"
    r"|consultant(?:ancy)?"
    r"|day\s*rate"
    r"|daily\s*rate"
    r"|b2b"
    r"|outside\s+ir35"
    r"|ir35\s+outside"
    r"|\d+[\-\u2013]\d+\s*month\s+(?:contract|engagement|role|assignment)"
    r"|fixed[\s\-]term(?:\s+contract)?"
    r"|interim"
    r"|self[\s\-]employed"
    r"|statement\s+of\s+work"
    r"|\bsow\b"
    r"|psc\s+only"
    r"|ltd\s+company\s+only"
    r")\b",
    re.IGNORECASE,
)

_PERMANENT_PATTERNS = re.compile(
    r"\b("
    r"permanent"
    r"|\bperm\b"
    r"|direct\s+employ(?:ment)?"
    r"|salaried"
    r"|annual\s+salary"
    r"|benefits\s+package"
    r"|pension\s+scheme"
    r")\b",
    re.IGNORECASE,
)

# ── Day-rate extraction ───────────────────────────────────────────────────────

_DAY_RATE_RE = re.compile(
    r"(?:£|R|€|\$|GBP|ZAR)?\s*(\d[\d,]+)\s*(?:per\s+day|/\s*day|\bpd\b|\bp/d\b|daily\s+rate)",
    re.IGNORECASE,
)

_CONTRACT_LENGTH_RE = re.compile(
    r"(\d+)\s*(month|week|year)s?\b",
    re.IGNORECASE,
)

_IR35_RE = re.compile(
    r"\b(inside|outside)\s+ir35\b",
    re.IGNORECASE,
)


# ── Public API ────────────────────────────────────────────────────────────────

def classify_role_type(title: str, description: str) -> str:
    """Deterministic classification from title + description text.

    Returns one of: "permanent", "contract", "contract_to_hire", "unknown".
    C2H is checked first (most specific patterns).
    """
    text = f"{title} {description}"
    if _C2H_PATTERNS.search(text):
        return CONTRACT_TO_HIRE
    if _CONTRACT_PATTERNS.search(text):
        return CONTRACT
    if _PERMANENT_PATTERNS.search(text):
        return PERMANENT
    return UNKNOWN


def extract_contract_fields(description: str) -> dict:
    """Extract day_rate, contract_length, and inside_ir35 from description text.

    Returns a dict with keys:
      day_rate (int | None), contract_length (str | None), inside_ir35 (bool | None).
    """
    return {
        "day_rate": _extract_day_rate(description),
        "contract_length": _extract_contract_length(description),
        "inside_ir35": _extract_ir35(description),
    }


def classify_role_type_llm(title: str, description: str, llm) -> dict:
    """LLM fallback for listings that deterministic classification left as "unknown".

    Never raises — returns {"role_type": "unknown", ...} on any failure.

    Args:
        title: job title string
        description: job description (will be trimmed to 3000 chars)
        llm: LLMClient instance with a complete_structured() method

    Returns dict with keys: role_type, day_rate, contract_length, inside_ir35.
    """
    desc_trimmed = (description or "")[:3000]
    try:
        result = llm.complete_structured(
            prompt=(
                f"Job title: {title}\n\n"
                f"Job description (truncated):\n{desc_trimmed}\n\n"
                "Classify this job listing. Answer these questions:\n"
                "1. Is this permanent employment, a contract/freelance engagement, "
                "contract-to-hire (temp-to-perm), or is it unclear (unknown)?\n"
                "2. If contract: what is the day rate as an integer (no currency symbol)? "
                "null if not stated.\n"
                "3. If contract: what is the engagement length, e.g. '6 months'? "
                "null if not stated.\n"
                "4. Is this inside IR35, outside IR35, or not applicable? "
                "true = inside IR35, false = outside IR35, null = not mentioned/not applicable."
            ),
            schema={
                "type": "object",
                "properties": {
                    "role_type": {
                        "type": "string",
                        "enum": ["permanent", "contract", "contract_to_hire", "unknown"],
                    },
                    "day_rate": {"type": ["integer", "null"]},
                    "contract_length": {"type": ["string", "null"]},
                    "inside_ir35": {"type": ["boolean", "null"]},
                },
                "required": ["role_type"],
            },
        )
        return {
            "role_type": result.get("role_type", UNKNOWN),
            "day_rate": result.get("day_rate"),
            "contract_length": result.get("contract_length"),
            "inside_ir35": result.get("inside_ir35"),
        }
    except Exception as exc:
        logger.warning("LLM role type classification failed: %s", exc)
        return {
            "role_type": UNKNOWN,
            "day_rate": None,
            "contract_length": None,
            "inside_ir35": None,
        }


# ── Private helpers ───────────────────────────────────────────────────────────

def _extract_day_rate(description: str) -> int | None:
    m = _DAY_RATE_RE.search(description)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except (ValueError, AttributeError):
        return None


def _extract_contract_length(description: str) -> str | None:
    m = _CONTRACT_LENGTH_RE.search(description)
    if not m:
        return None
    return f"{m.group(1)} {m.group(2)}s"


def _extract_ir35(description: str) -> bool | None:
    m = _IR35_RE.search(description)
    if not m:
        return None
    return m.group(1).lower() == "inside"
