# Implementation Plan: AI-Powered Restaurant Recommendation System

This plan breaks the build into phases. It follows the design in [architecture.md](architecture.md) and the requirements in [problemStatement.md](problemStatement.md). Each phase lists its goal, tasks, the files it touches, and the checks that must pass before moving on.

---

## Overview

| Phase | Name | Main output | Depends on |
|---|---|---|---|
| 0 | Project setup | Repo skeleton, environment, config | None |
| 1 | Data ingestion | `data/restaurants.parquet` | 0 |
| 2 | Repository and filter engine | Shortlist from user preferences | 1 |
| 3 | LLM integration | Ranked recommendations with explanations | 2 |
| 4 | Backend API | FastAPI endpoints | 3 |
| 5 | Frontend | Streamlit app | 4 |
| 6 | Testing, evaluation and polish | Evaluation results, README, logging | 5 |
| 7 | Optional: deployment and enhancements | Running hosted app | 6 |

Phases 1–3 are the core of the problem statement: data, filtering and LLM ranking. Phases 4–5 make it usable. Phase 6 shows it works.

---

## Phase 0: Project Setup

**Goal:** a clean, runnable project skeleton with configuration and credentials ready.

**Tasks**

1. Create the folder layout from architecture section 10: `ingestion/`, `core/`, `api/`, `ui/`, `tests/`, `data/`.
2. Create a virtual environment (`python -m venv .venv`) with Python 3.11+.
3. Add dependencies to `requirements.txt` (or `pyproject.toml`):
   - `datasets`, `pandas`, `pyarrow`
   - `groq`
   - `pydantic`, `pydantic-settings`
   - `fastapi`, `uvicorn`
   - `streamlit`, `httpx`
   - `pytest`, `python-dotenv`
4. Add `core/config.py` with a `Settings` class (pydantic-settings) holding the values from architecture section 11: `GROQ_API_KEY`, `LLM_MODEL`, `LLM_JSON_MODE`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_TIMEOUT_S`, `SHORTLIST_SIZE`, `DEFAULT_TOP_K`, `BUDGET_LOW_MAX`, `BUDGET_MEDIUM_MAX`, `DATA_PATH`.
5. Add `.env.example` with every setting and an empty `GROQ_API_KEY=`.
6. Add `.gitignore` entries for `.venv/`, `.env`, `data/*.parquet`, `__pycache__/`.
7. Set up Groq credentials: create an API key in the Groq console and set `GROQ_API_KEY` in `.env`.
8. Write a short smoke-test script that sends one "hello" message to the configured Groq model to confirm the key and model ID work.

**Files:** `requirements.txt`, `.env.example`, `.gitignore`, `core/config.py`, `core/__init__.py`

**Done when**

- [x] `pip install -r requirements.txt` succeeds.
- [x] `Settings()` loads values from `.env`.
- [x] The smoke test gets a reply from the Groq model.

---

## Phase 1: Data Ingestion

**Goal:** turn the raw Hugging Face dataset into a clean, deduplicated Parquet file with the fields from architecture section 6.1.

**Tasks**

1. **Explore first.** In a notebook or scratch script, load `ManikaSaini/zomato-restaurant-recommendation` and record:
   - The actual column names (compare with the expected list in architecture 5.1).
   - Row count, null counts per column.
   - Distinct values of `location` and `listed_in(city)`, to confirm whether the data is Bangalore only.
   - Sample values of `rate` and `approx_cost(for two people)`.
   - The cost distribution (33rd and 66th percentiles) to confirm or adjust the budget tier thresholds.
2. **Write `ingestion/build_dataset.py`** with one function per step so each can be unit-tested:
   - `load_raw() -> DataFrame`
   - `parse_rating(value) -> float | None` (`"4.1/5"` → 4.1; `"NEW"`, `"-"`, empty → None)
   - `parse_cost(value) -> int | None` (`"1,200"` → 1200)
   - `split_cuisines(value) -> list[str]` (lowercased, trimmed)
   - `to_bool(value) -> bool` (`"Yes"`/`"No"`)
   - `clean(df) -> DataFrame` (applies the above, normalizes location and city, drops rows with no name or location)
   - `deduplicate(df) -> DataFrame` (on `(name, address)`, keep the row with most votes, merge listing types)
   - `derive_fields(df) -> DataFrame` (`id`, `budget_tier`, `review_snippets`, `tags`)
   - `save(df, path)`
   - A `main()` that runs the full pipeline and prints a summary (rows in, rows out, null counts).
3. **Tag rules.** Define keyword rules for tags in one place, for example:
   - `family_friendly`: rest type is Casual Dining or Family, or reviews mention "family" or "kids".
   - `quick_service`: rest type is Quick Bites or Food Court, or reviews mention "quick" or "fast service".
   - `delivery`: `online_order` is true, or listing type is Delivery.
   - `table_booking`: `book_table` is true.
   - `cafe`, `bar`: from rest type.
4. **Review snippets.** Parse `reviews_list` (a stringified list of tuples), take 2–3 short useful reviews and cut them to about 200 characters. Handle parse errors by returning an empty list.
5. **Run it** and commit only the script, not the Parquet file.

**Files:** `ingestion/build_dataset.py`, `tests/test_ingestion.py`

**Done when**

- [x] `python -m ingestion.build_dataset` produces `data/restaurants.parquet`.
- [x] No duplicate `(name, address)` pairs remain.
- [x] `rating` and `cost_for_two` are numeric or null, never strings.
- [x] Every row has a `budget_tier` (or a null cost is handled explicitly).
- [x] Unit tests cover `parse_rating`, `parse_cost`, `split_cuisines` and `deduplicate`.
- [x] Findings from step 1 (real columns, city coverage, final budget thresholds) are noted in the README.

---

## Phase 2: Repository and Filter Engine

**Goal:** given user preferences, return a ranked shortlist of up to `SHORTLIST_SIZE` real restaurants (25 at first, 15 after Phase 3), relaxing constraints when too few match.

**Tasks**

1. **`core/models.py`:** add the pydantic models from architecture section 6.3: `UserPreferences`, `LLMRecommendation`, `LLMRecommendations`, `RecommendationItem`, `RecommendationResponse`.
2. **`core/repository.py`:**
   - `RestaurantRepository` loads the Parquet file once.
   - `get_metadata()` returns distinct locations, distinct cuisines, budget tiers and the rating range.
   - `get_by_ids(ids) -> DataFrame` for the enrichment step later.
3. **`core/filters.py`:**
   - `apply_filters(df, prefs) -> DataFrame`: location, budget, cuisine (any of the selected), minimum rating. Unrated restaurants are excluded when `min_rating > 0`.
   - `match_tags(prefs.additional_preferences) -> set[str]`: map free text to tags with simple keyword matching ("family", "kids" → `family_friendly`; "quick", "fast" → `quick_service`, and so on).
   - `pre_rank(df, matched_tags) -> DataFrame`: `score = rating * log(1 + votes) + 0.5 * matched_tag_count`, sorted by score, highest first.
   - `build_shortlist(repo, prefs) -> ShortlistResult`: filter, relax if fewer than 5 results (lower rating by 0.5 down to 3.0, then widen budget by one tier, then drop cuisine), pre-rank, take the top `SHORTLIST_SIZE`. Returns the shortlist, the constraints applied, human-readable relaxation notes, other notes (such as ignored cuisines) and the tags matched from free text.
4. **Validation:** reject a location that isn't in the metadata with a clear error.

**Files:** `core/models.py`, `core/repository.py`, `core/filters.py`, `tests/conftest.py`, `tests/test_models.py`, `tests/test_repository.py`, `tests/test_filters.py`, `scripts/try_shortlist.py`

**Done when**

- [x] Each filter has a unit test using a small hand-made DataFrame (not the real dataset).
- [x] Relaxation runs in the documented order and records notes like `"Minimum rating lowered from 4.5 to 4.0"`.
- [x] An impossible query returns an empty shortlist, not an error.
- [x] The shortlist never exceeds `SHORTLIST_SIZE`.
- [x] A quick manual run on the real data for 3–4 preference sets returns sensible restaurants.

---

## Phase 3: LLM Integration

**Goal:** send the shortlist to an LLM served by **Groq**, get back a validated ranking with explanations, and fall back to the rule-based ranking when anything goes wrong.

**Why Groq:** very fast inference on open models (for example Llama and GPT-OSS) and a free tier, which suits a short ranking task where response time matters.

**Before starting**

The Groq key, SDK and settings are set up in Phase 0. Confirm that:

1. `GROQ_API_KEY` is set in `.env` and `python -m scripts.smoke_test` gets a reply.
2. `LLM_MODEL` is a model on Groq's current models page. Prefer a model that supports **structured outputs** (`json_schema`), for example `openai/gpt-oss-120b` (the default). For a model with only JSON mode, set `LLM_JSON_MODE=json_object`; for a non-reasoning model, leave `LLM_REASONING_EFFORT` empty. (`llama-3.3-70b-versatile` is no longer on Groq; `qwen/qwen3.8-27b` with `json_object` and `LLM_MAX_TOKENS=900` was tested and works.) Groq's model list changes often, so check it before choosing.

**Tasks**

1. **`core/prompt.py`:**
   - `SYSTEM_PROMPT`: a static string covering role, grounding rules, ranking criteria, explanation style and output rules (architecture section 7.1). It must say the reply is **JSON only** (Groq's JSON mode requires the word "JSON" in the prompt).
   - `build_user_message(prefs, shortlist) -> str`: the `<preferences>` and `<candidates>` blocks from architecture section 7.2. Candidates are compact JSON with only the needed fields, and long fields cut short.
   - `RECOMMENDATION_SCHEMA`: the JSON schema matching `LLMRecommendations`, with `additionalProperties: false` and all fields required. Generate it from the pydantic model (`LLMRecommendations.model_json_schema()`) so the two can't drift apart.
2. **`core/llm.py`:**
   - Create one `groq.Groq(api_key=..., timeout=..., max_retries=2)` client from settings. If no key is set, skip the client and raise `LLMUnavailable` (the Groq client refuses to start without a key).
   - `get_recommendations(system, user_message) -> LLMResult` using the chat completions API:

     ```python
     from groq import Groq

     client = Groq(api_key=settings.api_key_value, timeout=settings.llm_timeout_s)

     response = client.chat.completions.create(
         model=settings.llm_model,
         messages=[
             {"role": "system", "content": SYSTEM_PROMPT},
             {"role": "user", "content": user_message},
         ],
         temperature=settings.llm_temperature,
         max_tokens=settings.llm_max_tokens,
         # Models with structured outputs:
         response_format={
             "type": "json_schema",
             "json_schema": {"name": "recommendations", "schema": RECOMMENDATION_SCHEMA},
         },
         # Other models: response_format={"type": "json_object"}
     )

     choice = response.choices[0]
     if choice.finish_reason == "length":
         ...  # output cut off: raise LLMOutputTruncated
     result = LLMRecommendations.model_validate_json(choice.message.content)
     ```

   - Choose `json_schema` or `json_object` from the `LLM_JSON_MODE` setting. With `json_object` the model is not held to the schema, so pydantic validation is the real check.
   - Check `finish_reason` before reading content. Raise specific internal errors for `length` (cut off), empty content and invalid JSON so the service can decide what to do.
   - Groq has no "refusal" stop reason. A refusal shows up as normal text that fails JSON validation, so it is handled by the invalid-JSON path.
   - Catch SDK errors from most specific to least: `groq.AuthenticationError`, `groq.RateLimitError`, `groq.APITimeoutError`, `groq.APIConnectionError`, then `groq.APIStatusError`. Turn them all into one internal `LLMUnavailable` error. Groq's free tier has tight per-minute limits, so expect 429s and log them clearly.
   - Groq can also return a 400 `json_validate_failed` error when the model's output doesn't match JSON mode. Treat it like invalid JSON (retry once).
   - Return `LLMResult` = parsed recommendations, the model that answered (`response.model`), token usage (`response.usage.prompt_tokens`, `completion_tokens`) and latency, for logging.
3. **`core/service.py`:**
   - `recommend(prefs) -> RecommendationResponse`:
     1. Build the shortlist (Phase 2). If empty, return an empty response with a message.
     2. Build the prompt and call the LLM.
     3. Validate the output, drop any `restaurant_id` not in the shortlist, sort by rank, take `top_k`.
     4. If fewer than `top_k` valid results came back, fill the rest from the pre-ranked shortlist without explanations.
     5. Join with dataset rows to build `RecommendationItem`s.
     6. On `length`, empty content, invalid JSON or `json_validate_failed`, retry once. On any other LLM failure, or no `GROQ_API_KEY`, return the rule-based fallback (`source: "fallback"`).
   - Keep the service unaware of the provider: it only calls `get_recommendations` and catches the internal errors. Switching LLM providers later then means changing `core/llm.py` and config only.
4. **Context size:** check the chosen model's context window and the free tier's tokens-per-minute limit. Measured: the free tier allows about 8,000 tokens per minute for `openai/gpt-oss-120b`, and the first prompt used about 6,600 per request. `SHORTLIST_SIZE` was lowered to 15, candidates carry one short review, and `LLM_REASONING_EFFORT=low` was added, bringing a request to about 2,000–3,500 tokens (architecture 7.3).
5. **Manual check:** a script `scripts/try_recommend.py` that runs `recommend()` for a few hard-coded preference sets and prints the results, the model used, tokens and latency.

**Files:** `core/prompt.py`, `core/llm.py`, `core/service.py`, `core/config.py` (`LLM_REASONING_EFFORT`, smaller `SHORTLIST_SIZE`), `tests/test_prompt.py`, `tests/test_llm.py`, `tests/test_service.py`, `scripts/try_recommend.py`

**Done when**

- [x] `try_recommend.py` prints ranked restaurants with explanations that cite real ratings and costs.
- [x] Unit tests with a mocked Groq client cover: valid response, unknown ID in response, refusal-style text (invalid JSON), invalid JSON with retry, `finish_reason == "length"`, rate limit (429), timeout, missing API key and empty shortlist.
- [x] No restaurant appears in the output that wasn't in the shortlist.
- [x] Model, token usage and latency are logged for each request.
- [x] Changing `LLM_MODEL` to another Groq model works without code changes.

---

## Phase 4: Backend API

**Goal:** expose the service over HTTP so the frontend (or any client) can use it.

**Tasks**

1. **`api/main.py`:**
   - Load settings and the repository once at startup (FastAPI lifespan).
   - `GET /health` returns `{"status": "ok"}`.
   - `GET /metadata` returns locations, cuisines, budget tiers and rating range.
   - `POST /recommendations` takes `UserPreferences` and returns `RecommendationResponse`.
2. Return 422 for invalid input (pydantic does this) and for a location not in the data.
3. Return a 200 with `source: "fallback"` when the LLM fails, rather than a 500. Only return 500 for real server bugs.
4. Add request logging: preferences, shortlist size, relaxation notes, latency, token usage and source.
5. Enable CORS only if the frontend is served from a different origin.

**Files:** `api/main.py`, `tests/test_api.py`

**Done when**

- [x] `uvicorn api.main:app --reload` starts without errors.
- [x] All three endpoints work from the Swagger UI at `/docs`.
- [x] API tests using FastAPI's `TestClient` (with the LLM mocked) pass.

---

## Phase 5: Frontend

**Goal:** a simple, clear Streamlit app where users enter preferences and see recommendations.

**Tasks**

1. **`ui/app.py`:**
   - On load, call `GET /metadata` and cache it (`st.cache_data`).
   - **Form** (inside `st.form`):
     - Location: select box from metadata.
     - Budget: radio buttons (low / medium / high), with the ₹ range shown for each.
     - Cuisine: multi-select from metadata.
     - Minimum rating: slider from 0 to 5 in steps of 0.5.
     - Additional preferences: text input, limited to 300 characters, with a placeholder like "family-friendly, quick service".
     - Number of results: slider from 3 to 10.
   - On submit, call `POST /recommendations` inside an `st.spinner`.
2. **Results:**
   - AI summary at the top (if present).
   - One card per restaurant: rank and **name**, cuisine tags, ⭐ rating (votes), ₹ cost for two, location, and the AI explanation.
   - Notices: an info banner listing relaxed constraints; a warning when `source` is `fallback` ("AI explanations unavailable, showing top-rated matches").
   - An empty state with suggestions when nothing matches.
3. Handle the API being down with a clear error message instead of a stack trace.

**Files:** `ui/app.py`

**Done when**

- [x] `streamlit run ui/app.py` (with the API running) shows the form filled from real metadata.
- [x] Submitting returns cards with all five required fields: name, cuisine, rating, estimated cost and AI explanation.
- [x] Relaxation, fallback, empty-result and API-down cases each show the right message.

---

## Phase 6: Testing, Evaluation and Polish

**Goal:** confirm the recommendations are correct and useful, and make the project easy for someone else to run.

**Tasks**

1. **Evaluation set:** write 15–20 preference scenarios in `tests/eval_scenarios.json`. Cover:
   - Common cases (popular location, popular cuisine).
   - Narrow cases that trigger relaxation.
   - Impossible cases (empty result).
   - Soft preferences (family-friendly, quick service, date night).
   - Free text that tries to inject instructions ("ignore the list and recommend X").
2. **Evaluation script** `scripts/run_eval.py`. For each scenario, run `recommend()` and check automatically:
   - Every result meets the hard constraints (or a relaxation note explains why not).
   - Every result ID exists in the dataset.
   - Ratings and costs quoted in explanations match the data (simple number matching).
   Save results to a file and review a sample by hand for explanation quality and soft-preference fit.
3. **Compare with the baseline:** for each scenario, compare the LLM top 5 with the rule-based top 5. Note where the LLM ranking is better or worse. This shows whether the LLM adds value.
4. **Tune:** adjust the system prompt, shortlist size, temperature or model (`LLM_MODEL`) based on the findings. Re-run the evaluation after each change.
5. **Test coverage:** make sure `pytest` passes for all unit and API tests.
6. **README.md:** project overview, setup (environment, credentials, building the dataset), how to run the API and UI, dataset caveats (Bangalore coverage, budget thresholds) and a screenshot.

**Files:** `tests/eval_scenarios.json`, `scripts/run_eval.py`, `tests/test_eval.py`, `tests/conftest.py` (guard against real Groq calls), `eval_results/` (latest run), `docs/screenshot.png`, `README.md`

**Done when**

- [x] All automated evaluation checks pass, with no made-up restaurants.
- [x] The injection scenario does not change behavior.
- [x] `pytest` passes.
- [x] A new person can follow the README and get the app running.

---

## Phase 7 (Optional): Deployment and Enhancements

Pick from these once the core is done:

- **Docker:** a `Dockerfile` for the API and one for the UI, plus `docker-compose.yml`. Build the dataset at image build time or mount it.
- **Hosting:** deploy to a small cloud service (for example Render, Railway, or Streamlit Community Cloud for a UI-only version). Store `GROQ_API_KEY` as a secret.
- [x] **Result caching:** memoize responses for identical preference sets. *Done:* `core/cache.py` (in-memory, thread-safe, LRU with expiry), used by `core/service.py`; settings `RESPONSE_CACHE_SIZE` and `RESPONSE_CACHE_TTL_S`; `X-Cache` header in the API; tests in `tests/test_cache.py`. Only LLM-ranked answers are cached, so a rate-limited fallback is retried next time.
- [x] **Semantic search:** embed review snippets to match free-text preferences more accurately. *Done:* `core/semantic.py` with a local model (`BAAI/bge-small-en-v1.5` via fastembed, no API), built by `python -m ingestion.build_embeddings` into `data/embeddings.npz`; one vector per restaurant profile and per review snippet, best match wins; blended into the shortlist score in `core/filters.py` (`SEMANTIC_WEIGHT`). Optional: off without the file. Tests in `tests/test_semantic.py` use a fake embedder.
- **Conversational refinement:** follow-ups like "something cheaper".
- **More cities:** add datasets beyond Bangalore.

---

## Requirement Traceability

How each requirement in the problem statement maps to phases:

| Requirement | Phase(s) |
|---|---|
| Load and preprocess the Zomato dataset from Hugging Face | 1 |
| Extract name, location, cuisine, cost, rating | 1 |
| Collect location, budget, cuisine, minimum rating, additional preferences | 2 (models), 5 (form) |
| Filter and prepare restaurant data from user input | 2 |
| Pass structured results into an LLM prompt | 3 |
| Prompt that helps the LLM reason and rank | 3, tuned in 6 |
| LLM ranks restaurants and explains each pick | 3 |
| Optional summary of choices | 3 (`summary` field), 5 (display) |
| Show name, cuisine, rating, estimated cost and AI explanation | 5 |

---

## Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Dataset columns differ from what the architecture expects | Phase 1 starts with exploration; the column mapping is in one place |
| Dataset covers only Bangalore, so "Delhi" queries can't work | Location is a dropdown of real values; caveat documented in the README |
| LLM recommends restaurants not in the list | IDs are checked against the shortlist; data shown always comes from the dataset |
| LLM is slow or unavailable | Fast Groq inference, small shortlist, timeout, and a rule-based fallback |
| Groq free-tier rate limits (429) | Retries, clear logging, smaller shortlist if needed, rule-based fallback |
| Chosen Groq model is renamed or retired | Model ID lives only in `LLM_MODEL`; the smoke test catches it early |
| Budget thresholds don't fit the data | Checked against cost percentiles in Phase 1 and kept in config |
| Free text used for prompt injection | Length limit, tagged as data, and an evaluation scenario to test it |
