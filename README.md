# ByteBrief

A live Hacker News wire: FastAPI backend, a background ingestion worker, an
in-memory cache, and a zero-build frontend (Tailwind via CDN + vanilla JS).
No database and no Node build step — Python 3.11+ and a few pinned libraries.

**Live demo:** https://bytebrief-6vft.onrender.com/

## How it works

A worker thread refreshes stories every minute into an in-memory snapshot;
the browser polls the cache every 90 seconds and never triggers a scrape.
Stories come from the first source that answers:

1. **HN Firebase API** — real scores, authors and comment counts
2. **RSS/Atom feeds** — timestamps and authors; scores stay `null`
3. **HTML scrape** of the HN front page — headlines and links only

Missing metrics are never invented. Each story is categorised by keyword
rules (AI & ML, Dev & Engineering, Show & Ask HN, Security & Infra, Science
& Hardware, Tech Culture) and ranked by a velocity heuristic,
`score / ((age_hours + 2) ** 1.8)`.

The reader drawer summarises articles through a fallback chain — primary
LLM, second LLM provider, local extractive summarizer, publisher-metadata
card — and labels which tier produced the text. Without an API key the
local tiers run, so the app works as-is. Thumbnails resolve the same way
(og:image → JSON-LD/in-article image → publisher feed → branded fallback)
in the background, so the feed never waits on them.

All outbound fetching goes through one SSRF-guarded fetcher: public
http(s) only, every redirect hop revalidated, hard timeouts, capped body
sizes.

## Run it

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py                    # http://localhost:8000
```

Tests (no network needed):

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Layout

```
app.py                  FastAPI entrypoint and routes
bytebrief/
  config.py             settings from environment variables
  worker.py             background refresh thread
  ingestion.py          the three story sources
  processor.py          normalise, dedupe, categorise, velocity, metrics
  cache.py              thread-safe story snapshot
  lifecycle.py          per-story velocity samples for the reader curve
  fetcher.py            SSRF-guarded HTTP client
  url_security.py       URL validation behind the fetcher
  extractor.py          article text extraction + brief cache
  summarizer.py         summary fallback chain
  thumbnails.py         thumbnail resolution + cache
static/
  index.html            page markup
  css/app.css
  js/app.js             UI logic
  js/theme-fx.js        WebGL theme/velocity-field effects
tests/
```

## API

| Endpoint | What it returns |
| --- | --- |
| `GET /` | the dashboard |
| `GET /api/news` | cached stories + metrics (`?refresh=true` queues a rate-limited refresh; `?mode=json\|rss\|html` picks a tier) |
| `GET /api/metrics` | cache age, source health, last error, worker status |
| `GET /api/scrape-summary?url=…&title=…` | summary, takeaways, and the tier that produced them |
| `GET /api/story/{id}/lifecycle` | velocity samples for one story |
| `POST /api/thumbnails/batch` | cached thumbnails for `{"items":[{"id","url","category"}]}`; misses resolve in the background |
| `GET /health` | worker and cache status |

## Configuration

Everything is environment variables; a project `.env` file is read at
startup without overriding real env vars. The ones you are most likely to
touch:

| Variable | Default | Meaning |
| --- | --- | --- |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | bind address |
| `REFRESH_INTERVAL_SECONDS` | `60` | worker refresh cadence |
| `STORY_LIMIT` | `30` | stories requested per refresh |
| `FETCH_TIMEOUT_SECONDS` | `8` | upstream request timeout |
| `MAX_WORKERS` | `8` | parallel story-detail fetches |
| `CUSTOM_FEED_URL` | — | extra RSS/Atom feed for tier 2 |
| `AI_API_KEY` (or `OPENAI_API_KEY`) | — | enables LLM summaries |
| `AI_BASE_URL` / `AI_MODEL` | OpenAI / `gpt-4o-mini` | any OpenAI-compatible endpoint works |
| `AI_FALLBACK_BASE_URL` / `AI_FALLBACK_API_KEY` / `AI_FALLBACK_MODEL` | — | second summary provider |
| `THUMBNAILS_ENABLED` | `1` | set `0` to skip thumbnail resolution |
| `THUMBNAIL_OVERRIDES` | — | JSON map of story id/URL → pinned image URL |

See `.env.example` for the AI settings and `bytebrief/config.py` for the
full list with defaults.

## Deployment

Any Python host works:

```bash
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1
```

Keep `--workers 1` — the cache is in process memory.
