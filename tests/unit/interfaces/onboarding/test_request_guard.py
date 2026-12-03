"""Reject public overload before application work, then recover without leaks."""

import asyncio
from dataclasses import replace
import unittest

from anki_builder_app.interfaces.onboarding.request_guard import (
    OnboardingRequestGuard, OnboardingRequestLimits,
)


class RequestGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0.0
        self.accepted = []
        self.limits = OnboardingRequestLimits()

        async def app(scope, receive, send):
            self.accepted.append(scope["path"])
            message = await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": message.get("body", b"")})

        self.app = app
        self.guard = self.make_guard(app)

    def make_guard(self, app, **limits):
        return OnboardingRequestGuard(app, limits=replace(self.limits, **limits), clock=lambda: self.now)

    async def request(self, *, guard=None, path="/setup/status", method="GET", chunks=(b"",), headers=(), receive=None):
        scope = {"type": "http", "path": path, "method": method, "headers": list(headers)}
        messages = iter({"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
                        for i, chunk in enumerate(chunks))

        async def read():
            return next(messages)

        output = []

        async def send(message):
            output.append(message)

        await (guard or self.guard)(scope, receive or read, send)
        return output

    async def test_declared_and_streamed_oversize_never_reach_application(self):
        for chunks, headers in (
            ((b"",), ((b"content-length", b"16385"),)),
            ((b"a" * 8192, b"b" * 8193), ()),
            ((b"a" * 16385,), ((b"content-length", b"1"),)),
        ):
            with self.subTest(headers=headers):
                result = await self.request(path="/claim", method="POST", chunks=chunks, headers=headers)
                self.assertEqual(result[0]["status"], 413)
                self.assertEqual(dict(result[0]["headers"])[b"cache-control"], b"no-store")
        self.assertEqual(self.accepted, [])
        result = await self.request(chunks=(b"a" * 8192, b"b" * 8192))
        self.assertEqual(result[0]["status"], 200)
        self.assertEqual(len(result[1]["body"]), 16384)

    async def test_slow_body_and_disconnect_release_capacity_without_work(self):
        guard = self.make_guard(self.app, body_seconds=0.01, http_concurrency=1)
        waiting = asyncio.Event()

        async def stalled():
            await waiting.wait()

        result = await self.request(guard=guard, receive=stalled)
        self.assertEqual(result[0]["status"], 408)

        async def disconnected():
            return {"type": "http.disconnect"}

        self.assertEqual(await self.request(guard=guard, receive=disconnected), [])
        self.assertEqual(self.accepted, [])
        self.assertEqual((await self.request(guard=guard))[0]["status"], 200)

    async def test_receive_timeout_does_not_interrupt_sending_rejection(self):
        output = []

        async def read():
            return {"type": "http.request", "body": b"too large", "more_body": False}

        async def slow_send(message):
            await asyncio.sleep(0.02)
            output.append(message)

        await self.make_guard(self.app, body_bytes=1, body_seconds=0.01)(
            {"type": "http", "path": "/claim", "method": "POST", "headers": []}, read, slow_send,
        )
        self.assertEqual(output[0]["status"], 413)
        self.assertEqual(len(output), 2)
        self.assertEqual(self.accepted, [])

    async def test_claim_bucket_preserves_other_users_polling_and_refills(self):
        for _ in range(10):
            self.assertEqual((await self.request(path="/claim", method="POST"))[0]["status"], 200)
        rejected = await self.request(path="/claim", method="POST", headers=(
            (b"x-forwarded-for", b"different-address"), (b"cookie", b"fake-session"),
        ))
        self.assertEqual(rejected[0]["status"], 429)
        self.assertEqual(dict(rejected[0]["headers"])[b"retry-after"], b"1")
        self.assertEqual(len(self.accepted), 10)
        self.assertEqual((await self.request())[0]["status"], 200)
        self.now += 1
        self.assertEqual((await self.request(path="/claim", method="POST"))[0]["status"], 200)

    async def test_twenty_polling_users_and_global_flood_recovery(self):
        for _ in range(12):
            results = await asyncio.gather(*(self.request() for _ in range(20)))
            self.assertTrue(all(r[0]["status"] == 200 for r in results))
            self.now += 5
        for _ in range(40):
            await self.request()
        self.assertEqual((await self.request())[0]["status"], 429)
        for path in ("/health", "/static/registration_queue.js"):
            self.assertEqual((await self.request(path=path))[0]["status"], 200)
        self.now += 1
        self.assertEqual((await self.request())[0]["status"], 200)

    async def test_running_operation_keeps_slot_and_is_not_body_timed_out(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def operation(scope, receive, send):
            if scope["path"] != "/health":
                entered.set()
                await release.wait()
            await self.app(scope, receive, send)

        guard = self.make_guard(operation, http_concurrency=1, body_seconds=0.01)
        task = asyncio.create_task(self.request(guard=guard))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            self.assertEqual((await self.request(guard=guard))[0]["status"], 429)
            self.assertEqual((await self.request(guard=guard, path="/health"))[0]["status"], 200)
            # Advance well beyond the receive timeout without timing out the operation.
            await asyncio.sleep(0.02)
            self.assertFalse(task.done())
            release.set()
            self.assertEqual((await task)[0]["status"], 200)
            self.assertEqual((await self.request(guard=guard))[0]["status"], 200)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_exception_and_cancel_release_request_slots(self):
        entered = asyncio.Event()

        async def app(scope, receive, send):
            if scope["path"] == "/error":
                raise RuntimeError("synthetic failure")
            if scope["path"] == "/held":
                entered.set()
                await asyncio.Event().wait()
            await self.app(scope, receive, send)

        guard = self.make_guard(app, http_concurrency=1)
        with self.assertRaises(RuntimeError):
            await self.request(guard=guard, path="/error")
        task = asyncio.create_task(self.request(guard=guard, path="/held"))
        try:
            await asyncio.wait_for(entered.wait(), 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((await self.request(guard=guard))[0]["status"], 200)

    async def test_four_socket_slots_cover_two_sessions_and_handoffs_and_recover(self):
        queues, outputs, tasks = [], [], []
        admitted = asyncio.Queue()

        async def socket_app(scope, receive, send):
            await admitted.put(True)
            await receive()

        guard = self.make_guard(socket_app)

        async def connect():
            queue, output = asyncio.Queue(), []
            queues.append(queue)
            outputs.append(output)

            async def send(message):
                output.append(message)

            return asyncio.create_task(guard({"type": "websocket", "path": "/setup/vnc"}, queue.get, send))

        try:
            for _ in range(4):
                tasks.append(await connect())
                await asyncio.wait_for(admitted.get(), 1)
            rejected = await connect()
            await rejected
            self.assertEqual(outputs[-1][0]["code"], 1008)
            self.assertTrue(admitted.empty())
            await queues[0].put({"type": "websocket.disconnect", "code": 1000})
            await tasks[0]
            self.now += 1
            tasks.append(await connect())
            await asyncio.wait_for(admitted.get(), 1)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_large_socket_message_is_not_forwarded(self):
        received, sent = [], []

        async def app(scope, receive, send):
            received.append(await receive())

        async def read():
            return {"type": "websocket.receive", "bytes": b"a" * (1024 * 1024 + 1)}

        async def send(message):
            sent.append(message)

        await self.make_guard(app)({"type": "websocket", "path": "/setup/vnc"}, read, send)
        self.assertEqual(received, [{"type": "websocket.disconnect", "code": 1009}])
        self.assertEqual(sent, [{"type": "websocket.close", "code": 1009}])
