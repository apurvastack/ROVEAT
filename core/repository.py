"""Loads the cleaned restaurant dataset once and answers lookups (architecture.md section 5.2).

Edge-case IDs (E2-xx) refer to edge-case.md.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

from core.models import BudgetTierInfo, Metadata, TopPick

REQUIRED_COLUMNS = [
    "id", "name", "location", "cuisines", "rating", "votes", "cost_for_two",
    "budget_tier", "tags", "rest_type", "review_snippets", "dish_liked",
]
LIST_COLUMNS = ["cuisines", "tags", "review_snippets", "dish_liked", "areas", "listing_types"]

BUILD_HINT = "Run `python -m ingestion.build_dataset` first."


class DatasetError(Exception):
    """The dataset file is missing, unreadable or has the wrong shape (E2-01..E2-03)."""


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _format_inr(amount: int) -> str:
    """1200 -> '₹1,200' (Indian grouping is the same as Western below ₹1,00,000)."""
    return f"₹{amount:,}"


def budget_tier_infos(low_max: int, medium_max: int) -> list[BudgetTierInfo]:
    """The three tiers with their ₹ ranges, for the UI and the prompt."""
    return [
        BudgetTierInfo(tier="low", min_cost=None, max_cost=low_max,
                       label=f"up to {_format_inr(low_max)} for two"),
        BudgetTierInfo(tier="medium", min_cost=low_max + 1, max_cost=medium_max,
                       label=f"{_format_inr(low_max + 1)} – {_format_inr(medium_max)} for two"),
        BudgetTierInfo(tier="high", min_cost=medium_max + 1, max_cost=None,
                       label=f"above {_format_inr(medium_max)} for two"),
    ]


class RestaurantRepository:
    """In-memory view of data/restaurants.parquet. Load once, share across requests."""

    def __init__(self, df: pd.DataFrame, low_max: int, medium_max: int):
        missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
        if missing:  # E2-02
            raise DatasetError(f"Dataset is missing columns {missing}. "
                               f"It may be from an older version. {BUILD_HINT}")
        if df.empty:  # E2-03
            raise DatasetError(f"Dataset has no restaurants. {BUILD_HINT}")

        df = df.copy()
        for col in LIST_COLUMNS:
            if col in df.columns:
                # Parquet returns numpy arrays; plain lists are simpler to work with.
                df[col] = df[col].map(lambda v: [] if v is None else list(v))
        self._df = df.reset_index(drop=True)
        self._by_id = self._df.set_index("id", drop=False)

        self._locations = {_key(loc): loc for loc in self._df["location"].dropna().unique()}
        self._cuisines = sorted({c for cs in self._df["cuisines"] for c in cs})
        self._cuisine_set = set(self._cuisines)

        ratings = self._df["rating"].dropna()
        # Computed once (E4-12).
        self._metadata = Metadata(
            locations=sorted(self._locations.values(), key=str.lower),
            cuisines=self._cuisines,  # E2-06: sorted alphabetically
            budget_tiers=budget_tier_infos(low_max, medium_max),
            min_rating=float(ratings.min()) if not ratings.empty else 0.0,
            max_rating=float(ratings.max()) if not ratings.empty else 5.0,
            restaurant_count=len(self._df),
            location_counts={str(k): int(v) for k, v in self._df["location"].value_counts().items()},
        )

    @classmethod
    def from_parquet(cls, path: Path, low_max: int, medium_max: int) -> "RestaurantRepository":
        if not path.exists():  # E2-01
            raise DatasetError(f"Dataset file not found: {path}. {BUILD_HINT}")
        try:
            df = pd.read_parquet(path)
        except Exception as exc:  # E2-02: corrupt file
            raise DatasetError(f"Could not read dataset file {path}: {exc}. {BUILD_HINT}") from exc
        return cls(df, low_max, medium_max)

    @classmethod
    def from_settings(cls) -> "RestaurantRepository":
        from core.config import get_settings

        settings = get_settings()
        return cls.from_parquet(settings.resolved_data_path, settings.budget_low_max,
                                settings.budget_medium_max)

    # --- lookups ----------------------------------------------------------

    @property
    def df(self) -> pd.DataFrame:
        return self._df

    def get_metadata(self) -> Metadata:
        return self._metadata

    def resolve_location(self, location: str) -> Optional[str]:
        """Dataset spelling of a location, matched case- and space-insensitively (E2-11)."""
        return self._locations.get(_key(location))

    def split_cuisines(self, cuisines: Iterable[str]) -> tuple[list[str], list[str]]:
        """Split requested cuisines into (known, unknown) (E2-14)."""
        known, unknown = [], []
        for cuisine in cuisines:
            (known if _key(cuisine) in self._cuisine_set else unknown).append(_key(cuisine))
        return known, unknown

    def top_rated(self, location: Optional[str] = None, limit: int = 6,
                  min_votes: int = 100) -> list[TopPick]:
        """Best-rated restaurants with enough votes to trust the rating, optionally in one
        location (matched like resolve_location). Ties go to the place with more votes."""
        df = self._df[self._df["rating"].notna() & (self._df["votes"] >= min_votes)]
        if location:
            df = df[df["location"].map(_key) == _key(location)]
        df = df.sort_values(["rating", "votes"], ascending=[False, False]).head(limit)
        picks = []
        for row in df.itertuples(index=False):
            cost = row.cost_for_two
            picks.append(TopPick(
                id=row.id, name=row.name, cuisines=list(row.cuisines),
                rating=float(row.rating), votes=int(row.votes),
                cost_for_two=None if pd.isna(cost) else int(cost),
                location=row.location,
                rest_type=row.rest_type if isinstance(row.rest_type, str) and row.rest_type else None,
                dishes_liked=list(row.dish_liked)[:3],
            ))
        return picks

    def get_by_ids(self, ids: Iterable[str]) -> pd.DataFrame:
        """Rows for the given IDs, in the given order. Unknown IDs are skipped (E2-04),
        duplicates returned once (E2-05)."""
        seen: list[str] = []
        for rid in ids:
            if rid in self._by_id.index and rid not in seen:
                seen.append(rid)
        return self._by_id.loc[seen].reset_index(drop=True)
