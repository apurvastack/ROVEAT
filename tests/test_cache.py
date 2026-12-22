"""Tests for the response cache (Phase 7): core.cache and its use in the service and API."""

import threading

import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from core.cache import TTLCache, preferences_key
from core.config import Settings
from core.llm import LLMUnavailable
from core.models import UserPreferences
from core.service import RecommendationService
from tests.conftest import make_repo, restaurant
from tests.test_service import KORA, FakeLLM, result, rows


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def settings(**kw):
    base = dict(_env_file=None, groq_api_key="gsk_test", shortlist_size=15)
    base.update(kw)
    return Settings(**base)


def prefs(**kw):
    data = {"location": KORA, "budget": "medium", "top_k": 3}
    data.update(kw)
    return UserPreferences(**data)


# ---------------------------------------------------------------------------
# TTLCache
# ---------------------------------------------------------------------------

def test_get_and_put():
    cache = TTLCache(10, 60)
    assert cache.get("a") is None
    cache.put("a", 1)
    assert cache.get("a") == 1 and len(cache) == 1
    assert (cache.hits, cache.misses) == (1, 1)


def test_entries_expire():
    clock = Clock()
    cache = TTLCache(10, 60, clock=clock)
    cache.put("a", 1)
    clock.now = 59.9
    assert cache.get("a") == 1
    clock.now = 60
    assert cache.get("a") is None and len(cache) == 0  # expired entries are removed


def test_least_recently_used_is_dropped():
    cache = TTLCache(2, 60)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.get("a")  # "a" is now the most recently used
    cache.put("c", 3)
    assert cache.get("b") is None and cache.get("a") == 1 and cache.get("c") == 3


def test_put_again_refreshes_value_and_time():
    clock = Clock()
    cache = TTLCache(10, 60, clock=clock)
    cache.put("a", 1)
    clock.now = 50
    cache.put("a", 2)
    clock.now = 100
    assert cache.get("a") == 2


@pytest.mark.parametrize("size, ttl", [(0, 60), (10, 0)])
def test_zero_size_or_ttl_turns_cache_off(size, ttl):
    cache = TTLCache(size, ttl)
    cache.put("a", 1)
    assert not cache.enabled and cache.get("a") is None and len(cache) == 0


def test_clear():
    cache = TTLCache(10, 60)
    cache.put("a", 1)
    cache.get("a")
    cache.clear()
    assert len(cache) == 0 and (cache.hits, cache.misses) == (0, 0)


def test_concurrent_use():
    cache = TTLCache(50, 60)

    def work(n):
        for i in range(200):
            cache.put((n, i % 80), i)
            cache.get((n, (i * 7) % 80))

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(cache) == 50


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------

def test_key_ignores_trivial_differences():
    s = settings()
    a = prefs(location="Koramangala 5th Block", cuisines=["Chinese", "Thai"], min_rating=4.0,
              additional_preferences="Family friendly,  quick")
    b = prefs(location="  koramangala   5th block ", cuisines=["thai ", "chinese", "Chinese"], min_rating=4,
              additional_preferences="family friendly, quick ")
    assert preferences_key(a, s) == preferences_key(b, s)


@pytest.mark.parametrize("change", [
    dict(budget="high"), dict(cuisines=["thai"]), dict(min_rating=4.5), dict(top_k=4),
    dict(additional_preferences="date night"), dict(location="Indiranagar"),
])
def test_key_differs_for_different_preferences(change):
    s = settings()
    assert preferences_key(prefs(), s) != preferences_key(prefs(**change), s)


@pytest.mark.parametrize("change", [
    dict(llm_model="other/model"), dict(llm_temperature=0.7), dict(shortlist_size=10),
    dict(budget_low_max=250), dict(llm_reasoning_effort="high"), dict(llm_json_mode="json_object"),
])
def test_key_differs_when_settings_change_the_answer(change):
    assert preferences_key(prefs(), settings()) != preferences_key(prefs(), settings(**change))


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

def service(llm, **settings_kw):
    return RecommendationService(make_repo(rows()), llm=llm, settings=settings(**settings_kw))


def test_identical_search_uses_cache():
    llm = FakeLLM(result(("r5", 1, "Best fit."), ("r2", 2, "Close."), ("r7", 3, "Cheap.")))
    svc = service(llm)

    first, stats1 = svc.recommend_with_stats(prefs())
    second, stats2 = svc.recommend_with_stats(prefs(budget=" Medium "))  # same search, written differently

    assert len(llm.calls) == 1
    assert second == first and second.source == "llm"
    assert not stats1.cached and stats2.cached
    assert stats2.source == "llm" and stats2.shortlist_size == stats1.shortlist_size == 8
    assert stats2.model == "m" and stats2.prompt_tokens == 0  # no tokens spent on a hit
    assert svc.last_stats is stats2


def test_cached_response_cannot_be_changed_by_callers():
    svc = service(FakeLLM(result(("r5", 1, "Best fit."))))
    first = svc.recommend(prefs(top_k=1))
    first.recommendations[0].explanation = "tampered"
    first.recommendations.clear()
    second = svc.recommend(prefs(top_k=1))
    assert second.recommendations[0].explanation == "Best fit."
    second.recommendations[0].name = "also tampered"
    assert svc.recommend(prefs(top_k=1)).recommendations[0].name == "R5"


def test_fallback_is_not_cached():
    # First try is rate limited -> fallback. The same search again must ask the LLM again.
    llm = FakeLLM(LLMUnavailable("busy", "rate_limit"), result(("r3", 1, "Good.")))
    svc = service(llm)
    assert svc.recommend(prefs()).source == "fallback"
    assert svc.recommend(prefs()).source == "llm"
    assert len(llm.calls) == 2
    assert svc.recommend_with_stats(prefs())[1].cached  # and now it is cached


def test_empty_result_is_not_cached():
    # Indiranagar's only restaurant is rated 2.0, below any relaxed rating: empty shortlist.
    data = rows() + [restaurant("x1", "Low", location="Indiranagar", rating=2.0)]
    svc = RecommendationService(make_repo(data), llm=FakeLLM(), settings=settings())  # FakeLLM() fails if called
    empty = prefs(location="Indiranagar", min_rating=4.0)
    assert svc.recommend(empty).source == "none"
    _, stats = svc.recommend_with_stats(empty)
    assert not stats.cached and len(svc.cache) == 0


def test_different_searches_miss():
    llm = FakeLLM(result(("r1", 1, "a")), result(("r2", 1, "b")))
    svc = service(llm)
    assert svc.recommend(prefs(top_k=1)).recommendations[0].id == "r1"
    assert svc.recommend(prefs(top_k=1, additional_preferences="quiet")).recommendations[0].id == "r2"
    assert len(llm.calls) == 2 and len(svc.cache) == 2


def test_cache_can_be_turned_off():
    llm = FakeLLM(result(("r1", 1, "a")), result(("r1", 1, "a")))
    svc = service(llm, response_cache_size=0)
    svc.recommend(prefs(top_k=1))
    _, stats = svc.recommend_with_stats(prefs(top_k=1))
    assert len(llm.calls) == 2 and not stats.cached


def test_unknown_location_still_rejected():
    from core.filters import UnknownLocationError
    svc = service(FakeLLM())
    with pytest.raises(UnknownLocationError):
        svc.recommend(prefs(location="Delhi"))


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def test_api_reports_cache_hits(caplog):
    from tests.test_api import FakeLLM as ApiFakeLLM

    llm = ApiFakeLLM()
    s = settings()
    client = TestClient(create_app(service=RecommendationService(make_repo(rows()), llm=llm, settings=s),
                                   settings=s))
    body = {"location": KORA, "budget": "medium", "top_k": 2}

    caplog.set_level("INFO", logger="api")
    first = client.post("/recommendations", json=body)
    second = client.post("/recommendations", json=body)

    assert first.status_code == second.status_code == 200
    assert first.headers["X-Cache"] == "MISS" and second.headers["X-Cache"] == "HIT"
    assert first.json() == second.json() and llm.calls == 1
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("recommendations ")]
    assert " cached=False " in lines[0] and " cached=True " in lines[1]
