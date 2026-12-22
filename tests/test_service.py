"""Tests for core.service with a fake LLM (no network). E3-25..E3-52 in edge-case.md."""

import pytest

from core.config import Settings
from core.filters import UnknownLocationError
from core.llm import LLMInvalidOutput, LLMResult, LLMUnavailable
from core.models import LLMRecommendation, LLMRecommendations, UserPreferences
from core.service import NO_MATCH_MESSAGE, RecommendationService
from tests.conftest import make_repo, restaurant

KORA = "Koramangala 5th Block"


def settings():
    return Settings(_env_file=None, groq_api_key="gsk_test", shortlist_size=15)


def rows(n=8):
    # r0 has the most votes, so the rule-based order is r0, r1, r2, ...
    return [restaurant(f"r{i}", f"R{i}", votes=1000 - i * 10) for i in range(n)]


def recs(*items, summary="Good picks."):
    return LLMRecommendations(
        recommendations=[LLMRecommendation(restaurant_id=i, rank=r, explanation=e) for i, r, e in items],
        summary=summary,
    )


def result(*items, summary="Good picks."):
    return LLMResult(recommendations=recs(*items, summary=summary), model="m", prompt_tokens=10,
                     completion_tokens=5, latency_s=0.1)


class FakeLLM:
    """Returns or raises the given outcomes in order."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def get_recommendations(self, system, user_message):
        self.calls.append((system, user_message))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def service(llm, data=None):
    return RecommendationService(make_repo(data or rows()), llm=llm, settings=settings())


def prefs(**kw):
    data = {"location": KORA, "budget": "medium", "top_k": 3}
    data.update(kw)
    return UserPreferences(**data)


def ids(response):
    return [r.id for r in response.recommendations]


def test_valid_llm_response():
    llm = FakeLLM(result(("r5", 1, "Best fit."), ("r2", 2, "Close."), ("r7", 3, "Cheap.")))
    svc = service(llm)
    resp = svc.recommend(prefs())
    assert resp.source == "llm"
    assert ids(resp) == ["r5", "r2", "r7"]
    assert [r.rank for r in resp.recommendations] == [1, 2, 3]
    assert resp.recommendations[0].explanation == "Best fit."
    assert resp.summary == "Good picks."
    assert len(llm.calls) == 1
    assert svc.last_stats.prompt_tokens == 10 and svc.last_stats.attempts == 1


def test_fields_come_from_dataset_not_llm():
    resp = service(FakeLLM(result(("r1", 1, "Rated 5.0, free food!")))).recommend(prefs(top_k=1))
    item = resp.recommendations[0]
    assert item.name == "R1" and item.rating == 4.0 and item.cost_for_two == 500 and item.votes == 990


def test_unknown_ids_dropped_and_slots_filled():  # E3-26, E3-30
    svc = service(FakeLLM(result(("ghost", 1, "Made up."), ("r4", 2, "Real."))))
    resp = svc.recommend(prefs())
    assert ids(resp) == ["r4", "r0", "r1"]
    assert resp.recommendations[0].explanation == "Real."
    assert resp.recommendations[1].explanation is None
    assert resp.source == "llm"
    assert svc.last_stats.dropped_ids == ["ghost"] and svc.last_stats.filled_slots == 2


def test_duplicate_ids_keep_best_rank():  # E3-27
    resp = service(FakeLLM(result(("r3", 2, "Second."), ("r3", 1, "First."), ("r1", 3, "Third.")))) \
        .recommend(prefs(top_k=2))
    assert ids(resp) == ["r3", "r1"]
    assert resp.recommendations[0].explanation == "First."


def test_messy_ranks_are_renumbered():  # E3-28
    resp = service(FakeLLM(result(("r2", 5, "a"), ("r6", 2, "b"), ("r4", 9, "c")))).recommend(prefs())
    assert ids(resp) == ["r6", "r2", "r4"]
    assert [r.rank for r in resp.recommendations] == [1, 2, 3]


def test_tied_ranks_keep_list_order():  # E3-28
    resp = service(FakeLLM(result(("r2", 1, "a"), ("r6", 1, "b")))).recommend(prefs(top_k=2))
    assert ids(resp) == ["r2", "r6"]


def test_more_than_top_k_is_cut():  # E3-29
    resp = service(FakeLLM(result(*[(f"r{i}", i + 1, "x") for i in range(6)]))).recommend(prefs())
    assert len(resp.recommendations) == 3


def test_empty_recommendations_use_fallback():  # E3-25
    resp = service(FakeLLM(result())).recommend(prefs())
    assert resp.source == "fallback"
    assert ids(resp) == ["r0", "r1", "r2"]
    assert resp.summary is None


def test_blank_explanation_and_summary():  # E3-31, E3-35
    resp = service(FakeLLM(result(("r1", 1, "   "), summary="  "))).recommend(prefs(top_k=1))
    assert resp.recommendations[0].explanation is None
    assert resp.summary is None


def test_invalid_output_retried_once_then_succeeds():  # E3-22, E3-24
    llm = FakeLLM(LLMInvalidOutput("bad", "invalid_json"), result(("r1", 1, "ok")))
    svc = service(llm)
    resp = svc.recommend(prefs(top_k=1))
    assert resp.source == "llm" and ids(resp) == ["r1"]
    assert len(llm.calls) == 2
    assert svc.last_stats.attempts == 2 and svc.last_stats.llm_error is None


def test_invalid_output_twice_falls_back():  # E3-36
    llm = FakeLLM(LLMInvalidOutput("bad", "length"), LLMInvalidOutput("bad", "length"))
    svc = service(llm)
    resp = svc.recommend(prefs())
    assert resp.source == "fallback" and ids(resp) == ["r0", "r1", "r2"]
    assert len(llm.calls) == 2
    assert svc.last_stats.llm_error == "length"


@pytest.mark.parametrize("kind", ["rate_limit", "timeout", "connection", "auth", "no_api_key"])
def test_unavailable_falls_back_without_retry(kind):  # E3-10..E3-15, E3-51
    llm = FakeLLM(LLMUnavailable("down", kind))
    resp = service(llm).recommend(prefs())
    assert resp.source == "fallback"
    assert all(r.explanation is None for r in resp.recommendations)
    assert len(llm.calls) == 1


def test_fallback_keeps_relaxation_notes():  # E3-52
    data = [restaurant("low1", "Low", tier="low", cost=200)] + \
           [restaurant(f"m{i}", f"M{i}", tier="medium") for i in range(6)]
    resp = service(FakeLLM(LLMUnavailable("down", "rate_limit")), data).recommend(prefs(budget="low"))
    assert resp.source == "fallback"
    assert resp.relaxed_constraints == ["Budget widened to include medium"]
    assert ids(resp)[0] == "low1"  # exact match ranked first


def test_empty_shortlist_skips_llm():  # E3-50
    llm = FakeLLM()
    data = rows() + [restaurant("i1", "Unknown Cost", location="Indiranagar", cost=None, tier=None)]
    resp = service(llm, data).recommend(prefs(location="Indiranagar"))  # nothing has a budget tier
    assert resp.recommendations == [] and resp.source == "none"
    assert resp.message == NO_MATCH_MESSAGE
    assert llm.calls == []


def test_unknown_location_raises():
    with pytest.raises(UnknownLocationError):
        service(FakeLLM()).recommend(prefs(location="Delhi"))


def test_notes_passed_through():
    resp = service(FakeLLM(result(("r1", 1, "ok")))).recommend(prefs(top_k=1, cuisines=["north indian", "martian"]))
    assert resp.notes == ["Ignored unknown cuisine: martian"]


def test_prompt_contains_shortlist_ids():
    llm = FakeLLM(result(("r1", 1, "ok")))
    service(llm).recommend(prefs(top_k=1))
    system, user = llm.calls[0]
    assert "JSON" in system and '"id":"c1"' in user and '"name":"R0"' in user
    assert "r0" not in user  # the model sees short codes, not real IDs


def test_short_codes_map_back_to_restaurants():
    # Rule-based order is r0, r1, r2, ... so c1 = r0, c3 = r2, c6 = r5.
    llm = FakeLLM(result(("c3", 1, "Third candidate."), (" C6 ", 2, "Sixth."), ("c1", 3, "First.")))
    svc = service(llm)
    resp = svc.recommend(prefs())
    assert ids(resp) == ["r2", "r5", "r0"]
    assert [r.explanation for r in resp.recommendations] == ["Third candidate.", "Sixth.", "First."]
    assert svc.last_stats.dropped_ids == [] and svc.last_stats.filled_slots == 0


def test_real_ids_still_accepted_and_bad_codes_dropped():
    llm = FakeLLM(result(("r4", 1, "Real id."), ("c99", 2, "No such candidate."), ("c2", 3, "Code.")))
    svc = service(llm)
    resp = svc.recommend(prefs())
    assert ids(resp)[:2] == ["r4", "r1"]
    assert svc.last_stats.dropped_ids == ["c99"] and svc.last_stats.filled_slots == 1


def test_missing_rating_and_cost_are_none():
    data = [restaurant("n", "New Place", rating=None, cost=None, tier="medium")]
    resp = service(FakeLLM(result(("n", 1, "New.")), ), data).recommend(prefs(top_k=1))
    item = resp.recommendations[0]
    assert item.rating is None and item.cost_for_two is None


def test_short_codes_in_text_become_names():
    # c1 = r0 ("R0"), c3 = r2 ("R2"); unknown codes and look-alike words stay as they are.
    llm = FakeLLM(result(("c3", 1, "Better than c1 for groups."), ("c1", 2, "Solid."),
                         summary="Top picks (c3, C1) beat c99; the c-suite would approve."))
    resp = service(llm).recommend(prefs(top_k=2))
    assert resp.recommendations[0].explanation == "Better than R0 for groups."
    assert resp.summary == "Top picks (R2, R0) beat c99; the c-suite would approve."
