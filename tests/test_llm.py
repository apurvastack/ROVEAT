"""Tests for core.llm with a fake Groq client (no network). E3-10..E3-24 in edge-case.md."""

import json
from types import SimpleNamespace

import groq
import httpx
import pytest

from core.config import Settings
from core.llm import GroqLLM, LLMInvalidOutput, LLMUnavailable

GOOD = json.dumps({"recommendations": [{"restaurant_id": "a1", "rank": 1, "explanation": "Great."}],
                   "summary": "Nice picks."})
REQ = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def settings(**kw):
    base = dict(_env_file=None, groq_api_key="gsk_test")
    base.update(kw)
    return Settings(**base)


def completion(content=GOOD, finish_reason="stop", model="openai/gpt-oss-120b"):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
        model=model,
    )


class FakeClient:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def status_error(cls, code, body=None):
    response = httpx.Response(code, request=REQ, json=body or {"error": {"message": "boom"}})
    return cls("boom", response=response, body=body or {"error": {"message": "boom"}})


def run(outcome, **kw):
    client = FakeClient(outcome)
    llm = GroqLLM(settings(**kw), client=client)
    return llm.get_recommendations("system", "user"), client


def test_success_returns_parsed_result():
    result, client = run(completion())
    assert result.recommendations.recommendations[0].restaurant_id == "a1"
    assert result.prompt_tokens == 100 and result.completion_tokens == 50
    assert result.model == "openai/gpt-oss-120b"
    call = client.calls[0]
    assert call["model"] == "openai/gpt-oss-120b"
    assert call["messages"][0] == {"role": "system", "content": "system"}
    assert call["response_format"]["type"] == "json_schema"
    assert call["reasoning_effort"] == "low"
    assert call["temperature"] == 0.2


def test_json_object_mode_and_no_reasoning_effort():
    _, client = run(completion(), llm_json_mode="json_object", llm_reasoning_effort="",
                    llm_model="llama-3.3-70b-versatile")
    call = client.calls[0]
    assert call["response_format"] == {"type": "json_object"}
    assert "reasoning_effort" not in call


def test_no_api_key():  # E0-01, E3-51
    llm = GroqLLM(settings(groq_api_key=""))
    assert not llm.available
    with pytest.raises(LLMUnavailable) as err:
        llm.get_recommendations("s", "u")
    assert err.value.kind == "no_api_key"


@pytest.mark.parametrize(
    "error, kind",
    [
        (status_error(groq.AuthenticationError, 401), "auth"),                 # E0-02
        (status_error(groq.PermissionDeniedError, 403), "permission"),
        (status_error(groq.NotFoundError, 404), "model_not_found"),           # E0-09
        (status_error(groq.RateLimitError, 429), "rate_limit"),               # E3-12
        (status_error(groq.BadRequestError, 400), "bad_request"),             # E3-14
        (status_error(groq.InternalServerError, 503), "http_503"),            # E3-13
        (groq.APITimeoutError(request=REQ), "timeout"),                       # E3-11
        (groq.APIConnectionError(request=REQ), "connection"),                 # E3-10
    ],
)
def test_api_errors_become_unavailable(error, kind):
    with pytest.raises(LLMUnavailable) as err:
        run(error)
    assert err.value.kind == kind


def test_json_validate_failed_is_invalid_output():  # E3-24
    body = {"error": {"message": "Failed to generate JSON", "code": "json_validate_failed"}}
    with pytest.raises(LLMInvalidOutput) as err:
        run(status_error(groq.BadRequestError, 400, body))
    assert err.value.kind == "json_validate_failed"


@pytest.mark.parametrize(
    "response, kind",
    [
        (completion(finish_reason="length"), "length"),                                  # E3-22
        (completion(content=""), "empty"),                                               # E3-21, E3-23
        (completion(content=None), "empty"),
        (completion(content="I'm sorry, I can't help with that."), "invalid_json"),     # E3-20
        (completion(content='{"recommendations": "nope", "summary": 1}'), "invalid_json"),  # E3-24
        (completion(content='{"recommendations": [], "summary": "s", "extra": 1}'), "invalid_json"),
        (SimpleNamespace(choices=[], usage=None, model="m"), "empty"),
    ],
)
def test_unusable_output(response, kind):
    with pytest.raises(LLMInvalidOutput) as err:
        run(response)
    assert err.value.kind == kind


def test_api_key_not_in_error_messages():
    with pytest.raises(LLMUnavailable) as err:
        run(status_error(groq.AuthenticationError, 401))
    assert "gsk_test" not in str(err.value)
