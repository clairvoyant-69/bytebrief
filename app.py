"""ByteBrief entrypoint.

Run with ``python app.py`` or ``uvicorn app:app``. One worker only: the
news cache lives in process memory.
"""

from __future__ import annotations

import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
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

STATIC_DIR = Path(__file__).resolve().parent / "static"
_STORY_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")


class ThumbnailItem(BaseModel):
    id: str = Field(..., max_length=64)
    url: str = Field("", max_length=2048)
    category: str = Field("", max_length=64)


class ThumbnailBatchRequest(BaseModel):
    items: list[ThumbnailItem] = Field(default_factory=list, max_length=24)


def create_app(settings: Settings | None = None, *, start_worker: bool = True) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = app.state
        worker = getattr(state, "worker", None)
        owns_worker = worker is None and start_worker
        if owns_worker:
            worker = IngestionWorker(settings)
            worker.start()
            state.worker = worker

        fetcher = worker.fetcher if worker is not None else SafeFetcher(settings)
        if getattr(state, "extractor", None) is None:
            state.extractor = Extractor(fetcher, settings, SummaryEngine(settings))

        thumbnails = getattr(state, "thumbnails", None)
        owns_thumbnails = thumbnails is None and settings.thumbnails_enabled
        if owns_thumbnails:
            thumbnails = ThumbnailResolver(fetcher, settings)
            state.thumbnails = thumbnails

        yield

        if owns_thumbnails:
            thumbnails.close()
            state.thumbnails = None
        if owns_worker:
            worker.stop()
            state.worker = None

    app = FastAPI(title="ByteBrief", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.worker = None
    app.state.extractor = None
    app.state.thumbnails = None
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def revalidate_static(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            # No hashed filenames, so let browsers revalidate (ETag -> 304)
            # instead of serving a stale bundle after a deploy.
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.get("/")
    async def index():
        return FileResponse(
            STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/api/news")
    async def api_news(
        request: Request,
        mode: str = Query("auto", pattern="^(auto|json|rss|html)$"),
        refresh: bool = Query(False),
        force_refresh: bool = Query(False),
    ):
        """Cached stories and metrics; reads never scrape upstream."""
        worker = _require_worker(request)
        cache = worker.cache
        if refresh or force_refresh:
            if not worker.trigger_refresh(manual=True, mode=mode):
                return _news_payload(cache.read(), cache, refreshing=True)
        elif mode != "auto":
            worker.trigger_refresh(manual=True, mode=mode)
        return _news_payload(cache.read(), cache, refreshing=cache.refresh_in_progress)

    @app.get("/api/metrics")
    async def api_metrics(request: Request):
        worker = _require_worker(request)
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
            "worker_alive": bool(getattr(worker, "is_alive", False)),
            "settings": settings.public_summary(),
            "generated_at": int(time.time()),
        }

    @app.get("/api/scrape-summary")
    async def api_scrape_summary(
        request: Request,
        url: str = Query("", max_length=2048),
        title: str = Query("", max_length=300),
    ):
        extractor = request.app.state.extractor
        if extractor is None:
            raise HTTPException(status_code=503, detail="Extractor not ready.")
        clean_url = url.strip()
        if not clean_url:
            raise HTTPException(status_code=400, detail="url query parameter is required.")
        # Fetching and summarising block, so keep them off the event loop.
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
    async def api_story_lifecycle(request: Request, story_id: str):
        """Velocity samples for one story, oldest first."""
        if not _STORY_ID_RE.fullmatch(story_id or ""):
            raise HTTPException(status_code=404, detail="Unknown story id.")
        worker = _require_worker(request)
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
    async def api_thumbnails_batch(request: Request, payload: ThumbnailBatchRequest):
        """Cached thumbnails now; missing ones resolve in the background."""
        resolver = request.app.state.thumbnails
        if resolver is None:
            raise HTTPException(
                status_code=503, detail="Thumbnail resolution is not enabled."
            )
        return resolver.batch([item.model_dump() for item in payload.items])

    @app.get("/health")
    async def health(request: Request):
        worker = request.app.state.worker
        worker_alive = bool(worker and getattr(worker, "is_alive", False))
        snapshot = worker.cache.read() if worker else None
        return {
            "status": "ok" if worker_alive or worker is None else "degraded",
            "worker_operating": worker_alive,
            "refreshing": worker.cache.refresh_in_progress if worker else False,
            "has_data": bool(snapshot and snapshot["stories"]),
            "last_updated": snapshot["last_updated"] if snapshot else None,
            "processed_ok": True,
        }

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def _require_worker(request: Request) -> IngestionWorker:
    worker = request.app.state.worker
    if worker is None:
        raise HTTPException(status_code=503, detail="Ingestion worker is not running.")
    return worker


def _news_payload(snapshot: dict, cache, *, refreshing: bool) -> dict:
    base = {
        "source_method": snapshot["source_method"],
        "last_updated": snapshot["last_updated"],
        "cache_age_seconds": cache.cache_age_seconds(),
        "refreshing": refreshing,
        "notes": snapshot.get("notes") or "",
        "stories": snapshot["stories"],
    }
    if snapshot["stories"]:
        return {"status": "ok", "cached": True, "metrics": snapshot["metrics"], **base}
    return {
        "status": "error",
        "message": "Unable to retrieve news at this time.",
        "stale_data_available": False,
        "cached": False,
        "metrics": {},
        "last_error": cache.last_error,
        **base,
    }


app = create_app()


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
        workers=1,
        log_level=settings.log_level,
    )


if __name__ == "__main__":
    main()
