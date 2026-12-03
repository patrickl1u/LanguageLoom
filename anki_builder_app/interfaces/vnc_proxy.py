"""Shared WebSocket-to-VNC transport helpers."""

from __future__ import annotations

import asyncio
import contextlib
import math
import logging
from collections.abc import Callable
from typing import Any
from enum import Enum
from urllib.parse import urlparse

from fastapi import WebSocket, status

from anki_builder_app.registration.lifecycle import (
    RegistrationLifecycleService,
)
from anki_builder_app.registration.models import (
    RegistrationInstance,
    RegistrationSession,
)
from anki_builder_app.registration.ports import RegistrationRepository


logger = logging.getLogger(__name__)
HANDOFF_WAIT_SECONDS = 10.0
HANDOFF_RETRY_SECONDS = 0.25


class VncProxyExitReason(Enum):
    """Reason an authenticated VNC relay stopped."""

    PEER_DISCONNECTED = "peer_disconnected"
    SESSION_TIMED_OUT = "session_timed_out"
    AUTHORIZATION_REVOKED = "authorization_revoked"


def same_origin(websocket: WebSocket) -> bool:
    """Accept absent origins or an exact browser Origin/Host match."""

    origin = websocket.headers.get("origin", "").strip()
    if not origin:
        return True
    host = websocket.headers.get("host", "").strip()
    parsed = urlparse(origin)
    return bool(host and parsed.netloc == host)


def exact_https_origin(connection: WebSocket, expected_origin: str) -> bool:
    """Require a browser Origin matching one configured public HTTPS origin."""

    origin = connection.headers.get("origin", "").strip()
    expected = expected_origin.strip().rstrip("/")
    if not origin or not expected:
        return False
    parsed = urlparse(origin)
    configured = urlparse(expected)
    return bool(
        parsed.scheme.lower() == "https"
        and configured.scheme.lower() == "https"
        and parsed.username is None
        and parsed.password is None
        and configured.username is None
        and configured.password is None
        and parsed.path in {"", "/"}
        and configured.path in {"", "/"}
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
        and not configured.params
        and not configured.query
        and not configured.fragment
        and parsed.netloc.lower() == configured.netloc.lower()
    )


async def proxy_websocket_to_tcp(
    websocket: WebSocket,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    timeout_seconds: float,
    authorization_check: Callable[[], bool],
) -> VncProxyExitReason:
    """Relay one authenticated browser WebSocket to a private VNC socket."""

    if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
        raise ValueError("VNC proxy timeout must be finite and non-negative")

    async def browser_to_vnc() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                writer.write(message["bytes"])
                await writer.drain()
            elif message.get("text") is not None:
                writer.write(message["text"].encode("latin-1"))
                await writer.drain()

    async def vnc_to_browser() -> None:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            await websocket.send_bytes(chunk)

    async def watch_authorization() -> None:
        while await _authorized(authorization_check):
            await asyncio.sleep(1.0)

    authorization_task = asyncio.create_task(watch_authorization())
    tasks = {
        asyncio.create_task(browser_to_vnc()),
        asyncio.create_task(vnc_to_browser()),
        authorization_task,
    }
    done: set[asyncio.Task[None]] = set()
    try:
        done, _pending = await asyncio.wait(
            tasks,
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        pending = {task for task in tasks if not task.done()}
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in tasks - pending:
            if not task.cancelled():
                with contextlib.suppress(Exception):
                    task.result()
    if not done:
        return VncProxyExitReason.SESSION_TIMED_OUT
    if authorization_task in done:
        return VncProxyExitReason.AUTHORIZATION_REVOKED
    return VncProxyExitReason.PEER_DISCONNECTED


async def _authorized(check: Callable[[], bool]) -> bool:
    task = asyncio.create_task(asyncio.to_thread(check))
    try:
        return await asyncio.shield(task)
    except Exception as exc:
        logger.warning("Registration authorization unavailable (%s)", type(exc).__name__)
        return False
    finally:
        if await _settle(task):
            raise asyncio.CancelledError


async def _settle(task: asyncio.Task[Any]) -> bool:
    """Join owned blocking work even if its request receives repeated cancellation."""

    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    if not task.cancelled():
        task.exception()
    return cancelled


async def open_vnc_connection(
    host: str,
    port: int,
    *,
    timeout_seconds: float,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a private VNC socket within a finite caller-owned deadline."""

    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("VNC connection timeout must be finite and positive")
    return await asyncio.wait_for(
        asyncio.open_connection(host, port),
        timeout=timeout_seconds,
    )


async def serve_registration_vnc(
    websocket: WebSocket,
    *,
    repository: RegistrationRepository,
    lifecycle: RegistrationLifecycleService,
    session: RegistrationSession,
    instance: RegistrationInstance,
    web_session_id: str,
    app_user_id: int,
    actor_user_id: int,
    vnc_token: str,
    vnc_connect_timeout_seconds: float,
    authorization_check: Callable[[], bool],
) -> None:
    """Serve one authenticated registration session until its deadline."""

    async def expire_session() -> None:
        try:
            await asyncio.to_thread(
                lifecycle.expire_session,
                session=session,
                web_session_id=web_session_id,
                app_user_id=app_user_id,
                actor_user_id=actor_user_id,
            )
        except Exception as exc:
            logger.error(
                "Registration expiration could not be recorded failure=%s",
                type(exc).__name__,
                extra={
                    "registration_instance_id": instance.id,
                    "registration_session_id": session.id,
                },
            )

    remaining_seconds = repository.session_seconds_remaining(session)
    if remaining_seconds <= 0:
        await expire_session()
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    claim_task = asyncio.create_task(asyncio.to_thread(
        repository.claim_vnc_connection,
        session_id=session.id, token=vnc_token,
        web_session_id=web_session_id, app_user_id=app_user_id,
    ))
    writer = None
    connect_task = None
    handoff_deadline = asyncio.get_running_loop().time() + min(
        remaining_seconds, HANDOFF_WAIT_SECONDS,
    )
    try:
        connection_id = await asyncio.shield(claim_task)
        while connection_id is None:
            wait_remaining = handoff_deadline - asyncio.get_running_loop().time()
            if wait_remaining <= 0 or not await _authorized(authorization_check):
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return
            await asyncio.sleep(min(HANDOFF_RETRY_SECONDS, wait_remaining))
            remaining_seconds = repository.session_seconds_remaining(session)
            if remaining_seconds <= 0:
                await expire_session()
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return
            if asyncio.get_running_loop().time() >= handoff_deadline:
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return
            # The previous relay alone releases its fence after confirmed socket
            # closure. Every attempt validates the current browser capability.
            claim_task = asyncio.create_task(asyncio.to_thread(
                repository.claim_vnc_connection,
                session_id=session.id, token=vnc_token,
                web_session_id=web_session_id, app_user_id=app_user_id,
            ))
            connection_id = await asyncio.shield(claim_task)

        def connection_authorized() -> bool:
            return (repository.vnc_connection_is_active(connection_id)
                    and authorization_check())

        try:
            connect_task = asyncio.create_task(open_vnc_connection(
                instance.vnc_host, instance.vnc_port,
                timeout_seconds=min(remaining_seconds, vnc_connect_timeout_seconds),
            ))
            reader, writer = await asyncio.shield(connect_task)
        except TimeoutError:
            if repository.session_seconds_remaining(session) <= 0:
                await expire_session()
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            else:
                await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
            return
        except OSError:
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
            return

        remaining_seconds = repository.session_seconds_remaining(session)
        if remaining_seconds <= 0:
            await expire_session()
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        if not await _authorized(connection_authorized):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await websocket.accept()
        exit_reason = await proxy_websocket_to_tcp(
            websocket,
            reader,
            writer,
            timeout_seconds=remaining_seconds,
            authorization_check=connection_authorized,
        )
        if exit_reason is VncProxyExitReason.AUTHORIZATION_REVOKED:
            with contextlib.suppress(RuntimeError):
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        elif exit_reason is VncProxyExitReason.SESSION_TIMED_OUT:
            await expire_session()
            with contextlib.suppress(RuntimeError):
                await websocket.close(
                    code=status.WS_1000_NORMAL_CLOSURE,
                    reason="Registration session expired",
                )
    finally:
        cancelled = False
        if connect_task is not None:
            cancelled = await _settle(connect_task)
            if not connect_task.cancelled() and connect_task.exception() is None:
                writer = connect_task.result()[1]
        closed = writer is None
        if writer is not None:
            writer.close()
            close_task = asyncio.create_task(asyncio.wait_for(writer.wait_closed(), 5.0))
            cancelled = await _settle(close_task) or cancelled
            closed = not close_task.cancelled() and close_task.exception() is None
            if not closed:
                writer.transport.abort()
                logger.error("Registration VNC close unconfirmed; retaining connection fence")
        cancelled = await _settle(claim_task) or cancelled
        if closed and not claim_task.cancelled() and claim_task.exception() is None:
            claimed_id = claim_task.result()
            if claimed_id is not None:
                release_task = asyncio.create_task(asyncio.to_thread(
                    repository.release_vnc_connection, claimed_id,
                ))
                cancelled = await _settle(release_task) or cancelled
                release_task.result()
        if cancelled:
            raise asyncio.CancelledError
