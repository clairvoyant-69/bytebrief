"""ByteBrief — FastAPI application entrypoint.

Run with:  python app.py        (uses HOST/PORT env vars, defaults 127.0.0.1:8000)
or:        python -m uvicorn app:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import logging
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from bytebrief.config import Settings, get_settings
from bytebrief.extractor import Extractor
from bytebrief.fetcher import SafeFetcher
from bytebrief.summarizer import SummaryEngine
from bytebrief.thumbnails import ThumbnailResolver
from bytebrief.worker import IngestionWorker

logger = logging.getLogger("bytebrief.app")

STATIC_DIR = PROJECT_ROOT / "static"
_STORY_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")

_state: dict = {}


class ThumbnailItem(BaseModel):
    """One story asking for a thumbnail (ids are opaque, URLs are public)."""

    id: str = Field(..., max_length=64)
    url: str = Field("", max_length=2048)
    category: str = Field("", max_length=64)


class ThumbnailBatchRequest(BaseModel):
    items: list[ThumbnailItem] = Field(default_factory=list, max_length=24)


def _build_app(settings: Settings | None = None, *, start_worker: bool = True) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        worker = _state.get("worker")
        if worker is None and start_worker:
            worker = IngestionWorker(settings)
            worker.start()
            _state["worker"] = worker
        extractor = _state.get("extractor")
        if extractor is None:
            engine = _state.get("summary_engine") or SummaryEngine(settings)
            _state["summary_engine"] = engine
            extractor = Extractor(worker.fetcher, settings, engine)
            _state["extractor"] = extractor
        thumbnails = _state.get("thumbnails")
        if thumbnails is None and getattr(settings, "thumbnails_enabled", True):
            fetcher = worker.fetcher if worker is not None else SafeFetcher(settings)
            thumbnails = ThumbnailResolver(fetcher, settings)
            _state["thumbnails"] = thumbnails
        yield
        if thumbnails is not None:
            thumbnails.close()
        _state["thumbnails"] = None
        if worker is not None:
            worker.stop()
        _state["worker"] = None

    app = FastAPI(title="ByteBrief", version="1.0.0", lifespan=lifespan)

    @app.get("/")
    async def index():
        # Revalidate on every load so static UI hotfixes show immediately.
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/news")
    async def api_news(
        mode: str = Query("auto", pattern="^(auto|json|rss|html)$"),
        refresh: bool = Query(False, description="Request an explicit refresh "
                                 "(rate limited and concurrency-protected)."),
        force_refresh: bool = Query(False),
    ):
        """Return cached stories and metrics without scraping upstream on reads."""
        worker = _state.get("worker")
        if worker is None:
            raise HTTPException(status_code=503, detail="Ingestion worker is not running.")
        cache = worker.cache
        if refresh or force_refresh:
            if not worker.trigger_refresh(manual=True, mode=mode):
                return _news_payload(cache.read(), cache, refreshing=True)
        elif mode != "auto":
            worker.trigger_refresh(manual=True, mode=mode)
        return _news_payload(cache.read(), cache, refreshing=cache.refresh_in_progress)

    @app.get("/api/metrics")
    async def api_metrics():
        worker = _state.get("worker")
        if worker is None:
            raise HTTPException(status_code=503, detail="Ingestion worker is not running.")
        snapshot = worker.cache.read()
        return {
            "status": "ok",
            "metrics": snapshot["metrics"],
            "source_health": {
                "active_source": snapshot.get("source_method"),
                "last_notes": snapshot.get("notes") or "",
            },
            "cache_age_seconds": worker.cache.cache_age_seconds(),
            "refresh_in_progress": worker.cache.refresh_in_progress,
            "last_attempt": worker.cache.last_attempt,
            "last_updated": snapshot["last_updated"],
            "last_error": worker.cache.last_error,
            "worker_alive": bool(worker._thread and worker._thread.is_alive()),
            "settings": settings.started_representation,
            "generated_at": int(time.time()),
        }

    @app.get("/api/scrape-summary")
    async def api_scrape_summary(
        url: str = Query("", max_length=2048),
        title: str = Query("", max_length=300),
    ):
        extractor = _state.get("extractor")
        if extractor is None:
            raise HTTPException(status_code=503, detail="Extractor not ready.")
        clean_url = url.strip()
        if not clean_url:
            raise HTTPException(status_code=400, detail="url query parameter is required.")
        # Extraction and AI summarization involve blocking I/O.
        brief = await run_in_threadpool(extractor.extract, clean_url, title.strip())
        ok = bool(brief.get("ok"))
        return {
            "status": "ok" if ok else "unavailable",
            "url_host": None,  # never echo the caller URL back
            "title": title[:300],
            "label": brief.get("source_label") if ok else None,
            "generation_mode": brief.get("generation_mode") if ok else None,
            "tier_used": brief.get("tier_used") if ok else None,
            "takeaways": brief.get("takeaways") or [],
            "summary": brief.get("summary") or "",
            "prose": brief.get("prose") or [],
            "summary_words": brief.get("summary_words") or 0,
            "message": brief.get("message"),
        }

    @app.get("/api/story/{story_id}/lifecycle")
    async def api_story_lifecycle(story_id: str):
        """Return velocity-sample history (oldest first) for one story."""
        if not _STORY_ID_RE.fullmatch(story_id or ""):
            raise HTTPException(status_code=404, detail="Unknown story id.")
        worker = _state.get("worker")
        if worker is None:
            raise HTTPException(status_code=503, detail="Ingestion worker is not running.")
        store = getattr(worker, "lifecycle", None)
        samples = store.history(story_id) if store else []
        return {
            "status": "ok",
            "story_id": story_id,
            "known": bool(samples),
            "samples": samples,
            "recorded_cycles": store.cycles if store else 0,
            "generated_at": int(time.time()),
        }

    @app.post("/api/thumbnails/batch")
    async def api_thumbnails_batch(payload: ThumbnailBatchRequest):
        """Return cached thumbnails immediately and queue missing ones in the background."""
        resolver = _state.get("thumbnails")
        if resolver is None:
            raise HTTPException(status_code=503, detail="Thumbnail resolution is not enabled.")
        return resolver.batch([item.model_dump() for item in payload.items])

    @app.get("/health")
    async def health():
        worker = _state.get("worker")
        worker_alive = bool(worker and worker._thread and worker._thread.is_alive())
        snapshot = worker.cache.read() if worker else None
        return {
            "status": "ok" if worker_alive or worker is None else "degraded",
            "worker_operating": worker_alive,
            "refreshing": worker.cache.refresh_in_progress if worker else False,
            "has_data": bool(snapshot and snapshot["stories"]),
            "last_updated": snapshot["last_updated"] if snapshot else None,
            "processed_ok": True,
        }

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR), html=False), name="static")
    return app


def _news_payload(snapshot: dict, cache, *, refreshing: bool) -> dict:
    has_data = bool(snapshot["stories"])
    base = {
        "source_method": snapshot["source_method"],
        "last_updated": snapshot["last_updated"],
        "cache_age_seconds": cache.cache_age_seconds(),
        "refreshing": refreshing,
        "notes": snapshot.get("notes") or "",
        "stories": snapshot["stories"],
    }
    if has_data:
        return {
            "status": "ok",
            "cached": True,
            "metrics": snapshot["metrics"],
            **base,
        }
    return {
        "status": "error",
        "message": "Unable to retrieve news at this time.",
        "stale_data_available": False,
        "cached": False,
        "metrics": {},
        "last_error": cache.last_error,
        **base,
    }


app = _build_app()


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    import uvicorn

    uvicorn.run(
        "app:app",
        host=settings.host,
        port=settings.port,
        workers=1,  # in-memory cache: single worker only
        log_level=settings.log_level,
    )


if __name__ == "__main__":
    main()
