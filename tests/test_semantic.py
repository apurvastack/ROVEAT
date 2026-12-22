"""Tests for semantic search (Phase 7) with a fake embedder: no model is downloaded or loaded."""

import logging
import re
import zlib

import numpy as np
import pytest

from core.cache import preferences_key
from core.config import Settings
from core.filters import build_shortlist, pre_rank
from core.models import UserPreferences
from core.semantic import (
    MAX_DISHES,
    MAX_PROFILE_CHARS,
    PROFILE_VERSION,
    EmbeddingsError,
    SemanticIndex,
    SemanticSearch,
    build_index,
    load_semantic_search,
    profile_text,
    query_prefix_for,
    review_texts,
)
from core.service import RecommendationService
from tests.conftest import make_repo, restaurant
from tests.test_service import FakeLLM, result

KORA = "Koramangala 5th Block"


class FakeEmbedder:
    """Bag of words hashed into a vector: texts sharing words are similar."""

    model_name = "fake/bag-of-words"

    def __init__(self, dim: int = 512, fail: bool = False):
        self.dim = dim
        self.fail = fail
        self.query_calls = 0

    def _vector(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for word in re.findall(r"[a-z]+", text.lower()):
            v[zlib.crc32(word.encode()) % self.dim] += 1
        return v

    def embed_documents(self, texts):
        return np.vstack([self._vector(t) for t in texts]) if texts else np.zeros((0, self.dim), np.float32)

    def embed_query(self, text):
        self.query_calls += 1
        if self.fail:
            raise RuntimeError("model broke")
        return self._vector(text)


def rows():
    """Popular places first; the quiet work cafe and the rooftop bar are the least popular."""
    data = [restaurant(f"p{i}", f"Popular {i}", rating=4.5, votes=5000 - i * 100,
                       review_snippets=["Great biryani and fast delivery."]) for i in range(6)]
    data += [
        restaurant("quiet", "Quiet Cafe", rating=4.0, votes=40, rest_type="Cafe", cuisines=("cafe",),
                   review_snippets=["Calm peaceful cafe, perfect place to work on a laptop.",
                                    "Good coffee."]),
        restaurant("roof", "Sky Bar", rating=4.1, votes=60, rest_type="Bar",
                   review_snippets=["Rooftop seating with live music every weekend."]),
        restaurant("bare", "No Reviews", rating=4.2, votes=30),
    ]
    return data


@pytest.fixture
def repo():
    return make_repo(rows())


@pytest.fixture
def semantic(repo):
    embedder = FakeEmbedder()
    return SemanticSearch(build_index(repo, embedder), embedder)


def prefs(**kw):
    data = {"location": KORA, "budget": "medium", "top_k": 3}
    data.update(kw)
    return UserPreferences(**data)


def settings(tmp_path, **kw):
    base = dict(_env_file=None, groq_api_key="gsk_test", embedding_model=FakeEmbedder.model_name,
                embeddings_path=tmp_path / "embeddings.npz")
    base.update(kw)
    return Settings(**base)


# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

def test_profile_text_describes_the_restaurant():
    row = restaurant("x", "Hatti Kaapi", rest_type="Quick Bites", cuisines=("south indian", "beverages"),
                     dish_liked=[f"dish{i}" for i in range(12)], tags=("quick_service", "family_friendly"),
                     listing_types=["Delivery", "Dine-out"], review_snippets=["Lovely filter coffee."])
    text = profile_text(row)
    assert text.startswith("Hatti Kaapi. Quick Bites. Cuisines: south indian, beverages")
    assert f"dish{MAX_DISHES - 1}" in text and f"dish{MAX_DISHES}" not in text
    assert "Known for: quick service, family friendly" in text
    assert "Listed under: Delivery, Dine-out" in text
    assert "filter coffee" not in text  # reviews are embedded separately
    assert "Koramangala" not in text and "500" not in text  # no location or cost


def test_profile_text_handles_missing_fields_and_long_text():
    assert profile_text({"name": "Bare"}) == "Bare"
    assert profile_text({"name": "A", "cuisines": np.array(["thai"]), "tags": None,
                         "dish_liked": float("nan")}) == "A. Cuisines: thai"
    long = profile_text({"name": "Long", "listing_types": ["word " * 400]})
    assert len(long) <= MAX_PROFILE_CHARS and not long.endswith(" ")


def test_review_texts():
    assert review_texts({"review_snippets": ["  Good   food. ", "", None, "Nice."]}) == ["Good food.", "Nice."]
    assert review_texts({}) == []


def test_query_prefix_only_for_bge_v15():
    assert query_prefix_for("BAAI/bge-small-en-v1.5").startswith("Represent this sentence")
    assert query_prefix_for("sentence-transformers/all-MiniLM-L6-v2") == ""


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------

def test_build_index_groups_vectors_by_restaurant(repo):
    index = build_index(repo, FakeEmbedder())
    assert index.ids == list(repo.df["id"])
    pos = {rid: index.position(rid) for rid in ("p0", "quiet", "bare")}
    assert index.counts[pos["quiet"]] == 3  # profile + 2 reviews
    assert index.counts[pos["bare"]] == 1   # profile only
    assert len(index.vectors) == int(index.counts.sum())
    assert np.allclose(np.linalg.norm(index.vectors, axis=1), 1.0)


def test_best_scores_use_the_best_matching_text(repo):
    embedder = FakeEmbedder()
    index = build_index(repo, embedder)
    query = embedder.embed_query("place to work on a laptop")
    query = query / np.linalg.norm(query)
    scores = index.best_scores(query, [index.position("quiet"), index.position("p0")])
    assert scores[0] > 0.4 and scores[0] > scores[1]
    assert len(index.best_scores(query, [])) == 0


def test_save_and_load(tmp_path, repo):
    index = build_index(repo, FakeEmbedder())
    path = tmp_path / "sub" / "embeddings.npz"
    index.save(path)
    loaded = SemanticIndex.load(path)
    assert loaded.ids == index.ids and loaded.model_name == FakeEmbedder.model_name
    assert list(loaded.counts) == list(index.counts) and loaded.profile_version == PROFILE_VERSION
    assert np.allclose(loaded.vectors, index.vectors, atol=2e-3)  # stored as float16
    assert [p.name for p in path.parent.iterdir()] == ["embeddings.npz"]  # no temp file left


def test_load_errors(tmp_path):
    with pytest.raises(EmbeddingsError, match="not found.*build_embeddings"):
        SemanticIndex.load(tmp_path / "missing.npz")

    corrupt = tmp_path / "corrupt.npz"
    corrupt.write_bytes(b"not a zip file")
    with pytest.raises(EmbeddingsError, match="Could not read"):
        SemanticIndex.load(corrupt)

    old = tmp_path / "old.npz"  # version 1: one vector per restaurant, no counts
    np.savez(old, ids=np.array(["a"], dtype=object), vectors=np.ones((1, 4)), model_name=np.array("m"),
             profile_version=np.array(1))
    with pytest.raises(EmbeddingsError, match="older format"):
        SemanticIndex.load(old)


def test_index_validation():
    with pytest.raises(EmbeddingsError, match="add up"):
        SemanticIndex(ids=["a"], vectors=np.ones((2, 4)), counts=[1], model_name="m")
    with pytest.raises(EmbeddingsError, match="at least one"):
        SemanticIndex(ids=["a", "b"], vectors=np.ones((1, 4)), counts=[1, 0], model_name="m")


def test_check_matches(repo):
    index = build_index(repo, FakeEmbedder())
    index.check_matches(list(repo.df["id"]), FakeEmbedder.model_name)  # fine
    with pytest.raises(EmbeddingsError, match="built with"):
        index.check_matches(list(repo.df["id"]), "other/model")
    with pytest.raises(EmbeddingsError, match="don't match the dataset"):
        index.check_matches(list(repo.df["id"]) + ["new"], FakeEmbedder.model_name)


# ---------------------------------------------------------------------------
# SemanticSearch
# ---------------------------------------------------------------------------

def test_similarities_aligned_with_ids(semantic):
    ids = ["p0", "roof", "quiet"]
    sims = semantic.similarities("rooftop live music", ids)
    assert sims.shape == (3,) and int(np.argmax(sims)) == 1
    sims = semantic.similarities("quiet place to work, laptop", ids)
    assert int(np.argmax(sims)) == 2


def test_similarities_blank_or_no_ids(semantic):
    assert semantic.similarities("   ", ["p0"]) is None
    assert semantic.similarities("rooftop", []) is None


def test_query_embeddings_are_cached(semantic):
    semantic.similarities("Rooftop  live music", ["p0"])
    semantic.similarities("rooftop live music ", ["roof"])
    assert semantic.embedder.query_calls == 1


def test_unknown_id_gets_lowest_score(semantic):
    sims = semantic.similarities("rooftop live music", ["roof", "ghost", "p0"])
    assert sims[1] == pytest.approx(min(sims[0], sims[2]))


def test_embedding_failure_returns_none(repo, caplog):
    embedder = FakeEmbedder(fail=True)
    search = SemanticSearch(build_index(repo, FakeEmbedder()), embedder)
    with caplog.at_level(logging.WARNING, logger="core.semantic"):
        assert search.similarities("rooftop", ["roof"]) is None
    assert "could not embed" in caplog.text


# ---------------------------------------------------------------------------
# load_semantic_search
# ---------------------------------------------------------------------------

def test_load_when_turned_off(tmp_path, repo):
    embedder = FakeEmbedder()
    assert load_semantic_search(settings(tmp_path, semantic_search=False), repo, embedder) is None
    assert embedder.query_calls == 0


def test_load_without_file(tmp_path, repo, caplog):
    with caplog.at_level(logging.WARNING, logger="core.semantic"):
        assert load_semantic_search(settings(tmp_path), repo, FakeEmbedder()) is None
    assert "not found" in caplog.text and "rating and votes" in caplog.text


def test_load_success(tmp_path, repo):
    s = settings(tmp_path)
    build_index(repo, FakeEmbedder()).save(s.resolved_embeddings_path)
    search = load_semantic_search(s, repo, FakeEmbedder())
    assert isinstance(search, SemanticSearch) and len(search.index) == len(repo.df)


@pytest.mark.parametrize("problem", ["model", "dataset", "dimensions", "broken_embedder"])
def test_load_refuses_mismatches(tmp_path, repo, caplog, problem):
    s = settings(tmp_path)
    build_index(repo, FakeEmbedder()).save(s.resolved_embeddings_path)
    embedder = FakeEmbedder()
    if problem == "model":
        s = settings(tmp_path, embedding_model="other/model")
    elif problem == "dataset":
        repo = make_repo(rows() + [restaurant("new", "New Place")])
    elif problem == "dimensions":
        embedder = FakeEmbedder(dim=64)
    else:
        embedder = FakeEmbedder(fail=True)
    with caplog.at_level(logging.WARNING, logger="core.semantic"):
        assert load_semantic_search(s, repo, embedder) is None
    assert "Semantic search is off" in caplog.text


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------

def frame(repo, ids):
    return repo.df.set_index("id", drop=False).loc[ids].reset_index(drop=True)


def test_pre_rank_without_similarity_is_unchanged(repo):
    df = frame(repo, ["quiet", "p0", "roof"])
    plain = pre_rank(df, set())
    assert list(plain["id"]) == ["p0", "roof", "quiet"]
    assert "similarity" not in plain
    assert list(pre_rank(df, set(), [0.1, 0.9, 0.5], semantic_weight=0)["id"]) == list(plain["id"])


def test_similarity_boost_counts_only_clear_gains():
    from core.filters import SIMILARITY_SPAN, similarity_boost
    sims = np.array([0.40, 0.41, 0.42, 0.42 + SIMILARITY_SPAN / 2, 0.42 + 2 * SIMILARITY_SPAN])
    boost = similarity_boost(sims)
    assert list(boost[:3]) == [0, 0, 0]           # at or below the median: no boost, no penalty
    assert boost[3] == pytest.approx(0.5) and boost[4] == 1.0


def test_pre_rank_blends_similarity(repo):
    df = frame(repo, ["p0", "p1", "p2", "quiet"])
    # Realistic values: the popular places score about the same; the quiet cafe clearly matches.
    sim = [0.44, 0.46, 0.45, 0.62]
    order = list(pre_rank(df, set(), sim, 0.5)["id"])
    # From last to third, despite 40 votes against 5,000: at weight 0.5 a perfect match with the
    # lowest popularity ties the most popular non-match, but doesn't beat it on that alone.
    assert order.index("quiet") == 2
    assert list(pre_rank(df, set(), sim, 0.7)["id"])[0] == "quiet"
    assert list(pre_rank(df, set(), sim, 0.1)["id"])[-1] == "quiet"  # low weight: popularity wins
    ranked = pre_rank(df, set(), sim, 0.5).set_index("id")
    assert ranked["score"].between(0, 1).all() and ranked.loc["quiet", "similarity"] == 0.62
    # Places that don't really match move very little: at most a small nudge between near-ties.
    popular = ranked.loc[["p0", "p1", "p2"], "score"]
    assert popular.max() - popular.min() < 0.05


def test_pre_rank_equal_similarity_keeps_popularity_order(repo):
    df = frame(repo, ["quiet", "p1", "p0"])
    assert list(pre_rank(df, set(), [0.4, 0.4, 0.4], 0.5)["id"]) == ["p0", "p1", "quiet"]


def test_pre_rank_rejects_wrong_length(repo):
    with pytest.raises(ValueError, match="similarity values"):
        pre_rank(frame(repo, ["p0", "p1"]), set(), [0.1], 0.5)


def test_shortlist_brings_in_matching_places(repo, semantic):
    p = prefs(additional_preferences="quiet place to work on a laptop")
    plain = build_shortlist(repo, p, shortlist_size=4)
    assert "quiet" not in set(plain.restaurants["id"]) and not plain.semantic_used

    smart = build_shortlist(repo, p, shortlist_size=4, semantic=semantic, semantic_weight=0.5)
    assert smart.semantic_used and smart.restaurants["id"].iloc[0] == "quiet"
    assert len(smart.restaurants) == 4


def test_shortlist_without_free_text_skips_semantic(repo, semantic):
    result = build_shortlist(repo, prefs(), shortlist_size=4, semantic=semantic)
    assert not result.semantic_used and semantic.embedder.query_calls == 0
    assert list(result.restaurants["id"]) == ["p0", "p1", "p2", "p3"]


def test_shortlist_weight_zero_skips_semantic(repo, semantic):
    result = build_shortlist(repo, prefs(additional_preferences="rooftop"), 4, semantic=semantic,
                             semantic_weight=0)
    assert not result.semantic_used and semantic.embedder.query_calls == 0


def test_exact_matches_stay_first_with_semantic():
    # Only 3 places match 4.4+, so the rating is lowered; the rooftop bar (4.1) only matches after that.
    data = rows()[:3] + [restaurant("roof", "Sky Bar", rating=4.1, votes=60,
                                    review_snippets=["Rooftop with live music."]),
                         restaurant("low", "Other", rating=4.0, votes=10)]
    repo = make_repo(data)
    embedder = FakeEmbedder()
    search = SemanticSearch(build_index(repo, embedder), embedder)
    result = build_shortlist(repo, prefs(min_rating=4.4, additional_preferences="rooftop live music"),
                             semantic=search)
    assert result.relaxed_constraints and result.semantic_used
    assert list(result.restaurants["id"][:3]) == ["p0", "p1", "p2"]  # exact matches first
    assert result.restaurants["id"].iloc[3] == "roof"                 # then the best relaxed match


def test_semantic_failure_falls_back_to_popularity(repo):
    search = SemanticSearch(build_index(repo, FakeEmbedder()), FakeEmbedder(fail=True))
    result = build_shortlist(repo, prefs(additional_preferences="quiet work"), 4, semantic=search)
    assert not result.semantic_used and list(result.restaurants["id"]) == ["p0", "p1", "p2", "p3"]


# ---------------------------------------------------------------------------
# Service and cache
# ---------------------------------------------------------------------------

def test_service_sends_semantic_shortlist_to_llm(tmp_path, repo, semantic):
    llm = FakeLLM(result(("quiet", 1, "Calm, good for work.")))
    svc = RecommendationService(repo, llm=llm, settings=settings(tmp_path, shortlist_size=4), semantic=semantic)
    response, stats = svc.recommend_with_stats(prefs(top_k=1, additional_preferences="quiet place to work"))
    assert stats.semantic and response.recommendations[0].id == "quiet"
    assert '"Quiet Cafe"' in llm.calls[0][1].split("<candidates>")[1]  # the LLM saw it


def test_service_without_semantic(tmp_path, repo):
    llm = FakeLLM(result(("p0", 1, "Popular.")))
    svc = RecommendationService(repo, llm=llm, settings=settings(tmp_path, shortlist_size=4))
    _, stats = svc.recommend_with_stats(prefs(top_k=1, additional_preferences="quiet place to work"))
    assert not stats.semantic and "Quiet Cafe" not in llm.calls[0][1].split("<candidates>")[1]


@pytest.mark.parametrize("change", [dict(semantic_search=False), dict(semantic_weight=0.2),
                                    dict(embedding_model="other/model")])
def test_cache_key_includes_semantic_settings(tmp_path, change):
    p = prefs(additional_preferences="rooftop")
    assert preferences_key(p, settings(tmp_path)) != preferences_key(p, settings(tmp_path, **change))
