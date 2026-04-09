"""
LLM client wrapper for Phase 4c — Ollama backend.

Wraps the Ollama /api/generate endpoint with:
- 3 retries with exponential backoff (1 s, 2 s, 4 s)
- 60-second per-request timeout
- Structured JSON output via complete_structured()

No global state — always inject LLMClient via constructor.
"""

from __future__ import annotations

import json
import logging
import time

import httpx

logger = logging.getLogger("envoy.llm.client")

_RETRY_DELAYS = (1.0, 2.0, 4.0)
_TIMEOUT = 60.0


class LLMClient:
    """Thin wrapper around Ollama /api/generate."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "qwen2.5:7b",
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._http = httpx.Client(timeout=_TIMEOUT)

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
