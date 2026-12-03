"""Internal HTTP service that exclusively owns direct AnkiConnect clients."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any, Self

import requests
from fastapi import FastAPI, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, model_validator

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.composition.registration_reset import (
    build_registration_reset_worker,
)
from anki_builder_app.concurrency.blocking import (
    BlockingWorkBusyError,
    BoundedThreadPoolExecutor,
)
from anki_builder_app.external.requests_http import WorkerRequestsHttpClient
from anki_builder_app.libs.anki_connect import AnkiClientFactoryBuilder
from anki_builder_app.libs.anki_connect.client import AnkiConnectError
from anki_builder_app.registration.reset import RegistrationResetWorker
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.users.account_repository import (
    SqliteAnkiAccountRepository,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.runtime_repository import (
    SqliteAnkiRuntimeRepository,
)
from anki_builder_app.user_sync.models import (
    SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
)
from anki_builder_app.user_sync.server_download_recovery_repository import (
    SqliteServerDownloadRecoveryStore,
)
from .errors import AnkiBusyError, AnkiRuntimeUnavailableError, AnkiSyncError
from .manager import AnkiRuntimeSessionManager, AnkiSessionCloseResult
from .models import (
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncMode,
)

logger = logging.getLogger(__name__)
SESSION_REAPER_INTERVAL_SECONDS = 5.0
GATEWAY_DRAIN_MARKER = Path("/tmp/anki-builder/gateway-drained")
ORDINARY_SYNC_REQUEST_TIMEOUT_SECONDS = 900.0


class OpenSessionRequest(BaseModel):
    operation_id: str
    operation_name: str
    runtime_id: str
    profile_name: str | None = None
    account_id: str | None = None
    app_user_id: int | None = None
    actor_user_id: int | None = None
    profile_id: str | None = None
    priority: int = int(AnkiOperationPriority.INTERACTIVE)
    profile_load_mode: AnkiProfileLoadMode = AnkiProfileLoadMode.CREATE_OR_LOAD
    access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL
    maintenance_owner: str | None = None
    profile_sync_state: dict[str, Any] | None = None
    unload_on_close: bool = True
    queue_timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)


class InvokeRequest(BaseModel):
    action: str
    params: dict[str, object] = Field(default_factory=dict)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=900.0)


class SyncRequest(BaseModel):
    mode: AnkiSyncMode
    reset_local_media: bool | None = None
    timeout_seconds: float = Field(
        gt=0.0,
        le=SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
    )

    @model_validator(mode="after")
    def validate_mode_timeout(self) -> Self:
        """Reserve the extended request window for download-only recovery."""

        if self.mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
            if self.reset_local_media is not False:
                raise ValueError(
                    "server-download media sync requires reset_local_media=false"
                )
        elif self.reset_local_media is not None:
            raise ValueError(
                "local media reset is only valid for server-download media sync"
            )
        if (
            self.mode
            not in {
                AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            }
            and self.timeout_seconds > ORDINARY_SYNC_REQUEST_TIMEOUT_SECONDS
        ):
            raise ValueError("ordinary sync timeout exceeds the gateway limit")
        return self


def create_app() -> FastAPI:
    """Create the internal gateway application."""

    config = load_app_config()
    database = RuntimeDatabase.open(config.paths.runtime_root / "profiles.sqlite3")
    http_client = WorkerRequestsHttpClient(requests.Session)
    manager = AnkiRuntimeSessionManager(
        runtimes=SqliteAnkiRuntimeRepository(database),
        accounts=SqliteAnkiAccountRepository(database),
        targets=SqliteStudyTargetRepository(database),
        recovery_destinations=SqliteServerDownloadRecoveryStore(database),
        client_factories=AnkiClientFactoryBuilder(
            timeout_seconds=config.bot.anki_connect_timeout_seconds,
            http_client=http_client,
            dry_run=config.bot.anki_dry_run,
        ),
        idle_profile_name=config.bot.anki_idle_profile_name,
        profile_switch_timeout_seconds=(config.bot.anki_profile_switch_timeout_seconds),
        profile_switch_poll_seconds=(config.bot.anki_profile_switch_poll_seconds),
    )
    control_executor = BoundedThreadPoolExecutor(
        max_workers=config.blocking_work.max_workers,
        max_pending=config.blocking_work.max_pending,
        thread_name_prefix="anki-gateway-control",
    )
    admission_executor = BoundedThreadPoolExecutor(
        max_workers=config.mutation_work.max_workers,
        max_pending=config.mutation_work.max_pending,
        thread_name_prefix="anki-gateway-admission",
    )
    mutation_executor = BoundedThreadPoolExecutor(
        max_workers=config.mutation_work.max_workers,
        max_pending=config.mutation_work.max_pending,
        thread_name_prefix="anki-gateway-mutation",
    )
    sync_executor = BoundedThreadPoolExecutor(
        max_workers=config.web.sync_queue_max_concurrent_runtimes,
        max_pending=config.web.sync_queue_max_concurrent_runtimes,
        thread_name_prefix="anki-gateway-sync",
    )
    reset_worker = build_registration_reset_worker(config.registration, database)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        GATEWAY_DRAIN_MARKER.unlink(missing_ok=True)
        stop_reaper = threading.Event()
        reaper = threading.Thread(
            target=_run_session_reaper,
            kwargs={
                "manager": manager,
                "stop": stop_reaper,
                "interval_seconds": SESSION_REAPER_INTERVAL_SECONDS,
            },
            name="anki-runtime-session-reaper",
            daemon=True,
        )
        reaper.start()
        reset_threads: list[threading.Thread] = []
        try:
            if reset_worker is not None:
                for instance in config.registration.instances:
                    thread = threading.Thread(
                        target=_run_registration_reset,
                        args=(reset_worker, instance.id, stop_reaper),
                        name=f"registration-reset-{instance.id}", daemon=True,
                    )
                    thread.start()
                    reset_threads.append(thread)
            yield
        finally:
            stop_reaper.set()
            for thread in reset_threads:
                thread.join()
            reaper.join()
            http_client.close()
            for executor in (
                admission_executor,
                mutation_executor,
                sync_executor,
                control_executor,
            ):
                executor.shutdown(wait=True, cancel_futures=True)

    app = FastAPI(
        title="Anki Runtime Gateway",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.manager = manager
    app.state.gateway_executors = (
        control_executor,
        admission_executor,
        mutation_executor,
        sync_executor,
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/drain")
    async def begin_drain(request: Request) -> dict[str, object]:
        caller = request.client
        if caller is None or caller.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="gateway drain is restricted to the local pod",
            )
        return await _run_gateway_work(control_executor, manager.begin_drain)

    @app.get("/drain")
    async def drain_status() -> dict[str, object]:
        return await _run_gateway_work(control_executor, manager.drain_status)

    @app.get("/ready")
    async def readiness() -> dict[str, str]:
        runtime_state = await _run_gateway_work(
            control_executor,
            manager.runtime_readiness,
            config.bot.anki_runtime_id,
        )
        if runtime_state == "unavailable":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "status": "not_ready",
                    "runtime_id": config.bot.anki_runtime_id,
                    "runtime_state": runtime_state,
                },
            )
        return {
            "status": "ready",
            "runtime_id": config.bot.anki_runtime_id,
            "runtime_state": runtime_state,
        }

    @app.post("/v1/sessions", status_code=status.HTTP_201_CREATED)
    async def open_session(payload: OpenSessionRequest) -> dict[str, str]:
        try:
            priority = AnkiOperationPriority(payload.priority)
            session_id = await _run_gateway_work(
                admission_executor,
                manager.open_session,
                AnkiOperationContext(
                    operation_id=payload.operation_id,
                    operation_name=payload.operation_name,
                    runtime_id=payload.runtime_id,
                    profile_name=payload.profile_name,
                    account_id=payload.account_id,
                    app_user_id=payload.app_user_id,
                    actor_user_id=payload.actor_user_id,
                    profile_id=payload.profile_id,
                    priority=priority,
                    profile_load_mode=payload.profile_load_mode,
                    access_mode=payload.access_mode,
                    maintenance_owner=payload.maintenance_owner,
                    profile_sync_state=payload.profile_sync_state,
                    unload_on_close=payload.unload_on_close,
                ),
                queue_timeout_seconds=payload.queue_timeout_seconds,
            )
        except (LookupError, PermissionError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (AnkiBusyError, BlockingWorkBusyError) as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except AnkiRuntimeUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"session_id": session_id}

    @app.post("/v1/sessions/{session_id}/invoke")
    async def invoke(session_id: str, payload: InvokeRequest) -> dict[str, object]:
        try:
            result = await _run_gateway_work(
                mutation_executor,
                manager.invoke,
                session_id,
                payload.action,
                payload.params,
                timeout_seconds=payload.timeout_seconds,
            )
        except AnkiConnectError as exc:
            return {
                "result": None,
                "error": {
                    "action": exc.operation,
                    "kind": exc.kind.value,
                    "message": str(exc),
                    "retryable": exc.retryable,
                    "status_code": exc.status_code,
                },
            }
        except AnkiRuntimeUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except BlockingWorkBusyError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"result": result, "error": None}

    @app.post("/v1/sessions/{session_id}/sync")
    async def sync(
        session_id: str,
        payload: SyncRequest,
    ) -> dict[str, object]:
        try:
            if payload.reset_local_media is None:
                result = await _run_gateway_work(
                    sync_executor,
                    manager.sync,
                    session_id,
                    payload.mode,
                    timeout_seconds=payload.timeout_seconds,
                )
            else:
                result = await _run_gateway_work(
                    sync_executor,
                    manager.sync,
                    session_id,
                    payload.mode,
                    reset_local_media=payload.reset_local_media,
                    timeout_seconds=payload.timeout_seconds,
                )
        except AnkiSyncError as exc:
            return {
                "job_id": exc.job_id,
                "mode": exc.mode.value,
                "result": None,
                "error": {
                    "code": exc.code.value,
                    "message": str(exc),
                    "retryable": exc.retryable,
                    "runtime_quarantined": exc.runtime_quarantined,
                },
            }
        except AnkiRuntimeUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except BlockingWorkBusyError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "job_id": result.job_id,
            "mode": result.mode.value,
            "result": result.result,
            "error": None,
        }

    @app.delete("/v1/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def close_session(session_id: str) -> Response:
        try:
            result = await _run_gateway_work(
                control_executor,
                manager.close_session,
                session_id,
            )
        except AnkiRuntimeUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except BlockingWorkBusyError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if result is AnkiSessionCloseResult.MISSING:
            raise HTTPException(status_code=404, detail="session not found")
        if result is AnkiSessionCloseResult.PENDING:
            return Response(status_code=status.HTTP_202_ACCEPTED)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


async def _run_gateway_work(
    executor: BoundedThreadPoolExecutor,
    function: Callable[..., Any],
    /,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Run one gateway operation in its explicit bounded execution lane."""

    return await asyncio.get_running_loop().run_in_executor(
        executor,
        partial(function, *args, **kwargs),
    )


def _run_session_reaper(
    *,
    manager: AnkiRuntimeSessionManager,
    stop: threading.Event,
    interval_seconds: float,
) -> None:
    while not stop.wait(interval_seconds):
        try:
            manager.expire_abandoned_sessions()
        except Exception:
            logger.exception("Anki runtime session reaper failed")


def _run_registration_reset(
    worker: RegistrationResetWorker, instance_id: str, stop: threading.Event,
) -> None:
    # One bounded lane per desktop. A failed/dead desktop never holds up its
    # peers, Anki session expiration, or an HTTP request for the setup page.
    while not stop.is_set():
        try:
            worker.advance(instance_id)
        except Exception as exc:
            logger.warning("Registration reset worker failed instance=%s failure=%s",
                           instance_id, type(exc).__name__)
        if stop.wait(SESSION_REAPER_INTERVAL_SECONDS):
            return


def main() -> None:
    """Run the internal gateway."""

    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = load_app_config()
    uvicorn.run(
        create_app(),
        host=config.bot.anki_gateway_bind_host,
        port=8790,
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
