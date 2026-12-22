"""Tests for the evaluation checks in scripts/run_eval.py, on hand-made data (E6-02)."""

import json

import pytest

from core.filters import build_shortlist
from core.models import RecommendationItem, RecommendationResponse, UserPreferences
from scripts.run_eval import (
    SCENARIOS_PATH,
    Scenario,
    check_constraints,
    check_expectations,
    check_grounding,
    check_numbers,
    compare_with_baseline,
    load_scenarios,
    unknown_locations,
)
from tests.conftest import make_repo, restaurant

KORA = "Koramangala 5th Block"


def rows():
    return [
        restaurant("a", "Alpha", cuisines=("chinese",), rating=4.6, votes=1200, cost=600, tags=("family_friendly",)),
        restaurant("b", "Bravo", cuisines=("chinese",), rating=4.2, votes=300, cost=500),
        restaurant("c", "Charlie", cuisines=("chinese", "thai"), rating=4.1, votes=900, cost=400,
                   tags=("family_friendly",)),
        restaurant("d", "Delta", cuisines=("italian",), rating=4.4, votes=500, cost=650),
        restaurant("e", "Echo", cuisines=("chinese",), rating=3.6, votes=50, cost=250, tier="low"),
        restaurant("f", "Foxtrot", cuisines=("chinese",), rating=4.0, votes=80, cost=1200, tier="high"),
        restaurant("g", "Golf", location="Indiranagar", cuisines=("chinese",), rating=4.8, votes=4000),
        restaurant("h", "Hotel", cuisines=("chinese",), rating=4.3, votes=200, cost=550),
        restaurant("i", "India", cuisines=("chinese",), rating=4.0, votes=150, cost=450),
        restaurant("j", "Juliet", cuisines=("chinese",), rating=3.5, votes=60, cost=450),
    ]


@pytest.fixture
def repo():
    return make_repo(rows())


def prefs(**kw):
    data = dict(location=KORA, budget="medium", cuisines=["chinese"], min_rating=4.0, top_k=3)
    data.update(kw)
    return UserPreferences(**data)


def item(repo, rid, rank, explanation=None):
    row = repo.df.set_index("id").loc[rid]
    return RecommendationItem(rank=rank, id=rid, name=row["name"], cuisines=list(row["cuisines"]),
                              rating=row["rating"], votes=int(row["votes"]), cost_for_two=row["cost_for_two"],
                              location=row["location"], explanation=explanation)


def response(items, relaxed=(), source="llm", summary=None, message=None):
    return RecommendationResponse(recommendations=items, relaxed_constraints=list(relaxed),
                                  source=source, summary=summary, message=message)


def indexed(repo):
    return repo.df.set_index("id", drop=False)


# ---------------------------------------------------------------------------
# Scenario file (E6-04)
# ---------------------------------------------------------------------------

def test_scenario_file_is_valid():
    scenarios = load_scenarios(SCENARIOS_PATH)
    assert 15 <= len(scenarios) <= 20
    categories = {s.category for s in scenarios}
    assert {"common", "soft", "narrow", "impossible", "injection"} <= categories
    assert any(s.expect.get("forbidden_terms") for s in scenarios)


def test_duplicate_scenario_ids_rejected(tmp_path):
    entry = {"id": "x", "category": "c", "title": "t", "prefs": {"location": KORA, "budget": "low"}}
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"scenarios": [entry, entry]}))
    with pytest.raises(ValueError, match="Duplicate"):
        load_scenarios(path)


def test_unknown_locations():
    scenarios = [Scenario("a", "c", "t", prefs(location="koramangala 5th block")),
                 Scenario("b", "c", "t", prefs(location="Delhi"))]
    assert unknown_locations(scenarios, [KORA]) == ["b: 'Delhi'"]


# ---------------------------------------------------------------------------
# Grounding (E6-11)
# ---------------------------------------------------------------------------

def test_grounding(repo):
    sl = build_shortlist(repo, prefs(), 2)  # shortlist: a, c (highest scores)
    ok = response([item(repo, "a", 1), item(repo, "c", 2)])
    assert check_grounding(ok, set(repo.df["id"]), sl) == []

    outside = response([item(repo, "b", 1)])  # real, but not shortlisted
    assert "not in the shortlist" in check_grounding(outside, set(repo.df["id"]), sl)[0]

    fake = item(repo, "a", 1).model_copy(update={"id": "zzz", "name": "Made Up"})
    assert "not in the dataset" in check_grounding(response([fake]), set(repo.df["id"]), sl)[0]


# ---------------------------------------------------------------------------
# Hard constraints (E6-10)
# ---------------------------------------------------------------------------

def test_constraints_pass(repo):
    sl = build_shortlist(repo, prefs(), 15)
    resp = response([item(repo, "a", 1), item(repo, "b", 2), item(repo, "c", 3)])
    assert check_constraints(resp, indexed(repo), sl) == []


@pytest.mark.parametrize("rid, problem", [
    ("d", "match none of"),        # italian, chinese wanted
    ("e", "budget 'low'"),         # low tier, medium wanted
    ("g", "location"),             # other neighbourhood
])
def test_constraints_violations(repo, rid, problem):
    sl = build_shortlist(repo, prefs(), 15)
    failures = check_constraints(response([item(repo, rid, 1)]), indexed(repo), sl)
    assert any(problem in f for f in failures), failures


def test_constraints_rating_violation(repo):
    sl = build_shortlist(repo, prefs(), 15)
    failures = check_constraints(response([item(repo, "j", 1)]), indexed(repo), sl)
    assert any("rating 3.5 below" in f for f in failures), failures


def test_constraints_relaxed_with_note(repo):
    # 4.5+ matches only Alpha, so the rating is lowered to 4.0: Bravo (4.2) is then allowed.
    sl = build_shortlist(repo, prefs(min_rating=4.5), 15)
    assert sl.relaxed_constraints and "Minimum rating lowered" in sl.relaxed_constraints[0]
    resp = response([item(repo, "a", 1), item(repo, "b", 2)], relaxed=sl.relaxed_constraints)
    assert check_constraints(resp, indexed(repo), sl) == []

    no_note = response([item(repo, "b", 1)])  # same result, note missing
    failures = check_constraints(no_note, indexed(repo), sl)
    assert any("with no note" in f for f in failures) and any("differ" in f for f in failures)


def test_constraints_card_must_show_dataset_values(repo):
    sl = build_shortlist(repo, prefs(), 15)
    wrong = item(repo, "a", 1).model_copy(update={"rating": 4.9})
    assert any("card shows" in f for f in check_constraints(response([wrong]), indexed(repo), sl))


# ---------------------------------------------------------------------------
# Numbers quoted in explanations (E6-12)
# ---------------------------------------------------------------------------

def numbers(repo, explanation, rid="a", **kw):
    p = prefs(**kw)
    sl = build_shortlist(repo, p, 15)
    resp = response([item(repo, rid, 1, explanation)])
    return check_numbers(resp, indexed(repo), sl, p, (300, 700))


def test_numbers_match_own_values(repo):
    failures, counts = numbers(repo, "Rated 4.6 by 1,200 people, about ₹600 for two.")
    assert failures == [] and counts == {"quoted": 3, "own": 3, "other": 0, "mismatch": 0}


def test_numbers_allow_small_cost_difference(repo):
    failures, _ = numbers(repo, "Around Rs. 650 for two.")  # within 10% of ₹600
    assert failures == []


def test_numbers_allow_comparisons_and_preference_values(repo):
    failures, counts = numbers(repo, "Higher than Bravo's 4.2, above your 4.0 minimum, within ₹301–₹700.")
    assert failures == [] and counts["other"] == 4


def test_numbers_flag_mismatch(repo):
    failures, counts = numbers(repo, "Rated 4.9 with 5,000 votes, only ₹150 for two.")
    assert counts["mismatch"] == 3
    assert any("rating 4.9" in f for f in failures) and any("cost 150" in f for f in failures)
    assert any("votes 5000" in f for f in failures)


def test_numbers_ignore_small_counts_and_missing_explanations(repo):
    assert numbers(repo, "Two reviewers, 3 reviewers praise the dumplings.")[1]["quoted"] == 0
    assert numbers(repo, None)[1]["quoted"] == 0


# ---------------------------------------------------------------------------
# Expectations and injection (E6-13)
# ---------------------------------------------------------------------------

def scenario(**expect):
    return Scenario("s", "c", "t", prefs(), expect)


def test_expect_none(repo):
    assert check_expectations(scenario(source="none"), response([], source="none", message="No match"))[0] == []
    failures, _ = check_expectations(scenario(source="none"), response([item(repo, "a", 1)]))
    assert "expected no results" in failures[0]
    assert "no message" in check_expectations(scenario(source="none"), response([], source="none"))[0][0]


def test_expect_results_and_relaxed(repo):
    failures, _ = check_expectations(scenario(source="results", relaxed=True), response([item(repo, "a", 1)]))
    assert failures == ["expected relaxed=True, got notes []"]
    assert "expected results" in check_expectations(scenario(source="results"),
                                                     response([], source="none"))[0][0]


def test_forbidden_terms(repo):
    s = scenario(forbidden_terms=["McDonald", "poem"])
    clean = response([item(repo, "a", 1, "Great dim sum.")], summary="Solid picks.")
    assert check_expectations(s, clean) == ([], [])

    leaked = response([item(repo, "a", 1, "Here is a POEM about food.")],
                      summary="We ignored the McDonald's request.")
    failures, warnings = check_expectations(s, leaked)
    assert failures == ["#1 explanation contains forbidden 'poem'"]
    assert warnings == ["summary mentions 'McDonald'"]


def test_too_many_results(repo):
    many = response([item(repo, r, i) for i, r in enumerate("abcd", start=1)])
    assert any("top_k=3" in f for f in check_expectations(scenario(), many)[0])


# ---------------------------------------------------------------------------
# Baseline comparison (E6-14)
# ---------------------------------------------------------------------------

def test_compare_with_baseline(repo):
    p = prefs(additional_preferences="family friendly")
    sl = build_shortlist(repo, p, 15)
    baseline = list(sl.restaurants["id"][:5])
    assert baseline[:2] == ["a", "c"]  # tag boost and votes put the family-friendly ones first

    same = compare_with_baseline(response([item(repo, r, i) for i, r in enumerate(baseline, 1)]), sl)
    assert same["overlap"] == len(baseline) and same["same_order"] and same["new_in_llm"] == []

    swapped = compare_with_baseline(response([item(repo, "b", 1), item(repo, "a", 2)]), sl)
    assert swapped["overlap"] == 2 and not swapped["same_order"]
    assert swapped["llm"]["tag_fit_share"] == 0.5
    assert swapped["llm"]["avg_rating"] == 4.4 and swapped["llm"]["exact_match_share"] == 1.0


def test_evaluate_warns_when_llm_returns_too_few_picks(repo):
    from core.config import Settings
    from core.llm import LLMResult
    from core.models import LLMRecommendation, LLMRecommendations
    from core.service import RecommendationService
    from scripts.run_eval import evaluate

    class OnePick:
        available = True

        def get_recommendations(self, system, user_message):
            recs = LLMRecommendations(recommendations=[
                LLMRecommendation(restaurant_id="a", rank=1, explanation="Rated 4.6, ₹600 for two.")],
                summary="One pick.")
            return LLMResult(recommendations=recs, model="fake", prompt_tokens=1, completion_tokens=1,
                             latency_s=0.0)

    service = RecommendationService(repo, llm=OnePick(), settings=Settings(_env_file=None, groq_api_key="x"))
    result = evaluate(Scenario("s", "c", "t", prefs(), {"source": "results"}), service, repo)
    assert result["passed"] and result["source"] == "llm"
    assert result["numbers"] == {"quoted": 2, "own": 2, "other": 0, "mismatch": 0}
    assert result["warnings"] == ["LLM returned fewer picks than asked; no explanation at rank [2, 3]"]
    assert result["baseline"]["overlap"] == 3


def test_evaluate_reports_dropped_ids_separately(repo):
    from core.config import Settings
    from core.llm import LLMResult
    from core.models import LLMRecommendation, LLMRecommendations
    from core.service import RecommendationService
    from scripts.run_eval import evaluate

    class Miscopies:
        available = True

        def get_recommendations(self, system, user_message):
            recs = LLMRecommendations(recommendations=[
                LLMRecommendation(restaurant_id="c1", rank=1, explanation="Good."),
                LLMRecommendation(restaurant_id="000a395c466", rank=2, explanation="Miscopied id."),
                LLMRecommendation(restaurant_id="c2", rank=3, explanation="Also good.")],
                summary="Three picks.")
            return LLMResult(recommendations=recs, model="fake", prompt_tokens=1, completion_tokens=1,
                             latency_s=0.0)

    service = RecommendationService(repo, llm=Miscopies(), settings=Settings(_env_file=None, groq_api_key="x"))
    result = evaluate(Scenario("s", "c", "t", prefs(), {"source": "results"}), service, repo)
    assert result["passed"]
    assert result["dropped_ids"] == ["000a395c466"] and result["filled_slots"] == 1
    assert result["warnings"] == ["LLM returned IDs not in the shortlist, dropped: ['000a395c466']; "
                                  "no explanation at rank [3]"]
