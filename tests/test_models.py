"""Tests for core.models input validation (E2-10..E2-23 in edge-case.md)."""

import pytest
from pydantic import ValidationError

from core.models import LLMRecommendations, UserPreferences


def prefs(**overrides):
    data = {"location": "Indiranagar", "budget": "medium"}
    data.update(overrides)
    return UserPreferences(**data)


def test_defaults():
    p = prefs()
    assert p.cuisines == [] and p.min_rating == 0 and p.additional_preferences == ""
    assert p.top_k == 5


def test_location_is_trimmed():  # E2-11
    assert prefs(location="  Koramangala   5th Block ").location == "Koramangala 5th Block"


@pytest.mark.parametrize("location", ["", "   "])
def test_empty_location_rejected(location):  # E2-12
    with pytest.raises(ValidationError):
        prefs(location=location)


@pytest.mark.parametrize("budget, expected", [("LOW", "low"), (" Medium ", "medium"), ("high", "high")])
def test_budget_case_insensitive(budget, expected):  # E2-13
    assert prefs(budget=budget).budget == expected


@pytest.mark.parametrize("budget", ["cheap", "", None, 3])
def test_unknown_budget_rejected(budget):  # E2-13
    with pytest.raises(ValidationError):
        prefs(budget=budget)


def test_cuisines_cleaned_and_deduplicated():  # E2-15, E2-16
    assert prefs(cuisines=["Chinese", " chinese ", "", "North  Indian"]).cuisines == ["chinese", "north indian"]
    assert prefs(cuisines=None).cuisines == []
    assert prefs(cuisines="Chinese, Italian").cuisines == ["chinese", "italian"]


@pytest.mark.parametrize("rating", [-0.1, 5.1, "abc", float("nan"), float("inf")])
def test_invalid_min_rating_rejected(rating):  # E2-17
    with pytest.raises(ValidationError):
        prefs(min_rating=rating)


@pytest.mark.parametrize("rating", [0, 3.5, 5])
def test_valid_min_rating(rating):  # E2-18, E2-19
    assert prefs(min_rating=rating).min_rating == rating


@pytest.mark.parametrize("top_k", [0, 11, -1])
def test_top_k_out_of_range(top_k):  # E2-20
    with pytest.raises(ValidationError):
        prefs(top_k=top_k)


def test_long_preferences_rejected():  # E2-21
    with pytest.raises(ValidationError):
        prefs(additional_preferences="x" * 301)
    assert len(prefs(additional_preferences="x" * 300).additional_preferences) == 300


def test_blank_preferences_become_empty():  # E2-22
    assert prefs(additional_preferences="   \n ").additional_preferences == ""


def test_unknown_fields_ignored():  # E2-23
    assert not hasattr(prefs(foo="bar"), "foo")


def test_llm_schema_forbids_extra_properties():
    schema = LLMRecommendations.model_json_schema()
    assert schema["additionalProperties"] is False
    item = schema["$defs"]["LLMRecommendation"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == {"restaurant_id", "rank", "explanation"}
