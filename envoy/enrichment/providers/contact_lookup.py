"""
Generic contact lookup provider — Phase 8 (Proactive Outreach).

Two-step extraction chain with LLM scoring:
  1. Broad regex sweep on post text (plain + obfuscated email patterns)
  2. Website scrape if domain known and step 1 yielded nothing

Both steps feed candidates into an LLM call that normalises the best
email and returns a confidence score (0.0–1.0). No GitHub, DDG, or
pattern-guess fallbacks — those produced too much noise.

Callers:
  - run_hn_contact_lookup()  — Phase 8 HN outreach runner
  - Wellfound adapter        — supplies domain hint
  - Any future outreach source

Usage::

    provider = ContactLookupProvider(llm)
    result = provider.lookup(
        company_name="Baseten",
        domain="baseten.co",
        hint_text="reach jason.dupree@baseten.co directly",
    )
    if result and result.confidence >= CONFIDENCE_THRESHOLD:
        # store on company
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx
from bs4 import BeautifulSoup

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.enrichment.providers.contact_lookup")

CONFIDENCE_THRESHOLD = 0.65

# ── Regex patterns ─────────────────────────────────────────────────────────────

# Standard email — require ≥2 chars in local part
_EMAIL_RE = re.compile(r"[\w.+-]{2,}@[\w-]+\.[a-zA-Z]{2,}")

# Obfuscated email — word-bounded "at" (bracketed or space-separated) prevents
# matching mid-word occurrences like "pl[at]form", "applic[at]ion"
_OBFUSCATED_RE = re.compile(
    r"([\w.+-]{2,})"
    r"\s*(?:[\[({<]\s*at\s*[\])}>]|\s+at\s+)"
    r"\s*([\w.-]+)"
    r"(?:\s*(?:[\[({<]\s*dot\s*[\])}>]|\s+dot\s+)"
    r"\s*([a-zA-Z]{2,}))?",
    re.IGNORECASE,
)

_GENERIC_PREFIXES = frozenset({
    "no-reply", "noreply", "support", "help", "info", "sales",
    "admin", "team", "careers", "jobs", "hr", "recruiting",
    "recruitment", "press", "media", "legal", "privacy",
})

# Common English words that appear as false-positive TLDs
# e.g. "contact jason.dupree directly" → direct@jason.dupree
_FAKE_TLDS = frozenset({
    "directly", "direct", "here", "there", "now", "more", "best",
    "scale", "corp", "inc", "llc", "ltd", "group",
})

_WEBSITE_PATHS = ("/", "/about", "/about-us", "/team", "/contact", "/contact-us")
_HTTP_TIMEOUT = 10.0


@dataclass
class ContactResult:
    email: str
    name: str | None
    confidence: float
    source: str          # "post_text" | "website"
    reasoning: str = ""


class ContactLookupProvider:
    """Two-step contact lookup with LLM normalisation and scoring."""

    def __init__(self, llm: "GroqClient") -> None:
        self._llm = llm

    def lookup(
        self,
        company_name: str,
        domain: str | None = None,
        known_name: str | None = None,
        hint_text: str | None = None,       # full post/email text to search
        hint_email: str | None = None,      # pre-extracted email (skip extraction)
        hint_confidence: float = 0.0,
        extra_hints: dict | None = None,
    ) -> ContactResult | None:
        """Run the lookup chain, returning a scored ContactResult or None.

        Args:
            company_name:     Company name (required).
            domain:           Company domain, e.g. "stripe.com".
            known_name:       Founder/contact name if already known.
            hint_text:        Raw post or email body text to extract from.
            hint_email:       Email already extracted — bypass extraction entirely.
            hint_confidence:  Confidence for hint_email (0.0–1.0).
            extra_hints:      Source-specific extras (unused, kept for API compat).
        """
        # Fast path: caller already extracted a concrete email
        if hint_email:
            logger.debug("Contact hint for %r: %s (%.2f)", company_name, hint_email, hint_confidence)
            return ContactResult(
                email=hint_email,
                name=known_name,
                confidence=hint_confidence,
                source="hint",
                reasoning="Pre-extracted by caller",
            )

        # Step 1 — extract from post text
        if hint_text:
            candidates = _extract_candidates(hint_text)
            if candidates:
                result = self._llm_score(company_name, domain, hint_text, candidates, "post_text")
                if result:
                    result.name = known_name
                    logger.debug(
                        "Post-text contact for %r: %s (%.2f) — %s",
                        company_name, result.email, result.confidence, result.reasoning,
                    )
                    return result

        # Step 2 — website scrape
        if domain:
            web_text, web_candidates = _scrape_website(domain)
            if web_candidates:
                result = self._llm_score(company_name, domain, web_text, web_candidates, "website")
                if result:
                    result.name = known_name
                    logger.debug(
                        "Website contact for %r: %s (%.2f) — %s",
                        company_name, result.email, result.confidence, result.reasoning,
                    )
                    return result

        logger.debug("No contact found for %r", company_name)
        return None

    def _llm_score(
        self,
        company_name: str,
        domain: str | None,
        context_text: str,
        candidates: list[str],
        source: str,
    ) -> ContactResult | None:
        """Ask LLM to pick, normalise and score the best candidate email."""
        cand_list = "\n".join(f"  - {e}" for e in candidates[:5])
        prompt = (
            f"Company: {company_name}\n"
            f"Domain: {domain or 'unknown'}\n"
            f"Source: {source}\n"
            f"Text excerpt:\n{context_text[:600]}\n\n"
            f"Candidate email(s) extracted:\n{cand_list}\n\n"
            "Tasks:\n"
            "1. Pick the most likely founder/hiring contact email from the candidates.\n"
            "2. Normalise it if needed (fix obfuscation artefacts, lowercase, trim).\n"
            "3. Score confidence 0.0–1.0 that this is a real, reachable contact for this company.\n"
            "   - 0.9+ : personal email on matching domain, clearly the hiring contact\n"
            "   - 0.7–0.9: plausible personal email, domain close match or known founder\n"
            "   - 0.5–0.7: uncertain — generic-ish or domain mismatch\n"
            "   - <0.5 : likely wrong company or clearly invalid\n\n"
            "Output JSON only:\n"
            '{"email": "<normalised email or null>", "confidence": <float>, "reasoning": "<one sentence>"}'
        )

        system = (
            "You are a contact validation assistant. "
            "Output only valid JSON, no preamble, no markdown fences."
        )

        try:
            raw = self._llm.complete(prompt, system=system).strip()
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
            parsed = json.loads(raw)
        except Exception as exc:
            logger.debug("LLM score failed for %r: %s", company_name, exc)
            return None

        email = parsed.get("email")
        confidence = float(parsed.get("confidence", 0.0))
        reasoning = parsed.get("reasoning", "")

        if not email or confidence < 0.5:
            return None

        return ContactResult(
            email=email.lower().strip(),
            name=None,
            confidence=confidence,
            source=source,
            reasoning=reasoning,
        )


# ── Extraction helpers ─────────────────────────────────────────────────────────

def _extract_candidates(text: str) -> list[str]:
    """Return deduplicated, filtered candidate email strings from text."""
    raw: list[str] = []

    # Standard emails
    for m in _EMAIL_RE.finditer(text):
        raw.append(m.group())

    # Obfuscated emails
    for m in _OBFUSCATED_RE.finditer(text):
        local = m.group(1).strip()
        domain_part = m.group(2).strip()
        tld = (m.group(3) or "").strip()

        if tld:
            email = f"{local}@{domain_part}.{tld}"
        elif "." in domain_part:
            email = f"{local}@{domain_part}"
        else:
            continue  # no TLD and no dot — not a valid email

        raw.append(email)

    seen: set[str] = set()
    out: list[str] = []
    for e in raw:
        e = e.lower().strip(".,;")
        if e in seen:
            continue
        seen.add(e)

        # Filter generic prefixes
        prefix = e.split("@")[0]
        if prefix in _GENERIC_PREFIXES:
            continue

        # Validate TLD
        after_at = e.split("@", 1)[1]
        parts = after_at.rsplit(".", 1)
        if len(parts) < 2 or len(parts[1]) < 2:
            continue
        if parts[1].lower() in _FAKE_TLDS:
            continue

        out.append(e)

    return out


def _scrape_website(domain: str) -> tuple[str, list[str]]:
    """Scrape company website pages and return (combined_text, candidates)."""
    base = f"https://{domain}"
    combined_text = ""
    for path in _WEBSITE_PATHS:
        url = base + path if path != "/" else base
        try:
            resp = httpx.get(url, timeout=_HTTP_TIMEOUT, follow_redirects=True)
            if resp.status_code != 200:
                continue
            text = BeautifulSoup(resp.text, "html.parser").get_text(separator=" ")
            combined_text += " " + text
            candidates = _extract_candidates(text)
            if candidates:
                return combined_text.strip(), candidates
        except (httpx.HTTPError, Exception):
            continue
    return combined_text.strip(), []


# ── HN entry point ─────────────────────────────────────────────────────────────

def run_hn_contact_lookup(db, llm: "GroqClient") -> None:
    """Find and store contacts for all HN-source companies that don't have one yet."""
    provider = ContactLookupProvider(llm)
    companies = db.get_companies_needing_contact(source="hn_who_is_hiring")

    logger.info(
        "HN contact lookup: %d companies to process",
        len(companies),
        extra={"phase": "outreach", "action": "contact_lookup_start"},
    )

    for company_row in companies:
        company_id = company_row["id"]
        company_name = company_row["name"]
        domain = company_row["domain"]

        job_raw = db.get_hn_job_raw(company_id)
        hint_email = job_raw.get("contact_email")
        hint_confidence = float(job_raw.get("contact_confidence") or 0.0)

        # Use the full job description as hint_text for extraction
        job_desc = db._conn.execute(
            "SELECT description FROM jobs WHERE source = 'hn_who_is_hiring' AND company_id = ? "
            "ORDER BY discovered_at DESC LIMIT 1",
            (company_id,),
        ).fetchone()
        hint_text = job_desc["description"] if job_desc else None

        try:
            result = provider.lookup(
                company_name=company_name,
                domain=domain,
                hint_email=hint_email,
                hint_confidence=hint_confidence,
                hint_text=hint_text,
            )
        except Exception as exc:
            logger.warning(
                "Contact lookup failed for %r: %s",
                company_name, exc,
                extra={"phase": "outreach", "action": "contact_lookup_error"},
            )
            continue

        if result is None:
            logger.debug("No contact found for %r", company_name)
            continue

        if result.confidence >= CONFIDENCE_THRESHOLD:
            import json as _json
            existing_raw = _json.loads(company_row["raw_json"] or "{}")
            existing_raw["contact_lookup"] = {
                "email": result.email,
                "confidence": result.confidence,
                "source": result.source,
                "reasoning": result.reasoning,
            }
            db.upsert_company({
                "id": company_id,
                "name": company_name,
                "normalised_name": company_row["normalised_name"],
                "recruiter_email": result.email,
                "recruiter_name": result.name,
                "raw_json": _json.dumps(existing_raw),
            })
            logger.info(
                "Stored contact for %r: %s (%.2f via %s)",
                company_name, result.email, result.confidence, result.source,
                extra={"phase": "outreach", "action": "contact_stored"},
            )
        else:
            logger.info(
                "Low-confidence contact for %r: %s (%.2f via %s) — storing for outreach draft",
                company_name, result.email, result.confidence, result.source,
                extra={"phase": "outreach", "action": "contact_low_confidence_stored"},
            )
            import json as _json
            existing_raw = _json.loads(company_row["raw_json"] or "{}")
            existing_raw["contact_lookup"] = {
                "email": result.email,
                "confidence": result.confidence,
                "source": result.source,
                "reasoning": result.reasoning,
            }
            db.upsert_company({
                "id": company_id,
                "name": company_name,
                "normalised_name": company_row["normalised_name"],
                "recruiter_email": result.email,
                "recruiter_name": result.name,
                "raw_json": _json.dumps(existing_raw),
            })
