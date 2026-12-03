"""FastAPI application factory and entrypoint for the web adapter."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from anki_builder_app.audio_refresh.runner import AudioRefreshBackgroundRunner
from anki_builder_app.audio_refresh.worker import AudioRefreshWorker
from anki_builder_app.user_sync.runner import AnkiUserSyncQueueBackgroundRunner
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.administration.operator_sessions import (
    OperatorSessionRepository,
)
from anki_builder_app.composition import create_app_container, setup_fastapi_container
from anki_builder_app.concurrency.blocking import BoundedThreadPoolExecutor, BlockingWorkBusyError
from anki_builder_app.concurrency.config import BlockingWorkConfig
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.interfaces.web.config import WebConfig

from .activity_deck_routes import ACTIVITY_DECKS_PATH, connected_decks_router, discord_activity_owner
from .routes import router
from .session import ensure_web_session_cookie, prepare_web_session

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Create the FastAPI web application."""

    app_config = load_app_config()
    container = create_app_container(app_config)
    web_config = container.get(WebConfig)
    blocking_config = container.get(BlockingWorkConfig)
    blocking_executor = BoundedThreadPoolExecutor(
        max_workers=blocking_config.max_workers,
        max_pending=blocking_config.max_pending,
        thread_name_prefix="anki-builder-web",
    )
    sync_worker = container.get(AnkiUserSyncWorkerService)
    sync_runner = AnkiUserSyncQueueBackgroundRunner(
        worker=sync_worker,
        enabled=web_config.sync_queue_enabled,
        poll_interval_seconds=web_config.sync_queue_poll_interval_seconds,
        max_concurrent_runtimes=(
            web_config.sync_queue_max_concurrent_runtimes
        ),
    )
    audio_refresh_runner = AudioRefreshBackgroundRunner(
        container.get(AudioRefreshWorker), enabled=web_config.sync_queue_enabled,
    )
    operator_session_repository = container.get(OperatorSessionRepository)
    activity_discord = httpx.Client(timeout=8.0, trust_env=False) if web_config.activity_application_id else None

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        asyncio.get_running_loop().set_default_executor(blocking_executor)
        sync_runner.start()
        audio_refresh_runner.start()
        try:
            yield
        finally:
            await audio_refresh_runner.stop()
            await sync_runner.stop()
            if activity_discord is not None:
                activity_discord.close()
            container.close()
            blocking_executor.shutdown(wait=True, cancel_futures=True)

    app = FastAPI(title="Anki Builder Web", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.get("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        return JSONResponse(
            {"status": "ok", "service": "anki-builder-web"},
            headers={"cache-control": "no-store"},
        )

    @app.get("/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        # The server starts accepting requests after its configured lifespan.
        # This checks web availability, not Anki, a user or database write access.
        return JSONResponse(
            {"status": "ready", "service": "anki-builder-web"},
            headers={"cache-control": "no-store"},
        )

    @app.middleware("http")
    async def dynamic_html_cache_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        response = await call_next(request)
        content_type = response.headers.get("content-type", "")
        if content_type.partition(";")[0].strip().lower() == "text/html":
            response.headers["cache-control"] = "no-store"
        return response

    @app.middleware("http")
    async def web_session_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        if request.url.path == ACTIVITY_DECKS_PATH or request.url.path.startswith(ACTIVITY_DECKS_PATH + "/"):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        if request.url.path in {"/health", "/ready"} or request.url.path.startswith("/static/"):
            return await call_next(request)
        try:
            set_session_cookie = await asyncio.to_thread(
                prepare_web_session, request, web_config, operator_session_repository,
            )
        except (BlockingWorkBusyError, sqlite3.OperationalError) as exc:
            if isinstance(exc, sqlite3.OperationalError) and (
                getattr(exc, "sqlite_errorcode", 0) & 0xFF
            ) not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            return JSONResponse(
                {"detail": "Browser session is busy; retry shortly."},
                status_code=503,
                headers={"Retry-After": "1", "cache-control": "no-store"},
            )
        response = await call_next(request)
        ensure_web_session_cookie(
            request,
            response,
            web_config,
            set_session_cookie=set_session_cookie,
        )
        return response

    @app.middleware("http")
    async def request_log_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = request.headers.get("x-request-id") or secrets.token_hex(8)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("web request failed method=%s path=%s", request.method, request.url.path)
            raise
        response.headers["x-request-id"] = request_id
        logger.info(
            "web request method=%s path=%s status=%s duration_ms=%.2f",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        return response

    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    app.include_router(router)
    if activity_discord is not None:
        app.include_router(connected_decks_router(
            partial(discord_activity_owner, activity_discord, web_config.activity_application_id)
        ))
    setup_fastapi_container(container, app)
    return app


def main() -> None:
    """Run the web server."""

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = load_app_config().web
    uvicorn.run(
        create_app(),
        host=config.host,
        port=config.port,
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
