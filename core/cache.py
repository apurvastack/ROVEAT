"""In-memory cache of recommendation responses for identical preference sets (Phase 7).

Groq's free tier allows only a few requests a minute, so repeating a search (pressing the
button again, or two people trying the same example) should not spend another LLM call.
Entries expire after a while and the least recently used ones are dropped when full.
The cache lives in the process: restarting the API empties it.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Generic, Hashable, Optional, TypeVar

from core.config import Settings
from core.models import UserPreferences

V = TypeVar("V")


class TTLCache(Generic[V]):
    """A small thread-safe LRU cache whose entries expire after `ttl_s` seconds.

    FastAPI runs the plain-`def` recommendation endpoint in a thread pool, so access is
    locked. A size or TTL of 0 turns the cache off.
    """

    def __init__(self, max_entries: int, ttl_s: float, clock: Callable[[], float] = time.monotonic):
        self.max_entries = max(0, int(max_entries))
        self.ttl_s = max(0.0, float(ttl_s))
        self._clock = clock
        self._data: OrderedDict[Hashable, tuple[float, V]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @property
    def enabled(self) -> bool:
        return self.max_entries > 0 and self.ttl_s > 0

    def get(self, key: Hashable) -> Optional[V]:
        if not self.enabled:
            return None
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.misses += 1
                return None
            stored_at, value = entry
            if self._clock() - stored_at >= self.ttl_s:
                del self._data[key]
                self.misses += 1
                return None
            self._data.move_to_end(key)  # most recently used
            self.hits += 1
            return value

    def put(self, key: Hashable, value: V) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._data[key] = (self._clock(), value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)  # least recently used

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = self.misses = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


def preferences_key(prefs: UserPreferences, settings: Settings) -> tuple[Any, ...]:
    """Cache key: the preferences, normalized so trivially different requests match,
    plus every setting that changes the answer (so editing .env never serves stale results)."""
    return (
        " ".join(prefs.location.split()).casefold(),  # locations match case-insensitively (E2-11)
        prefs.budget,
        tuple(sorted({c.strip().casefold() for c in prefs.cuisines if c.strip()})),
        round(prefs.min_rating, 1),
        " ".join(prefs.additional_preferences.split()).casefold(),
        prefs.top_k,
        settings.llm_model,
        settings.llm_json_mode,
        settings.llm_reasoning_effort,
        settings.llm_temperature,
        settings.llm_max_tokens,
        settings.shortlist_size,
        settings.budget_low_max,
        settings.budget_medium_max,
        settings.semantic_search,
        settings.semantic_weight,
        settings.embedding_model,
    )
