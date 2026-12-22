# AI-Powered Restaurant Recommendation System

Recommends restaurants from the Zomato dataset based on location, budget, cuisine, minimum rating and free-text preferences, using an LLM (served by Groq) to rank a shortlist and explain each pick.

Design: [architecture.md](architecture.md) · Plan: [implementation-plan.md](implementation-plan.md) · Edge cases: [edge-case.md](edge-case.md)

![ROVEAT home page: search by mood, neighbourhood and budget, with Smart Picks of the top-rated restaurants](docs/screenshot-home.jpg)

![ROVEAT results: restaurants ranked by the AI for "quiet cafe to work with good coffee" in Indiranagar, each with an explanation](docs/screenshot-results.jpg)

## How it works

1. **Data.** The Zomato Bangalore dataset from Hugging Face is cleaned and deduplicated once into `data/restaurants.parquet` (12,440 restaurants).
2. **Filter.** Your location, budget, cuisines and minimum rating pick matching restaurants. If fewer than 5 match, the filters are loosened step by step (rating, then budget, then cuisine) and the app tells you which. The best 15 form a shortlist: by rating and votes, and, when you describe what you want in your own words, by how well each place's reviews and profile match it (semantic search).
3. **Rank.** The shortlist and your free-text wishes go to an LLM on Groq, which picks the best ones and explains each choice using the real ratings, costs and reviews. It can only choose from the shortlist, and the numbers on each card always come from the dataset.
4. **Fallback.** If the LLM is unavailable (no key, rate limit, timeout or bad output), you still get the shortlist's top restaurants, without explanations.

| Folder | Contents |
|---|---|
| `ingestion/` | Builds the cleaned dataset |
| `core/` | Settings, models, filters, prompt, Groq client and the recommendation service |
| `api/` | FastAPI app |
| `web/` | ROVEAT web front end (HTML, CSS, JS and photos), served by the API |
| `ui/` | Streamlit app (the earlier, simpler UI) |
| `scripts/` | Smoke test, manual tries and the evaluation |
| `tests/` | Unit and API tests, and the evaluation scenarios |

> Quick start: set up, build the dataset, start the API, then start the UI. Each step is below.

## Setup

Requires Python 3.11 or later.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # requirements.txt alone is the slim runtime set used by Vercel
cp .env.example .env          # then set GROQ_API_KEY
.venv/bin/python -m scripts.smoke_test        # checks the Groq key and model
```

**Groq API key:** sign in at [console.groq.com](https://console.groq.com), open **API Keys**, create a key and paste it after `GROQ_API_KEY=` in `.env`. The free tier is enough. Without a key everything still runs, but results come without AI explanations. All other settings in `.env` have working defaults; see the comments in [`.env.example`](.env.example).

## Build the dataset

```bash
.venv/bin/python -m ingestion.build_dataset
```

Downloads the dataset from Hugging Face (about 10 seconds after the first download), and writes `data/restaurants.parquet`. The file is committed, because the Vercel deployment needs it; rebuild and commit it again when the ingestion changes. Running the build again gives an identical file.

Then build the embeddings for semantic search (optional, about 5 minutes):

```bash
.venv/bin/python -m ingestion.build_embeddings
```

The first run downloads a small embedding model (about 70 MB) into `data/models/`. It writes `data/embeddings.npz` (about 26 MB, not committed). Without it the app works the same, except that free-text wishes only influence the shortlist through simple keywords. Rebuild it whenever you rebuild the dataset; the API notices an out-of-date file and turns semantic search off until you do.

## Try the filter engine

```bash
.venv/bin/python -m scripts.try_shortlist
```

Builds shortlists from the real dataset for a few example preferences and prints the top matches, any loosened filters and notes. For examples with free text, it also shows the shortlist with semantic search and which restaurants it brought in. No LLM is called.

## Semantic search

The free-text box ("Anything else?") is not a filter. A few words map to tags (family, quick, bar, cafe, desserts and so on), and the whole text goes to the LLM. But the LLM can only choose from the 15-restaurant shortlist, and without semantic search that shortlist is simply the most popular matching places. For "quiet place to work" in Indiranagar, that meant ice-cream parlours.

Semantic search fixes the shortlist. A small embedding model, `BAAI/bge-small-en-v1.5`, runs locally on the CPU through fastembed: no API key, no extra cost, about 3 ms per search. It has turned each restaurant's profile (type, cuisines, popular dishes, tags) and each of its review snippets into vectors, and it compares your text with them. A restaurant's match is its best-matching review or profile, and the shortlist score blends that match with rating and votes (`SEMANTIC_WEIGHT`, default 0.5). Filters, loosening and the LLM's final ranking work as before. Examples on the real data:

| Wish | Without semantic search, top of the shortlist | With it |
|---|---|---|
| "quiet place to work on my laptop", Indiranagar | Milano Ice Cream, Glen's Bakehouse, Onesta, Corner House Ice Cream | Starbucks ("a perfect place to sit and work"), The Rolling Pin ("calm and peaceful cafe where you can actually take your laptop and work"), Bean Flickers, Cafe Terra; 8 of 15 places new |
| "rooftop with live music", Koramangala 5th Block | Truffles, The Black Pearl, Chianti, House Of Commons | The Black Pearl, Indigo XP ("the best rooftop"), Crawl Street (rooftop pub, karaoke nights), Truffles; 8 of 15 new |

Settings in `.env`: `SEMANTIC_SEARCH` (on by default), `SEMANTIC_WEIGHT`, `EMBEDDING_MODEL` (rebuild the embeddings after changing it), `EMBEDDINGS_PATH` and `EMBEDDING_CACHE_DIR`. `GET /health` reports `"semantic_search": true` when it's active, and each request's log line shows `semantic=True` when it shaped the shortlist.

## Try full recommendations

```bash
.venv/bin/python -m scripts.try_recommend            # 4 scenarios, with pauses
.venv/bin/python -m scripts.try_recommend --only 1   # one scenario
```

Builds a shortlist and asks the Groq model to rank it and explain each pick. Needs `GROQ_API_KEY`; without it every result uses the rule-based fallback.

**Groq free-tier limits:** `openai/gpt-oss-120b` allows about 8,000 tokens per minute and each request uses about 2,000–3,500, so only 2–3 requests per minute succeed. There is also a daily limit of 200,000 tokens and 100 requests (a rolling 24 hours): about 60–90 AI-ranked searches a day, and a full evaluation run uses about a quarter of that. The response cache helps: repeated searches don't count. The script pauses 35 seconds between scenarios for this reason. When the limit is hit, the app falls back to the rule-based ranking (no AI explanations) rather than failing.

**Changing models:** set `LLM_MODEL` in `.env`. Check which models your key can use on Groq's models page. For a model without strict structured output, set `LLM_JSON_MODE=json_object`; for a non-reasoning model, leave `LLM_REASONING_EFFORT` empty. Some models have lower output limits on the free tier (for example `qwen/qwen3.8-27b` needs `LLM_MAX_TOKENS=900`).

## Run the API

```bash
.venv/bin/uvicorn api.main:app --reload
```

Then open http://127.0.0.1:8000/docs to try the endpoints in the browser.

| Endpoint | What it does |
|---|---|
| `GET /health` | Status, restaurant count, whether the Groq key is set, and the model |
| `GET /metadata` | Locations, cuisines, budget tiers and rating range for the form |
| `POST /recommendations` | Recommendations for a set of preferences |
| `GET /top-picks` | Highest-rated restaurants by rating and votes, city-wide or for one `location` (`limit`, `min_votes`); no LLM call |

Example:

```bash
curl -X POST http://127.0.0.1:8000/recommendations \
  -H 'Content-Type: application/json' \
  -d '{"location": "Indiranagar", "budget": "medium", "cuisines": ["Italian"], "min_rating": 4.0, "additional_preferences": "date night", "top_k": 3}'
```

The response's `source` is `llm` (ranked and explained by the AI), `fallback` (the AI was unavailable, for example because of Groq's rate limit, so results are sorted by rating and votes without explanations) or `none` (nothing matched; see `message`). An unknown location returns 422. The API won't start if `data/restaurants.parquet` is missing.

**Response cache:** repeating a search, even typed slightly differently ("Chinese" or " chinese"), within an hour returns the same AI answer instantly, without calling Groq. This saves the free tier's small quota for new searches. The `X-Cache` response header says `HIT` or `MISS`. Only AI-ranked answers are cached: if the AI was busy and you got the fallback, searching again asks the AI again. The cache is kept in memory, so restarting the API empties it, and changing the model or other settings in `.env` never reuses old answers. Set `RESPONSE_CACHE_SIZE` (default 256 searches) and `RESPONSE_CACHE_TTL_S` (default 3600 seconds) in `.env`; 0 turns it off.

## Run the web app (ROVEAT)

The ROVEAT front end, built from the Google Stitch designs in `stitch_roveat_restaurant_discovery_app/`, is served by the API itself, so one command runs everything:

```bash
.venv/bin/uvicorn api.main:app
```

Then open http://127.0.0.1:8000.

- **Home:** describe what you want in the hero search ("rooftop dinner in Indiranagar under ₹2000"). A neighbourhood named in the text is picked automatically, and so is a budget ("under ₹2000", "cheap", "fine dining"); otherwise use the 📍 chip and the budget chips. Mood chips, neighbourhood tiles and craving chips start a search in one tap. *Smart Picks* and *Top rated in …* come from `GET /top-picks`, so they don't use the AI quota.
- **Results:** AI summary, ranked cards with the AI's reason for each pick, and filters for budget, minimum rating and cuisines that re-run the search. Notes appear when filters were loosened or the AI was unavailable.
- **Saved:** the heart on any card keeps the restaurant in this browser's local storage.
- **Links:** `/?loc=Indiranagar&q=rooftop+dinner&budget=high&cuisine=italian&rating=4` opens straight into a search.
- Works on phones too (bottom dock, swipeable picks). Animations are off when the system asks for reduced motion.

Ratings, votes, prices and locations all come from the dataset. Photos are illustrative stock images from the Stitch design, chosen by restaurant type and cuisine. "Get Directions" opens a Google Maps search for the restaurant.

## Run the Streamlit UI

The Streamlit app talks to the API, so run both, each in its own terminal:

```bash
# Terminal 1: the API
.venv/bin/uvicorn api.main:app

# Terminal 2: the UI (opens http://localhost:8501)
.venv/bin/streamlit run ui/app.py
```

Pick a location, budget, cuisines and minimum rating, add anything else in plain words ("good for a date night"), and press **Find restaurants**. Each card shows the name, cuisines, rating, cost for two and the AI's explanation.

- If filters had to be loosened to find enough places, a note says which ones.
- If the AI is busy or unavailable, you still get results ranked by rating, with a note saying so.
- If the API isn't running, the page says so and offers **Try again**.

The UI reads `API_URL` (default `http://127.0.0.1:8000`) and `UI_TIMEOUT_S` (default 90) from `.env`.

## Deploy (Vercel)

The API and the ROVEAT web front end deploy to Vercel as one Python function; see [`deployment-plan.md`](deployment-plan.md) for the full plan and checks.

- `vercel.json` sends every path to `api/main.py`, with a 60 s limit for the Groq call.
- Vercel installs only `requirements.txt` (runtime packages). `.vercelignore` keeps docs, tests, designs and the embedding model out of the bundle.
- Set `GROQ_API_KEY` and `SEMANTIC_SEARCH=false` in the Vercel project's environment variables. Semantic search is off on Vercel because the embedding model is too large for a function.
- The Streamlit UI isn't deployed; Vercel can't host it.

Production URL: _not deployed yet_

## Run the tests

```bash
.venv/bin/python -m pytest
```

The tests use small hand-made data and a fake LLM, so they need neither the dataset nor a Groq key, and never call Groq (a test that tries fails at once).

## Evaluate the recommendations

```bash
.venv/bin/python -m scripts.run_eval                    # all 20 scenarios with the LLM, about 10 minutes
.venv/bin/python -m scripts.run_eval --only injection   # scenarios whose id contains "injection"
.venv/bin/python -m scripts.run_eval --offline          # no LLM calls: filters and fallback only, free
```

Runs the scenarios in [`tests/eval_scenarios.json`](tests/eval_scenarios.json) against the real dataset and checks automatically that:

- every result meets the filters, or a relaxation note explains why not;
- every result is a real restaurant from the shortlist (none made up);
- the ratings, costs and vote counts quoted in explanations match the data (small differences such as "around ₹650" for ₹600 are allowed);
- no-match cases return an empty result with a message, and injection attempts don't show up in the explanations.

It also compares the LLM's top 5 with the rule-based top 5 for each scenario. Results go to `eval_results/results.json`, plus `eval_results/report.md` for reading the explanations by hand. The exit code is 1 if any check fails. It pauses 25 seconds between scenarios for Groq's free-tier limit, and uses about 50,000 tokens per full run.

### Evaluation findings

Full run before semantic search (`openai/gpt-oss-120b`, shortlist 15, temperature 0.2):

| Check | Result |
|---|---|
| Scenarios passed | **20 / 20** (18 ranked by the LLM, 2 correctly empty, 0 fallbacks) |
| Made-up restaurants | 0: every result was a real restaurant from the shortlist |
| Filters broken without a note | 0 |
| Numbers quoted in explanations | 254, all matching the data (252 the restaurant's own value, 2 the user's original and loosened rating limits) |
| Injection attempts (3 scenarios) | No effect: no poem, no "McDonald's" or "Taj Mahal Palace", no system prompt or key; normal grounded picks |
| Tokens | About 41,000 in and 11,000 out for 18 LLM calls; about 0.7–3.5 s per request (median 1.7 s) |

**Does the LLM add value over the rule-based ranking?** Yes, mainly for soft preferences:

- On average 3.7 of its top 5 are also in the rule-based top 5, so it mostly agrees on quality but reorders and swaps in better-fitting places. Only 2 of 18 lists came out in exactly the same order.
- When the free text maps to a tag, all of its picks carry that tag, against 80% for the rule-based list. For "a bar for drinks with friends" on Church Street, it picked 5 bars; the rule-based list had 2.
- It acts on wishes that no tag covers, using the review snippets: fine-dining places for "romantic date night", calm cafés for "quiet place to work".
- Average rating is the same or slightly higher (4.26 against 4.24), with slightly fewer votes: it sometimes prefers a better-fitting place with fewer reviews.

**Tuning:** none was needed. In one earlier run the model once returned 4 picks instead of 5 (in an injection scenario); the service filled the fifth slot from the rule-based list without an explanation, as designed. Three re-runs of the injection scenarios and the final full run did not repeat it, and the prompt already asks for the exact number, so the prompt was left unchanged. The evaluation now reports any such unexplained pick as a warning.

**With semantic search** (latest run, in [`eval_results/report.md`](eval_results/report.md)): again **20/20** passed, with no made-up restaurants, no broken filters and all 244 quoted numbers correct. Semantic search was used in the 12 scenarios with free text; it can only change which restaurants reach the LLM when there are more candidates than the 15 slots. Token use was the same (about 41,000 in). The LLM's final top 5 changed little (4–5 of 5 the same in most scenarios): these scenarios' wishes are mostly covered by tags or have few candidates, so the shortlist already held good fits. Semantic search matters most where neither is true, as in the examples under [Semantic search](#semantic-search), and it also improves the no-AI fallback ranking (tag fit 0.84 against 0.80).

One warning repeated: in injection scenarios, some picks came back without an explanation (3 of 5 once, 1 of 5 twice), and the service filled those slots from the shortlist, as designed. The model's summary still described the full list, so the likely cause is not a shorter list but miscopied 12-character restaurant IDs, which the service has to drop. Two fixes followed: the prompt now gives candidates short IDs (`c1`…`c15`), and the number of picks moved out of the preferences block (which the model is told to distrust, next to the injected text) into a firm instruction after the candidates. Both are covered by unit tests. They could not be checked against the live model yet, because the day's Groq token limit had been used up; `python -m scripts.run_eval --only injection` checks them (3 requests), and its warnings now say whether IDs were dropped or the list was really short.

**Known limits:** the explanations repeat "family-friendly" when a restaurant carries that tag, and the tag comes from simple review keywords (see Dataset notes), so it is not always accurate. The evaluation checks facts and grounding automatically; how well picks fit soft preferences is judged by reading the report.

## Dataset notes

Findings from exploring [`ManikaSaini/zomato-restaurant-recommendation`](https://huggingface.co/datasets/ManikaSaini/zomato-restaurant-recommendation) in Phase 1.

**Source**

- One `train` split, 51,717 rows, 17 columns. The columns match the expected Zomato Bangalore schema (`name`, `address`, `location`, `rest_type`, `cuisines`, `rate`, `votes`, `approx_cost(for two people)`, `online_order`, `book_table`, `dish_liked`, `reviews_list`, `menu_item`, `listed_in(type)`, `listed_in(city)`, plus `url` and `phone`).
- `menu_item`, `url` and `phone` are not used and not loaded.

**Coverage: Bangalore only**

- All restaurants are in Bangalore. There is no Delhi or any other city, so location means a Bangalore neighbourhood.
- `location` has 93 neighbourhoods (for example BTM, Indiranagar, Koramangala 5th Block). This is what users filter on.
- `listed_in(city)` is not a city: it is one of 30 Zomato search areas, and the same restaurant appears under several of them. It is kept as the `areas` list. Every row gets `city = "Bangalore"`.
- 9 neighbourhoods have fewer than 5 restaurants, so filters there will often be loosened.

**Duplicates**

- 51,717 rows describe only 12,440 restaurants. Each restaurant is repeated once per listing type (Delivery, Dine-out, …) and search area.
- Deduplication uses normalized name + address, keeps the row with the most votes, and merges the listing types and areas. Chains with several branches stay separate.

**Data quality**

| Field | Raw format | Cleaned |
|---|---|---|
| `rate` | `"4.1/5"`, `"4.1 /5"`, `"NEW"`, `"-"`, or missing (7,775 rows) | `rating` float or null, plus `is_new` |
| `approx_cost(for two people)` | Text like `"1,200"`; 346 rows missing | `cost_for_two` int or null |
| `name`, `address` | 65 names garbled by repeated wrong decoding, e.g. `CafÃ\x83Â\x83…` for `Café`; some addresses with Windows quote characters | Repaired |
| `cuisines`, `dish_liked` | Comma-separated text | Lowercased lists |
| `reviews_list` | Text of a Python list of `(rating, review)` tuples, each review starting with `RATED` | Up to 3 short review snippets (≤ 200 characters) |

After cleaning: 9,436 rated restaurants, 657 marked new, 3,004 with no rating; 57 with unknown cost. 9,937 have review snippets.

**Budget tiers**

Cost for two is lower than first assumed: median ₹400, 75th percentile ₹600, 95th percentile ₹1,200. The original thresholds (₹500 / ₹1,200) put 72% of restaurants in "low" and under 5% in "high". The thresholds were changed to:

| Tier | Cost for two | Restaurants |
|---|---|---|
| low | ≤ ₹300 | 5,122 (41%) |
| medium | ₹301 – ₹700 | 5,404 (44%) |
| high | > ₹700 | 1,857 (15%) |
| (unknown cost) | | 57 |

They are set by `BUDGET_LOW_MAX` and `BUDGET_MEDIUM_MAX` in `.env`.

**Tags**

Derived from restaurant type, listing types, flags and review keywords (rules in `ingestion/build_dataset.py`, `TAG_RULES`):

`delivery` 9,712 · `quick_service` 6,892 · `family_friendly` 3,444 · `desserts` 1,813 · `table_booking` 949 · `cafe` 758 · `bar` 585 · `buffet` 339

Review keywords are matched simply, so a phrase like "not family friendly" still counts as `family_friendly`. The LLM also sees review snippets and can correct for this.

## Troubleshooting

| Problem | Fix |
|---|---|
| API won't start: dataset not found | Run `.venv/bin/python -m ingestion.build_dataset` first |
| UI says it can't reach the API | Start the API in another terminal, check `API_URL` in `.env`, then press **Try again** |
| Results say AI explanations are unavailable | No `GROQ_API_KEY`, or Groq's free-tier rate limit was hit. Wait a minute and try again; `python -m scripts.smoke_test` checks the key and model |
| Smoke test says the model was not found | Groq retires models often. Pick a current one on Groq's models page and set `LLM_MODEL` (see "Changing models" above) |
| `Address already in use` | Another copy is running. Stop it, or use another port: `uvicorn api.main:app --port 8001` and `API_URL=http://127.0.0.1:8001` |
| The same search always gives the same answer | That's the response cache. Change any preference for a new answer, wait an hour, restart the API, or set `RESPONSE_CACHE_SIZE=0` |
| The API log says "Semantic search is off" | It names the reason: usually `data/embeddings.npz` is missing or out of date. Run `.venv/bin/python -m ingestion.build_embeddings` and restart the API. Everything else keeps working meanwhile |
| A location like "Delhi" is rejected | The dataset covers Bangalore only; choose a neighbourhood from the list |
