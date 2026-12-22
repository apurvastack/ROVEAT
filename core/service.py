"""Recommendation service: shortlist -> LLM ranking -> validated, enriched response.

Coordinates one request (architecture.md sections 5.6 and 5.7). Falls back to the
rule-based ranking whenever the LLM can't be used.

Edge-case IDs (E3-xx) refer to edge-case.md.
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from typing import Optional, Protocol

import pandas as pd

from core.cache import TTLCache, preferences_key
from core.config import Settings, get_settings
from core.filters import ShortlistResult, build_shortlist
from core.llm import GroqLLM, LLMError, LLMInvalidOutput, LLMResult
from core.models import RecommendationItem, RecommendationResponse, UserPreferences
from core.prompt import SYSTEM_PROMPT, build_user_message, candidate_aliases
from core.repository import RestaurantRepository
from core.semantic import SemanticSearch

log = logging.getLogger(__name__)

MAX_LLM_ATTEMPTS = 2  # first try + one retry on invalid output (E3-36)

NO_MATCH_MESSAGE = (
    "No restaurants match these preferences, even after loosening the filters. "
    "Try another location, a lower minimum rating, a different budget or fewer cuisines."
)


class LLMClient(Protocol):
    def get_recommendations(self, system: str, user_message: str) -> LLMResult: ...


@dataclass
class RequestStats:
    """What happened during one request, for logging (Phase 4 adds these to request logs)."""

    shortlist_size: int = 0
    source: str = "none"
    attempts: int = 0
    llm_error: Optional[str] = None
    model: Optional[str] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_latency_s: float = 0.0
    dropped_ids: list[str] = field(default_factory=list)
    filled_slots: int = 0
    total_latency_s: float = 0.0
    cached: bool = False  # answered from the response cache, no LLM call
    semantic: bool = False  # free-text similarity helped choose the shortlist


@dataclass(frozen=True)
class _CachedAnswer:
    response: RecommendationResponse
    shortlist_size: int
    model: Optional[str]


def _clean_number(value, cast):
    if value is None or value is pd.NA:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return cast(value)


def _item(row: pd.Series, rank: int, explanation: Optional[str]) -> RecommendationItem:
    """Every displayed field comes from the dataset, never from the LLM."""
    return RecommendationItem(
        rank=rank,
        id=str(row["id"]),
        name=str(row["name"]),
        cuisines=list(row["cuisines"]),
        rating=_clean_number(row["rating"], float),
        votes=int(row["votes"]),
        cost_for_two=_clean_number(row["cost_for_two"], int),
        location=str(row["location"]),
        explanation=explanation,
    )


_ALIAS_RE = re.compile(r"\b[cC]\d+\b")


def _replace_aliases(text: str, names: dict[str, str]) -> str:
    """Swap short candidate codes ("c12") for restaurant names; "(c12, c2)" becomes
    "(Cafe Max, Jonah's)". Codes the shortlist doesn't know are left as they are."""
    if not text:
        return text
    return _ALIAS_RE.sub(lambda m: names.get(m.group(0).lower(), m.group(0)), text)


class RecommendationService:
    def __init__(self, repo: RestaurantRepository, llm: Optional[LLMClient] = None,
                 settings: Optional[Settings] = None, semantic: Optional[SemanticSearch] = None):
        """`semantic` is passed in, never loaded here, so tests never load the real model.
        The API and scripts load it with core.semantic.load_semantic_search()."""
        self.repo = repo
        self.settings = settings or get_settings()
        self.semantic = semantic
        self.llm = llm if llm is not None else GroqLLM(self.settings)
        self.cache: TTLCache[_CachedAnswer] = TTLCache(self.settings.response_cache_size,
                                                       self.settings.response_cache_ttl_s)
        self.last_stats = RequestStats()

    # ------------------------------------------------------------------ public

    def recommend(self, prefs: UserPreferences) -> RecommendationResponse:
        """Raises filters.UnknownLocationError for a location not in the dataset."""
        return self.recommend_with_stats(prefs)[0]

    def recommend_with_stats(self, prefs: UserPreferences) -> tuple[RecommendationResponse, RequestStats]:
        """Same as recommend(), plus this request's stats. Safe for concurrent requests:
        use the returned stats rather than last_stats, which another request may overwrite."""
        started = time.perf_counter()
        stats = RequestStats()

        key = preferences_key(prefs, self.settings)
        hit = self.cache.get(key)
        if hit is not None:  # Phase 7: identical search seen recently; no LLM call
            stats.cached = True
            stats.source = hit.response.source
            stats.shortlist_size = hit.shortlist_size
            stats.model = hit.model
            stats.total_latency_s = time.perf_counter() - started
            self.last_stats = stats
            log.info("recommend cache hit location=%r budget=%s cuisines=%s min_rating=%s prefs=%r "
                     "source=%s entries=%d", prefs.location, prefs.budget, prefs.cuisines,
                     prefs.min_rating, prefs.additional_preferences[:100], stats.source, len(self.cache))
            return hit.response.model_copy(deep=True), stats  # a copy, so callers can't alter the cache

        shortlist = build_shortlist(self.repo, prefs, self.settings.shortlist_size,
                                    semantic=self.semantic, semantic_weight=self.settings.semantic_weight)
        stats.shortlist_size = len(shortlist.restaurants)
        stats.semantic = shortlist.semantic_used

        if shortlist.is_empty:  # E3-50: no LLM call
            response = RecommendationResponse(
                recommendations=[], notes=shortlist.notes, message=NO_MATCH_MESSAGE, source="none",
            )
        else:
            response = self._rank(prefs, shortlist, stats)

        stats.source = response.source
        if response.source == "llm":
            # Only LLM answers are worth keeping: a fallback (often a rate limit) should get a
            # fresh try next time, and an empty result is cheap to recompute.
            self.cache.put(key, _CachedAnswer(response.model_copy(deep=True), stats.shortlist_size, stats.model))
        stats.total_latency_s = time.perf_counter() - started
        self.last_stats = stats  # convenience for scripts; not for concurrent use
        self._log(prefs, shortlist, stats)
        return response, stats

    # ----------------------------------------------------------------- helpers

    def _rank(self, prefs: UserPreferences, shortlist: ShortlistResult,
              stats: RequestStats) -> RecommendationResponse:
        user_message = build_user_message(prefs, shortlist, self.settings.budget_low_max,
                                          self.settings.budget_medium_max)
        result: Optional[LLMResult] = None
        for attempt in range(1, MAX_LLM_ATTEMPTS + 1):
            stats.attempts = attempt
            try:
                result = self.llm.get_recommendations(SYSTEM_PROMPT, user_message)
                break
            except LLMInvalidOutput as exc:  # E3-20, E3-22..E3-24: retry once
                stats.llm_error = exc.kind
                log.warning("LLM output unusable (attempt %d/%d, %s): %s",
                            attempt, MAX_LLM_ATTEMPTS, exc.kind, exc)
            except LLMError as exc:  # E3-10..E3-15, E3-51: no retry
                stats.llm_error = exc.kind
                log.warning("LLM unavailable (%s): %s", exc.kind, exc)
                break

        if result is None:
            return self._fallback(prefs, shortlist)

        stats.llm_error = None
        stats.model = result.model
        stats.prompt_tokens = result.prompt_tokens
        stats.completion_tokens = result.completion_tokens
        stats.llm_latency_s = result.latency_s
        return self._from_llm(prefs, shortlist, result, stats)

    def _from_llm(self, prefs: UserPreferences, shortlist: ShortlistResult, result: LLMResult,
                  stats: RequestStats) -> RecommendationResponse:
        rows = shortlist.restaurants.set_index("id", drop=False)
        top_k = prefs.top_k

        # Keep only shortlisted IDs (E3-26), first occurrence of each (E3-27), sorted by the
        # model's rank with its list order as tie-break (E3-28), cut to top_k (E3-29).
        picks: list[tuple[str, Optional[str]]] = []
        seen: set[str] = set()
        ordered = sorted(enumerate(result.recommendations.recommendations),
                         key=lambda pair: (pair[1].rank, pair[0]))
        aliases = candidate_aliases(shortlist)  # the model sees "c1", "c2", ... (core.prompt)
        for _, rec in ordered:
            rid = rec.restaurant_id.strip()
            if rid not in rows.index:  # a real ID still works; otherwise map the short code back
                rid = aliases.get(rid.lower(), rid)
            if rid not in rows.index:
                stats.dropped_ids.append(rid)
                continue
            if rid in seen:
                continue
            seen.add(rid)
            explanation = rec.explanation.strip() or None  # E3-31
            picks.append((rid, explanation))
        if stats.dropped_ids:
            log.warning("LLM returned IDs not in the shortlist (dropped): %s", stats.dropped_ids)

        if not picks:  # E3-25: nothing usable -> rule-based ranking
            return self._fallback(prefs, shortlist)

        picks = picks[:top_k]
        # E3-30: fill missing slots from the pre-ranked shortlist, without explanations.
        for rid in shortlist.restaurants["id"]:
            if len(picks) >= top_k:
                break
            if rid not in seen:
                seen.add(rid)
                picks.append((rid, None))
                stats.filled_slots += 1

        # The model sometimes cites candidates by their short codes ("c12") despite the prompt;
        # put the restaurant names back so users never see internal codes.
        names = {alias: str(rows.loc[rid, "name"]) for alias, rid in aliases.items() if rid in rows.index}
        picks = [(rid, _replace_aliases(text, names) if text else text) for rid, text in picks]
        items = [_item(rows.loc[rid], rank, explanation)
                 for rank, (rid, explanation) in enumerate(picks, start=1)]  # renumbered 1..N
        summary = _replace_aliases(result.recommendations.summary.strip(), names) or None  # E3-35
        return RecommendationResponse(
            recommendations=items,
            summary=summary,
            relaxed_constraints=shortlist.relaxed_constraints,
            notes=shortlist.notes,
            source="llm",
        )

    def _fallback(self, prefs: UserPreferences, shortlist: ShortlistResult) -> RecommendationResponse:
        """Top K by pre-rank score, no explanations or summary (E3-52)."""
        top = shortlist.restaurants.head(prefs.top_k)
        items = [_item(row, rank, None) for rank, (_, row) in enumerate(top.iterrows(), start=1)]
        return RecommendationResponse(
            recommendations=items,
            relaxed_constraints=shortlist.relaxed_constraints,
            notes=shortlist.notes,
            source="fallback",
        )

    def _log(self, prefs: UserPreferences, shortlist: ShortlistResult, stats: RequestStats) -> None:
        log.info(
            "recommend location=%r budget=%s cuisines=%s min_rating=%s prefs=%r shortlist=%d "
            "relaxed=%s source=%s attempts=%d llm_error=%s model=%s tokens=%d/%d "
            "llm_latency=%.2fs total=%.2fs dropped=%d filled=%d semantic=%s",
            prefs.location, prefs.budget, prefs.cuisines, prefs.min_rating,
            prefs.additional_preferences[:100], stats.shortlist_size,
            shortlist.relaxed_constraints, stats.source, stats.attempts, stats.llm_error,
            stats.model, stats.prompt_tokens, stats.completion_tokens, stats.llm_latency_s,
            stats.total_latency_s, len(stats.dropped_ids), stats.filled_slots, stats.semantic,
        )
