# Deployment plan: ROVEAT on Vercel

How to deploy ROVEAT (the FastAPI backend and the `web/` front end) to Vercel from the GitHub repo `apurvastack/ROVEAT`.

**Status:** repo changes from section 3, the dataset commit (2.1) and the lazy startup (2.5) are done; all 410 tests pass. Runtime packages measured at 219 MB without bytecode caches (pyarrow 130 MB). A Vercel build then failed with `LAMBDA_SIZE_EXCEEDED` (541 MB), so `pyarrow` was replaced with `fastparquet` (step 3 of 2.2): runtime packages are now about 128 MB unpacked, and the API returns identical results. Remaining: Vercel project setup (section 4) and the checks (section 5).

---

## 1. What gets deployed

| Piece | Deploy to Vercel? | How |
|---|---|---|
| `api/main.py` (FastAPI) | Yes | One Python serverless function that handles every route |
| `web/` (ROVEAT front end) | Yes | Served by the same FastAPI app: `/`, `/app.js`, `/styles.css`, `/assets/*` |
| `data/restaurants.parquet` | Yes | Bundled with the function and loaded at startup |
| `ui/` (Streamlit) | **No** | Streamlit needs a long-running server and websockets, which Vercel functions don't support. Keep it for local use, or host it separately (Streamlit Community Cloud, Render) with `API_URL` pointing at the Vercel deployment |
| `ingestion/`, `scripts/`, `tests/` | No | Build-time and dev tools only |
| Semantic search (`fastembed`, ONNX model, `embeddings.npz`) | **Not at first** | Too heavy for the function size limit (see section 2.2). Launch with `SEMANTIC_SEARCH=false`. The app already falls back to rating × votes |

The front end calls the API on the same origin (`const API = ""` in `web/app.js`), so everything runs on one Vercel domain and **CORS stays off**.

```
Browser ──► https://roveat.vercel.app/*  ──(rewrite)──► api/main.py (FastAPI, Python 3.12)
                                                         ├─ serves web/ (HTML, JS, CSS, assets)
                                                         ├─ GET  /metadata, /top-picks, /health
                                                         └─ POST /recommendations ──► Groq API
```

---

## 2. Blockers found in the current repo

### 2.1 The dataset isn't in git
`.gitignore` excludes `data/*.parquet`, and the README describes `restaurants.parquet` as generated and uncommitted. Vercel builds from git, so the deployed app would fail at startup with `DatasetError` (edge case E4-07).

**Fix:** commit the built file (3.2 MB). The build is deterministic, so committing it is safe. Add an exception to `.gitignore`:

```gitignore
data/*.parquet
!data/restaurants.parquet
```

*Rejected alternative:* running `ingestion/build_dataset.py` during the Vercel build. It downloads from Hugging Face on every deploy (slow, can fail, needs `datasets`, which is large).

### 2.2 The function bundle is too big
Vercel limits the uncompressed size of a Python function. The limit has been 250 MB; check the current number in Vercel's docs before you start. Sizes measured in the local `.venv`:

| Package | Size | Needed at runtime? |
|---|---|---|
| pyarrow | 130 MB | Yes (`pd.read_parquet`) |
| onnxruntime | 85 MB | Only for semantic search |
| pandas | 79 MB | Yes |
| numpy | 34 MB | Yes |
| ONNX model (`data/models/`) | 64 MB | Only for semantic search |
| `embeddings.npz` | 25 MB | Only for semantic search |
| streamlit, datasets, pytest | large | **No** |
| fastapi, pydantic, groq, etc. | ~10 MB | Yes |

The core runtime (pandas, pyarrow, numpy) is already about 245 MB before stripping, so it's close to the limit. Semantic search adds about 175 MB, which doesn't fit.

**Fix (in order, stop when the build fits):**
1. Split the requirements (section 3.2) so Vercel installs only runtime packages.
2. Launch with semantic search off.
3. If it's still too big, replace `pyarrow` with `fastparquet` (a few MB). `pd.read_parquet(path, engine="fastparquet")` reads the same file. Run `tests/test_repository.py` afterwards to confirm the list columns (`cuisines`, `tags`, ...) still load as lists.

### 2.3 `requirements.txt` mixes runtime and dev packages
Vercel installs everything in `requirements.txt`, including `streamlit`, `datasets` and `pytest`. See section 3.2.

### 2.4 The filesystem is read-only
Only `/tmp` is writable on Vercel. The app doesn't write at request time, but `fastembed` downloads its model into `data/models` on first use. That matters only if semantic search is turned on later (section 6).

### 2.5 Startup work happens in the `lifespan` hook
`create_app()` loads the dataset in the ASGI `lifespan` startup. Confirm on the first preview deploy that Vercel's Python runtime runs lifespan events (`/health` returns 200 with `restaurants > 0`). If it doesn't, add lazy initialisation as a safety net:

```python
def _service(request: Request) -> RecommendationService:
    if getattr(request.app.state, "service", None) is None:   # cold start without lifespan
        repo = RestaurantRepository.from_settings()
        semantic = load_semantic_search(settings, repo)
        request.app.state.service = RecommendationService(repo, settings=settings, semantic=semantic)
    return request.app.state.service
```

---

## 3. Changes to make in the repo

### 3.1 `vercel.json` and `index.py` (new, at the project root)

**Changed after the first deploy:** the first version rewrote every path (`/(.*)`) to `api/main.py`. The app built, but every URL returned FastAPI's `404 Not Found`, because the function received the rewrite destination as its path instead of the original URL. The fix is Vercel's FastAPI preset: a root entrypoint that exports `app`, which receives every request with its original path and needs no rewrites.

`index.py`:
```python
from api.main import app  # noqa: F401
```

`vercel.json`:
```json
{
  "$schema": "https://openapi.vercel.sh/vercel.json",
  "framework": "fastapi",
  "functions": {
    "index.py": {
      "maxDuration": 60,
      "memory": 1024,
      "includeFiles": "{data/restaurants.parquet,web/**}"
    }
  }
}
```

- **Entrypoint:** the FastAPI preset looks for `app` in `app.py`, `index.py`, `server.py`, `main.py`, `wsgi.py` or `asgi.py` at the root (or in `src/` or `app/`). With a preset, files in `api/` don't become separate functions. Locally, `uvicorn api.main:app` still works.
- **`maxDuration: 60`:** the Groq call has a 20 s timeout and up to two retries, so the worst case is about 60 s. The front end waits up to 90 s (`TIMEOUT_MS` in `web/app.js`), so the function times out before the browser does and the user sees an error instead of a hung page.
- **`memory: 1024`:** pandas plus the loaded dataset needs a few hundred MB. Lower it after checking real usage in the logs.
- **Bundle limit:** Vercel's documented limit for Python functions is 500 MB uncompressed.

### 3.2 Split the requirements

`requirements.txt` (what Vercel installs, runtime only):
```
pandas>=2.2
fastparquet>=2024.2    # instead of pyarrow, see 2.2
numpy
groq>=0.30
pydantic>=2.7
pydantic-settings>=2.3
python-dotenv>=1.0
fastapi>=0.111
```

`requirements-dev.txt` (local development, tests, ingestion, Streamlit):
```
-r requirements.txt
datasets>=2.19
fastembed>=0.10
uvicorn>=0.30
streamlit>=1.36
httpx>=0.27
pytest>=8.2
```

Change the README install step to `pip install -r requirements-dev.txt`. `httpx` stays in dev because FastAPI's `TestClient` needs it.

### 3.3 `.vercelignore` (new)

This keeps the upload small and stops design files, docs and tests from being served as static files:
```
.venv/
.env
.pytest_cache/
__pycache__/
tests/
scripts/
ingestion/
ui/
eval_results/
docs/
stitch_roveat_restaurant_discovery_app/
data/models/
data/embeddings.npz
*.md
*.txt
!requirements.txt
```

### 3.4 Pin the Python version
Vercel needs to run Python 3.12, which matches the local `.venv`. Add a `.python-version` file containing `3.12`. Some Vercel setups read the version from `pyproject.toml` (`requires-python`) instead; check the current docs and use whichever one Vercel honours.

---

## 4. Vercel project setup

1. **Import the repo:** vercel.com → Add New → Project → `apurvastack/ROVEAT`.
   - Framework preset: **Other**
   - Root directory: `./` (the repo root is the old `M1/` folder)
   - Build and output settings: leave empty; `vercel.json` covers them
2. **Environment variables** (Project → Settings → Environment Variables):

   | Name | Production | Preview | Notes |
   |---|---|---|---|
   | `GROQ_API_KEY` | ✅ secret | ✅ (optional, separate key) | Without it the app still works in fallback mode (no AI explanations) |
   | `SEMANTIC_SEARCH` | `false` | `false` | See 2.2 |
   | `LLM_MODEL` | `openai/gpt-oss-120b` | same | Default; set it explicitly so it's visible |
   | `CORS_ORIGINS` | *(empty)* | *(empty)* | Same origin, so not needed |

   The other settings (`SHORTLIST_SIZE`, `BUDGET_*`, cache values) can stay at their defaults from `core/config.py`. `.env` is never uploaded.
3. **Deploy:** push to a branch to get a Preview deployment, then check it (section 5) before merging to `main`, which deploys to Production.

---

## 5. Checks after deploying

Run these against the **preview** URL first, then against production:

- [ ] `GET /health` → `200`, `restaurants` > 0, `llm_configured: true`, `semantic_search: false`
- [ ] `GET /` loads the ROVEAT page, and the logo and images under `/assets/` load
- [ ] `GET /metadata` returns locations, cuisines and budget tiers, and the search form fills in
- [ ] `GET /top-picks?limit=6` returns 6 restaurants
- [ ] `POST /recommendations` with a real search → `source: "llm"` and explanations shown
- [ ] Repeat the same search → `X-Cache: HIT` (only if it reaches the same warm instance; see section 7)
- [ ] An unknown location → `422` with `type: unknown_location`
- [ ] `GET /does-not-exist` → `404` from FastAPI
- [ ] `/README.md`, `/.env.example` and `/architecture.md` are **not** served (`.vercelignore` works)
- [ ] Function logs show the startup line `Loaded N restaurants; LLM configured ...` and no tracebacks
- [ ] Cold start time (first request after idle) is acceptable. Expect a few seconds for importing pandas and loading the parquet file

A small script helps here: run `scripts/smoke_test.py` with its base URL set to the deployment.

---

## 6. Later: turning semantic search back on

Only query text needs embedding at request time; the restaurant vectors are already in `embeddings.npz`. Options, from most to least practical:

1. **Use a hosted embedding API for queries** (for example Hugging Face Inference or another provider serving the same `bge-small-en-v1.5`), and bundle only `embeddings.npz` (25 MB). This removes `onnxruntime` and the 64 MB model. It needs a small `Embedder` implementation in `core/semantic.py`, which already uses an embedder abstraction.
2. **Move the API to a container host** (Render, Fly.io, Railway, Cloud Run) where size isn't a problem, and keep Vercel for the static front end only. That requires setting `API` in `web/app.js` to the API URL and setting `CORS_ORIGINS`.
3. Bundle fastembed and the model in the function. This only works if Vercel's size limit has grown enough. Set `EMBEDDING_CACHE_DIR=/tmp/models`, or bundle the model, because `data/` is read-only.

---

## 7. Known trade-offs on serverless

- **The response cache is per instance.** `core/cache.py` is in memory, so cache hits happen only on a warm instance and the cache is lost on cold starts. That's fine for launch. If Groq free-tier quota becomes a problem, move the cache to Vercel KV or Upstash Redis.
- **Cold starts:** each new instance imports pandas and loads the dataset. Fluid Compute, Vercel's default for new projects, reuses instances and makes this less frequent.
- **Groq rate limits:** the free tier's tokens-per-minute limit is shared by all users. When it's hit, the app degrades to `source: "fallback"` (E4-05) rather than failing.
- **No abuse protection:** `/recommendations` is public and spends Groq quota. Consider Vercel's firewall rate limiting on `/recommendations` once the URL is shared.

---

## 8. Rollback

- Vercel keeps every deployment. In Deployments, pick the last good one and choose **Promote to Production** (instant, no rebuild).
- Config mistakes such as env vars need a redeploy after the fix, because env changes don't apply to existing deployments.

---

## 9. Task checklist

- [ ] Allow `data/restaurants.parquet` in `.gitignore` and commit it (2.1)
- [ ] Split into `requirements.txt` and `requirements-dev.txt`, and update the README (3.2)
- [ ] Add `vercel.json` (3.1), `.vercelignore` (3.3) and the Python version pin (3.4)
- [ ] Run the tests locally: `pytest` (all should still pass)
- [ ] Create the Vercel project and set the env vars (4)
- [ ] Push a branch, check the preview (5), and add lazy initialisation if lifespan doesn't run (2.5)
- [ ] If the build is too big, switch to `fastparquet` (2.2, step 3)
- [ ] Merge to `main` → production, then run section 5 again on the production URL
- [ ] Add a "Deploy" section to the README with the production URL
