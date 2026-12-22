"""Phase 2 manual check: build shortlists from the real dataset for a few preference sets.

Run from the project folder (after building the dataset):
    python -m scripts.try_shortlist

With semantic search available (Phase 7: `python -m ingestion.build_embeddings`), scenarios
with free text are shown twice: ranked by rating and votes only, then with semantic search,
listing the restaurants it brought into the shortlist. No LLM is called.
"""

import sys
import time

from core.config import get_settings
from core.filters import ShortlistResult, UnknownLocationError, build_shortlist
from core.models import UserPreferences
from core.repository import DatasetError, RestaurantRepository
from core.semantic import SemanticSearch, load_semantic_search

SCENARIOS = [
    ("Common: Chinese in Indiranagar, medium budget, 4.0+",
     dict(location="Indiranagar", budget="medium", cuisines=["Chinese"], min_rating=4.0)),
    ("Soft preferences: family-friendly, quick service in BTM, low budget",
     dict(location="BTM", budget="low", min_rating=3.5,
          additional_preferences="family-friendly, quick service")),
    ("Narrow: Italian 4.5+ in Jayanagar, high budget (should relax)",
     dict(location="Jayanagar", budget="high", cuisines=["Italian"], min_rating=4.5)),
    ("Tiny location: Jakkur, anything 4.0+",
     dict(location="jakkur", budget="medium", min_rating=4.0)),
    ("Unknown cuisine plus bar preference in Koramangala 5th Block",
     dict(location="Koramangala 5th Block", budget="high", cuisines=["Martian", "North Indian"],
          additional_preferences="craft beer and live music")),
    ("Atmosphere: quiet place to work in Indiranagar (no tag covers this)",
     dict(location="Indiranagar", budget="medium", min_rating=3.5,
          additional_preferences="quiet place to work on my laptop")),
    ("Atmosphere: rooftop with live music in Koramangala 5th Block",
     dict(location="Koramangala 5th Block", budget="high", min_rating=4.0,
          additional_preferences="rooftop with live music")),
    ("Unknown location", dict(location="Delhi", budget="low")),
]


def show(title: str, raw: dict, repo: RestaurantRepository, semantic: SemanticSearch | None) -> None:
    print(f"\n=== {title}")
    prefs = UserPreferences(**raw)
    started = time.perf_counter()
    try:
        result = build_shortlist(repo, prefs)  # rating and votes only
    except UnknownLocationError as exc:
        print(f"  Rejected: {exc}")
        return
    ms = (time.perf_counter() - started) * 1000
    c = result.constraints
    print(f"  Applied: location={c.location} budgets={'/'.join(c.budgets)} "
          f"cuisines={list(c.cuisines) or 'any'} min_rating={c.min_rating}")
    print(f"  Exact matches: {result.exact_match_count} | shortlist: {len(result.restaurants)} "
          f"| tags from text: {sorted(result.matched_tags) or '-'} | {ms:.0f} ms")
    for note in result.relaxed_constraints:
        print(f"  Relaxed: {note}")
    for note in result.notes:
        print(f"  Note: {note}")
    if result.is_empty:
        print("  No restaurants found.")
    print_top(result)

    if semantic is not None and prefs.additional_preferences.strip() and not result.is_empty:
        started = time.perf_counter()
        with_semantic = build_shortlist(repo, prefs, semantic=semantic,
                                        semantic_weight=get_settings().semantic_weight)
        ms = (time.perf_counter() - started) * 1000
        before = set(result.restaurants["id"])
        added = [n for i, n in zip(with_semantic.restaurants["id"], with_semantic.restaurants["name"])
                 if i not in before]
        print(f"  With semantic search ({ms:.0f} ms): {len(added)} of {len(with_semantic.restaurants)} "
              f"in the shortlist are new: {added or '-'}")
        print_top(with_semantic)


def print_top(result: ShortlistResult, n: int = 5) -> None:
    for _, r in result.restaurants.head(n).iterrows():
        rating = "new" if r["rating"] != r["rating"] else f"{r['rating']:.1f}"
        mark = "" if r["exact_match"] else " (relaxed)"
        similarity = f" | similarity {r['similarity']:.2f}" if "similarity" in r else ""
        print(f"   - {r['name']}: {rating}★ ({r['votes']} votes), ₹{r['cost_for_two']} for two, "
              f"{', '.join(r['cuisines'][:3])} | tags {r['tags']} | score {r['score']:.2f}{similarity}{mark}")


def main() -> int:
    try:
        repo = RestaurantRepository.from_settings()
    except DatasetError as exc:
        print(f"FAILED: {exc}")
        return 1
    meta = repo.get_metadata()
    print(f"Loaded {meta.restaurant_count} restaurants, {len(meta.locations)} locations, "
          f"{len(meta.cuisines)} cuisines")
    print("Budget tiers: " + "; ".join(f"{t.tier} = {t.label}" for t in meta.budget_tiers))
    semantic = load_semantic_search(get_settings(), repo)
    print(f"Semantic search: {'on' if semantic else 'off (run python -m ingestion.build_embeddings)'}")
    for title, raw in SCENARIOS:
        show(title, raw, repo, semantic)
    return 0


if __name__ == "__main__":
    sys.exit(main())
