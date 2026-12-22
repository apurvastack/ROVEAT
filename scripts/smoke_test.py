"""Phase 0 smoke test: confirm settings load and the Groq API can be reached.

Run from the project folder:
    python -m scripts.smoke_test

Exit code 0 means the model replied with valid JSON. Any other exit code means
something needs fixing; the message says what.
"""

import json
import sys
import time

import groq
from pydantic import ValidationError

from core.config import get_settings

# Tiny schema, so the smoke test also checks that LLM_JSON_MODE works with LLM_MODEL.
PING_SCHEMA = {
    "type": "object",
    "properties": {"reply": {"type": "string"}},
    "required": ["reply"],
    "additionalProperties": False,
}


def main() -> int:
    # E0-05: invalid settings fail fast with a readable message.
    try:
        settings = get_settings()
    except ValidationError as exc:
        print(f"Invalid settings in .env or environment:\n{exc}")
        return 2

    print(f"Model:     {settings.llm_model}")
    print(f"JSON mode: {settings.llm_json_mode}")
    print(f"Reasoning: {settings.llm_reasoning_effort or '-'}")

    # E0-01 / E0-03: no key (or a blank one).
    if not settings.api_key_value:
        print("FAILED: GROQ_API_KEY is not set. Create a key in the Groq console "
              "and add it to .env (see .env.example).")
        return 1

    if settings.llm_json_mode == "json_schema":
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": "ping", "schema": PING_SCHEMA},
        }
    else:
        response_format = {"type": "json_object"}

    extra = {"reasoning_effort": settings.llm_reasoning_effort} if settings.llm_reasoning_effort else {}
    client = groq.Groq(api_key=settings.api_key_value, timeout=settings.llm_timeout_s)
    started = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=settings.llm_model,
            messages=[
                {"role": "system", "content": "You reply only with JSON of the form {\"reply\": \"...\"}."},
                {"role": "user", "content": "Reply with the JSON {\"reply\": \"hello from Groq\"}."},
            ],
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
            response_format=response_format,
            **extra,
        )
    # Most specific first (E0-02, E0-09, E3-10..E3-15).
    except groq.AuthenticationError:
        print("FAILED: GROQ_API_KEY was rejected. Check the key in .env.")
        return 1
    except groq.PermissionDeniedError:
        print("FAILED: this key doesn't have access to this model.")
        return 1
    except groq.NotFoundError:
        print(f"FAILED: model '{settings.llm_model}' was not found. Check LLM_MODEL "
              "against Groq's models page.")
        return 1
    except groq.RateLimitError:
        print("FAILED: rate limited even after retries. Wait a minute and try again.")
        return 1
    except groq.BadRequestError as exc:
        hint = ""
        if settings.llm_json_mode == "json_schema":
            hint += ("\n  This model may not support json_schema. "
                     "Try LLM_JSON_MODE=json_object or another model.")
        if settings.llm_reasoning_effort:
            hint += ("\n  If this is not a reasoning model, leave LLM_REASONING_EFFORT empty.")
        print(f"FAILED: bad request: {exc.message}{hint}")
        return 1
    except groq.APIStatusError as exc:
        print(f"FAILED: API error {exc.status_code}: {exc.message}")
        return 1
    except groq.APITimeoutError:
        print(f"FAILED: request timed out after {settings.llm_timeout_s}s.")
        return 1
    except groq.APIConnectionError:
        print("FAILED: could not connect to the Groq API. Check your internet connection.")
        return 1

    elapsed = time.perf_counter() - started
    choice = response.choices[0]
    content = (choice.message.content or "").strip()

    if choice.finish_reason == "length":
        print("FAILED: output was cut off (finish_reason=length). Raise LLM_MAX_TOKENS.")
        return 1
    try:
        reply = json.loads(content)["reply"]
    except (ValueError, KeyError, TypeError):
        print(f"FAILED: reply was not the expected JSON: {content[:200]!r}")
        return 1

    usage = response.usage
    print(f"Reply:     {reply!r}")
    print(f"Served by {response.model} in {elapsed:.2f}s; tokens in/out: "
          f"{usage.prompt_tokens}/{usage.completion_tokens}")
    print("OK: Groq API is reachable and returns JSON.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
