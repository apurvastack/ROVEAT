"""Pydantic models for user input, LLM output and API responses (architecture.md section 6.3).

Edge-case IDs (E2-xx) refer to edge-case.md.
"""

from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.config import get_settings

BudgetTier = Literal["low", "medium", "high"]
BUDGET_TIERS: tuple[BudgetTier, ...] = ("low", "medium", "high")

MAX_PREFERENCE_CHARS = 300


def _default_top_k() -> int:
    return get_settings().default_top_k


class UserPreferences(BaseModel):
    """What the user asks for. Location is checked against the dataset later (E2-10)."""

    model_config = ConfigDict(extra="ignore")  # E2-23: unknown fields are ignored

    location: str = Field(min_length=1)  # E2-12
    budget: BudgetTier
    cuisines: list[str] = Field(default_factory=list, max_length=20)
    min_rating: float = Field(0.0, ge=0, le=5, allow_inf_nan=False)  # E2-17
    additional_preferences: str = Field("", max_length=MAX_PREFERENCE_CHARS)  # E2-21
    top_k: int = Field(default_factory=_default_top_k, ge=1, le=10)  # E2-20

    @field_validator("location", mode="before")
    @classmethod
    def _clean_location(cls, value):
        # E2-11: trim and collapse spaces; case is matched later against the dataset.
        if isinstance(value, str):
            return re.sub(r"\s+", " ", value).strip()
        return value

    @field_validator("budget", mode="before")
    @classmethod
    def _clean_budget(cls, value):
        # E2-13: accept "LOW" or " Low "; unknown values like "cheap" still fail.
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("cuisines", mode="before")
    @classmethod
    def _clean_cuisines(cls, value):
        # E2-15, E2-16: lowercase, trim, drop blanks and duplicates (order kept).
        if value is None:
            return []
        if isinstance(value, str):
            value = value.split(",")
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("cuisines must be a list of strings")
            text = re.sub(r"\s+", " ", item).strip().lower()
            if text and text not in cleaned:
                cleaned.append(text)
        return cleaned

    @field_validator("additional_preferences", mode="after")
    @classmethod
    def _clean_preferences(cls, value: str) -> str:
        # E2-22: whitespace-only means no preference.
        return re.sub(r"\s+", " ", value).strip()


# ---------------------------------------------------------------------------
# LLM output. extra="forbid" makes the JSON schema say additionalProperties: false,
# which Groq's strict json_schema mode needs (Phase 3).
# ---------------------------------------------------------------------------

class LLMRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restaurant_id: str
    rank: int
    explanation: str  # 1-3 sentences, tied to the user's preferences


class LLMRecommendations(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recommendations: list[LLMRecommendation]
    summary: str  # 2-3 sentence overview of the picks


# ---------------------------------------------------------------------------
# API output
# ---------------------------------------------------------------------------

class RecommendationItem(BaseModel):
    rank: int
    id: str
    name: str
    cuisines: list[str]
    rating: Optional[float]
    votes: int
    cost_for_two: Optional[int]
    location: str
    explanation: Optional[str] = None  # None when the fallback was used


class RecommendationResponse(BaseModel):
    recommendations: list[RecommendationItem]
    summary: Optional[str] = None
    relaxed_constraints: list[str] = Field(default_factory=list)  # e.g. "Minimum rating lowered from 4.5 to 4.0"
    notes: list[str] = Field(default_factory=list)  # e.g. "Ignored unknown cuisine: martian"
    message: Optional[str] = None  # e.g. why there are no results
    # llm: ranked and explained by the LLM; fallback: rule-based because the LLM failed;
    # none: nothing matched, so no LLM call was made.
    source: Literal["llm", "fallback", "none"]


class BudgetTierInfo(BaseModel):
    tier: BudgetTier
    min_cost: Optional[int]  # inclusive; None = no lower bound
    max_cost: Optional[int]  # inclusive; None = no upper bound
    label: str  # e.g. "₹301 – ₹700 for two"


class Metadata(BaseModel):
    """Values that fill the UI form (GET /metadata)."""

    locations: list[str]
    cuisines: list[str]
    budget_tiers: list[BudgetTierInfo]
    min_rating: float
    max_rating: float
    restaurant_count: int
    # Restaurants per location, for neighbourhood tiles in the web UI.
    location_counts: dict[str, int] = Field(default_factory=dict)


class TopPick(BaseModel):
    """A highly rated restaurant, chosen by rating and votes only (no LLM): GET /top-picks."""

    id: str
    name: str
    cuisines: list[str]
    rating: Optional[float]
    votes: int
    cost_for_two: Optional[int]
    location: str
    rest_type: Optional[str] = None
    dishes_liked: list[str] = Field(default_factory=list)
