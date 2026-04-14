"""
LLM client — Groq API only.

Builds a GroqClient when ``groq_api_key`` is set in CredentialsStore.
Returns None when no key is available (LLM features disabled).

All clients expose:
  complete(prompt, system, temperature) -> str
  complete_structured(prompt, schema, temperature) -> dict

No global state — always inject via constructor or build_llm_client().
"""

from __future__ import annotations

import json
import logging
import re
import time

import httpx

logger = logging.getLogger("envoy.llm.client")

# ---------------------------------------------------------------------------
# Groq backend (API)
# ---------------------------------------------------------------------------

_GROQ_TIMEOUT = 120.0
_GROQ_API_BASE = "https://api.groq.com/openai/v1"
_GROQ_MODEL = "llama-3.3-70b-versatile"
# Groq rate limits reset per minute — back off much longer than local models
_GROQ_RETRY_DELAYS = (60.0, 120.0, 240.0)
# Proactive rate limiting: enforce a minimum gap between calls.
# Actual free-tier limits (from x-ratelimit-limit-* headers): 1000 RPM, 12k TPM.
# Full JD scoring prompts are ~2000–2500 tokens → 12000 TPM / 2250 ≈ 5.3 calls/min.
# 12s → ~5 calls/min = ~11,250 TPM, leaving a small safety buffer.
# The retry-after header handler adapts dynamically on any remaining 429s.
_GROQ_MIN_CALL_INTERVAL = 12.0


class GroqClient:
    """Groq API backend — OpenAI-compatible.

    Uses httpx directly against the Groq chat completions endpoint.
    Structured output uses ``response_format: {"type": "json_object"}`` so the
    model is constrained to valid JSON output.
    """

    is_local: bool = False

    def __init__(
        self,
        api_key: str,
        model: str = _GROQ_MODEL,
    ) -> None:
        self._model = model
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        self._http = httpx.Client(timeout=_GROQ_TIMEOUT)
        self._session_input_tokens = 0
        self._session_output_tokens = 0
        self._session_calls = 0
        self._last_call_time: float = 0.0

    def _call(
        self,
        messages: list[dict],
        system: str | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        response_format: dict | None = None,
    ) -> str:
        msgs: list[dict] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(messages)

        payload: dict = {
            "model": self._model,
            "messages": msgs,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if response_format:
            payload["response_format"] = response_format

        # Proactive rate limiting — sleep if the last call was too recent
        elapsed = time.monotonic() - self._last_call_time
        if elapsed < _GROQ_MIN_CALL_INTERVAL:
            time.sleep(_GROQ_MIN_CALL_INTERVAL - elapsed)

        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_GROQ_RETRY_DELAYS, None), start=1):
            try:
                self._last_call_time = time.monotonic()
                resp = self._http.post(
                    f"{_GROQ_API_BASE}/chat/completions",
                    headers=self._headers,
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                usage = body.get("usage", {})
                self._session_input_tokens  += usage.get("prompt_tokens", 0)
                self._session_output_tokens += usage.get("completion_tokens", 0)
                self._session_calls         += 1
                return body["choices"][0]["message"]["content"]
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429 and delay is not None:
                    # Prefer the server's own retry-after value; fall back to
                    # our hardcoded delay if the header is absent or unparseable.
                    # Groq sends a plain-seconds "retry-after" on 429.
                    retry_after = delay
                    ra_header = exc.response.headers.get("retry-after")
                    if ra_header:
                        try:
                            # Cap at 120s — Groq rate limits reset per minute,
                            # so anything longer is overly conservative.
                            retry_after = min(max(float(ra_header), 1.0), 120.0)
                        except ValueError:
                            pass
                    logger.debug(
                        "Groq 429 on attempt %d, retrying in %.0fs (retry-after=%s)",
                        attempt, retry_after, ra_header,
                    )
                    last_exc = exc
                    time.sleep(retry_after)
                    continue
                raise
            except Exception as exc:
                last_exc = exc
                if delay is None:
                    break
                logger.debug(
                    "Groq attempt %d failed (%s), retrying in %.0fs",
                    attempt, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(
            f"Groq request failed after {len(_GROQ_RETRY_DELAYS) + 1} attempts"
        ) from last_exc

    @property
    def session_usage(self) -> dict:
        """Accumulated token usage for this client instance."""
        return {
            "model":         self._model,
            "input_tokens":  self._session_input_tokens,
            "output_tokens": self._session_output_tokens,
            "calls":         self._session_calls,
        }

    def complete(self, prompt: str, system: str | None = None, temperature: float | None = None) -> str:
        return self._call(
            messages=[{"role": "user", "content": prompt}],
            system=system,
            temperature=temperature if temperature is not None else 0.7,
        )

    def complete_structured(self, prompt: str, schema: dict, temperature: float = 0.0) -> dict:
        """Return a dict matching schema using Groq's JSON mode.

        The system prompt contains "JSON" (required by Groq for json_object mode).
        """
        system = (
            "You are a structured-output assistant. "
            "Respond ONLY with valid JSON matching this schema:\n"
            + json.dumps(schema, indent=2)
            + "\nDo not include any text outside the JSON object."
        )
        raw = self._call(
            messages=[{"role": "user", "content": prompt}],
            system=system,
            temperature=temperature,
            response_format={"type": "json_object"},
        )

        # Strip markdown code fences if the model wrapped the JSON anyway
        raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        raw = re.sub(r"\s*```$", "", raw)

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                return json.loads(match.group())
            raise ValueError(f"Groq returned non-JSON: {raw[:200]!r}")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GroqClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_llm_client(credentials_store=None, db=None) -> "GroqClient | None":
    """Build a GroqClient if ``groq_api_key`` is set in CredentialsStore.

    Returns None when:
    - No key is available (LLM features disabled).
    - ``scoring.mode`` is set to ``"agent"`` in the DB — agent mode delegates
      all intelligent steps to Claude Code via MCP tools, so no Groq calls should
      ever be made automatically.  Callers already guard on ``llm is None``.

    ``db`` is accepted and used to check agent mode when provided; otherwise the
    DB is opened ephemerally for the setting check.
    """
    # ── Agent-mode guard ─────────────────────────────────────────────────────
    # When scoring.mode = "agent", Claude Code controls all intelligent pipeline
    # steps via MCP (get_job_for_grading → save_grade, prepare_application, …).
    # Groq must never be called automatically in this mode.
    _mode: str | None = None
    try:
        if db is not None:
            _mode = db.get_settings().get("scoring.mode")
        else:
            from envoy.database.tracker import DatabaseTracker
            _mode = DatabaseTracker().get_settings().get("scoring.mode")
    except Exception:
        pass  # DB unavailable — proceed to key check as normal

    if _mode == "agent":
        logger.info(
            "LLM: agent mode — Groq disabled; Claude Code handles intelligent steps via MCP",
            extra={"phase": "llm", "action": "client_init", "backend": "none", "reason": "agent_mode"},
        )
        return None
    # ─────────────────────────────────────────────────────────────────────────

    from envoy.credentials.store import CredentialsStore

    creds = credentials_store or CredentialsStore()
    groq_key = creds.get("groq_api_key")
    if groq_key:
        logger.info(
            "LLM: using Groq (%s)",
            _GROQ_MODEL,
            extra={"phase": "llm", "action": "client_init", "backend": "groq", "model": _GROQ_MODEL},
        )
        return GroqClient(groq_key)

    logger.warning(
        "LLM: no Groq API key found — LLM features disabled. "
        "Set groq_api_key via the credentials store.",
        extra={"phase": "llm", "action": "client_init", "backend": "none"},
    )
    return None
