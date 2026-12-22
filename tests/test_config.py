"""Tests for core.config (edge cases E0-03 to E0-06 in edge-case.md)."""

import pytest
from pydantic import ValidationError

from core.config import PROJECT_ROOT, Settings

SETTING_VARS = [
    "GROQ_API_KEY", "LLM_MODEL", "LLM_JSON_MODE", "LLM_REASONING_EFFORT", "LLM_TEMPERATURE", "LLM_MAX_TOKENS",
    "LLM_TIMEOUT_S", "SHORTLIST_SIZE", "DEFAULT_TOP_K", "BUDGET_LOW_MAX",
    "BUDGET_MEDIUM_MAX", "DATA_PATH",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Keep the developer's real environment out of these tests."""
    for name in SETTING_VARS:
        monkeypatch.delenv(name, raising=False)


def make() -> Settings:
    # _env_file=None ignores any real .env file.
    return Settings(_env_file=None)


def test_defaults_without_env_file():  # E0-04
    s = make()
    assert s.llm_model == "openai/gpt-oss-120b"
    assert s.llm_json_mode == "json_schema"
    assert s.llm_temperature == 0.2
    assert s.llm_max_tokens == 2048
    assert s.shortlist_size == 15
    assert s.llm_reasoning_effort == "low"
    assert s.default_top_k == 5
    assert (s.budget_low_max, s.budget_medium_max) == (300, 700)
    assert s.groq_api_key is None


def test_reads_environment_variables(monkeypatch):
    monkeypatch.setenv("SHORTLIST_SIZE", "30")
    monkeypatch.setenv("LLM_JSON_MODE", "json_object")
    monkeypatch.setenv("LLM_MODEL", "llama-3.3-70b-versatile")
    s = make()
    assert s.shortlist_size == 30
    assert s.llm_json_mode == "json_object"
    assert s.llm_model == "llama-3.3-70b-versatile"


def test_reads_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_TOP_K=7\nBUDGET_LOW_MAX=400\nGROQ_API_KEY=gsk_from_file\n")
    s = Settings(_env_file=env_file)
    assert s.default_top_k == 7
    assert s.budget_low_max == 400
    assert s.api_key_value == "gsk_from_file"


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_api_key_is_treated_as_unset(monkeypatch, blank):  # E0-03
    monkeypatch.setenv("GROQ_API_KEY", blank)
    s = make()
    assert s.groq_api_key is None
    assert s.api_key_value is None


def test_api_key_is_hidden_in_repr(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_secret")
    s = make()
    assert s.api_key_value == "gsk_test_secret"
    assert "gsk_test_secret" not in repr(s)


@pytest.mark.parametrize(
    "name, value",
    [
        ("SHORTLIST_SIZE", "abc"),
        ("SHORTLIST_SIZE", "0"),
        ("DEFAULT_TOP_K", "11"),
        ("LLM_JSON_MODE", "xml"),
        ("LLM_REASONING_EFFORT", "extreme"),
        ("LLM_TEMPERATURE", "3"),
        ("LLM_MAX_TOKENS", "10"),
        ("LLM_TIMEOUT_S", "-5"),
        ("LLM_MODEL", "   "),
    ],
)
def test_invalid_values_fail_fast(monkeypatch, name, value):  # E0-05
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        make()


@pytest.mark.parametrize("low, medium", [("1200", "1200"), ("1500", "1200")])
def test_budget_thresholds_must_be_ordered(monkeypatch, low, medium):  # E0-06
    monkeypatch.setenv("BUDGET_LOW_MAX", low)
    monkeypatch.setenv("BUDGET_MEDIUM_MAX", medium)
    with pytest.raises(ValidationError, match="BUDGET_LOW_MAX"):
        make()


def test_relative_data_path_resolves_from_project_root():
    s = make()
    assert s.resolved_data_path == PROJECT_ROOT / "data" / "restaurants.parquet"


def test_absolute_data_path_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_PATH", str(tmp_path / "x.parquet"))
    assert make().resolved_data_path == tmp_path / "x.parquet"


@pytest.mark.parametrize("value, expected", [("", None), ("  ", None), ("HIGH", "high"), ("none", "none")])
def test_reasoning_effort_values(monkeypatch, value, expected):
    monkeypatch.setenv("LLM_REASONING_EFFORT", value)
    assert make().llm_reasoning_effort == expected
