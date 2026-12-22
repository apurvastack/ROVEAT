"""Phase 4: HTTP API for the recommendation service (architecture.md section 5.8).

Run from the project folder:
    uvicorn api.main:app --reload
Then open http://127.0.0.1:8000/docs

Edge-case IDs (E4-xx) refer to edge-case.md.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.config import Settings, get_settings
from core.filters import UnknownLocationError
from core.models import Metadata, RecommendationResponse, TopPick, UserPreferences
from core.repository import RestaurantRepository
from core.semantic import load_semantic_search
from core.service import RecommendationService

log = logging.getLogger("api")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"  # the ROVEAT web front end

MAX_BODY_BYTES = 16 * 1024  # E4-13: preferences are tiny; reject anything much larger


class HealthResponse(BaseModel):
    status: str
    restaurants: int
    llm_configured: bool
    llm_model: str
    semantic_search: bool


def _configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:  # don't override uvicorn's or a test runner's setup
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("api", "core"):
        logging.getLogger(name).setLevel(logging.INFO)


LOG_TEXT_CHARS = 80  # E4-10: free text is logged, but trimmed


def _prefs_for_log(prefs: UserPreferences) -> dict:
    """Preferences as a compact dict for the request log, with free text cut short."""
    data = prefs.model_dump(mode="json")
    text = data.get("additional_preferences") or ""
    if len(text) > LOG_TEXT_CHARS:
        data["additional_preferences"] = text[:LOG_TEXT_CHARS] + "..."
    return data


def create_app(service: Optional[RecommendationService] = None,
               settings: Optional[Settings] = None) -> FastAPI:
    """Build the app. Tests pass a ready service (with a fake LLM); normally the
    dataset is loaded once at startup (E4-07: startup fails clearly if it's missing)."""
    settings = settings or get_settings()

    init_lock = threading.Lock()

    def ensure_service(app: FastAPI) -> RecommendationService:
        """Build the service once. Normally called by the lifespan startup; also called on the
        first request, for serverless hosts (Vercel) that may not run ASGI lifespan events."""
        if getattr(app.state, "service", None) is None:
            with init_lock:  # requests run in a thread pool: build only once
                if getattr(app.state, "service", None) is None:
                    _configure_logging()
                    repo = RestaurantRepository.from_settings()  # raises DatasetError -> startup fails
                    # Optional: None (with a warning in the log) if the embeddings aren't built.
                    semantic = load_semantic_search(settings, repo)
                    svc = RecommendationService(repo, settings=settings, semantic=semantic)
                    log.info("Loaded %d restaurants; LLM %s (%s); semantic search %s",
                             svc.repo.get_metadata().restaurant_count,
                             "configured" if getattr(svc.llm, "available", True)
                             else "NOT configured: fallback only",
                             settings.llm_model, "on" if svc.semantic is not None else "off")
                    app.state.service = svc
        return app.state.service

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        _configure_logging()
        ensure_service(app)
        yield

    app = FastAPI(
        title="Restaurant Recommendation API",
        version="1.0.0",
        description="AI-powered restaurant recommendations for Bangalore, from the Zomato dataset. "
                    "Filters restaurants by your preferences, then an LLM (via Groq) ranks them and "
                    "explains each pick.",
        lifespan=lifespan,
    )
    app.state.service = service

    origins = settings.cors_origin_list
    if origins:  # E4-11: only when the UI is served from another origin; never "*" by default
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                           allow_headers=["Content-Type"])

    @app.middleware("http")
    async def limit_and_log(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:  # E4-13
            return JSONResponse(status_code=413, content={"detail": "Request body too large"},
                                headers={"X-Request-ID": request_id})
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        log.info("%s %s -> %d in %.0f ms [%s]", request.method, request.url.path,
                 response.status_code, elapsed_ms, request_id)
        return response

    @app.exception_handler(UnknownLocationError)
    async def unknown_location(_: Request, exc: UnknownLocationError):
        # E2-10, E4: same shape as FastAPI's own 422 validation errors.
        return JSONResponse(status_code=422, content={"detail": [{
            "type": "unknown_location",
            "loc": ["body", "location"],
            "msg": str(exc),
            "input": exc.location,
        }]})

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # E4-06: generic message to the client, full traceback in the logs only.
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    def _service(request: Request) -> RecommendationService:
        return ensure_service(request.app)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health(request: Request) -> HealthResponse:
        """Liveness check. Also reports whether AI explanations and semantic search are available."""
        svc = _service(request)
        return HealthResponse(
            status="ok",
            restaurants=svc.repo.get_metadata().restaurant_count,
            llm_configured=bool(getattr(svc.llm, "available", True)),
            llm_model=svc.settings.llm_model,
            semantic_search=svc.semantic is not None,
        )

    @app.get("/metadata", response_model=Metadata, tags=["recommendations"])
    def metadata(request: Request) -> Metadata:
        """Values for the preference form: locations, cuisines, budget tiers and rating range.
        Computed once at startup (E4-12)."""
        return _service(request).repo.get_metadata()

    @app.get("/top-picks", response_model=list[TopPick], tags=["recommendations"])
    def top_picks(request: Request,
                  location: Optional[str] = Query(None, max_length=100),
                  limit: int = Query(6, ge=1, le=20),
                  min_votes: int = Query(100, ge=0)) -> list[TopPick]:
        """Highest-rated restaurants (with at least `min_votes` votes), city-wide or in one
        location. Uses the dataset only, no LLM call, so it is cheap enough for a home page."""
        return _service(request).repo.top_rated(location=location, limit=limit, min_votes=min_votes)

    # Plain `def`, not `async def`: the Groq call blocks, so FastAPI runs this in its
    # thread pool and other requests are not stalled (E4-09).
    @app.post(
        "/recommendations",
        response_model=RecommendationResponse,
        tags=["recommendations"],
        responses={422: {"description": "Invalid preferences or unknown location"}},
    )
    def recommendations(prefs: UserPreferences, request: Request,
                        http_response: Response) -> RecommendationResponse:
        """Recommend restaurants for the given preferences.

        `source` says how the list was made: `llm` (ranked and explained by the LLM),
        `fallback` (the LLM was unavailable, so restaurants are sorted by rating and votes,
        without explanations) or `none` (nothing matched; see `message`).
        If the LLM fails, this still returns 200 with `source: "fallback"` (E4-05).
        A repeated identical search within the cache period is answered from the response
        cache without calling the LLM; the `X-Cache` header says `HIT` or `MISS`.
        """
        response, stats = _service(request).recommend_with_stats(prefs)
        http_response.headers["X-Cache"] = "HIT" if stats.cached else "MISS"
        log.info(
            "recommendations prefs=%s source=%s shortlist=%d results=%d relaxed=%s "
            "model=%s tokens=%d/%d llm_latency=%.2fs total_latency=%.2fs llm_error=%s cached=%s semantic=%s",
            _prefs_for_log(prefs), stats.source, stats.shortlist_size,
            len(response.recommendations), response.relaxed_constraints or "none",
            stats.model, stats.prompt_tokens, stats.completion_tokens,
            stats.llm_latency_s, stats.total_latency_s, stats.llm_error, stats.cached, stats.semantic,
        )
        return response

    # The ROVEAT web front end: its three files at fixed paths plus /assets, so unknown
    # paths and wrong methods on API routes still get the API's own 404 and 405 (E4-03, E4-04).
    if (WEB_DIR / "index.html").is_file():
        def _web_file(name: str):
            def serve() -> FileResponse:
                return FileResponse(WEB_DIR / name)
            return serve

        app.get("/", include_in_schema=False)(_web_file("index.html"))
        app.get("/app.js", include_in_schema=False)(_web_file("app.js"))
        app.get("/styles.css", include_in_schema=False)(_web_file("styles.css"))
        app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="web-assets")

    return app


app = create_app()
