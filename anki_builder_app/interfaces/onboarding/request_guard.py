"""Small process-local admission boundary for the setup HTTP/WebSocket app."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import math

from starlette.responses import HTMLResponse, JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass(frozen=True)
class OnboardingRequestLimits:
    body_bytes: int = 16 * 1024
    body_seconds: float = 5.0
    http_concurrency: int = 16
    http_rate: float = 20.0
    http_burst: int = 40
    claim_rate: float = 2.0
    claim_burst: int = 10
    websocket_concurrency: int = 4
    websocket_rate: float = 2.0
    websocket_burst: int = 4
    websocket_bytes: int = 1024 * 1024
    websocket_queue: int = 4


SECURITY_HEADERS = {
    b"cache-control": b"no-store",
    # no-referrer makes navigation-mode form POST Origin null in browsers.
    # strict-origin preserves that check without ever referring a claim URL.
    b"referrer-policy": b"strict-origin",
    b"x-content-type-options": b"nosniff",
    b"x-frame-options": b"DENY",
    b"content-security-policy": b"frame-ancestors 'none'; form-action 'self'; base-uri 'self'",
}


class _Bucket:
    def __init__(self, rate: float, capacity: int, now: float) -> None:
        self.rate, self.capacity = rate, capacity
        self.tokens, self.updated = float(capacity), now

    def take(self, now: float) -> int:
        self.tokens = min(self.capacity, self.tokens + max(0, now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < 1:
            return max(1, math.ceil((1 - self.tokens) / self.rate))
        self.tokens -= 1
        return 0


class OnboardingRequestGuard:
    """Admit before parsing/DI; never time out an admitted application operation.

    One event-loop-owned instance has fixed-size state, not attacker-keyed maps.
    Forwarded addresses and cookies confer no admission privileges.
    """

    def __init__(
        self, app: ASGIApp, *, limits: OnboardingRequestLimits,
        clock: Callable[[], float],
    ) -> None:
        self.app, self.limits, self.clock = app, limits, clock
        self.http_active = self.websocket_active = 0
        now = clock()
        self.http = _Bucket(limits.http_rate, limits.http_burst, now)
        self.claim = _Bucket(limits.claim_rate, limits.claim_burst, now)
        self.websocket = _Bucket(limits.websocket_rate, limits.websocket_burst, now)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind, path = scope["type"], scope.get("path", "")
        if kind == "websocket":
            await self._websocket(scope, receive, send)
            return
        if kind != "http" or path == "/health" or path.startswith("/static/"):
            await self.app(scope, receive, send)
            return

        async def protected_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in SECURITY_HEADERS]
                message = {**message, "headers": headers + list(SECURITY_HEADERS.items())}
            await send(message)

        retry = 1 if self.http_active >= self.limits.http_concurrency else self.http.take(self.clock())
        if not retry and path.rstrip("/") == "/claim" and scope["method"] == "POST":
            retry = self.claim.take(self.clock())
        if retry:
            await self._reject(scope, receive, protected_send, 429, retry)
            return
        self.http_active += 1
        try:
            lengths = [v for k, v in scope.get("headers", []) if k.lower() == b"content-length"]
            if lengths and (len(lengths) != 1 or not lengths[0].isdigit()):
                await self._reject(scope, receive, protected_send, 400)
                return
            if lengths and (len(lengths[0]) > 10 or int(lengths[0]) > self.limits.body_bytes):
                await self._reject(scope, receive, protected_send, 413)
                return
            body = bytearray()
            oversized = False
            try:
                async with asyncio.timeout(self.limits.body_seconds):
                    while True:
                        message = await receive()
                        if message["type"] == "http.disconnect":
                            return
                        chunk = message.get("body", b"")
                        if len(body) + len(chunk) > self.limits.body_bytes:
                            oversized = True
                            break
                        body.extend(chunk)
                        if not message.get("more_body", False):
                            break
            except TimeoutError:
                await self._reject(scope, receive, protected_send, 408)
                return
            if oversized:
                await self._reject(scope, receive, protected_send, 413)
                return

            delivered = False

            async def replay() -> Message:
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            await self.app(scope, replay, protected_send)
        finally:
            self.http_active -= 1

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (self.websocket_active >= self.limits.websocket_concurrency
                or self.websocket.take(self.clock())):
            # Reject before accept/auth/private connection; UI owns explicit retry.
            await send({"type": "websocket.close", "code": 1008, "reason": "Setup busy; reconnect shortly"})
            return
        self.websocket_active += 1
        try:
            async def bounded_receive() -> Message:
                message = await receive()
                data = message.get("bytes")
                size = len(data) if data is not None else len(message.get("text", "").encode("utf-8"))
                if size > self.limits.websocket_bytes:
                    await send({"type": "websocket.close", "code": 1009})
                    return {"type": "websocket.disconnect", "code": 1009}
                return message

            await self.app(scope, bounded_receive, send)
        finally:
            self.websocket_active -= 1

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, status: int, retry: int = 0) -> None:
        detail = {
            400: "Invalid setup request.",
            408: "Setup request took too long to arrive. Please retry.",
            413: "Setup request is too large.",
            429: f"Setup is busy. Please retry in {retry} second(s). Your request was not submitted.",
        }[status]
        headers = {"Retry-After": str(retry)} if retry else {}
        accepts = dict(scope.get("headers", [])).get(b"accept", b"")
        response = (
            JSONResponse({"detail": detail}, status_code=status, headers=headers)
            if b"application/json" in accepts else
            HTMLResponse(f"<!doctype html><title>Anki setup</title><h1>Setup request not submitted</h1>"
                         f"<p>{detail}</p><p>Go back to retry, or use /setup in Discord for a new link.</p>",
                         status_code=status, headers=headers)
        )
        await response(scope, receive, send)
