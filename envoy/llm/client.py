"""
LLM client wrappers — Ollama (local) and Groq (API).

Priority when building a client:
  1. Groq (llama-3.3-70b-versatile) — if ``groq_api_key`` is set in CredentialsStore
  2. Local Ollama                    — if reachable at config.llm.base_url
  3. None                            — LLM features disabled

All clients expose the same interface:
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

_RETRY_DELAYS = (1.0, 2.0, 4.0)
_OLLAMA_TIMEOUT = 60.0

# ---------------------------------------------------------------------------
# Groq backend (API)
# ---------------------------------------------------------------------------

_GROQ_TIMEOUT = 120.0
_GROQ_API_BASE = "https://api.groq.com/openai/v1"
_GROQ_MODEL = "llama-3.3-70b-versatile"
# Groq rate limits reset per minute — back off much longer than Ollama
_GROQ_RETRY_DELAYS = (60.0, 120.0, 240.0)
# Proactive rate limiting: enforce a minimum gap between calls.
# Actual free-tier limits (from x-ratelimit-limit-* headers): 1000 RPM, 12k TPM.
# Full JD scoring prompts are ~2000–2500 tokens → 12000 TPM / 2250 ≈ 5.3 calls/min.
# 12s → ~5 calls/min = ~11,250 TPM, leaving a small safety buffer.
# The retry-after header handler adapts dynamically on any remaining 429s.
_GROQ_MIN_CALL_INTERVAL = 12.0


class GroqClient:
    """Groq API backend — OpenAI-compatible, drop-in replacement for LLMClient.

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
                            retry_after = max(float(ra_header), 1.0)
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
# Ollama backend (local)
# ---------------------------------------------------------------------------

class LLMClient:
    """Thin wrapper around Ollama /api/generate."""

    is_local: bool = True

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "qwen2.5:7b",
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._http = httpx.Client(timeout=_OLLAMA_TIMEOUT)

    def complete(self, prompt: str, system: str | None = None, temperature: float | None = None) -> str:
        """Send a prompt and return the response text.

        Retries up to 3 times with exponential backoff on transient errors.
        """
        payload: dict = {
            "model": self._model,
            "prompt": prompt,
            "stream": False,
        }
        if system:
            payload["system"] = system
        if temperature is not None:
            payload["options"] = {"temperature": temperature}

        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), start=1):
            try:
                resp = self._http.post(
                    f"{self._base_url}/api/generate", json=payload
                )
                resp.raise_for_status()
                return resp.json()["response"]
            except Exception as exc:
                last_exc = exc
                if delay is None:
                    break
                logger.debug(
                    "LLM attempt %d failed (%s), retrying in %.0fs",
                    attempt, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(
            f"LLM request failed after {len(_RETRY_DELAYS) + 1} attempts"
        ) from last_exc

    def complete_structured(self, prompt: str, schema: dict, temperature: float = 0.0) -> dict:
        """Request JSON output matching schema.

        Uses Ollama's native ``format: "json"`` grammar-constrained decoding so
        the model is forced to produce valid JSON at the token level — more
        reliable than prompt-only instructions which Qwen occasionally ignores.
        Raises ValueError if the response cannot be parsed (should be rare).
        """
        system = (
            "You are a structured-output assistant. "
            "Respond ONLY with valid JSON matching this schema:\n"
            + json.dumps(schema, indent=2)
            + "\nDo not include any text outside the JSON object."
        )
        payload: dict = {
            "model": self._model,
            "prompt": prompt,
            "system": system,
            "stream": False,
            "format": "json",
            "options": {"temperature": temperature},
        }

        last_exc: Exception | None = None
        raw = ""
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), start=1):
            try:
                resp = self._http.post(f"{self._base_url}/api/generate", json=payload)
                resp.raise_for_status()
                raw = resp.json()["response"].strip()
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                # format:json should prevent this, but handle it just in case
                raise ValueError(f"LLM returned non-JSON response: {raw[:200]!r}") from exc
            except Exception as exc:
                last_exc = exc
                if delay is None:
                    break
                logger.debug(
                    "LLM structured attempt %d failed (%s), retrying in %.0fs",
                    attempt, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(
            f"LLM structured request failed after {len(_RETRY_DELAYS) + 1} attempts"
        ) from last_exc

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "LLMClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_local_llm_client(config, credentials_store=None) -> "GroqClient | LLMClient | None":
    """Build the best available grader LLM client.

    Priority:
      1. Groq (llama-3.3-70b-versatile) — if ``groq_api_key`` is set. The 70B
         model grades significantly more accurately than a local 7B, and grading
         call volume is low enough that free-tier rate limits are not a concern.
      2. Local Ollama — fallback when no Groq key is configured.
      3. None — callers fall back to the main LLM client.
    """
    from envoy.credentials.store import CredentialsStore

    creds = credentials_store or CredentialsStore()
    groq_key = creds.get("groq_api_key")
    if groq_key:
        logger.info(
            "Grader LLM: using Groq (%s)",
            _GROQ_MODEL,
            extra={"phase": "llm", "action": "grader_init", "backend": "groq", "model": _GROQ_MODEL},
        )
        return GroqClient(groq_key)

    try:
        httpx.get(config.llm.base_url + "/api/tags", timeout=3.0)
        logger.info(
            "Grader LLM: using local Ollama (%s)",
            config.llm.model,
            extra={"phase": "llm", "action": "grader_init", "backend": "ollama", "model": config.llm.model},
        )
        return LLMClient(config.llm.base_url, config.llm.model)
    except Exception:
        logger.warning(
            "Grader LLM: Ollama unreachable — graders will use main LLM client",
            extra={"phase": "llm", "action": "grader_init", "backend": "none"},
        )
        return None


def build_llm_client(config, credentials_store=None, db=None) -> "GroqClient | LLMClient | None":
    """Build the best available LLM client.

    Priority:
      1. Groq (llama-3.3-70b-versatile) — if ``groq_api_key`` is in CredentialsStore
      2. Local Ollama                    — if reachable at config.llm.base_url
      3. None                            — LLM features disabled

    ``credentials_store`` is optional; a fresh CredentialsStore() is used when omitted.
    ``db`` is retained for call-site compatibility but is no longer used.
    """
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

    try:
        httpx.get(config.llm.base_url + "/api/tags", timeout=3.0)
        logger.info(
            "LLM: using local Ollama (%s)",
            config.llm.model,
            extra={"phase": "llm", "action": "client_init", "backend": "ollama", "model": config.llm.model},
        )
        return LLMClient(config.llm.base_url, config.llm.model)
    except Exception:
        logger.warning(
            "LLM: Ollama unreachable and no Groq API key — LLM features disabled",
            extra={"phase": "llm", "action": "client_init", "backend": "none"},
        )
        return None
