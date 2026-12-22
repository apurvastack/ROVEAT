"""Build data/embeddings.npz for semantic search (Phase 7).

Run from the project folder, after building the dataset:
    python -m ingestion.build_embeddings

Embeds every restaurant's profile (type, cuisines, popular dishes, tags) and each of its
review snippets with the local model in EMBEDDING_MODEL. The first run downloads the model
(about 70 MB) into EMBEDDING_CACHE_DIR. Embedding all of them takes a few minutes on a
laptop CPU. Rebuild after rebuilding the dataset or changing EMBEDDING_MODEL; the API
detects an out-of-date file and turns semantic search off until you do.
"""

from __future__ import annotations

import sys
import time

from core.config import get_settings
from core.repository import DatasetError, RestaurantRepository
from core.semantic import FastEmbedder, build_index, query_prefix_for


def main() -> int:
    settings = get_settings()
    try:
        repo = RestaurantRepository.from_settings()
    except DatasetError as exc:
        print(f"FAILED: {exc}")
        return 1

    print(f"Loading {settings.embedding_model} (downloads once into {settings.resolved_embedding_cache_dir})")
    started = time.perf_counter()
    try:
        embedder = FastEmbedder(settings.embedding_model, settings.resolved_embedding_cache_dir,
                                query_prefix=query_prefix_for(settings.embedding_model))
    except ImportError:
        print("FAILED: fastembed is not installed. Run `pip install -r requirements.txt`.")
        return 1
    print(f"Model ready in {time.perf_counter() - started:.1f}s. "
          f"Embedding profiles and review snippets of {len(repo.df):,} restaurants...", flush=True)

    started = time.perf_counter()
    index = build_index(repo, embedder)
    elapsed = time.perf_counter() - started

    path = settings.resolved_embeddings_path
    index.save(path)
    size_mb = path.stat().st_size / 1e6
    print(f"Wrote {path}: {len(index):,} restaurants, {len(index.vectors):,} vectors x {index.dim} dims, "
          f"{size_mb:.1f} MB, in {elapsed:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
