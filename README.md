# ByteBrief — Live Hacker News Dashboard

ByteBrief is a lightweight, production-ready news aggregator for Hacker News, built with **FastAPI**, pure Python, a background ingestion worker, and a thread-safe in-memory cache. The frontend is a zero-build HTML page (Tailwind via CDN + vanilla JS + Lucide icons).

It has **no database, no Redis, no Spark and no Node.js build step** — the only runtime requirements are Python 3.11+ and a handful of pinned libraries. AI summaries are optional: any OpenAI-compatible endpoint can be configured, and without a key the pipeline degrades to local extractive excerpts.

## What it does

- Collects the top 30 Hacker News stories in a **background worker** (independent of browser requests).
- Three-tier ingestion with automatic fallback:
  1. **Tier 1 — Official HN Firebase JSON API** (real scores, authors, comment counts).
  2. **Tier 2 — RSS/Atom** via feedparser (real timestamps/authors; unavailable metrics stay `null`, never fabricated).
  3. **Tier 3 — BeautifulSoup HTML** scraping (real headlines/links only; no synthetic engagement numbers, no fake `120 - index * 3` scores).
- Serves **cached** results to the frontend; the browser polls every 90 seconds (1.5 min) and never triggers a scrape per request.
- Classifies every story into six categories with deterministic compiled-regex rules:
  **AI & ML, Dev & Engineering, Show & Ask HN, Security & Infra, Science & Hardware, Tech Culture** (fallback).
- Computes a documented **velocity score** — `score / ((age_hours + 2) ** 1.8)` — as a heuristic ranking signal, *not* a statistically validated prediction. Missing score or time ⇒ `null`.
- **Thumbnails** resolved in a four-tier failsafe pipeline (see below) with a deterministic branded card as the guaranteed fallback.
- Frontend features: three views (The Wire / Categories / Saved), a masthead search, four sort modes (velocity / newest / score / comments), persistent bookmarks, a reader drawer with summary + takeaways tabs and a lifecycle curve, Copy Briefing (Markdown, Clipboard API with fallback), a command palette, dark/light theme with an animated transition, and a visible 1.5 min countdown.
- On-demand **AI summaries + key takeaways** (`/api/scrape-summary`) generated through a four-tier failsafe cascade — primary LLM → cross-vendor LLM failover → local extractive summarizer → metadata preview — each response labeled with the tier that produced it.
- `/health` and `/api/metrics` endpoints surface worker status, cache age, source health, and the latest collection error.

## Architecture

```
Browser (90 s poll) ──▶ FastAPI ──▶ NewsCache.read() (in-memory, lock-fast)
                                       ▲ atomic snapshot publish
Background worker thread ───────────────┘
   ├── Tier 1: Firebase JSON API  (ThreadPoolExecutor, bounded)
   ├── Tier 2: RSS / Atom feeds
   └── Tier 3: BeautifulSoup HTML
         └─ all fetches happen OUTSIDE the cache lock;
            publish under a short-held lock
```

Key modules (`bytebrief/` package):

| Module | Responsibility |

| `config.py` | Environment-variable settings with defaults |
| `processor.py` | Pure functions: normalize, dedupe, classify, velocity, metrics |
| `url_security.py` | SSRF-safe URL validation (DNS resolution, private-range blocking) |
| `fetcher.py` | Bounded HTTP client: timeouts, rewrite-checked redirects, byte caps |
| `ingestion.py` | Tier 1/2/3 adapters + auto/manual orchestration |
| `cache.py` | Thread-safe snapshot cache + refresh slot/rate limiting |
| `worker.py` | Background ingestion thread with clean shutdown |
| `extractor.py` | Article body extraction (SSRF-safe fetch, clean text) with brief caching + singleflight |
| `summarizer.py` | AI summary/takeaway engine: 4-tier failsafe cascade, prompt-injection defence, JSON validation |
| `thumbnails.py` | Tiered, cached, non-blocking article thumbnail resolution |
| `lifecycle.py` | Bounded per-story velocity-sample store (lifecycle timelines) |

## Directory structure

```
bytebrief/          (this project root)
├── app.py                # FastAPI entrypoint (python app.py)
├── static/index.html     # complete frontend (Tailwind CDN + vanilla JS)
├── bytebrief/              # backend package (see table above)
├── tests/
│   ├── test_processor.py  # processor units
│   ├── test_api.py        # API + cache behavior + latency benchmark
│   ├── test_security.py   # SSRF/URL validation + fetcher guards
│   ├── test_summarizer.py # 4-tier summary cascade + validators
│   ├── test_thumbnails.py # tier order, caches, pinning
│   └── test_lifecycle.py  # velocity-sample store
├── .env.example          # optional AI provider template (copy to .env)
├── requirements.txt      # pinned dependency versions
└── conftest.py           # makes the project root importable for pytest
```

The optional `thumbnail-overrides.json` pin file (see [Thumbnails](#thumbnails)) is created in the project root only when you want to pin images.

## Frontend

Everything lives in `static/index.html` — one zero-build file with the CSS, Tailwind class usage and vanilla JS. `POLL_SECONDS = 90` at the top of the script is the only cadence knob; the HUD counts down to the next poll and a manual refresh never breaks the timer.

**Layout (desktop, ≥1024 px):**

- **Masthead band** — the wordmark over an animated velocity-field canvas, then a telemetry strip (stories / points / comments / saved).
- **Tool row** — ingestion-tier dropdown (`auto` / `json` / `rss` / `html`), auto-refresh toggle, Copy Briefing, the solid refresh key and the labelled light/dark switch.
- **Left rail (210 px)** — Views (The Wire, Categories, Saved), Topics and Most discussed; the current view is marked with `aria-current="page"`.
- **Main column** — editorial lead, Up next, then The Wire, with a 300 px right rail (Velocity desk, Reading list).

**Views** — `The Wire` (editorial home), `Categories` (everything cached, sorted by velocity / newest / score / comments) and `Saved` (bookmarks). All three are `navTo()` targets, so the rail, the phone menu, the command palette and the right-rail “open →” links drive the same state. Below `1024 px`, when the left rail is hidden, topic filtering uses a compact custom dropdown (`#catDD`: 38 px trigger, 36 px single-line rows, live counts, keyboard navigation, and viewport-clamped height).

**Search** — the masthead field is the single search entry point (`search title, author, domain`); typing filters the list and jumps to Categories. The Categories view has no box of its own. On desktop it unfolds from a chip; on phones it is always open.

**Reader drawer** — right-side panel on desktop (`min(680px, 94vw)`), bottom sheet on phones; summary/takeaways tabs, metadata tiles and the lifecycle curve for the story's velocity samples.

**Command palette** — `⌘K` / `Ctrl+K`. Navigation, theme, auto-refresh, refresh, briefing and search all have entries; `Esc` closes the palette, the reader or an open menu.

**Theme** — `bytebrief-theme` in `localStorage`, applied before first paint so the page never flashes; the switch plays a short full-screen wave transition (skipped under `prefers-reduced-motion`). Light mode keeps the warm editorial palette; dark mode uses a 5-tier monochrome charcoal/gray surface scale (`#0E0E0E` -> `#141414` -> `#1C1C1C` -> `#262626` -> `#303030`) with off-white/gray text (`#F2F2F2`/`#D4D4D4`/`#A3A3A3`/`#787878`), translucent borders, and `#FF4D00` (`#FF783D` badge text) signal-orange accents preserved on key UI elements (the `Brief` wordmark span, section icons, `HOT` tags/bars/cards, active tabs/chips/nav/dropdown selections, the `LIVE` dot, `#progress`, and focus rings), while search inputs suppress inner focus-outline artifacts. Bookmark and auto-refresh preferences are stored the same way (`bytebrief-auto`), so a reload restores the view you left.

**Phones (<768 px):**

- Header reorders to a search line above the wordmark (the refresh key and the theme switch move down beside the wordmark, level with it), then the tool row.
- The telemetry strip (`#telemetry`: stories / points / comments / saved) relocates from the masthead to the bottom of the page directly above the footer (`syncTelemetryPlacement()`), with bottom clearance above `#hud` and `#toast`.
- The search bar is permanently unfolded across the full width of that top line — there is no chip to tap first.
- The three views move from the rail into a hamburger menu placed just before the ingestion-tier dropdown, while topic filtering uses the compact custom `#catDD` dropdown; only one dropdown is open at a time (opening `#catDD` temporarily fades `#hud` when cramped).
- Every tap target is at least 44 × 44 px with 8 px spacing, inputs are 16 px (no iOS focus zoom), the reader becomes a `88dvh` bottom sheet with `safe-area-inset` padding, and the layout never scrolls horizontally.
- Below 360 px the refresh key moves back into the tool row, because the wordmark row cannot hold both keys at that width.

## Install & run

### Windows (PowerShell or Command Prompt)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

### Unix / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Then open **http://localhost:8000**.

Run tests:

```bash
python -m pytest tests/ -v
```

## Configuration (environment variables)

| Variable | Default | Meaning |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | Bind address |
| `PORT` | `8000` | Listen port |
| `LOG_LEVEL` | `info` | Python logging level |
| `REFRESH_INTERVAL_SECONDS` | `60` | Background worker refresh cadence |
| `STORY_LIMIT` | `30` | Stories collected per refresh |
| `FETCH_TIMEOUT_SECONDS` | `8` | Per-request upstream timeout (connect+read) |
| `MAX_WORKERS` | `8` | Thread-pool size for Tier 1 story-details fetches |
| `CACHE_TTL_SECONDS` | `60` | Documented intended freshness horizon for cached data |
| `MAX_REDIRECT_HOPS` | `3` | Maximum manual redirect hops followed by `SafeFetcher` (every hop revalidated) |
| `MAX_EXTRACT_BYTES` | `512000` | Maximum response body bytes read during article extraction |
| `MANUAL_REFRESH_COOLDOWN_SECONDS` | `10` | Minimum gap between two user-triggered refreshes |
| `MANUAL_REFRESH_PER_MINUTE` | `4` | Ceiling on manual refreshes per minute |
| `CUSTOM_FEED_URL` | *(unset)* | Optional configured custom RSS/Atom feed, attempted as part of the Tier 2 stage; strictly SSRF-validated before use |
| `AI_ENABLED` | `1` | Enable the AI summary tiers (fallbacks still work when `0`) |
| `AI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL for the primary provider |
| `AI_API_KEY` (or `OPENAI_API_KEY`) | *(unset)* | Primary provider key; unset ⇒ local extractive summaries |
| `AI_MODEL` | `gpt-4o-mini` | Primary model name |
| `AI_TIMEOUT_SECONDS` | `6` | Tier 1 timeout (Connect stays at 3 s) |
| `AI_FALLBACK_BASE_URL` / `AI_FALLBACK_API_KEY` / `AI_FALLBACK_MODEL` | *(unset)* | Optional tier 2 cross-vendor provider (`OPENROUTER_API_KEY` is also accepted) |
| `AI_FALLBACK_TIMEOUT_SECONDS` | `8` | Tier 2 timeout |
| `AI_MIN_BODY_CHARS` | `450` | Minimum extracted characters required before calling Tier 1/2 AI summarization |
| `AI_MAX_BODY_CHARS` | `12000` | Body text sent to the model (cost guardrail) |
| `AI_CACHE_TTL_SECONDS` | `2592000` | Cache lifetime for AI briefs (30 days) |
| `SUMMARY_CACHE_TTL_SECONDS` | `7200` | Cache lifetime for extractive/metadata briefs (2 h, so they can upgrade) |
| `LIFECYCLE_MAX_STORIES` | `400` | Maximum stories retained in the process-local lifecycle velocity store |
| `LIFECYCLE_MAX_SAMPLES` | `96` | Maximum velocity samples retained per story |

A project `.env` file is read at startup if present (it never overrides real environment variables); `.env.example` provides a ready-to-copy template for the optional AI summary and caching settings. See **Thumbnails** below for `THUMBNAILS_*` / `THUMBNAIL_*` variables and `bytebrief/config.py` for all `Settings` defaults.

## API reference

| Endpoint | Description |
| --- | --- |
| `GET /` | Dashboard frontend |
| `GET /api/news` | Cached stories + metrics + cache status. Optional `?refresh=true` queues an explicit refresh (rate-limited, concurrency-protected). |
| `GET /api/metrics` | Collection metrics, category counts, source health, cache age, refresh status, last error. |
| `GET /api/scrape-summary?url=...&title=...` | AI summary + key takeaways with a 4-tier failsafe cascade. Returns `label`, `generation_mode` (`ai`/`extractive`/`metadata`), `tier_used`, `summary`, `prose[]` and `takeaways[]`. |
| `GET /api/story/{id}/lifecycle` | Velocity-sample history for a story — one sample per ingest cycle; drawn as the reader's lifecycle curve. |
| `POST /api/thumbnails/batch` | Cached thumbnails for up to 12 stories; uncached ones resolve in the background and appear on the next poll. Body: `{"items":[{"id","url","category"}]}`. |
| `GET /health` | App health + ingestion-worker status. |

`/api/news` success shape:

```json
{
  "status": "ok",
  "cached": true,
  "source_method": "Tier 1: JSON API",
  "last_updated": 1700000000,
  "cache_age_seconds": 12.4,
  "refreshing": false,
  "notes": "",
  "metrics": { "total_stories": 30, "total_points": 1200, "categories": {} },
  "stories": [ { "id": "1", "title": "...", "url": "...", "domain": "...",
                 "by": "...", "score": 100, "time": 1700000000,
                 "descendants": 42, "category": "Dev & Engineering",
                 "velocity_score": 3.1, "ingestion_method": "Tier 1: JSON API" } ]
}
```

Error shape (when no data has ever been collected): `{"status": "error", "message": "...", "stale_data_available": false, ...}` — previously collected snapshots are preserved and served when available, so failed refreshes never blank the UI.

## Thumbnails

Upstream story metadata has no image URLs, so `bytebrief/thumbnails.py` resolves them in strict tier order and stops at the first usable result:

1. **Head meta** — `og:image`, `og:image:secure_url`, `twitter:image`. The response is streamed and aborted at `</head>`, so bodies are never downloaded (≈3.5 s timeout).
2. **Structured data** — JSON-LD `Article`/`NewsArticle` `image` (string, list or `ImageObject`), else the first large `<img>` inside `<article>`/`<main>`.
3. **Feed / link preview** — the publisher's own RSS/Atom feed declared by the page (`media:content`, `media:thumbnail`, image enclosures), or an optional link-preview API you configure.
4. **Branded fallback** — publisher favicon, a domain/category-derived hue, publisher name and category. The page draws its deterministic editorial art from this, and any image that fails to load removes itself, so a card never shows a broken image.

Behaviour:

- `POST /api/thumbnails/batch` never scrapes inline; it returns cache hits and queues the rest (bounded thread pool). The page polls until everything settles.
- Two-way cache: resolved URLs 7 days, failures 6 hours, keyed by a normalized hash of the article URL (bounded to 800 entries).
- SSRF: article URLs are validated with the same DNS/private-range guard as extraction, every redirect hop is revalidated by `SafeFetcher`, and image URLs must be public http(s). Tracking pixels, 1×1 spacers, SVG and favicon-only “heroes” are rejected.
- Hotlink-safe rendering: `referrerpolicy="no-referrer"`, `loading="lazy"`, fixed 16:9 slot.

| Variable | Default | Meaning |
| --- | --- | --- |
| `THUMBNAILS_ENABLED` | `1` | Set `0` to disable resolution entirely |
| `THUMBNAIL_TIMEOUT_SECONDS` | `3.5` | Per-request timeout for thumbnail fetches |
| `THUMBNAIL_CACHE_TTL_SECONDS` | `604800` | Positive cache lifetime (7 days) |
| `THUMBNAIL_NEGATIVE_TTL_SECONDS` | `21600` | Failure cache lifetime (6 hours) |
| `THUMBNAIL_CONCURRENCY` | `4` | Background resolver threads |
| `THUMBNAIL_MAX_BATCH` | `12` | Stories resolved per batch call |
| `THUMBNAIL_HEAD_BYTES` | `262144` | Cap while streaming the document head |
| `THUMBNAIL_PREVIEW_API` | *(unset)* | Tier 3 link-preview URL template containing `{url}` (e.g. Microlink) |
| `THUMBNAIL_PREVIEW_API_KEY` | *(unset)* | Sent as `Authorization: Bearer …` when set |
| `THUMBNAIL_PREVIEW_PER_MINUTE` | `6` | Rate guard for the preview API |
| `THUMBNAIL_OVERRIDES_FILE` | `thumbnail-overrides.json` | Per-story pins file (re-read when it changes) |
| `THUMBNAIL_OVERRIDES` | *(unset)* | Inline JSON pins, merged over the file |
| `THUMBNAIL_PROXY_TEMPLATE` | *(unset)* | Optional image proxy/resizer template containing `{url}` (e.g. `https://wsrv.nl/?url={url}&w=480&h=270&fit=cover&output=webp`) |

### Pinning one story's image

Create `thumbnail-overrides.json` in the project root, keyed by story id (the `id` in `/api/news`) or by the article URL:

```json
{
  "24782391": "https://example.com/my-preferred-image.jpg",
  "https://example.com/some-article": "https://cdn.example.com/better-hero.webp"
}
```

Only that story changes; everything else keeps resolving automatically. The file is re-read when it changes (no restart), outranks all four tiers (`tier: 0`, `source: "override"`), and accepts only public http(s) image URLs — anything else is ignored. Remove a key to return to automatic resolution.

## AI summaries & key takeaways

`/api/scrape-summary` no longer post-processes raw paragraphs: `bytebrief/extractor.py` fetches and cleans the article, then `bytebrief/summarizer.py` runs a four-tier failsafe cascade and stops at the first valid payload.

| Tier | What runs | Trigger | Label |
| --- | --- | --- | --- |
| 1 | Primary LLM (OpenAI-compatible chat completions, JSON mode, 6 s) | Default when a provider is configured and the body is ≥ 450 characters | `ai summary` |
| 2 | Cross-vendor failover LLM (8 s) | Tier 1 times out, returns 429/5xx, or produces malformed JSON | `ai summary` |
| 3 | Deterministic extractive summarizer: TF-IDF sentence salience, per-slice coverage picks, boilerplate/narration penalties | No provider configured, both AI tiers failed, or the text is very short | `key excerpts · extractive` (`— no ai key set` when nothing is configured) |
| 4 | Metadata preview card (domain + headline + explanation) | Full text could not be fetched or parsed | `publisher preview` |

Guardrails:

- Scraped text is wrapped in `<article_content>…</article_content>` and the system prompt treats it as untrusted data, ignoring any instructions embedded in the article; the model may only use stated facts.
- Replies must parse as JSON with a 40+ character summary and at least two takeaways; anything else counts as a failed tier.
- Body text is truncated to `AI_MAX_BODY_CHARS` (12 000) before it is sent, and requests cap output tokens.
- AI briefs cache for 30 days; extractive/metadata briefs for 2 hours so they can upgrade once a key is configured. Concurrent requests for one URL collapse into a single extraction + LLM call (singleflight).

Response shape (unchanged for the frontend, plus tier transparency):

```json
{
  "status": "ok",
  "label": "ai summary",
  "generation_mode": "ai",
  "tier_used": 1,
  "summary": "A crisp two-sentence brief…",
  "prose": ["A crisp two-sentence brief…"],
  "takeaways": ["Fact one", "Fact two", "Fact three"],
  "summary_words": 54,
  "message": null
}
```

Without any API key every story degrades to tier 3/4 with the matching label, so the reader panel always fills. Copy `.env.example` to `.env` and set `AI_API_KEY` (plus `AI_MODEL`/`AI_BASE_URL` if you are not using OpenAI) to switch the panel to AI briefs; the reader caption always names the tier that actually produced the text.

## Security notes

- **SSRF protection:** `/api/scrape-summary` and custom RSS feeds accept only `http`/`https` URLs. Localhost, private ranges (10/8, 172.16/12, 192.168/16, 127/8), link-local/multicast/reserved networks, IPv4-mapped IPv6 trickery, and cloud metadata endpoints (`169.254.169.254`, `metadata.google.internal`, …) are blocked. Hostnames are resolved with `getaddrinfo` and **every** resolved IP is validated, closing the classic DNS-rebinding path. URLs with embedded credentials are rejected.
- **Redirect safety:** redirects are followed manually (max hops enforced) and every hop's destination is revalidated.
- **Bounded resources:** connect/read timeouts on every request; hard byte caps on responses (2 MB general, 512 KB extraction); bounded thread pools; no infinite retries; cached extraction results are TTL-bounded.
- **No secrets** are required or committed. Client errors are generic; detailed diagnostics stay in server logs, and log lines never include full sensitive URLs.
- **CORS:** disabled by default — the frontend is same-origin.

## Known limitations

- **Single-worker deployment required:** the cache is an in-memory, process-local snapshot (it resets on restart). Running multiple uvicorn processes would give each process its own independent cache — deploy with `workers=1` behind either one replica, or accept per-process staleness at your layer.
- Trending velocity is a transparent heuristic; it is not a prediction.
- RSS and HTML tiers genuinely lack score/comment data — the UI shows an explicit unavailable indicator instead of a zero.
- HTML scraping respects robots.txt/site terms and access controls: the aggregator never bypasses CAPTCHAs, paywalls, or bot protection and backs off on `403/429`.
- Tailwind/Inter/Lucide/GSAP/anime.js/three.js load from CDNs; an offline frontend would need those assets vendored.
- The phone header is tuned for 320–767 px widths; the wide layout assumes ≥1024 px. Between those two the rail is hidden, topic switching uses the compact `#catDD` dropdown, and the content stays in one column.

## Deployment

Any Lightweight Python host works:

```bash
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1
```

- Keep `--workers 1` (in-memory cache).
- Set `HOST=0.0.0.0`, `PORT`, `LOG_LEVEL` per environment.
- Terminate TLS at your platform's edge; no proxy headers handling is required for basic operation.
- A `Procfile`-style start is simply: `web: uvicorn app:app --host 0.0.0.0 --port $PORT --workers 1`.

## Troubleshooting

- **Homepage shows “No stories cached yet”** — the worker collects on startup (first refresh happens immediately, then every `REFRESH_INTERVAL_SECONDS`); check `/api/metrics` for `last_error`.
- **All tiers failing** — verify outbound network access to `hacker-news.firebaseio.com`; check `LOG_LEVEL=debug` for per-tier notes.
- **Extraction unavailable for a story** — many sites block bots; the UI shows a clear label rather than text invented by us.
- **Tests fail to import `bytebrief`** — run pytest from the project root (the provided `conftest.py` handles the path).
