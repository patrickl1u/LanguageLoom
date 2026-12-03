"""Internal HTTP service that exclusively owns the IndexTTS model."""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator

from anki_builder_app.audio.factory import create_local_index_tts_engine
from anki_builder_app.configuration.runtime import AppConfig, load_app_config
from anki_builder_app.libs.tts.indextts import validate_emotion_vector
from anki_builder_app.libs.tts.priority import TtsPriority

from .service import IndexTtsWorkerBusyError, IndexTtsWorkerService


class LoadRequest(BaseModel):
    edge_fallback_enabled: bool


class SynthesizeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10_000)
    log_prefix: str = Field(min_length=1, max_length=100)
    pad_seconds: float = Field(default=0, ge=0, le=10)
    edge_fallback_enabled: bool
    priority: TtsPriority = TtsPriority.INTERACTIVE
    emotion_vector: tuple[float, ...] | None = Field(
        default=None,
        min_length=8,
        max_length=8,
    )

    @field_validator("emotion_vector")
    @classmethod
    def validate_vector(
        cls,
        value: tuple[float, ...] | None,
    ) -> tuple[float, ...] | None:
        """Reject emotion settings that the model cannot accept."""

        if value is None:
            return None
        return validate_emotion_vector(value)


def create_service(config: AppConfig) -> IndexTtsWorkerService:
    """Create the worker-owned local model and bounded execution lane."""

    return IndexTtsWorkerService(
        engine=create_local_index_tts_engine(config.tts),
        max_pending=config.tts.indextts_worker_max_pending,
        queue_timeout_seconds=config.tts.indextts_worker_queue_timeout_seconds,
        ffmpeg_path=config.tts.ffmpeg_path,
    )


def create_app(
    service: IndexTtsWorkerService | None = None,
    *,
    preload_edge_fallback_enabled: bool | None = None,
) -> FastAPI:
    """Create the internal IndexTTS worker application."""

    if service is None:
        config = load_app_config()
        worker = create_service(config)
        preload_edge_fallback_enabled = config.tts.edge_fallback_enabled
    else:
        worker = service

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if preload_edge_fallback_enabled is not None:
            preload_thread = threading.Thread(
                target=_preload_model,
                kwargs={
                    "worker": worker,
                    "edge_fallback_enabled": preload_edge_fallback_enabled,
                },
                name="indextts-model-preload",
                daemon=True,
            )
            preload_thread.start()
        yield

    app = FastAPI(
        title="IndexTTS Worker",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    @app.get("/health")
    def health() -> dict[str, object]:
        result = worker.health()
        if result["status"] != "ok":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=result,
            )
        return result

    @app.get("/ready")
    def readiness() -> dict[str, object]:
        result = worker.readiness()
        if result["status"] != "ready":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=result,
            )
        return result

    @app.post("/v1/load")
    def load_model(payload: LoadRequest) -> dict[str, bool]:
        try:
            ready = worker.load_model(
                edge_fallback_enabled=payload.edge_fallback_enabled,
            )
        except IndexTtsWorkerBusyError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        return {"ready": ready}

    @app.post("/v1/synthesize")
    def synthesize(payload: SynthesizeRequest) -> Response:
        try:
            audio = worker.synthesize(
                payload.text,
                log_prefix=payload.log_prefix,
                pad_seconds=payload.pad_seconds,
                edge_fallback_enabled=payload.edge_fallback_enabled,
                emotion_vector=payload.emotion_vector,
                priority=payload.priority,
            )
        except IndexTtsWorkerBusyError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        if audio is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="IndexTTS worker could not synthesize audio",
            )
        return Response(content=audio, media_type="audio/mpeg")

    return app


def _preload_model(
    worker: IndexTtsWorkerService,
    *,
    edge_fallback_enabled: bool,
) -> None:
    try:
        ready = worker.load_model(
            edge_fallback_enabled=edge_fallback_enabled,
        )
    except Exception:
        logging.getLogger(__name__).exception("IndexTTS model preload failed")
        return
    if not ready:
        logging.getLogger(__name__).error("IndexTTS model preload was unavailable")


def main() -> None:
    """Run the internal IndexTTS worker."""

    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = load_app_config()
    uvicorn.run(
        create_app(
            create_service(config),
            preload_edge_fallback_enabled=config.tts.edge_fallback_enabled,
        ),
        host=config.tts.indextts_worker_bind_host,
        port=config.tts.indextts_worker_port,
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
