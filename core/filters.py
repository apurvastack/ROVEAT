"""Filter engine: hard filters, tag matching, pre-ranking and relaxation (architecture.md 5.3).

Edge-case IDs (E2-xx) refer to edge-case.md.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Optional, Sequence

import numpy as np
import pandas as pd

from core.models import UserPreferences
from core.repository import RestaurantRepository

if TYPE_CHECKING:  # only for type hints; semantic search is optional
    from core.semantic import SemanticSearch

MIN_RESULTS = 5            # relax when fewer than this many restaurants match
RATING_RELAX_STEP = 0.5
RATING_RELAX_FLOOR = 3.0
TAG_BOOST = 0.5
# Semantic search: how far above the candidates' median similarity counts as a full match.
# Measured with bge-small-en-v1.5 on real queries: typical reviews score about 0.40-0.50,
# a review that clearly matches the wish about 0.15 higher.
SIMILARITY_SPAN = 0.15

# Budget widening: each tier gains its neighbouring tier (E2-52, E2-53).
# low -> also medium; medium -> also low (cheaper is usually fine); high -> also medium.
BUDGET_WIDEN = {
    "low": ("low", "medium"),
    "medium": ("low", "medium"),
    "high": ("medium", "high"),
}

# Free-text keywords -> dataset tags (see TAG_RULES in ingestion/build_dataset.py).
# Whole-word, case-insensitive, so "bar" does not match "barbecue".
PREFERENCE_KEYWORDS = {
    "family_friendly": r"family|families|kids?|children|child|toddlers?",
    "quick_service": r"quick|fast|hurry|speedy|in a rush|on the go|takeaway|take away",
    "delivery": r"deliver|delivery|home delivery|order in|online order",
    "table_booking": r"book|booking|reserve|reservation|table booking",
    "cafe": r"cafe|café|coffee",
    "bar": r"bars?|pubs?|drinks|beer|cocktails?|nightlife|brewery|alcohol",
    "buffet": r"buffets?",
    "desserts": r"desserts?|sweets?|cakes?|ice ?cream|bakery|pastr(?:y|ies)",
}
_KEYWORD_RES = {tag: re.compile(rf"\b(?:{pattern})\b", re.I) for tag, pattern in PREFERENCE_KEYWORDS.items()}


class UnknownLocationError(ValueError):
    """The requested location is not in the dataset (E2-10)."""

    def __init__(self, location: str, available: list[str]):
        self.location = location
        self.available = available
        super().__init__(f"Unknown location '{location}'. The dataset covers {len(available)} "
                         f"Bangalore locations, for example: {', '.join(available[:5])}.")


@dataclass(frozen=True)
class Constraints:
    """The hard filters actually applied (after validation and any relaxation)."""

    location: str
    budgets: tuple[str, ...]
    cuisines: tuple[str, ...] = ()
    min_rating: float = 0.0


@dataclass
class ShortlistResult:
    restaurants: pd.DataFrame                 # pre-ranked, at most shortlist_size rows
    constraints: Constraints                  # what was finally applied
    original_constraints: Constraints         # what the user asked for
    relaxed_constraints: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    matched_tags: set[str] = field(default_factory=set)
    exact_match_count: int = 0                # restaurants matching the original constraints
    semantic_used: bool = False               # free-text similarity helped choose the shortlist

    @property
    def is_empty(self) -> bool:
        return self.restaurants.empty


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------

def apply_filters(df: pd.DataFrame, c: Constraints) -> pd.DataFrame:
    """Apply the hard filters. Location is exact (already resolved to dataset spelling)."""
    mask = df["location"] == c.location
    # E2-31: unknown cost has no tier, so isin() leaves it out.
    mask &= df["budget_tier"].isin(c.budgets)
    if c.cuisines:  # E2-15: no cuisines selected -> no cuisine filter
        wanted = set(c.cuisines)
        mask &= df["cuisines"].map(lambda cs: not wanted.isdisjoint(cs))  # E2-34: any of them
    if c.min_rating > 0:  # E2-18: 0 means no rating filter, unrated allowed
        mask &= df["rating"].notna() & (df["rating"] >= round(c.min_rating, 1))  # E2-30, E2-32
    return df[mask]


def match_tags(text: str) -> set[str]:
    """Map free-text preferences to dataset tags (E2-44, E2-45)."""
    if not text or not text.strip():
        return set()
    return {tag for tag, regex in _KEYWORD_RES.items() if regex.search(text)}


def _min_max(values: np.ndarray) -> np.ndarray:
    """Scale to 0..1 across the candidates; all equal -> all 0."""
    low, high = float(np.min(values)), float(np.max(values))
    return (values - low) / (high - low) if high > low else np.zeros_like(values)


def similarity_boost(similarity: np.ndarray) -> np.ndarray:
    """0..1: how clearly each candidate matches the wish, compared with the others.

    Only the part above the candidates' median counts, in absolute terms: a gain of
    SIMILARITY_SPAN or more is a full match. Scaling min..max instead would blow up tiny,
    meaningless differences between places that don't match at all.
    """
    return np.clip((similarity - np.median(similarity)) / SIMILARITY_SPAN, 0.0, 1.0)


def pre_rank(df: pd.DataFrame, matched_tags: set[str],
             similarity: Optional[Sequence[float]] = None, semantic_weight: float = 0.0) -> pd.DataFrame:
    """Score and sort.

    Popularity is rating * log(1 + votes) + 0.5 * matched tags. Missing rating counts as 0
    (E2-41); zero votes gives 0 for the first term (E2-40).

    With `similarity` (one value per row, from semantic search) and a weight above 0, the
    score is (1 - weight) * popularity scaled to 0..1 across these candidates
    + weight * similarity_boost. Places that don't match keep their popularity order;
    clear matches climb. Rating and votes stay in play, so an obscure place that merely
    mentions the right words doesn't win on that alone.

    Ties break on votes, then name, then id, so the order is stable (E2-42).
    """
    if df.empty:
        return df.assign(score=pd.Series(dtype="float64"))
    ratings = df["rating"].fillna(0.0).astype(float)
    votes = df["votes"].clip(lower=0).astype(float)
    tag_hits = df["tags"].map(lambda tags: len(matched_tags.intersection(tags))) if matched_tags else 0
    popularity = ratings * votes.map(math.log1p) + TAG_BOOST * tag_hits
    if similarity is not None and semantic_weight > 0:
        sim = np.asarray(similarity, dtype=float)
        if len(sim) != len(df):
            raise ValueError(f"{len(sim)} similarity values for {len(df)} restaurants")
        weight = min(float(semantic_weight), 1.0)
        score = (1 - weight) * _min_max(popularity.to_numpy(dtype=float)) + weight * similarity_boost(sim)
        scored = df.assign(score=score, similarity=sim)
    else:
        scored = df.assign(score=popularity)
    return scored.sort_values(
        ["score", "votes", "name", "id"], ascending=[False, False, True, True], kind="mergesort"
    )


def _fmt_rating(value: float) -> str:
    return f"{value:.1f}"




# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def resolve_constraints(repo: RestaurantRepository, prefs: UserPreferences) -> tuple[Constraints, list[str]]:
    """Validate preferences against the dataset. Raises UnknownLocationError (E2-10).

    Unknown cuisines are ignored with a note rather than rejected (E2-14).
    """
    location = repo.resolve_location(prefs.location)
    if location is None:
        raise UnknownLocationError(prefs.location, repo.get_metadata().locations)

    notes: list[str] = []
    known, unknown = repo.split_cuisines(prefs.cuisines)
    if unknown:
        notes.append(f"Ignored unknown cuisine{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}")
    if prefs.cuisines and not known:
        notes.append("No known cuisines selected, so all cuisines are included")

    constraints = Constraints(
        location=location,
        budgets=(prefs.budget,),
        cuisines=tuple(known),
        min_rating=round(prefs.min_rating, 1),
    )
    return constraints, notes


def build_shortlist(
    repo: RestaurantRepository,
    prefs: UserPreferences,
    shortlist_size: Optional[int] = None,
    min_results: int = MIN_RESULTS,
    semantic: Optional["SemanticSearch"] = None,
    semantic_weight: float = 0.5,
) -> ShortlistResult:
    """Filter, relax if needed, pre-rank and cut to the shortlist size.

    With `semantic` and free text, candidates are ranked partly by how closely their
    profile or reviews match the text (pre_rank), so the shortlist sent to the LLM holds
    places that fit the wish, not only the most popular ones. Filtering and relaxation are
    the same either way.

    Restaurants that match the original request are always ranked before ones that
    only match after relaxation (E2-38). An impossible query returns an empty
    shortlist, not an error (E2-56).
    """
    if shortlist_size is None:
        from core.config import get_settings
        shortlist_size = get_settings().shortlist_size

    df = repo.df
    original, notes = resolve_constraints(repo, prefs)
    matched_tags = match_tags(prefs.additional_preferences)

    exact = apply_filters(df, original)
    current, current_rows = original, exact
    relaxed_notes: list[str] = []

    if len(current_rows) < min_results:
        for step_constraints, note in _relaxation_steps(original):
            current = step_constraints
            current_rows = apply_filters(df, current)
            relaxed_notes.append(note)
            if len(current_rows) >= min_results:
                break

    similarity = None
    if semantic is not None and semantic_weight > 0 and prefs.additional_preferences.strip() \
            and len(current_rows) > 1:
        similarity = semantic.similarities(prefs.additional_preferences, list(current_rows["id"].astype(str)))
    ranked = pre_rank(current_rows, matched_tags, similarity, semantic_weight)
    if not ranked.empty:
        exact_ids = set(exact["id"])
        ranked = ranked.assign(exact_match=ranked["id"].isin(exact_ids))
        ranked = ranked.sort_values("exact_match", ascending=False, kind="mergesort")  # keeps score order
    shortlist = ranked.head(shortlist_size).reset_index(drop=True)  # E2-36, E2-37

    if shortlist.empty:
        relaxed_notes = []  # nothing to explain if nothing was found

    return ShortlistResult(
        restaurants=shortlist,
        constraints=current,
        original_constraints=original,
        relaxed_constraints=relaxed_notes,
        notes=notes,
        matched_tags=matched_tags,
        exact_match_count=len(exact),
        semantic_used=similarity is not None,
    )


def _relaxation_steps(c: Constraints):
    """Yield (constraints, note) cumulatively: rating, then budget, then cuisine.

    Rating drops by 0.5 but not below 3.0, and is skipped if already <= 3.0 (E2-50, E2-51).
    Budget gains its neighbouring tier (E2-52, E2-53). Cuisine is skipped if none was
    selected (E2-54). Location is never relaxed (E2-57).
    """
    if c.min_rating > RATING_RELAX_FLOOR:
        lowered = max(RATING_RELAX_FLOOR, round(c.min_rating - RATING_RELAX_STEP, 1))
        note = f"Minimum rating lowered from {_fmt_rating(c.min_rating)} to {_fmt_rating(lowered)}"
        c = replace(c, min_rating=lowered)
        yield c, note
    if len(c.budgets) == 1:
        widened = BUDGET_WIDEN[c.budgets[0]]
        added = [t for t in widened if t not in c.budgets]
        c = replace(c, budgets=widened)
        yield c, f"Budget widened to include {' and '.join(added)}"
    if c.cuisines:
        names = ", ".join(x.title() for x in c.cuisines)
        c = replace(c, cuisines=())
        yield c, f"Cuisine filter removed (too few {names} restaurants)"
