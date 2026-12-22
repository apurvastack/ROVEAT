"""Semantic search over restaurant profiles and reviews (Phase 7, architecture.md section 14).

Free text like "quiet place to work" or "rooftop with live music" often maps to no tag, so
the keyword matcher in core.filters can't use it. Here each restaurant gets several
vectors from a small local embedding model (fastembed + ONNX; no API calls):

* one for its profile: type, cuisines, popular dishes, tags and listing types, which
  catches wishes about food ("filter coffee breakfast");
* one per review snippet, which catches atmosphere ("calm and peaceful cafe where you can
  actually take your laptop and work").

A restaurant's similarity to the free text is its best match among these. Tried on real
queries, one vector per restaurant was dominated by cuisine and dish lists (bars came top
for "quiet place to work"); the best-review match found the right places.

Similarity only reorders candidates when the shortlist is chosen: hard filters are
unchanged, and the LLM still makes the final ranking. Everything here is optional: without
the embeddings file, without fastembed, or with SEMANTIC_SEARCH=false,
load_semantic_search() returns None and ranking works as before.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence

import numpy as np
import pandas as pd

from core.cache import TTLCache
from core.config import Settings
from core.repository import RestaurantRepository

log = logging.getLogger(__name__)

# Bump when the texts that get embedded change, so old files are detected as out of date.
PROFILE_VERSION = 2
MAX_PROFILE_CHARS = 600
MAX_DISHES = 8
BUILD_HINT = "Run `python -m ingestion.build_embeddings` to rebuild it."
QUERY_CACHE_SIZE = 512
QUERY_CACHE_TTL_S = 24 * 3600


# ---------------------------------------------------------------------------
# Texts to embed
# ---------------------------------------------------------------------------

def _items(value: Any) -> list[str]:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    return [str(v).strip() for v in value if v is not None and str(v).strip()]


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def profile_text(row: pd.Series | dict) -> str:
    """What a restaurant is and serves, in plain words: name, type, cuisines, popular
    dishes, tags and listing types. Reviews are embedded separately (review_texts).

    Location and cost are left out: hard filters handle them, and they would only add
    noise to the similarity.
    """
    get = row.get
    parts = [str(get("name") or "").strip(), str(get("rest_type") or "").strip()]
    cuisines = _items(get("cuisines"))
    if cuisines:
        parts.append("Cuisines: " + ", ".join(cuisines))
    dishes = _items(get("dish_liked"))[:MAX_DISHES]
    if dishes:
        parts.append("Popular dishes: " + ", ".join(dishes))
    tags = [t.replace("_", " ") for t in _items(get("tags"))]
    if tags:
        parts.append("Known for: " + ", ".join(tags))
    listings = _items(get("listing_types"))
    if listings:
        parts.append("Listed under: " + ", ".join(listings))
    text = _squash(". ".join(p for p in parts if p))
    if len(text) > MAX_PROFILE_CHARS:
        text = text[:MAX_PROFILE_CHARS].rsplit(" ", 1)[0]
    return text


def review_texts(row: pd.Series | dict) -> list[str]:
    """The restaurant's review snippets, each embedded on its own."""
    return [_squash(t) for t in _items(row.get("review_snippets")) if _squash(t)]


def normalize_query(text: str) -> str:
    return " ".join(text.split()).casefold()


def _unit_rows(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.ndim == 1:
        matrix = matrix[None, :]
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


# ---------------------------------------------------------------------------
# Embedders
# ---------------------------------------------------------------------------

class Embedder(Protocol):
    model_name: str

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


class FastEmbedder:
    """Local embedding model via fastembed (ONNX Runtime on the CPU; no PyTorch, no API).

    The model is downloaded once into `cache_dir` (about 70 MB for bge-small) and loaded
    when this object is created, which takes about a second.
    """

    def __init__(self, model_name: str, cache_dir: Optional[Path] = None, query_prefix: str = ""):
        from fastembed import TextEmbedding  # imported here so the app runs without fastembed

        self.model_name = model_name
        self.query_prefix = query_prefix
        self._model = TextEmbedding(model_name=model_name,
                                    cache_dir=str(cache_dir) if cache_dir else None)

    def embed_documents(self, texts: Sequence[str], batch_size: int = 64) -> np.ndarray:
        vectors = list(self._model.embed(list(texts), batch_size=batch_size))
        return _unit_rows(np.vstack(vectors)) if vectors else np.zeros((0, 0), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        vector = next(iter(self._model.query_embed(self.query_prefix + text)))
        return _unit_rows(vector)[0]


def query_prefix_for(model_name: str) -> str:
    """Instruction that bge v1.5 models recommend before a short search query."""
    if model_name.startswith("BAAI/bge-") and model_name.endswith("-en-v1.5"):
        return "Represent this sentence for searching relevant passages: "
    return ""


# ---------------------------------------------------------------------------
# Stored index
# ---------------------------------------------------------------------------

class EmbeddingsError(Exception):
    """The embeddings file is missing, unreadable, or doesn't match the dataset or settings."""


@dataclass
class SemanticIndex:
    """Vectors grouped by restaurant: restaurant i owns rows starts[i] .. starts[i] + counts[i] - 1
    (its profile first, then one row per review snippet)."""

    ids: list[str]
    vectors: np.ndarray            # (total rows, dim), unit length
    counts: np.ndarray             # rows per restaurant, each >= 1
    model_name: str
    profile_version: int = PROFILE_VERSION
    starts: np.ndarray = field(init=False, repr=False)
    _pos: dict[str, int] = field(init=False, repr=False)

    def __post_init__(self):
        self.counts = np.asarray(self.counts, dtype=np.int64)
        self.vectors = (_unit_rows(self.vectors) if len(self.vectors)
                        else np.zeros((0, 0), dtype=np.float32))
        if len(self.counts) != len(self.ids):
            raise EmbeddingsError(f"{len(self.ids)} restaurants but {len(self.counts)} row counts")
        if len(self.ids) and (self.counts < 1).any():
            raise EmbeddingsError("every restaurant needs at least one vector")
        if int(self.counts.sum()) != len(self.vectors):
            raise EmbeddingsError(f"row counts add up to {int(self.counts.sum())}, "
                                  f"but there are {len(self.vectors)} vectors")
        self.starts = np.concatenate([[0], np.cumsum(self.counts)[:-1]]).astype(np.int64) \
            if len(self.counts) else np.zeros(0, dtype=np.int64)
        self._pos = {rid: i for i, rid in enumerate(self.ids)}

    @property
    def dim(self) -> int:
        return int(self.vectors.shape[1]) if len(self.vectors) else 0

    def __len__(self) -> int:
        return len(self.ids)

    def position(self, rid: str) -> Optional[int]:
        return self._pos.get(rid)

    def best_scores(self, query: np.ndarray, positions: Sequence[int]) -> np.ndarray:
        """For each restaurant position, its highest similarity to the query."""
        if len(positions) == 0:
            return np.zeros(0, dtype=np.float32)
        positions = np.asarray(positions, dtype=np.int64)
        counts = self.counts[positions]
        rows = np.concatenate([np.arange(s, s + c) for s, c in zip(self.starts[positions], counts)])
        sims = self.vectors[rows] @ np.asarray(query, dtype=np.float32)
        segment_starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
        return np.maximum.reduceat(sims, segment_starts)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.stem + ".tmp.npz")
        np.savez_compressed(tmp, ids=np.array(self.ids, dtype=object),
                            vectors=self.vectors.astype(np.float16),  # half the size, same ranking
                            counts=self.counts.astype(np.int32),
                            model_name=np.array(self.model_name),
                            profile_version=np.array(self.profile_version))
        tmp.replace(path)  # never leave a half-written file behind

    @classmethod
    def load(cls, path: Path) -> "SemanticIndex":
        if not path.exists():
            raise EmbeddingsError(f"Embeddings file not found: {path}. {BUILD_HINT}")
        try:
            with np.load(path, allow_pickle=True) as data:
                version = int(data["profile_version"]) if "profile_version" in data else 0
                if version != PROFILE_VERSION or "counts" not in data:
                    raise EmbeddingsError(f"Embeddings file {path} uses an older format. {BUILD_HINT}")
                return cls(ids=[str(i) for i in data["ids"]],
                           vectors=data["vectors"].astype(np.float32),
                           counts=data["counts"],
                           model_name=str(data["model_name"]),
                           profile_version=version)
        except EmbeddingsError:
            raise
        except Exception as exc:
            raise EmbeddingsError(f"Could not read embeddings file {path}: {exc}. {BUILD_HINT}") from exc

    def check_matches(self, repo_ids: Sequence[str], model_name: str) -> None:
        """Raise if the file was built from another model or another version of the dataset."""
        if self.model_name != model_name:
            raise EmbeddingsError(f"Embeddings were built with {self.model_name}, but EMBEDDING_MODEL is "
                                  f"{model_name}. {BUILD_HINT}")
        if set(self.ids) != set(repo_ids):
            raise EmbeddingsError(f"Embeddings don't match the dataset (was it rebuilt?). {BUILD_HINT}")


def build_index(repo: RestaurantRepository, embedder: Embedder) -> SemanticIndex:
    """Embed every restaurant's profile and review snippets, grouped by restaurant."""
    ids, counts, texts = [], [], []
    for _, row in repo.df.iterrows():
        own = [profile_text(row)] + review_texts(row)
        ids.append(str(row["id"]))
        counts.append(len(own))
        texts.extend(own)
    vectors = embedder.embed_documents(texts)
    return SemanticIndex(ids=ids, vectors=vectors, counts=np.array(counts), model_name=embedder.model_name)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

class SemanticSearch:
    """Scores restaurants by how closely their profile or reviews match a free-text wish.

    Safe for concurrent requests: the index is read-only, ONNX Runtime sessions can run in
    parallel, and the query cache has its own lock.
    """

    def __init__(self, index: SemanticIndex, embedder: Embedder):
        self.index = index
        self.embedder = embedder
        self._queries: TTLCache[np.ndarray] = TTLCache(QUERY_CACHE_SIZE, QUERY_CACHE_TTL_S)

    @property
    def model_name(self) -> str:
        return self.index.model_name

    def query_vector(self, text: str) -> np.ndarray:
        key = normalize_query(text)
        vector = self._queries.get(key)
        if vector is None:
            vector = _unit_rows(self.embedder.embed_query(key))[0]
            self._queries.put(key, vector)
        return vector

    def similarities(self, text: str, ids: Sequence[str]) -> Optional[np.ndarray]:
        """Best similarity of each restaurant to the text, aligned with `ids`.

        Returns None (meaning: rank without it) for blank text or if embedding fails, so a
        problem here never breaks a request. A restaurant missing from the index gets the
        lowest score among the others.
        """
        if not normalize_query(text) or len(ids) == 0:
            return None
        try:
            query = self.query_vector(text)
        except Exception as exc:  # a broken model must not break recommendations
            log.warning("Semantic search skipped: could not embed the query (%s)", exc)
            return None
        positions = [self.index.position(str(rid)) for rid in ids]
        known = [i for i, p in enumerate(positions) if p is not None]
        scores = np.full(len(ids), np.nan, dtype=np.float32)
        if known:
            scores[known] = self.index.best_scores(query, [positions[i] for i in known])
        floor = float(np.nanmin(scores)) if known else 0.0
        return np.nan_to_num(scores, nan=floor)


def load_semantic_search(settings: Settings, repo: RestaurantRepository,
                         embedder: Optional[Embedder] = None) -> Optional[SemanticSearch]:
    """Semantic search for this dataset, or None (with a log line saying why) if it's off,
    not built, out of date, or the model can't be loaded."""
    if not settings.semantic_search:
        log.info("Semantic search is off (SEMANTIC_SEARCH=false)")
        return None
    try:
        index = SemanticIndex.load(settings.resolved_embeddings_path)
        index.check_matches(list(repo.df["id"].astype(str)), settings.embedding_model)
    except EmbeddingsError as exc:
        log.warning("Semantic search is off: %s Ranking uses rating and votes only.", exc)
        return None
    try:
        embedder = embedder or FastEmbedder(settings.embedding_model, settings.resolved_embedding_cache_dir,
                                            query_prefix=query_prefix_for(settings.embedding_model))
        probe = np.asarray(embedder.embed_query("test"))
        if probe.shape[-1] != index.dim:
            raise ValueError(f"model gives {probe.shape[-1]} dimensions, the file has {index.dim}")
    except Exception as exc:
        log.warning("Semantic search is off: could not load %s (%s). Ranking uses rating and votes only.",
                    settings.embedding_model, exc)
        return None
    log.info("Semantic search on: %d restaurants, %d vectors, model %s",
             len(index), len(index.vectors), index.model_name)
    return SemanticSearch(index, embedder)
