"""Tests for api.main with FastAPI's TestClient and a fake LLM (E4-xx in edge-case.md)."""

import json

import pytest
from fastapi.testclient import TestClient

from api.main import MAX_BODY_BYTES, create_app
from core.config import Settings
from core.llm import LLMResult, LLMUnavailable
from core.models import LLMRecommendation, LLMRecommendations
from core.repository import DatasetError
from core.service import RecommendationService
from tests.conftest import make_repo, restaurant

KORA = "Koramangala 5th Block"


def settings(**kw):
    base = dict(_env_file=None, groq_api_key="gsk_test", shortlist_size=15)
    base.update(kw)
    return Settings(**base)


class FakeLLM:
    available = True

    def __init__(self, outcome=None):
        self.outcome = outcome
        self.calls = 0

    def get_recommendations(self, system, user_message):
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        if self.outcome is not None:
            return self.outcome
        # Default: pick the first candidate id from the prompt.
        first = json.loads(user_message.split("<candidates>\n")[1].split("\n</candidates>")[0])[0]["id"]
        recs = LLMRecommendations(
            recommendations=[LLMRecommendation(restaurant_id=first, rank=1, explanation="Great fit.")],
            summary="One good pick.",
        )
        return LLMResult(recommendations=recs, model="fake-model", prompt_tokens=10,
                         completion_tokens=5, latency_s=0.01)


def rows():
    return [restaurant(f"r{i}", f"R{i}", votes=100 - i) for i in range(6)] + [
        restaurant("i1", "Indi", location="Indiranagar", cuisines=("cafe",), rating=4.4),
        restaurant("j1", "No Cost", location="Jakkur", cost=None, tier=None),  # can never match a budget
    ]


def client_for(llm=None, data=None, **settings_kw):
    s = settings(**settings_kw)
    svc = RecommendationService(make_repo(data or rows()), llm=llm or FakeLLM(), settings=s)
    return TestClient(create_app(service=svc, settings=s), raise_server_exceptions=False)


@pytest.fixture
def client():
    return client_for()


def body(**kw):
    data = {"location": KORA, "budget": "medium", "top_k": 3}
    data.update(kw)
    return data


# ---------------------------------------------------------------------------
# /health and /metadata
# ---------------------------------------------------------------------------

def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "restaurants": 8, "llm_configured": True,
                           "llm_model": "openai/gpt-oss-120b", "semantic_search": False}
    assert resp.headers["X-Request-ID"]


def test_metadata(client):
    resp = client.get("/metadata")
    assert resp.status_code == 200
    data = resp.json()
    assert data["locations"] == ["Indiranagar", "Jakkur", KORA]
    assert "cafe" in data["cuisines"]
    assert [t["tier"] for t in data["budget_tiers"]] == ["low", "medium", "high"]
    assert data["budget_tiers"][1]["label"] == "₹301 – ₹700 for two"
    assert data["restaurant_count"] == 8
    assert data["location_counts"] == {KORA: 6, "Indiranagar": 1, "Jakkur": 1}


def test_top_picks(client):
    resp = client.get("/top-picks", params={"limit": 2, "min_votes": 0})
    assert resp.status_code == 200
    picks = resp.json()
    assert [p["id"] for p in picks] == ["i1", "r0"]  # 4.4 first, then the 4.0 with most votes
    assert picks[0]["location"] == "Indiranagar"
    assert set(picks[0]) >= {"name", "cuisines", "rating", "votes", "cost_for_two", "rest_type", "dishes_liked"}


def test_top_picks_by_location_and_vote_floor(client):
    picks = client.get("/top-picks", params={"location": "indiranagar", "min_votes": 0}).json()
    assert [p["id"] for p in picks] == ["i1"]
    assert client.get("/top-picks", params={"min_votes": 101}).json() == []  # nobody has over 100 votes
    assert client.get("/top-picks", params={"limit": 0}).status_code == 422


def test_web_front_end_served(client):
    page = client.get("/")
    assert page.status_code == 200 and "ROVEAT" in page.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/styles.css").status_code == 200
    assert client.get("/assets/logo-mark.svg").status_code == 200
    assert client.get("/assets/nope.jpg").status_code == 404


# ---------------------------------------------------------------------------
# /recommendations
# ---------------------------------------------------------------------------

def test_recommendations_llm(client):
    resp = client.post("/recommendations", json=body())
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "llm"
    assert data["summary"] == "One good pick."
    assert len(data["recommendations"]) == 3
    first = data["recommendations"][0]
    assert first["rank"] == 1 and first["explanation"] == "Great fit."
    assert set(first) >= {"id", "name", "cuisines", "rating", "votes", "cost_for_two", "location"}
    assert data["recommendations"][1]["explanation"] is None  # filled from the shortlist


def test_llm_failure_returns_200_fallback():  # E4-05
    client = client_for(llm=FakeLLM(LLMUnavailable("down", "rate_limit")))
    resp = client.post("/recommendations", json=body())
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "fallback"
    assert all(r["explanation"] is None for r in data["recommendations"])


def test_no_match_returns_200_none(client):
    resp = client.post("/recommendations", json=body(location="Jakkur"))
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "none" and data["recommendations"] == [] and data["message"]


def test_unknown_location_is_422(client):  # E2-10
    resp = client.post("/recommendations", json=body(location="Delhi"))
    assert resp.status_code == 422
    detail = resp.json()["detail"][0]
    assert detail["type"] == "unknown_location"
    assert detail["loc"] == ["body", "location"]
    assert "Delhi" in detail["msg"] and detail["input"] == "Delhi"


@pytest.mark.parametrize(
    "payload",
    [
        {"budget": "medium"},                                   # missing location
        body(budget="cheap"),                                   # E2-13
        body(min_rating=6),                                     # E2-17
        body(top_k=0),                                          # E2-20
        body(additional_preferences="x" * 301),                 # E2-21
        body(cuisines=[1, 2]),
    ],
)
def test_invalid_input_is_422(client, payload):
    assert client.post("/recommendations", json=payload).status_code == 422


def test_invalid_json_is_422(client):  # E4-01
    resp = client.post("/recommendations", content=b"{not json", headers={"Content-Type": "application/json"})
    assert resp.status_code == 422


def test_unknown_fields_ignored(client):  # E2-23
    assert client.post("/recommendations", json=body(foo="bar")).status_code == 200


def test_wrong_method_and_route(client):  # E4-03, E4-04
    assert client.get("/recommendations").status_code == 405
    assert client.get("/nope").status_code == 404


def test_body_too_large(client):  # E4-13
    big = json.dumps(body(additional_preferences="x" * (MAX_BODY_BYTES + 10)))
    resp = client.post("/recommendations", content=big, headers={"Content-Type": "application/json"})
    assert resp.status_code == 413


def test_unexpected_error_is_generic_500():  # E4-06
    class BrokenLLM(FakeLLM):
        def get_recommendations(self, system, user_message):
            raise RuntimeError("secret internal detail")

    client = client_for(llm=BrokenLLM())
    resp = client.post("/recommendations", json=body())
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal server error"}
    assert "secret" not in resp.text


def test_request_id_echoed(client):
    resp = client.get("/health", headers={"X-Request-ID": "abc123"})
    assert resp.headers["X-Request-ID"] == "abc123"


def test_docs_available(client):  # Phase 4: endpoints visible in Swagger UI
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths) == {"/health", "/metadata", "/recommendations", "/top-picks"}


# ---------------------------------------------------------------------------
# Startup and CORS
# ---------------------------------------------------------------------------

def test_startup_fails_without_dataset(monkeypatch, tmp_path):  # E4-07
    monkeypatch.setenv("DATA_PATH", str(tmp_path / "missing.parquet"))
    from core.config import get_settings
    get_settings.cache_clear()
    try:
        app = create_app(settings=settings())
        with pytest.raises(DatasetError, match="build_dataset"):
            with TestClient(app):
                pass
    finally:
        get_settings.cache_clear()


def test_lifespan_keeps_injected_service(client):
    with client as c:  # runs startup
        assert c.get("/health").status_code == 200


def test_no_cors_by_default(client):  # E4-11
    resp = client.options("/metadata", headers={"Origin": "http://evil.example",
                                                "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in resp.headers


def test_cors_for_configured_origin():  # E4-11
    client = client_for(cors_origins="http://localhost:3000")
    resp = client.get("/metadata", headers={"Origin": "http://localhost:3000"})
    assert resp.headers["access-control-allow-origin"] == "http://localhost:3000"
    other = client.get("/metadata", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers


def test_request_log_has_required_fields(client, caplog):  # Phase 4 task 4, E4-10
    caplog.set_level("INFO", logger="api")
    long_text = "family friendly " * 15  # 240 chars, under the 300 limit
    client.post("/recommendations", json=body(additional_preferences=long_text, min_rating=4.5))
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("recommendations "))
    for part in ("prefs=", "'location': 'Koramangala 5th Block'", "shortlist=", "relaxed=",
                 "Minimum rating lowered", "tokens=10/5", "total_latency=", "source=llm"):
        assert part in line
    assert long_text not in line and "..." in line  # free text trimmed
    assert "gsk_test" not in line  # never log the API key
