"""Tests for the Streamlit UI: formatting helpers, the API client and the page (E5-xx).

The API client is tested against the real FastAPI app through TestClient (fake LLM),
and the page with Streamlit's AppTest, so nothing touches the network.
"""

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.main import create_app
from core.config import Settings
from core.llm import LLMUnavailable
from core.service import RecommendationService
from tests.conftest import make_repo, restaurant
from tests.test_api import FakeLLM
from ui import api_client as api_client_module
from ui.api_client import ApiClient, ApiError
from ui.formatting import (
    budget_option_label,
    cuisine_tags,
    escape_md,
    format_cost,
    format_inr,
    format_rating,
    truncate,
)

KORA = "Koramangala 5th Block"
APP_PATH = Path(__file__).resolve().parent.parent / "ui" / "app.py"


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "amount, expected",
    [(0, "₹0"), (300, "₹300"), (1200, "₹1,200"), (60000, "₹60,000"), (120000, "₹1,20,000"),
     (12345678, "₹1,23,45,678"), (None, "")],
)
def test_format_inr(amount, expected):  # E5-15
    assert format_inr(amount) == expected


def test_format_cost():  # E5-11
    assert format_cost(1200) == "₹1,200 for two"
    assert format_cost(None) == "Cost not available"


def test_format_rating():  # E5-10
    assert format_rating(4.3, 4709) == "★ 4.3 (4,709 votes)"
    assert format_rating(4.0, 1) == "★ 4.0 (1 vote)"
    assert format_rating(None, 0) == "New · not rated yet"


def test_cuisine_tags():  # E5-12
    assert cuisine_tags(["north indian", "chinese"]) == "North Indian · Chinese"
    assert cuisine_tags([f"c{i}" for i in range(8)]).endswith("· +3 more")
    assert cuisine_tags([]) == "Cuisine not listed"


def test_escape_md():  # E5-13
    assert escape_md("*Bold* _x_ [link](http://a) # $5 <script>") == \
        r"\*Bold\* \_x\_ \[link\]\(http://a\) \# \$5 \<script\>"
    assert escape_md(None) == ""


def test_truncate():  # E5-12
    assert truncate("short") == "short"
    out = truncate("word " * 200, 50)
    assert out.endswith("…") and len(out) <= 51
    assert truncate(None) == ""


def test_budget_option_label():
    assert budget_option_label({"tier": "medium", "label": "₹301 – ₹700 for two"}) == "Medium · ₹301 – ₹700 for two"


# ---------------------------------------------------------------------------
# API client against the real FastAPI app (fake LLM)
# ---------------------------------------------------------------------------

def rows():
    return [restaurant(f"r{i}", f"R{i}", votes=100 - i) for i in range(6)] + [
        restaurant("j1", "No Cost", location="Jakkur", cost=None, tier=None),
    ]


def api_client(llm=None) -> ApiClient:
    s = Settings(_env_file=None, groq_api_key="gsk_test")
    svc = RecommendationService(make_repo(rows()), llm=llm or FakeLLM(), settings=s)
    test_client = TestClient(create_app(service=svc, settings=s), raise_server_exceptions=False)
    return ApiClient("http://testserver", client=test_client)


def test_client_metadata_and_health():
    c = api_client()
    assert c.metadata()["locations"] == ["Jakkur", KORA]
    assert c.health()["status"] == "ok"


def test_client_recommend():
    resp = api_client().recommend({"location": KORA, "budget": "medium", "top_k": 3})
    assert resp["source"] == "llm" and len(resp["recommendations"]) == 3


def test_client_fallback():
    resp = api_client(FakeLLM(LLMUnavailable("down", "rate_limit"))).recommend(
        {"location": KORA, "budget": "medium"})
    assert resp["source"] == "fallback"


def test_client_unknown_location_message():
    with pytest.raises(ApiError) as err:
        api_client().recommend({"location": "Delhi", "budget": "low"})
    assert err.value.kind == "invalid"
    assert "Unknown location 'Delhi'" in err.value.details[0]


def test_client_validation_messages():
    with pytest.raises(ApiError) as err:
        api_client().recommend({"location": KORA, "budget": "cheap", "min_rating": 9})
    fields = " ".join(err.value.details)
    assert "budget" in fields and "min_rating" in fields


def mock_client(handler) -> ApiClient:
    return ApiClient("http://api", client=httpx.Client(base_url="http://api",
                                                         transport=httpx.MockTransport(handler)))


def test_client_connection_refused():  # E5-01
    def handler(request):
        raise httpx.ConnectError("refused", request=request)
    with pytest.raises(ApiError) as err:
        mock_client(handler).metadata()
    assert err.value.kind == "unavailable" and "uvicorn" in err.value.message


def test_client_timeout():  # E5-06
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)
    with pytest.raises(ApiError) as err:
        mock_client(handler).recommend({})
    assert err.value.kind == "timeout"


@pytest.mark.parametrize("status, kind", [(500, "server"), (503, "server"), (413, "invalid")])
def test_client_http_errors(status, kind):
    with pytest.raises(ApiError) as err:
        mock_client(lambda r: httpx.Response(status, json={"detail": "x"})).metadata()
    assert err.value.kind == kind


def test_client_non_json_response():
    with pytest.raises(ApiError) as err:
        mock_client(lambda r: httpx.Response(200, text="<html>")).metadata()
    assert err.value.kind == "server"


# ---------------------------------------------------------------------------
# The page (Streamlit AppTest, API client methods patched)
# ---------------------------------------------------------------------------

META = {
    "locations": ["BTM", KORA],
    "cuisines": ["chinese", "italian"],
    "budget_tiers": [
        {"tier": "low", "min_cost": None, "max_cost": 300, "label": "up to ₹300 for two"},
        {"tier": "medium", "min_cost": 301, "max_cost": 700, "label": "₹301 – ₹700 for two"},
        {"tier": "high", "min_cost": 701, "max_cost": None, "label": "above ₹700 for two"},
    ],
    "min_rating": 1.8, "max_rating": 4.9, "restaurant_count": 12440,
}
HEALTH = {"status": "ok", "restaurants": 12440, "llm_configured": True, "llm_model": "openai/gpt-oss-120b"}


def item(rank, name, explanation="Great fit.", rating=4.3, cost=600):
    return {"rank": rank, "id": f"id{rank}", "name": name, "cuisines": ["italian", "cafe"],
            "rating": rating, "votes": 4709, "cost_for_two": cost, "location": KORA,
            "explanation": explanation}


@pytest.fixture
def page(monkeypatch):
    """Returns a function that runs the app with patched API responses."""
    import streamlit as st

    def run(metadata=META, recommend=None, health=HEALTH):
        st.cache_data.clear()
        st.cache_resource.clear()
        calls = []

        def fake_metadata(self):
            if isinstance(metadata, Exception):
                raise metadata
            return metadata

        def fake_recommend(self, prefs):
            calls.append(prefs)
            if isinstance(recommend, Exception):
                raise recommend
            return recommend

        monkeypatch.setattr(api_client_module.ApiClient, "metadata", fake_metadata)
        monkeypatch.setattr(api_client_module.ApiClient, "health", lambda self: health)
        monkeypatch.setattr(api_client_module.ApiClient, "recommend", fake_recommend)
        at = AppTest.from_file(str(APP_PATH), default_timeout=30)
        at.run()
        return at, calls

    return run


def texts(elements):
    return " ".join(str(e.value) for e in elements)


def submit(at, location=KORA):
    if location:
        at.selectbox[0].set_value(location)
    at.button[0].click()
    return at.run()


def test_page_loads_form(page):
    at, _ = page()
    assert not at.exception
    assert at.selectbox[0].options == ["BTM", KORA]
    assert at.selectbox[0].value is None
    assert at.radio[0].value == "medium"
    assert "12,440 restaurants" in texts(at.sidebar.markdown)


def test_page_api_down(page):  # E5-01
    at, _ = page(metadata=ApiError("Can't reach the recommendation API at x.", "unavailable"))
    assert "Can't reach" in texts(at.error)
    assert at.button[0].label == "Try again"
    assert len(at.selectbox) == 0


def test_page_empty_metadata(page):  # E5-03
    at, _ = page(metadata={**META, "locations": []})
    assert "no restaurant data" in texts(at.warning)


def test_page_requires_location(page):  # E5-04
    at, calls = page(recommend={"recommendations": [], "source": "none"})
    submit(at, location=None)
    assert "choose a location" in texts(at.warning)
    assert calls == []


def test_page_shows_llm_results(page):
    resp = {"recommendations": [item(1, "Onesta"), item(2, "Glen's *Bake* House", explanation=None)],
            "summary": "Two good picks.", "relaxed_constraints": [], "notes": [], "message": None,
            "source": "llm"}
    at, calls = page(recommend=resp)
    at.slider[1].set_value(5)
    submit(at)
    assert not at.exception
    assert calls[0]["location"] == KORA and calls[0]["budget"] == "medium" and calls[0]["top_k"] == 5
    md = texts(at.markdown)
    assert "1\\. Onesta" in md or "1. Onesta" in md
    assert "Glen's \\*Bake\\* House" in md           # E5-13: escaped, not bold
    assert "Two good picks" in md
    assert "★ 4\\.3" in md and "₹600 for two" in md
    assert "Italian · Cafe" in texts(at.caption)      # cuisine tags on each card
    assert "Great fit" in md                          # AI explanation
    assert "Only 2 matches found" in texts(at.caption)  # E5-14
    assert "no AI explanation" in texts(at.caption)


def test_page_fallback_warning(page):  # E5-08
    resp = {"recommendations": [item(1, "Onesta", explanation=None)], "summary": None,
            "relaxed_constraints": [], "notes": [], "message": None, "source": "fallback"}
    at, _ = page(recommend=resp)
    submit(at)
    assert "AI explanations are unavailable" in texts(at.warning)
    assert "no AI explanation" not in texts(at.caption)  # banner already explains it


def test_page_relaxed_and_notes(page):  # E5-09
    resp = {"recommendations": [item(1, "Onesta")], "summary": None,
            "relaxed_constraints": ["Minimum rating lowered from 4.5 to 4.0"],
            "notes": ["Ignored unknown cuisine: martian"], "message": None, "source": "llm"}
    at, _ = page(recommend=resp)
    submit(at)
    assert "Minimum rating lowered from 4\\.5 to 4\\.0" in texts(at.info)
    assert "martian" in texts(at.caption)


def test_page_empty_result(page):  # E5-07
    resp = {"recommendations": [], "summary": None, "relaxed_constraints": [], "notes": [],
            "message": "No restaurants match these preferences.", "source": "none"}
    at, _ = page(recommend=resp)
    submit(at)
    assert "No restaurants match" in texts(at.info)
    assert "Lower the minimum rating" in texts(at.markdown)


def test_page_missing_rating_and_cost(page):  # E5-10, E5-11
    resp = {"recommendations": [item(1, "New Place", rating=None, cost=None)], "summary": None,
            "relaxed_constraints": [], "notes": [], "message": None, "source": "llm"}
    at, _ = page(recommend=resp)
    submit(at)
    md = texts(at.markdown)
    assert "None" not in md
    assert "not rated yet" in md and "Cost not available" in md


def test_page_api_error_keeps_form(page):  # E5-02
    at, _ = page(recommend=ApiError("Can't reach the recommendation API.", "unavailable"))
    submit(at)
    assert "Can't reach" in texts(at.error)
    assert at.selectbox[0].value == KORA  # input kept


def test_page_validation_error_details(page):
    at, _ = page(recommend=ApiError("Some preferences aren't valid.", "invalid",
                                    ["Unknown location 'X'."]))
    submit(at)
    assert "aren't valid" in texts(at.error)
    assert "Unknown location" in texts(at.caption)
