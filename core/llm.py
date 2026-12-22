"""Groq client wrapper: the only module that knows which LLM provider is used.

The service sees two kinds of failure:
- LLMInvalidOutput: the model answered, but not with usable JSON. Worth one retry.
- LLMUnavailable: the call itself failed (no key, network, auth, rate limit, ...). No retry
  here beyond the SDK's own; the service falls back to rule-based ranking.

Edge-case IDs (E0-xx, E3-xx) refer to edge-case.md.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

import groq
from pydantic import ValidationError

from core.config import Settings, get_settings
from core.models import LLMRecommendations
from core.prompt import response_format

log = logging.getLogger(__name__)


class LLMError(Exception):
    """Base class for LLM failures. `kind` is a short machine-readable reason for logs."""

    def __init__(self, message: str, kind: str):
        super().__init__(message)
        self.kind = kind


class LLMUnavailable(LLMError):
    """The LLM could not be called. Use the rule-based fallback."""


class LLMInvalidOutput(LLMError):
    """The LLM replied, but the reply is not valid recommendations JSON. Retry once."""


@dataclass
class LLMResult:
    recommendations: LLMRecommendations
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_s: float


def _error_code(exc: groq.APIStatusError) -> Optional[str]:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    return error.get("code") if isinstance(error, dict) else None


class GroqLLM:
    """Calls Groq's chat completions API and returns validated recommendations."""

    def __init__(self, settings: Optional[Settings] = None, client: Any = None):
        self.settings = settings or get_settings()
        self._client = client  # injected in tests; created lazily otherwise

    @property
    def available(self) -> bool:
        return self._client is not None or bool(self.settings.api_key_value)

    def _get_client(self):
        if self._client is None:
            if not self.settings.api_key_value:  # E0-01, E3-51
                raise LLMUnavailable("GROQ_API_KEY is not set", kind="no_api_key")
            self._client = groq.Groq(
                api_key=self.settings.api_key_value,
                timeout=self.settings.llm_timeout_s,
                max_retries=2,
            )
        return self._client

    def get_recommendations(self, system: str, user_message: str) -> LLMResult:
        s = self.settings
        client = self._get_client()
        params: dict[str, Any] = dict(
            model=s.llm_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_message},
            ],
            temperature=s.llm_temperature,
            max_tokens=s.llm_max_tokens,
            response_format=response_format(s.llm_json_mode),
        )
        if s.llm_reasoning_effort:
            params["reasoning_effort"] = s.llm_reasoning_effort

        started = time.perf_counter()
        try:
            response = client.chat.completions.create(**params)
        # Most specific first. Keys are never logged.
        except groq.AuthenticationError as exc:  # E0-02
            raise LLMUnavailable(f"Groq rejected the API key: {exc.message}", kind="auth") from exc
        except groq.PermissionDeniedError as exc:
            raise LLMUnavailable(f"No access to model {s.llm_model}: {exc.message}", kind="permission") from exc
        except groq.NotFoundError as exc:  # E0-09
            raise LLMUnavailable(f"Model {s.llm_model} not found: {exc.message}", kind="model_not_found") from exc
        except groq.RateLimitError as exc:  # E3-12
            raise LLMUnavailable(f"Groq rate limit reached: {exc.message}", kind="rate_limit") from exc
        except groq.BadRequestError as exc:
            if _error_code(exc) == "json_validate_failed":  # E3-24: model output failed JSON mode
                raise LLMInvalidOutput(f"Groq could not produce valid JSON: {exc.message}",
                                       kind="json_validate_failed") from exc
            # E3-14: a code or config bug (e.g. json_schema on a model without it). No retry.
            log.error("Groq bad request (check LLM_MODEL / LLM_JSON_MODE): %s", exc.message)
            raise LLMUnavailable(f"Groq bad request: {exc.message}", kind="bad_request") from exc
        except groq.APIStatusError as exc:  # E3-13
            raise LLMUnavailable(f"Groq API error {exc.status_code}: {exc.message}",
                                 kind=f"http_{exc.status_code}") from exc
        except groq.APITimeoutError as exc:  # E3-11
            raise LLMUnavailable("Groq request timed out", kind="timeout") from exc
        except groq.APIConnectionError as exc:  # E3-10
            raise LLMUnavailable("Could not connect to Groq", kind="connection") from exc
        latency = time.perf_counter() - started

        if not response.choices:
            raise LLMInvalidOutput("Groq returned no choices", kind="empty")
        choice = response.choices[0]
        content = (choice.message.content or "").strip()

        if choice.finish_reason == "length":  # E3-22
            raise LLMInvalidOutput("Output was cut off (finish_reason=length)", kind="length")
        if not content:  # E3-21, E3-23: e.g. a reasoning model used its whole budget thinking
            raise LLMInvalidOutput("Groq returned empty content", kind="empty")
        try:
            parsed = LLMRecommendations.model_validate_json(content)
        except ValidationError as exc:  # E3-20 (refusal text), E3-24
            raise LLMInvalidOutput(f"Reply is not valid recommendations JSON: {content[:200]!r}",
                                   kind="invalid_json") from exc

        usage = response.usage
        return LLMResult(
            recommendations=parsed,
            model=getattr(response, "model", s.llm_model),
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            latency_s=latency,
        )
