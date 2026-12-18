# ByteBrief

**A live Hacker News wire that reads the front page so you don't have to refresh it.**

ByteBrief watches Hacker News continuously, ranks what's actually gaining
traction right now, sorts it into topics, and lets you read a short brief of
any article without leaving the page. It is a single FastAPI process with an
in-memory cache and a zero-build frontend — no database, no Node toolchain,
no build step. Clone it, install six Python packages, run one command.

**Live demo:** https://bytebrief-6vft.onrender.com/

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688)
![No build step](https://img.shields.io/badge/frontend-zero--build-orange)

---

## What you get

- **A front page ranked by momentum, not just points.** Every story gets a
  velocity score — `score / ((age_hours + 2) ** 1.8)` — so a story climbing
  fast in its first hour outranks a stale one sitting on old points. The
  lead story, rails, and grids all follow that ranking.
- **Topics instead of one long list.** Stories are classified by keyword
  rules into AI & ML, Dev & Engineering, Show & Ask HN, Security & Infra,
  Science & Hardware, and Tech Culture, with per-category counts and
  filtering.
- **A reader drawer with honest summaries.** Open any story and ByteBrief
  extracts the article text and summarises it through a fallback chain
  (below). The drawer labels which tier produced the text, so you always
  know whether you're reading an LLM brief, a local extractive summary, or
  just the publisher's own description.
- **A velocity curve per story.** The worker samples each story's score over
  time, and the reader plots how it climbed — useful for telling a story
  that's still rising from one that already peaked.
- **Thumbnails that never block the feed.** Images resolve in the
  background (og:image → structured data / in-article image → publisher
  feed → branded fallback card) and are cached for a week. The page renders
  immediately; pictures fill in as they arrive.
- **The small things:** full-text search over the current wire, a command
  palette, bookmarks saved in your browser, auto-refresh toggle, dark
  themes with a WebGL velocity-field backdrop, and a layout that works on
  a phone.

## How it works

```mermaid
flowchart LR
    subgraph Sources
        A[HN Firebase API]
        B[RSS / Atom feeds]
        C[HN front-page HTML]
    end
    A --> W[Ingestion worker<br/>every 60s]
    B --> W
    C --> W
    W --> P[Processor<br/>dedupe · categorise · velocity]
    P --> K[(In-memory<br/>snapshot cache)]
    K --> API[FastAPI routes]
    API --> UI[Browser<br/>polls every 90s]
    UI -->|open story| S[Summary fallback chain]
    UI -->|thumbnails| T[Thumbnail resolver]
```

### Ingestion: three tiers, first one that answers wins

A background worker thread refreshes the wire every minute into an
in-memory snapshot. Browsers only ever read that snapshot — a page view
never triggers a scrape, so the site stays fast and HN sees one polite
client instead of one per visitor.

1. **HN Firebase API** — the real thing: scores, authors, comment counts,
   timestamps.
2. **RSS/Atom feeds** (hnrss front page + newest-with-points, plus an
   optional feed of your own) — titles, links, authors, timestamps. Scores
   aren't in the feed, so they stay `null`.
3. **HTML scrape** of the HN front page — headlines and links only, as a
   last resort.

That honesty rule runs through the whole app: **missing metrics are never
invented.** If a tier doesn't provide a number, the UI shows it as unknown
rather than making one up.

### Summaries: a fallback chain, labelled

When you open a story, the article is fetched and its text extracted, then
summarised by the first tier that succeeds:

1. **Primary LLM** — any OpenAI-compatible endpoint (OpenAI by default).
2. **Second LLM provider** — e.g. OpenRouter, if configured.
3. **Local extractive summarizer** — sentence-salience scoring in pure
   Python, no network, no key.
4. **Publisher metadata card** — the page's own description, when nothing
   else is available.

No API key? Tiers 3–4 still run, so the reader works out of the box.
Briefs are cached, and concurrent requests for the same article share one
fetch instead of stampeding the publisher.

### Safety: one guarded door for all outbound traffic

ByteBrief fetches arbitrary URLs from the internet, so every outbound
request goes through a single SSRF-guarded fetcher: public http(s)
addresses only, private/loopback/link-local ranges rejected, every
redirect hop revalidated, hard timeouts, and capped response sizes.
Article extraction, thumbnails, and ingestion all share it — there is no
second, less careful path.

## Quick start

Requires Python 3.11+.

```bash
git clone https://github.com/clairvoyant-69/bytebrief.git
cd bytebrief
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:8000. That's it — the worker starts with the app,
the first snapshot lands within a few seconds, and summaries run on the
local tiers until you add an API key.

To enable LLM briefs, copy `.env.example` to `.env` and set `AI_API_KEY`
(or `OPENAI_API_KEY`). Any OpenAI-compatible endpoint works via
`AI_BASE_URL` / `AI_MODEL`.

## Configuration

Everything is environment variables; a project `.env` file is read at
startup without overriding real environment variables. The ones you're
most likely to touch:

| Variable | Default | Meaning |
| --- | --- | --- |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Bind address |
| `REFRESH_INTERVAL_SECONDS` | `60` | Worker refresh cadence |
| `STORY_LIMIT` | `30` | Stories requested per refresh |
| `FETCH_TIMEOUT_SECONDS` | `8` | Upstream request timeout |
| `MAX_WORKERS` | `8` | Parallel story-detail fetches |
| `CUSTOM_FEED_URL` | — | Extra RSS/Atom feed for tier 2 |
| `AI_API_KEY` (or `OPENAI_API_KEY`) | — | Enables LLM summaries |
| `AI_BASE_URL` / `AI_MODEL` | OpenAI / `gpt-4o-mini` | Primary summary provider |
| `AI_FALLBACK_BASE_URL` / `AI_FALLBACK_API_KEY` / `AI_FALLBACK_MODEL` | — | Second summary provider |
| `THUMBNAILS_ENABLED` | `1` | Set `0` to skip thumbnail resolution |
| `THUMBNAIL_OVERRIDES` | — | JSON map of story id/URL → pinned image URL |

The full list with defaults lives in `bytebrief/config.py`.

## API

The frontend is a client of the same JSON API you can use directly:

| Endpoint | What it returns |
| --- | --- |
| `GET /` | The dashboard |
| `GET /api/news` | Cached stories + metrics. `?refresh=true` queues a rate-limited refresh; `?mode=json\|rss\|html` pins an ingestion tier |
| `GET /api/metrics` | Cache age, per-source health, last error, worker status |
| `GET /api/scrape-summary?url=…&title=…` | Summary, key takeaways, and which tier produced them |
| `GET /api/story/{id}/lifecycle` | Velocity samples for one story |
| `POST /api/thumbnails/batch` | Cached thumbnails for `{"items":[{"id","url","category"}]}`; misses resolve in the background |
| `GET /health` | Worker and cache status, for uptime checks |

## Project layout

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
  css/app.css           styles
  js/app.js             UI logic
  js/theme-fx.js        WebGL theme / velocity-field effects
tests/                  pytest suite, runs fully offline
```

The frontend is deliberately boring technology: Tailwind and Lucide from
CDN, vanilla JS, no bundler. Edit a file, refresh the page.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

83 tests covering the API, categorisation and velocity maths, the summary
fallback chain, thumbnail resolution, lifecycle sampling, and the SSRF
guard. No network access needed — upstream calls are faked.

## Deployment

Any host that runs Python works (the demo runs on Render):

```bash
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1
```

Keep `--workers 1`: the snapshot cache and velocity history live in process
memory, so a second worker would serve a different, emptier wire. For the
same reason a restart starts cold — the first refresh repopulates the feed
within seconds, and thumbnail/summary caches rebuild as stories are opened.

## Design notes

- **In-memory on purpose.** The data is a live wire, not a record. A
  database would add deployment weight to store things that are stale in
  an hour.
- **Degrade, don't fail.** Every external dependency — HN API, feeds, LLM
  providers, publisher sites — has a fallback, and the UI says which level
  it's operating at.
- **One process, one worker thread.** Simple to run anywhere, including a
  free-tier dyno, and the refresh cadence is gentle on upstream sources.
