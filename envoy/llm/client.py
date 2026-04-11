"""
LLM client wrappers — Ollama (local) and Claude (Anthropic API).

Priority when building a client:
  1. Claude Haiku — if ``anthropic_api_key`` is set in CredentialsStore
  2. Local Ollama  — if reachable at config.llm.base_url
  3. None          — LLM features disabled

Both clients expose the same interface:
  complete(prompt, system, temperature) -> str
  complete_structured(prompt, schema, temperature) -> dict

No global state — always inject via constructor or build_llm_client().

Credits exhaustion handling
----------------------------
When the Anthropic API returns HTTP 402 (Payment Required) or a billing-related
400, ``ClaudeClient._call()`` raises ``ClaudeCreditsExhaustedError`` instead of
the generic RuntimeError.  Callers that can enqueue work for later (scoring,
application runner) should catch this and call ``db.enqueue_llm_task()`` so the
review queue shows what needs to be retried after credits are topped up.

``build_llm_client()`` accepts an optional ``db`` argument.  When supplied, it
reads the ``llm.claude_credits_exhausted`` setting and skips Claude entirely
(falling back to Ollama) until the flag is cleared via the dashboard.
"""

from __future__ import annotations

import json
import logging
import re
import time

import httpx

logger = logging.getLogger("envoy.llm.client")


class ClaudeCreditsExhaustedError(RuntimeError):
    """Raised when the Anthropic API key has no remaining credits (HTTP 402).

    Callers should:
    1. Log the failure with the job/application context.
    2. Call ``db.enqueue_llm_task(task_type, job_id, application_id)`` so the
       dashboard review queue shows what needs reprocessing.
    3. Set the ``llm.claude_credits_exhausted`` setting to ``True`` so
       subsequent calls skip Claude and fall back to Ollama.
    """

_RETRY_DELAYS = (1.0, 2.0, 4.0)
_OLLAMA_TIMEOUT = 60.0
_CLAUDE_TIMEOUT = 120.0

# Model used when the Anthropic API key is present.
_CLAUDE_MODEL = "claude-haiku-4-5-20251001"
_CLAUDE_API_BASE = "https://api.anthropic.com/v1"
_CLAUDE_API_VERSION = "2023-06-01"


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
# Claude backend (Anthropic API)
# ---------------------------------------------------------------------------

class ClaudeClient:
    """Claude (Anthropic API) backend — drop-in replacement for LLMClient.

    Uses the Messages API directly via httpx — no anthropic package required.
    Structured output uses assistant prefill (``{"`` ) so Claude is forced to
    begin its response inside a JSON object, then we prepend the brace and parse.
    """

    is_local: bool = False

    def __init__(
        self,
        api_key: str,
        model: str = _CLAUDE_MODEL,
    ) -> None:
        self._model = model
        self._headers = {
            "x-api-key": api_key,
            "anthropic-version": _CLAUDE_API_VERSION,
            "content-type": "application/json",
        }
        self._http = httpx.Client(timeout=_CLAUDE_TIMEOUT)
        # Session-level token accumulators — reset per client instance
        self._session_input_tokens = 0
        self._session_output_tokens = 0
        self._session_calls = 0

    def _call(
        self,
        messages: list[dict],
        system: str | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.7,
    ) -> str:
        payload: dict = {
            "model": self._model,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        if system:
            payload["system"] = system
        if temperature != 0.7:
            payload["temperature"] = temperature

        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), start=1):
            try:
                resp = self._http.post(
                    f"{_CLAUDE_API_BASE}/messages",
                    headers=self._headers,
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                usage = body.get("usage", {})
                self._session_input_tokens  += usage.get("input_tokens", 0)
                self._session_output_tokens += usage.get("output_tokens", 0)
                self._session_calls         += 1
                return body["content"][0]["text"]
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                # 402 = credits exhausted — not retryable, surface immediately
                if status == 402:
                    raise ClaudeCreditsExhaustedError(
                        "Anthropic API credits exhausted (HTTP 402). "
                        "Top up your account and clear the flag in the dashboard."
                    ) from exc
                # Billing errors can also come as 400 with a specific error type
                if status == 400:
                    try:
                        body = exc.response.json()
                        err_type = body.get("error", {}).get("type", "")
                        err_msg  = body.get("error", {}).get("message", "")
                    except Exception:
                        err_type, err_msg = "", ""
                    if "billing" in err_type or "credit" in err_msg.lower():
                        raise ClaudeCreditsExhaustedError(
                            f"Anthropic API billing error: {err_msg}"
                        ) from exc
                # 529 = overloaded; 429 = rate-limited — both are retryable
                if status in (429, 529) and delay is not None:
                    logger.debug(
                        "Claude %d on attempt %d, retrying in %.0fs",
                        status, attempt, delay,
                    )
                    last_exc = exc
                    time.sleep(delay)
                    continue
                raise
            except Exception as exc:
                last_exc = exc
                if delay is None:
                    break
                logger.debug(
                    "Claude attempt %d failed (%s), retrying in %.0fs",
                    attempt, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(
            f"Claude request failed after {len(_RETRY_DELAYS) + 1} attempts"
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
        """Return a dict matching schema.

        Uses assistant prefill ``{`` to force JSON output from the first token.
        The API continues from where the prefill ends, so we prepend ``{`` before
        parsing.
        """
        system = (
            "You are a structured-output assistant. "
            "Respond ONLY with valid JSON matching this schema:\n"
            + json.dumps(schema, indent=2)
            + "\nDo not include any text outside the JSON object."
        )
        messages = [
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": "{"},  # prefill — forces JSON start
        ]
        continuation = self._call(messages, system=system, temperature=temperature)
        raw = "{" + continuation

        # Strip markdown code fences if the model wrapped the JSON anyway
        raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        raw = re.sub(r"\s*```$", "", raw)

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # Last resort: extract the outermost JSON object
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                return json.loads(match.group())
            raise ValueError(f"Claude returned non-JSON: {raw[:200]!r}")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ClaudeClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_llm_client(config, credentials_store=None, db=None) -> "LLMClient | ClaudeClient | None":
    """Build the best available LLM client.

    Priority:
      1. Claude Haiku (Anthropic API) — if ``anthropic_api_key`` is in CredentialsStore
         AND ``llm.claude_credits_exhausted`` is not set in the DB.
      2. Local Ollama               — if reachable at config.llm.base_url
      3. None                       — LLM features disabled

    ``credentials_store`` is optional; a fresh CredentialsStore() is used when omitted.
    ``db`` is optional; when supplied, the ``llm.claude_credits_exhausted`` setting is
    checked before attempting Claude so exhausted runs skip straight to Ollama.
    """
    from envoy.credentials.store import CredentialsStore

    creds = credentials_store or CredentialsStore()
    api_key = creds.get("anthropic_api_key")
    if api_key:
        # Skip Claude if credits were previously flagged as exhausted
        credits_exhausted = False
        if db is not None:
            try:
                credits_exhausted = bool(db.get_setting("llm.claude_credits_exhausted", False))
            except Exception:
                pass

        if credits_exhausted:
            logger.warning(
                "LLM: Claude credits marked exhausted — skipping Claude, falling back to Ollama. "
                "Clear the flag in the dashboard once credits are replenished.",
                extra={"phase": "llm", "action": "client_init", "backend": "claude_skipped"},
            )
        else:
            logger.info(
                "LLM: using Claude Haiku via Anthropic API",
                extra={"phase": "llm", "action": "client_init", "backend": "claude", "model": _CLAUDE_MODEL},
            )
            return ClaudeClient(api_key)

    # Fall back to local Ollama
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
            "LLM: Ollama unreachable and no Anthropic API key — LLM features disabled",
            extra={"phase": "llm", "action": "client_init", "backend": "none"},
        )
        return None
