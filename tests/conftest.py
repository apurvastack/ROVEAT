"""Shared test fixtures: a small hand-made restaurant dataset (never the real file)."""

import pandas as pd
import pytest

from core.repository import RestaurantRepository


@pytest.fixture(autouse=True)
def no_real_groq(monkeypatch):
    """E6-01: tests must never call the real Groq API. Tests that exercise core.llm
    inject a fake client; creating a real one fails loudly instead of spending tokens."""
    import groq

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to create a real Groq client; inject a fake LLM instead")

    monkeypatch.setattr(groq, "Groq", refuse)


@pytest.fixture(autouse=True)
def no_real_embedding_model(monkeypatch):
    """E6-02: tests never load the real embedding model (a download and a second of startup).
    Semantic-search tests use a fake embedder instead."""
    try:
        import fastembed
    except ImportError:
        return

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to load the real embedding model; use a fake embedder instead")

    monkeypatch.setattr(fastembed, "TextEmbedding", refuse)


def restaurant(rid, name, location="Koramangala 5th Block", cuisines=("north indian",),
               rating=4.0, votes=100, cost=500, tier="medium", tags=(), **extra):
    row = {
        "id": rid, "name": name, "location": location, "city": "Bangalore",
        "cuisines": list(cuisines), "rest_type": "Casual Dining", "rating": rating,
        "is_new": rating is None, "votes": votes, "cost_for_two": cost, "budget_tier": tier,
        "online_order": True, "book_table": False, "tags": list(tags),
        "listing_types": ["Delivery"], "areas": [location], "dish_liked": [],
        "review_snippets": [], "address": f"{rid} Main Road",
    }
    row.update(extra)
    return row


def make_repo(rows, low_max=300, medium_max=700) -> RestaurantRepository:
    return RestaurantRepository(pd.DataFrame(rows), low_max, medium_max)


@pytest.fixture
def sample_rows():
    return [
        restaurant("a1", "Alpha", cuisines=("north indian", "chinese"), rating=4.5, votes=2000),
        restaurant("a2", "Bravo", cuisines=("chinese",), rating=4.1, votes=300),
        restaurant("a3", "Charlie", cuisines=("italian",), rating=3.6, votes=50, cost=250, tier="low"),
        restaurant("a4", "Delta", cuisines=("italian", "pizza"), rating=None, votes=0, cost=900,
                   tier="high"),
        restaurant("a5", "Echo", location="Indiranagar", cuisines=("cafe",), rating=4.3, votes=800),
        restaurant("a6", "Foxtrot", cuisines=("south indian",), rating=4.0, votes=100, cost=None,
                   tier=None),
    ]


@pytest.fixture
def repo(sample_rows):
    return make_repo(sample_rows)
