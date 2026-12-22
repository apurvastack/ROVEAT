"""Tests for core.filters (E2-30..E2-58 in edge-case.md). Hand-made data only."""

import math

import pytest

from core.filters import (
    Constraints,
    UnknownLocationError,
    apply_filters,
    build_shortlist,
    match_tags,
    pre_rank,
)
from core.models import UserPreferences
from tests.conftest import make_repo, restaurant

KORA = "Koramangala 5th Block"


def prefs(**overrides):
    data = {"location": KORA, "budget": "medium"}
    data.update(overrides)
    return UserPreferences(**data)


def ids(df):
    return df["id"].tolist()


# ---------------------------------------------------------------------------
# apply_filters
# ---------------------------------------------------------------------------

def test_location_and_budget(repo):
    out = apply_filters(repo.df, Constraints(location=KORA, budgets=("medium",)))
    assert sorted(ids(out)) == ["a1", "a2"]


def test_unknown_cost_never_matches_a_budget(repo):  # E2-31
    for tiers in [("low",), ("medium",), ("high",), ("low", "medium", "high")]:
        assert "a6" not in ids(apply_filters(repo.df, Constraints(location=KORA, budgets=tiers)))


def test_cuisine_any_of(repo):  # E2-34
    c = Constraints(location=KORA, budgets=("low", "medium", "high"), cuisines=("italian", "chinese"))
    assert sorted(ids(apply_filters(repo.df, c))) == ["a1", "a2", "a3", "a4"]


def test_no_cuisine_means_all(repo):  # E2-15
    c = Constraints(location=KORA, budgets=("low", "medium", "high"))
    assert len(apply_filters(repo.df, c)) == 4


def test_cuisine_exact_match_only(repo):  # E2-35
    c = Constraints(location=KORA, budgets=("medium",), cuisines=("indian",))
    assert apply_filters(repo.df, c).empty


def test_unrated_excluded_when_min_rating_set(repo):  # E2-30
    c = Constraints(location=KORA, budgets=("high",), min_rating=1.0)
    assert apply_filters(repo.df, c).empty


def test_unrated_included_when_min_rating_zero(repo):  # E2-18
    c = Constraints(location=KORA, budgets=("high",), min_rating=0)
    assert ids(apply_filters(repo.df, c)) == ["a4"]


def test_rating_boundary_inclusive(repo):  # E2-32
    c = Constraints(location=KORA, budgets=("medium",), min_rating=4.1)
    assert sorted(ids(apply_filters(repo.df, c))) == ["a1", "a2"]


def test_float_noise_in_min_rating(repo):  # E2-33
    c = Constraints(location=KORA, budgets=("medium",), min_rating=4.0999999)
    assert sorted(ids(apply_filters(repo.df, c))) == ["a1", "a2"]


# ---------------------------------------------------------------------------
# match_tags
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("family-friendly, quick service", {"family_friendly", "quick_service"}),
        ("good for KIDS", {"family_friendly"}),
        ("want to book a table", {"table_booking"}),
        ("craft beer and cocktails", {"bar"}),
        ("great barbecue", set()),               # whole words only
        ("comfortable seating", set()),          # 'table' inside another word
        ("ice cream after dinner", {"desserts"}),
        ("", set()),                             # E2-44
        ("   ", set()),
        ("romantic date night", set()),          # no known tag; text still goes to the LLM
    ],
)
def test_match_tags(text, expected):
    assert match_tags(text) == expected


# ---------------------------------------------------------------------------
# pre_rank
# ---------------------------------------------------------------------------

def frame(rows):
    return make_repo(rows).df


def test_score_formula():
    df = frame([restaurant("x", "X", rating=4.0, votes=99, tags=["family_friendly", "bar"])])
    out = pre_rank(df, {"family_friendly", "bar", "cafe"})
    assert out["score"].iloc[0] == pytest.approx(4.0 * math.log(100) + 0.5 * 2)


def test_zero_votes_scores_only_tags():  # E2-40
    df = frame([restaurant("x", "X", rating=4.9, votes=0, tags=["cafe"])])
    assert pre_rank(df, {"cafe"})["score"].iloc[0] == pytest.approx(0.5)


def test_missing_rating_does_not_crash():  # E2-41
    df = frame([restaurant("x", "X", rating=None, votes=500)])
    assert pre_rank(df, set())["score"].iloc[0] == 0


def test_ties_are_stable():  # E2-42
    df = frame([
        restaurant("b", "Same", rating=4.0, votes=100),
        restaurant("a", "Same", rating=4.0, votes=100),
        restaurant("c", "Another", rating=4.0, votes=100),
    ])
    assert ids(pre_rank(df, set())) == ["c", "a", "b"]
    assert ids(pre_rank(df.iloc[::-1], set())) == ["c", "a", "b"]


def test_votes_outweigh_tiny_samples():  # E2-43
    df = frame([
        restaurant("few", "Few Votes", rating=4.9, votes=3),
        restaurant("many", "Many Votes", rating=4.2, votes=5000),
    ])
    assert ids(pre_rank(df, set())) == ["many", "few"]


def test_tag_boost_changes_order():  # E2-45
    df = frame([
        restaurant("plain", "Plain", rating=4.0, votes=100),
        restaurant("fam", "Family", rating=4.0, votes=95, tags=["family_friendly"]),
    ])
    assert ids(pre_rank(df, set())) == ["plain", "fam"]
    assert ids(pre_rank(df, {"family_friendly"})) == ["fam", "plain"]


def test_empty_frame():
    assert pre_rank(frame([restaurant("x", "X")]).iloc[0:0], set()).empty


# ---------------------------------------------------------------------------
# build_shortlist: validation
# ---------------------------------------------------------------------------

def test_unknown_location_raises(repo):  # E2-10
    with pytest.raises(UnknownLocationError) as err:
        build_shortlist(repo, prefs(location="Delhi"))
    assert "Delhi" in str(err.value) and err.value.available


def test_location_case_insensitive(repo):  # E2-11
    result = build_shortlist(repo, prefs(location="koramangala 5TH block"), min_results=1)
    assert result.constraints.location == KORA


def test_unknown_cuisine_ignored_with_note(repo):  # E2-14
    result = build_shortlist(repo, prefs(cuisines=["chinese", "martian"]), min_results=1)
    assert result.original_constraints.cuisines == ("chinese",)
    assert result.notes == ["Ignored unknown cuisine: martian"]


def test_only_unknown_cuisines_means_all(repo):  # E2-14
    result = build_shortlist(repo, prefs(cuisines=["martian"]), min_results=1)
    assert result.original_constraints.cuisines == ()
    assert len(result.notes) == 2


# ---------------------------------------------------------------------------
# build_shortlist: size and ordering
# ---------------------------------------------------------------------------

def many(n, **kw):
    return [restaurant(f"r{i:03d}", f"R{i:03d}", votes=10 + i, **kw) for i in range(n)]


def test_shortlist_capped(repo):  # E2-36
    big = make_repo(many(60))
    result = build_shortlist(big, prefs(), shortlist_size=25)
    assert len(result.restaurants) == 25
    assert result.relaxed_constraints == []
    assert ids(result.restaurants)[0] == "r059"  # most votes first


def test_exactly_shortlist_size():  # E2-37
    result = build_shortlist(make_repo(many(25)), prefs(), shortlist_size=25)
    assert len(result.restaurants) == 25


def test_matched_tags_reported(repo):
    result = build_shortlist(repo, prefs(additional_preferences="family friendly"), min_results=1)
    assert result.matched_tags == {"family_friendly"}


# ---------------------------------------------------------------------------
# build_shortlist: relaxation (E2-38, E2-50..E2-58)
# ---------------------------------------------------------------------------

def test_no_relaxation_when_enough(repo):
    result = build_shortlist(repo, prefs(), min_results=2)
    assert result.relaxed_constraints == []
    assert result.constraints == result.original_constraints


def test_rating_relaxed_first():  # E2-58 note text
    rows = many(5, rating=4.2) + [restaurant("top", "Top", rating=4.6, votes=5)]
    result = build_shortlist(make_repo(rows), prefs(min_rating=4.5))
    assert result.relaxed_constraints == ["Minimum rating lowered from 4.5 to 4.0"]
    assert result.constraints.min_rating == 4.0
    assert len(result.restaurants) == 6


def test_exact_matches_ranked_first():  # E2-38
    rows = many(5, rating=4.2) + [restaurant("top", "Top", rating=4.6, votes=5)]
    result = build_shortlist(make_repo(rows), prefs(min_rating=4.5))
    assert ids(result.restaurants)[0] == "top"  # fewer votes, but matches the original request
    assert result.exact_match_count == 1
    assert result.restaurants["exact_match"].tolist() == [True] + [False] * 5


def test_rating_not_lowered_below_floor():  # E2-51
    rows = many(5, rating=3.0)
    result = build_shortlist(make_repo(rows), prefs(min_rating=3.2))
    assert result.relaxed_constraints[0] == "Minimum rating lowered from 3.2 to 3.0"


def test_rating_step_skipped_at_floor():  # E2-50
    rows = many(5, cost=200, tier="low", rating=2.5)
    result = build_shortlist(make_repo(rows), prefs(min_rating=3.0, budget="low"))
    assert not any("rating" in n.lower() for n in result.relaxed_constraints)


@pytest.mark.parametrize(
    "budget, other_tier, note",
    [
        ("high", "medium", "Budget widened to include medium"),    # E2-52
        ("medium", "low", "Budget widened to include low"),        # E2-53
        ("low", "medium", "Budget widened to include medium"),
    ],
)
def test_budget_widening(budget, other_tier, note):
    rows = many(6, tier=other_tier)
    result = build_shortlist(make_repo(rows), prefs(budget=budget))
    assert result.relaxed_constraints == [note]
    assert len(result.restaurants) == 6


def test_cuisine_dropped_last():
    rows = [restaurant("it", "Italiano", cuisines=("italian",))] + many(6, cuisines=("chinese",))
    result = build_shortlist(make_repo(rows), prefs(cuisines=["italian"]))
    assert result.relaxed_constraints == [
        "Budget widened to include low",
        "Cuisine filter removed (too few Italian restaurants)",
    ]
    assert ids(result.restaurants)[0] == "it"


def test_cuisine_step_skipped_without_cuisine():  # E2-54
    rows = [restaurant("x", "X", tier="high", cost=900)]
    result = build_shortlist(make_repo(rows), prefs(budget="high", min_rating=4.5))
    assert not any("Cuisine" in n for n in result.relaxed_constraints)


def test_some_but_fewer_than_min_results():  # E2-55
    rows = [restaurant("x", "X"), restaurant("y", "Y", cuisines=("thai",))]
    result = build_shortlist(make_repo(rows), prefs(cuisines=["thai"], min_rating=4.0))
    assert len(result.restaurants) == 2
    assert len(result.relaxed_constraints) == 3  # every step tried


def test_impossible_query_returns_empty():  # E2-56
    rows = [restaurant("x", "X", location="Indiranagar")]
    result = build_shortlist(make_repo(rows + [restaurant("y", "Y", location=KORA, tier=None, cost=None)]),
                             prefs(min_rating=4.5, cuisines=["north indian"]))
    assert result.is_empty
    assert result.relaxed_constraints == []


def test_location_never_relaxed(repo):  # E2-57
    result = build_shortlist(repo, prefs(location="Indiranagar", budget="low"))
    assert set(result.restaurants["location"]) <= {"Indiranagar"}
    assert result.constraints.location == "Indiranagar"
