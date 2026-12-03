"""Tests for the shared browser-to-VNC transport boundary."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from anki_builder_app.registration.config import RegistrationInstanceConfig
from anki_builder_app.registration.sqlite_repository import SqliteRegistrationRepository
from tests.helpers.canonical_users import canonical_user_adapters

from anki_builder_app.interfaces.vnc_proxy import (
    VncProxyExitReason,
    open_vnc_connection,
    proxy_websocket_to_tcp,
    same_origin,
    serve_registration_vnc,
)


class VncProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_fence_handoff_waits_for_held_old_socket_without_extending_session(self) -> None:
        loop = asyncio.get_running_loop()
        closing = asyncio.Event()
        allow_close = asyncio.Event()
        waiting = asyncio.Event()
        old_writer, new_writer = Mock(), Mock()

        async def held_close():
            closing.set()
            await allow_close.wait()

        old_writer.wait_closed = held_close
        new_writer.wait_closed = AsyncMock()
        with TemporaryDirectory() as directory:
            users = canonical_user_adapters(Path(directory) / "users.sqlite3")
            repository = SqliteRegistrationRepository(users.database, session_ttl_seconds=300)
            repository.seed_instances((RegistrationInstanceConfig(
                id="registration-1", anki_connect_url="http://desktop:8765",
                vnc_host="desktop", vnc_port=5900,
            ),))
            with users.database.connect() as connection:
                connection.execute("UPDATE web_registration_instances SET lifecycle_status='available'")
            owner = users.identities.create_user("Owner")
            repository.request_session(app_user_id=owner.id, web_session_id="old")
            first = repository.accept_session(app_user_id=owner.id, web_session_id="old")
            claim = repository.claim_vnc_connection

            def observed_claim(**credentials):
                result = claim(**credentials)
                if result is None and credentials["web_session_id"] == "new":
                    loop.call_soon_threadsafe(waiting.set)
                return result

            def serve(started, browser, websocket):
                return serve_registration_vnc(websocket, repository=repository, lifecycle=Mock(),
                    session=started.session, instance=started.instance, web_session_id=browser,
                    app_user_id=owner.id, actor_user_id=700, vnc_token=started.token,
                    vnc_connect_timeout_seconds=10, authorization_check=lambda:
                        repository.validate_session_token(session_id=started.session.id,
                            token=started.token, web_session_id=browser, app_user_id=owner.id) is not None)

            with (
                patch.object(repository, "claim_vnc_connection", side_effect=observed_claim),
                patch("anki_builder_app.interfaces.vnc_proxy.HANDOFF_RETRY_SECONDS", 0.001),
                patch("anki_builder_app.interfaces.vnc_proxy.open_vnc_connection", new=AsyncMock(
                    side_effect=[(_HangingReader(), old_writer), (_HangingReader(), new_writer)],
                )) as connect,
                patch("anki_builder_app.interfaces.vnc_proxy.proxy_websocket_to_tcp", new=AsyncMock(
                    return_value=VncProxyExitReason.PEER_DISCONNECTED,
                )),
            ):
                old_task = asyncio.create_task(serve(first, "old", _websocket()))
                new_task = None
                try:
                    await asyncio.wait_for(closing.wait(), 2)
                    resumed = repository.request_session(app_user_id=owner.id, web_session_id="new")
                    self.assertEqual(resumed.session.started_at, first.session.started_at)
                    new_socket = _websocket()
                    new_task = asyncio.create_task(serve(resumed, "new", new_socket))
                    await asyncio.wait_for(waiting.wait(), 2)
                    self.assertEqual(connect.await_count, 1)
                    new_socket.accept.assert_not_awaited()
                    self.assertFalse(new_task.done())
                finally:
                    allow_close.set()
                    await asyncio.wait_for(asyncio.gather(old_task, *([new_task] if new_task else [])), 3)
                self.assertEqual(connect.await_count, 2)
                new_socket.accept.assert_awaited_once()
                new_writer.wait_closed.assert_awaited_once()
                # Both relay-owned fences were released only after closure.
                credentials = dict(session_id=resumed.session.id, token=resumed.token,
                    web_session_id="new", app_user_id=owner.id)
                final_claim = claim(**credentials)
                self.assertIsNotNone(final_claim)
                repository.release_vnc_connection(final_claim)

    async def test_handoff_rechecks_revocation_and_expiry_without_opening_socket(self) -> None:
        for expired in (False, True):
            with self.subTest(expired=expired):
                repository = _registration_repository(remaining_seconds=15)
                repository.claim_vnc_connection.return_value = None
                if expired:
                    repository.session_seconds_remaining.side_effect = [15, 0]
                websocket = _websocket()
                with (
                    patch("anki_builder_app.interfaces.vnc_proxy.HANDOFF_RETRY_SECONDS", 0),
                    patch("anki_builder_app.interfaces.vnc_proxy.open_vnc_connection", new=AsyncMock()) as connect,
                ):
                    await serve_registration_vnc(websocket, repository=repository, lifecycle=repository.lifecycle,
                        session=_session(), instance=_instance(), web_session_id="new", app_user_id=70,
                        actor_user_id=700, vnc_token="new", vnc_connect_timeout_seconds=10,
                        authorization_check=Mock(return_value=expired))
                connect.assert_not_awaited()
                repository.release_vnc_connection.assert_not_called()
                self.assertEqual(repository.lifecycle.expire_session.call_count, int(expired))
                websocket.close.assert_awaited_once_with(code=1008)

    async def test_browser_handoff_waits_for_previous_connection_to_close(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        repository.claim_vnc_connection.side_effect = [None, "replacement-connection"]
        websocket = _websocket()
        writer = Mock()
        writer.wait_closed = AsyncMock()
        with (
            patch("anki_builder_app.interfaces.vnc_proxy.HANDOFF_RETRY_SECONDS", 0),
            patch("anki_builder_app.interfaces.vnc_proxy.open_vnc_connection", new=AsyncMock(
                return_value=(_ChunkReader([]), writer),
            )) as connect,
            patch("anki_builder_app.interfaces.vnc_proxy.proxy_websocket_to_tcp", new=AsyncMock(
                return_value=VncProxyExitReason.PEER_DISCONNECTED,
            )),
        ):
            await serve_registration_vnc(
                websocket, repository=repository, lifecycle=repository.lifecycle,
                session=_session(), instance=_instance(), web_session_id="new-browser",
                app_user_id=70, actor_user_id=700, vnc_token="new-token",
                vnc_connect_timeout_seconds=10.0, authorization_check=_authorized,
            )
        connect.assert_awaited_once()
        websocket.accept.assert_awaited_once()
        websocket.close.assert_not_awaited()
        repository.release_vnc_connection.assert_called_once_with("replacement-connection")

    async def test_competing_relay_is_rejected_without_opening_or_releasing_owner(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        repository.claim_vnc_connection.return_value = None
        websocket = _websocket()
        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(),
        ) as connect, patch(
            "anki_builder_app.interfaces.vnc_proxy.HANDOFF_WAIT_SECONDS", 0,
        ):
            await serve_registration_vnc(
                websocket, repository=repository, lifecycle=repository.lifecycle,
                session=_session(), instance=_instance(), web_session_id="browser",
                app_user_id=70, actor_user_id=700, vnc_token="vnc-token",
                vnc_connect_timeout_seconds=10.0, authorization_check=_authorized,
            )
        connect.assert_not_awaited()
        websocket.accept.assert_not_awaited()
        websocket.close.assert_awaited_once_with(code=1008)
        repository.release_vnc_connection.assert_not_called()

    async def test_unconfirmed_socket_close_retains_the_connection_fence(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        writer = Mock()
        writer.wait_closed = AsyncMock(side_effect=OSError("close unconfirmed"))
        with (
            patch(
                "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
                new=AsyncMock(return_value=(_HangingReader(), writer)),
            ),
            self.assertLogs("anki_builder_app.interfaces.vnc_proxy", level="ERROR"),
        ):
            await serve_registration_vnc(
                _websocket(), repository=repository, lifecycle=repository.lifecycle,
                session=_session(), instance=_instance(), web_session_id="browser",
                app_user_id=70, actor_user_id=700, vnc_token="vnc-token",
                vnc_connect_timeout_seconds=10.0, authorization_check=lambda: False,
            )
        writer.close.assert_called_once_with()
        writer.transport.abort.assert_called_once_with()
        repository.release_vnc_connection.assert_not_called()

    async def test_cancellation_joins_claim_and_releases_its_eventual_connection(self) -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release_claim = threading.Event()
        repository = _registration_repository(remaining_seconds=15.0)

        def claim(**_kwargs: object) -> str:
            loop.call_soon_threadsafe(started.set)
            if not release_claim.wait(timeout=5):
                raise TimeoutError("test claim was not released")
            return "claimed-after-cancel"

        repository.claim_vnc_connection.side_effect = claim
        task = asyncio.create_task(serve_registration_vnc(
            _websocket(), repository=repository, lifecycle=repository.lifecycle,
            session=_session(), instance=_instance(), web_session_id="browser",
            app_user_id=70, actor_user_id=700, vnc_token="vnc-token",
            vnc_connect_timeout_seconds=10.0, authorization_check=_authorized,
        ))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            task.cancel()
        finally:
            release_claim.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        repository.release_vnc_connection.assert_called_once_with("claimed-after-cancel")

    async def test_cancellation_during_connect_closes_eventually_opened_socket(self) -> None:
        started = asyncio.Event()
        allow_connect = asyncio.Event()
        repository = _registration_repository(remaining_seconds=15.0)
        writer = Mock()
        writer.wait_closed = AsyncMock()

        async def connect(*_args: object, **_kwargs: object):
            started.set()
            await allow_connect.wait()
            return _HangingReader(), writer

        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            side_effect=connect,
        ):
            task = asyncio.create_task(serve_registration_vnc(
                _websocket(), repository=repository, lifecycle=repository.lifecycle,
                session=_session(), instance=_instance(), web_session_id="browser",
                app_user_id=70, actor_user_id=700, vnc_token="vnc-token",
                vnc_connect_timeout_seconds=10.0, authorization_check=_authorized,
            ))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                task.cancel()
            finally:
                allow_connect.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()
        repository.release_vnc_connection.assert_called_once_with("connection")

    async def test_revoked_authorization_stops_an_open_relay(self) -> None:
        browser_waiting = asyncio.Event()
        checked = asyncio.Event()

        async def receive() -> object:
            browser_waiting.set()
            await asyncio.Future()

        def revoked() -> bool:
            self.loop.call_soon_threadsafe(checked.set)
            return False

        self.loop = asyncio.get_running_loop()
        websocket = SimpleNamespace(receive=receive, send_bytes=AsyncMock())
        writer = _Writer()
        result = await asyncio.wait_for(proxy_websocket_to_tcp(
            websocket, _HangingReader(), writer,
            timeout_seconds=30.0, authorization_check=revoked,
        ), timeout=2.0)

        self.assertTrue(checked.is_set())
        self.assertTrue(browser_waiting.is_set())
        self.assertIs(result, VncProxyExitReason.AUTHORIZATION_REVOKED)
        self.assertEqual(writer.chunks, [])
        websocket.send_bytes.assert_not_awaited()

    async def test_revocation_during_connect_never_accepts_or_relays(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        websocket = _websocket()
        writer = Mock()
        writer.wait_closed = AsyncMock()
        authorized = Mock(return_value=False)
        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(return_value=(_HangingReader(), writer)),
        ):
            await serve_registration_vnc(
                websocket, repository=repository, lifecycle=repository.lifecycle,
                session=_session(), instance=_instance(), web_session_id="browser",
                app_user_id=70, actor_user_id=700,
                vnc_connect_timeout_seconds=10.0, authorization_check=authorized,
                vnc_token="vnc-token",
            )
        websocket.accept.assert_not_awaited()
        websocket.close.assert_awaited_once_with(code=1008)
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()
        repository.lifecycle.expire_session.assert_not_called()

    def test_origin_requires_exact_host_when_present(self) -> None:
        self.assertTrue(same_origin(SimpleNamespace(headers={})))
        self.assertTrue(
            same_origin(
                SimpleNamespace(
                    headers={
                        "origin": "https://setup.example",
                        "host": "setup.example",
                    }
                )
            )
        )
        self.assertFalse(
            same_origin(
                SimpleNamespace(
                    headers={
                        "origin": "https://other.example",
                        "host": "setup.example",
                    }
                )
            )
        )

    async def test_text_frame_is_forwarded_and_pending_reader_is_joined(self) -> None:
        websocket = SimpleNamespace(
            receive=AsyncMock(
                side_effect=[
                    {"type": "websocket.receive", "text": "browser"},
                    {"type": "websocket.disconnect"},
                ]
            ),
            send_bytes=AsyncMock(),
        )
        writer = _Writer()

        exit_reason = await proxy_websocket_to_tcp(
            websocket,
            _HangingReader(),
            writer,
            timeout_seconds=10.0,
            authorization_check=_authorized,
        )

        self.assertIs(exit_reason, VncProxyExitReason.PEER_DISCONNECTED)
        self.assertEqual(writer.chunks, [b"browser"])
        self.assertEqual(writer.drain_count, 1)
        websocket.send_bytes.assert_not_awaited()

    async def test_vnc_bytes_are_forwarded_until_private_peer_disconnects(self) -> None:
        websocket = SimpleNamespace(
            receive=AsyncMock(side_effect=_wait_forever),
            send_bytes=AsyncMock(),
        )

        exit_reason = await proxy_websocket_to_tcp(
            websocket,
            _ChunkReader([b"vnc", b""]),
            _Writer(),
            timeout_seconds=10.0,
            authorization_check=_authorized,
        )

        self.assertIs(exit_reason, VncProxyExitReason.PEER_DISCONNECTED)
        websocket.send_bytes.assert_awaited_once_with(b"vnc")

    async def test_proxy_cancels_both_directions_at_session_deadline(self) -> None:
        websocket = SimpleNamespace(
            receive=AsyncMock(side_effect=_wait_forever),
            send_bytes=AsyncMock(),
        )

        exit_reason = await proxy_websocket_to_tcp(
            websocket,
            _HangingReader(),
            _Writer(),
            timeout_seconds=0.0,
            authorization_check=_authorized,
        )

        self.assertIs(exit_reason, VncProxyExitReason.SESSION_TIMED_OUT)

    async def test_proxy_rejects_non_finite_timeout(self) -> None:
        with self.assertRaisesRegex(ValueError, "finite and non-negative"):
            await proxy_websocket_to_tcp(
                _websocket(),
                _HangingReader(),
                _Writer(),
                timeout_seconds=float("nan"),
                authorization_check=_authorized,
            )

    async def test_private_connection_attempt_has_a_finite_timeout(self) -> None:
        with patch(
            "anki_builder_app.interfaces.vnc_proxy.asyncio.open_connection",
            new=AsyncMock(side_effect=_wait_forever),
        ):
            with self.assertRaises(TimeoutError):
                await open_vnc_connection(
                    "vnc",
                    5900,
                    timeout_seconds=0.001,
                )

        with self.assertRaisesRegex(ValueError, "finite and positive"):
            await open_vnc_connection("vnc", 5900, timeout_seconds=0.0)

    async def test_expired_session_is_released_without_opening_vnc(self) -> None:
        repository = _registration_repository(remaining_seconds=0.0)
        websocket = _websocket()

        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(),
        ) as open_connection:
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        open_connection.assert_not_awaited()
        repository.lifecycle.expire_session.assert_called_once_with(
            session=_session(),
            web_session_id="browser",
            app_user_id=70,
            actor_user_id=700,
        )
        websocket.close.assert_awaited_once_with(code=1008)

    async def test_expired_session_cleanup_failure_still_closes_websocket(self) -> None:
        repository = _registration_repository(remaining_seconds=0.0)
        repository.lifecycle.expire_session.side_effect = RuntimeError(
            "reset failed"
        )
        websocket = _websocket()

        with (
            patch(
                "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
                new=AsyncMock(),
            ) as open_connection,
            self.assertLogs(
                "anki_builder_app.interfaces.vnc_proxy",
                level="ERROR",
            ),
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        open_connection.assert_not_awaited()
        websocket.close.assert_awaited_once_with(code=1008)

    async def test_private_connection_failure_does_not_expire_live_session(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        websocket = _websocket()

        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(side_effect=OSError("offline")),
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        repository.lifecycle.expire_session.assert_not_called()
        websocket.close.assert_awaited_once_with(code=1011)

    async def test_session_expiring_during_connect_releases_reservation(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        repository.session_seconds_remaining.side_effect = [15.0, 0.0]
        websocket = _websocket()

        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(side_effect=TimeoutError),
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        repository.lifecycle.expire_session.assert_called_once_with(
            session=_session(),
            web_session_id="browser",
            app_user_id=70,
            actor_user_id=700,
        )
        websocket.close.assert_awaited_once_with(code=1008)

    async def test_connect_timeout_keeps_unexpired_session_available(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        repository.session_seconds_remaining.side_effect = [15.0, 14.0]
        websocket = _websocket()

        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(side_effect=TimeoutError),
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        repository.lifecycle.expire_session.assert_not_called()
        websocket.close.assert_awaited_once_with(code=1011)

    async def test_session_expiring_after_connect_closes_tcp_without_accept(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        repository.session_seconds_remaining.side_effect = [15.0, 0.0]
        websocket = _websocket()
        writer = Mock()
        writer.wait_closed = AsyncMock()

        with patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(return_value=(object(), writer)),
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        websocket.accept.assert_not_awaited()
        websocket.close.assert_awaited_once_with(code=1008)
        repository.lifecycle.expire_session.assert_called_once_with(
            session=_session(),
            web_session_id="browser",
            app_user_id=70,
            actor_user_id=700,
        )
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()

    async def test_relay_timeout_expires_session_and_closes_both_sockets(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        websocket = _websocket()
        reader = object()
        writer = Mock()
        writer.wait_closed = AsyncMock()

        with (
            patch(
                "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
                new=AsyncMock(return_value=(reader, writer)),
            ) as open_connection,
            patch(
                "anki_builder_app.interfaces.vnc_proxy.proxy_websocket_to_tcp",
                new=AsyncMock(
                    return_value=VncProxyExitReason.SESSION_TIMED_OUT
                ),
            ) as proxy,
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        open_connection.assert_awaited_once_with(
            "vnc",
            5900,
            timeout_seconds=10.0,
        )
        websocket.accept.assert_awaited_once_with()
        authorization_check = proxy.await_args.kwargs["authorization_check"]
        proxy.assert_awaited_once_with(
            websocket,
            reader,
            writer,
            timeout_seconds=15.0,
            authorization_check=authorization_check,
        )
        self.assertTrue(authorization_check())
        repository.lifecycle.expire_session.assert_called_once_with(
            session=_session(),
            web_session_id="browser",
            app_user_id=70,
            actor_user_id=700,
        )
        websocket.close.assert_awaited_once_with(
            code=1000,
            reason="Registration session expired",
        )
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()

    async def test_peer_disconnect_closes_tcp_without_expiring_session(self) -> None:
        repository = _registration_repository(remaining_seconds=15.0)
        websocket = _websocket()
        reader = object()
        writer = Mock()
        writer.wait_closed = AsyncMock()

        with (
            patch(
                "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
                new=AsyncMock(return_value=(reader, writer)),
            ),
            patch(
                "anki_builder_app.interfaces.vnc_proxy.proxy_websocket_to_tcp",
                new=AsyncMock(
                    return_value=VncProxyExitReason.PEER_DISCONNECTED
                ),
            ),
        ):
            await serve_registration_vnc(
                websocket,
                repository=repository,
                lifecycle=repository.lifecycle,
                session=_session(),
                instance=_instance(),
                web_session_id="browser",
                app_user_id=70,
                actor_user_id=700,
                vnc_connect_timeout_seconds=10.0,
                vnc_token="vnc-token",
                authorization_check=_authorized,
            )

        repository.lifecycle.expire_session.assert_not_called()
        websocket.close.assert_not_awaited()
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()


class _HangingReader:
    async def read(self, _size: int) -> bytes:
        await asyncio.Future()
        raise AssertionError("unreachable")


class _ChunkReader:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def read(self, _size: int) -> bytes:
        return self.chunks.pop(0)


class _Writer:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.drain_count = 0

    def write(self, value: bytes) -> None:
        self.chunks.append(value)

    async def drain(self) -> None:
        self.drain_count += 1


async def _wait_forever(*_args: object, **_kwargs: object) -> object:
    await asyncio.Future()
    raise AssertionError("unreachable")


def _registration_repository(*, remaining_seconds: float) -> Mock:
    repository = Mock()
    repository.session_seconds_remaining.return_value = remaining_seconds
    repository.claim_vnc_connection.return_value = "connection"
    repository.vnc_connection_is_active.return_value = True
    repository.lifecycle = Mock()
    return repository


def _authorized() -> bool:
    return True


def _session() -> SimpleNamespace:
    return SimpleNamespace(id="session", instance_id="registration-1")


def _instance() -> SimpleNamespace:
    return SimpleNamespace(id="registration-1", vnc_host="vnc", vnc_port=5900)


def _websocket() -> SimpleNamespace:
    return SimpleNamespace(
        accept=AsyncMock(),
        close=AsyncMock(),
    )


if __name__ == "__main__":
    unittest.main()
