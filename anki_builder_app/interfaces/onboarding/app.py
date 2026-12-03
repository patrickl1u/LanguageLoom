"""FastAPI application for Tailnet-only user onboarding."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.composition import create_app_container, setup_fastapi_container

from .routes import router
from .request_guard import SECURITY_HEADERS, OnboardingRequestGuard, OnboardingRequestLimits


def create_app() -> FastAPI:
    config = load_app_config()
    container = create_app_container(config)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            container.close()

    app = FastAPI(
        title="Anki Builder Setup",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.exception_handler(Exception)
    async def unavailable(_request: Request, _error: Exception) -> JSONResponse:
        # ServerErrorMiddleware is outside user middleware: protect its response too.
        return JSONResponse(
            {"detail": "Setup is temporarily unavailable. Review the current result before retrying."},
            status_code=500,
            headers={key.decode(): value.decode() for key, value in SECURITY_HEADERS.items()},
        )
    static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    app.include_router(router)
    setup_fastapi_container(container, app)
    app.add_middleware(OnboardingRequestGuard, limits=OnboardingRequestLimits(), clock=monotonic)
    return app


def main() -> None:
    import uvicorn

    config = load_app_config().onboarding
    uvicorn.run(
        create_app(),
        host=config.host,
        port=config.port,
        access_log=False,
        log_config=None,
        ws="websockets",
        ws_max_size=OnboardingRequestLimits().websocket_bytes,
        ws_max_queue=OnboardingRequestLimits().websocket_queue,
    )


if __name__ == "__main__":
    main()
