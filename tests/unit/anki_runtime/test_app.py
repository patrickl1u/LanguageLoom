"""Tests for the internal Anki runtime gateway HTTP surface."""

from __future__ import annotations


import asyncio
import inspect
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException, Response
from fastapi.testclient import TestClient

from anki_builder_app.anki_runtime import app as gateway_app
from anki_builder_app.anki_runtime.app import (
    InvokeRequest,
    OpenSessionRequest,
    SyncRequest,
)
from anki_builder_app.anki_runtime.errors import (
    AnkiBusyError,
    AnkiRuntimeUnavailableError,
    AnkiSyncError,
)
from anki_builder_app.anki_runtime.models import (
    AnkiOperationAccessMode,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncErrorCode,
    AnkiSyncMode,
    AnkiSyncResult,
)
from anki_builder_app.anki_runtime.manager import AnkiSessionCloseResult
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpRequest
from anki_builder_app.registration.config import RegistrationConfig, RegistrationInstanceConfig
from anki_builder_app.registration.reset import RegistrationWorkload
from tests.helpers.canonical_users import canonical_user_adapters
from anki_builder_app.libs.anki_connect import AnkiConnectError
from anki_builder_app.user_sync.models import (
    SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
)


class AnkiRuntimeGatewayAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = Mock()
        self.manager.open_session.return_value = "session-1"
        self.manager.invoke.return_value = {"version": 6}
        self.manager.close_session.return_value = AnkiSessionCloseResult.COMPLETED
        self.manager.runtime_readiness.return_value = "ready"
        self.manager.sync.return_value = AnkiSyncResult(
            job_id="job-1",
            mode=AnkiSyncMode.COLLECTION,
            result={"mode": "normal", "sync_output": {}},
        )
        self.session = Mock()
        config = SimpleNamespace(
            paths=SimpleNamespace(runtime_root=Path("/runtime")),
            registration=RegistrationConfig((), 300, 10.0),
            blocking_work=SimpleNamespace(max_workers=4, max_pending=16),
            mutation_work=SimpleNamespace(max_workers=4, max_pending=16),
            web=SimpleNamespace(sync_queue_max_concurrent_runtimes=2),
            bot=SimpleNamespace(
                anki_connect_timeout_seconds=12.0,
                anki_dry_run=True,
                anki_runtime_id="primary",
                anki_idle_profile_name="AnkiBuilderIdle",
                anki_profile_switch_timeout_seconds=8.0,
                anki_profile_switch_poll_seconds=0.2,
            ),
        )
        self.config = config
        with (
            patch.object(gateway_app, "load_app_config", return_value=config),
            patch.object(gateway_app, "RuntimeDatabase", return_value=Mock()),
            patch.object(
                gateway_app,
                "SqliteAnkiRuntimeRepository",
                return_value=Mock(),
            ),
            patch.object(
                gateway_app,
                "SqliteAnkiAccountRepository",
                return_value=Mock(),
            ),
            patch.object(
                gateway_app,
                "SqliteStudyTargetRepository",
                return_value=Mock(),
            ),
            patch.object(gateway_app.requests, "Session", return_value=self.session),
            patch.object(
                gateway_app,
                "AnkiRuntimeSessionManager",
                return_value=self.manager,
            ),
        ):
            self.app = gateway_app.create_app()
            for executor in self.app.state.gateway_executors:
                self.addCleanup(
                    executor.shutdown,
                    wait=True,
                    cancel_futures=True,
                )
            self.http_client = gateway_app.AnkiRuntimeSessionManager.call_args.kwargs[
                "client_factories"
            ].http_client

    def test_health_and_session_lifecycle_routes(self) -> None:
        health = _endpoint(self.app, "/health")()
        readiness = _endpoint(self.app, "/ready")()
        opened = _endpoint(self.app, "/v1/sessions")(_open_request())
        invoked = _endpoint(self.app, "/v1/sessions/{session_id}/invoke")(
            "session-1",
            InvokeRequest(
                action="version",
                params={"scope": "test"},
                timeout_seconds=3,
            ),
        )
        closed = _endpoint(self.app, "/v1/sessions/{session_id}")("session-1")

        self.assertEqual(health, {"status": "ok"})
        self.assertEqual(
            readiness,
            {
                "status": "ready",
                "runtime_id": "primary",
                "runtime_state": "ready",
            },
        )
        self.assertEqual(opened, {"session_id": "session-1"})
        self.assertEqual(
            invoked,
            {"result": {"version": 6}, "error": None},
        )
        self.assertIsInstance(closed, Response)
        self.assertEqual(closed.status_code, 204)
        self.manager.expire_abandoned_sessions.assert_not_called()
        context = self.manager.open_session.call_args.args[0]
        self.assertEqual(context.operation_id, "operation-1")
        self.assertEqual(context.runtime_id, "primary")
        self.assertEqual(context.priority, AnkiOperationPriority.BACKGROUND)
        self.assertEqual(
            context.profile_load_mode,
            AnkiProfileLoadMode.CREATE_OR_LOAD,
        )
        self.assertEqual(context.access_mode, AnkiOperationAccessMode.NORMAL)
        self.assertEqual(context.profile_sync_state, {"syncKey": "secret"})
        self.manager.invoke.assert_called_once_with(
            "session-1",
            "version",
            {"scope": "test"},
            timeout_seconds=3.0,
        )
        self.manager.close_session.assert_called_once_with("session-1")

    def test_drain_routes_latch_admission_and_report_quiescence(self) -> None:
        self.manager.begin_drain.return_value = {
            "draining": True,
            "drained": False,
            "active_operations": 1,
            "open_sessions": 1,
        }
        self.manager.drain_status.return_value = {
            "draining": True,
            "drained": True,
            "active_operations": 0,
            "open_sessions": 1,
        }

        begin_drain = _endpoint(self.app, "/drain", method="POST")
        for host in ("127.0.0.1", "::1"):
            with self.subTest(host=host):
                started = begin_drain(
                    SimpleNamespace(client=SimpleNamespace(host=host))
                )
                self.assertFalse(started["drained"])
        drained = _endpoint(self.app, "/drain", method="GET")()

        self.assertTrue(drained["drained"])
        self.assertEqual(self.manager.begin_drain.call_count, 2)
        self.manager.drain_status.assert_called_once_with()

        for host in ("192.0.2.8", None):
            request = SimpleNamespace(
                client=(SimpleNamespace(host=host) if host is not None else None)
            )
            with (
                self.subTest(rejected_host=host),
                self.assertRaises(HTTPException) as raised,
            ):
                begin_drain(request)
            self.assertEqual(raised.exception.status_code, 403)

    def test_health_is_side_effect_and_dependency_free(self) -> None:
        self.manager.expire_abandoned_sessions.side_effect = RuntimeError("blocked")
        self.manager.runtime_readiness.side_effect = RuntimeError("offline")

        self.assertEqual(_endpoint(self.app, "/health")(), {"status": "ok"})

        self.manager.expire_abandoned_sessions.assert_not_called()
        self.manager.runtime_readiness.assert_not_called()

    def test_readiness_treats_owned_runtime_lane_as_busy_and_ready(self) -> None:
        self.manager.runtime_readiness.return_value = "busy"

        result = _endpoint(self.app, "/ready")()

        self.assertEqual(
            result,
            {
                "status": "ready",
                "runtime_id": "primary",
                "runtime_state": "busy",
            },
        )

    def test_readiness_maps_unavailable_runtime_to_http_503(self) -> None:
        self.manager.runtime_readiness.return_value = "unavailable"

        with self.assertRaises(HTTPException) as raised:
            _endpoint(self.app, "/ready")()

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.detail["runtime_id"], "primary")

    def test_open_maps_validation_busy_and_unavailable_failures(self) -> None:
        endpoint = _endpoint(self.app, "/v1/sessions")
        failures = (
            (ValueError("bad priority"), 422),
            (AnkiBusyError("busy"), 429),
            (AnkiRuntimeUnavailableError("offline"), 503),
        )
        for failure, expected_status in failures:
            with self.subTest(expected_status=expected_status):
                self.manager.open_session.side_effect = failure
                with self.assertRaises(HTTPException) as raised:
                    endpoint(_open_request())
                self.assertEqual(raised.exception.status_code, expected_status)
        self.manager.open_session.side_effect = None

        with self.assertRaises(HTTPException) as raised:
            endpoint(_open_request(priority=999))
        self.assertEqual(raised.exception.status_code, 422)

    def test_open_propagates_explicit_read_only_access_mode(self) -> None:
        _endpoint(self.app, "/v1/sessions")(
            _open_request(access_mode=AnkiOperationAccessMode.READ_ONLY)
        )

        context = self.manager.open_session.call_args.args[0]
        self.assertEqual(context.access_mode, AnkiOperationAccessMode.READ_ONLY)

    def test_open_propagates_explicit_maintenance_access_mode(self) -> None:
        _endpoint(self.app, "/v1/sessions")(
            _open_request(
                access_mode=AnkiOperationAccessMode.MAINTENANCE,
                maintenance_owner="maintenance:test:operation-1",
            )
        )

        context = self.manager.open_session.call_args.args[0]
        self.assertEqual(context.access_mode, AnkiOperationAccessMode.MAINTENANCE)
        self.assertEqual(
            context.maintenance_owner,
            "maintenance:test:operation-1",
        )

    def test_waiting_session_admission_does_not_starve_invoke_close_or_readiness(
        self,
    ) -> None:
        entered = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        open_count = 0

        def blocked_open(*_args, **_kwargs):
            nonlocal open_count
            with lock:
                open_count += 1
                if open_count == self.config.mutation_work.max_workers:
                    entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release session admission")
            return "session-1"

        self.manager.open_session.side_effect = blocked_open
        open_session = _raw_endpoint(self.app, "/v1/sessions")
        invoke = _raw_endpoint(self.app, "/v1/sessions/{session_id}/invoke")
        close = _raw_endpoint(
            self.app,
            "/v1/sessions/{session_id}",
            method="DELETE",
        )
        readiness = _raw_endpoint(self.app, "/ready")

        async def scenario() -> None:
            opens = [
                asyncio.create_task(open_session(_open_request()))
                for _ in range(self.config.mutation_work.max_workers)
            ]
            try:
                admitted = await asyncio.to_thread(entered.wait, 2)
                self.assertTrue(admitted)
                invoked, ready, closed = await asyncio.gather(
                    asyncio.wait_for(
                        invoke("session-1", InvokeRequest(action="version")),
                        1,
                    ),
                    asyncio.wait_for(readiness(), 1),
                    asyncio.wait_for(close("session-1"), 1),
                )
                self.assertEqual(invoked["result"], {"version": 6})
                self.assertEqual(ready["status"], "ready")
                self.assertEqual(closed.status_code, 204)
            finally:
                release.set()
                await asyncio.gather(*opens)

        asyncio.run(scenario())

    def test_invoke_and_close_map_fenced_session_failures(self) -> None:
        invoke = _endpoint(self.app, "/v1/sessions/{session_id}/invoke")
        close = _endpoint(self.app, "/v1/sessions/{session_id}")
        self.manager.invoke.side_effect = AnkiRuntimeUnavailableError("expired")

        with self.assertRaises(HTTPException) as raised:
            invoke("expired", InvokeRequest(action="version"))
        self.assertEqual(raised.exception.status_code, 409)

        self.manager.close_session.return_value = AnkiSessionCloseResult.PENDING
        pending = close("session-1")
        self.assertEqual(pending.status_code, 202)

        self.manager.close_session.side_effect = AnkiRuntimeUnavailableError(
            "profile control unavailable"
        )
        with self.assertRaises(HTTPException) as raised:
            close("session-1")
        self.assertEqual(raised.exception.status_code, 503)

        self.manager.close_session.side_effect = None
        self.manager.close_session.return_value = AnkiSessionCloseResult.MISSING
        with self.assertRaises(HTTPException) as raised:
            close("missing")
        self.assertEqual(raised.exception.status_code, 404)

    def test_invoke_preserves_anki_connect_failure_details(self) -> None:
        self.manager.invoke.side_effect = AnkiConnectError(
            action="ankiBuilderSync",
            kind=ExternalCallFailureKind.REJECTED,
            message=(
                "ordinary collection sync requires server-authoritative "
                "recovery: required=4"
            ),
            retryable=False,
        )

        response = _endpoint(
            self.app,
            "/v1/sessions/{session_id}/invoke",
        )(
            "session-1",
            InvokeRequest(action="ankiBuilderSync"),
        )

        self.assertEqual(
            response,
            {
                "result": None,
                "error": {
                    "action": "ankiBuilderSync",
                    "kind": "rejected",
                    "message": (
                        "ordinary collection sync requires server-authoritative "
                        "recovery: required=4"
                    ),
                    "retryable": False,
                    "status_code": None,
                },
            },
        )

    def test_sync_returns_terminal_result_and_typed_error(self) -> None:
        endpoint = _endpoint(self.app, "/v1/sessions/{session_id}/sync")

        succeeded = endpoint(
            "session-1",
            SyncRequest(mode=AnkiSyncMode.COLLECTION, timeout_seconds=12),
        )

        self.assertEqual(
            succeeded,
            {
                "job_id": "job-1",
                "mode": "collection",
                "result": {"mode": "normal", "sync_output": {}},
                "error": None,
            },
        )
        self.manager.sync.assert_called_once_with(
            "session-1",
            AnkiSyncMode.COLLECTION,
            timeout_seconds=12.0,
        )

        self.manager.sync.side_effect = AnkiSyncError(
            job_id="job-2",
            mode=AnkiSyncMode.COLLECTION_AND_MEDIA,
            code=AnkiSyncErrorCode.MEDIA_SYNC_FAILED,
            message="media failed",
            retryable=True,
        )
        failed = endpoint(
            "session-1",
            SyncRequest(
                mode=AnkiSyncMode.COLLECTION_AND_MEDIA,
                timeout_seconds=30,
            ),
        )

        self.assertEqual(
            failed,
            {
                "job_id": "job-2",
                "mode": "collection_and_media",
                "result": None,
                "error": {
                    "code": "media_sync_failed",
                    "message": "media failed",
                    "retryable": True,
                    "runtime_quarantined": False,
                },
            },
        )

    def test_retired_full_upload_mode_is_rejected_by_http_validation(self) -> None:
        self.manager.sync.reset_mock()

        with TestClient(self.app) as client:
            response = client.post(
                "/v1/sessions/session-1/sync",
                json={"mode": "full_upload", "timeout_seconds": 12},
            )

        self.assertEqual(response.status_code, 422)
        self.manager.sync.assert_not_called()

    def test_sync_accepts_bounded_large_deck_recovery_timeout(self) -> None:
        request = SyncRequest(
            mode=AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
            timeout_seconds=SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
        )

        self.assertEqual(
            request.timeout_seconds,
            float(SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS),
        )

        with TestClient(self.app) as client:
            response = client.post(
                "/v1/sessions/session-1/sync",
                json={
                    "mode": "server_download_collection",
                    "timeout_seconds": (
                        SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS + 1
                    ),
                },
            )

        self.assertEqual(response.status_code, 422)

    def test_media_recovery_requires_scoped_reset_decision(self) -> None:
        with self.assertRaisesRegex(ValueError, "reset_local_media=false"):
            SyncRequest(
                mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                timeout_seconds=12,
            )
        with self.assertRaisesRegex(ValueError, "reset_local_media=false"):
            SyncRequest(
                mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                reset_local_media=True,
                timeout_seconds=12,
            )
        with self.assertRaisesRegex(ValueError, "only valid"):
            SyncRequest(
                mode=AnkiSyncMode.COLLECTION,
                reset_local_media=False,
                timeout_seconds=12,
            )

        request = SyncRequest(
            mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            reset_local_media=False,
            timeout_seconds=12,
        )

        self.assertIs(request.reset_local_media, False)

    def test_media_recovery_forwards_resume_without_reset(self) -> None:
        endpoint = _endpoint(self.app, "/v1/sessions/{session_id}/sync")
        request = SyncRequest(
            mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            reset_local_media=False,
            timeout_seconds=12,
        )

        endpoint("session-1", request)

        self.manager.sync.assert_called_once_with(
            "session-1",
            AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            reset_local_media=False,
            timeout_seconds=12.0,
        )

    def test_sync_reserves_extended_timeout_for_server_download_recovery(self) -> None:
        with TestClient(self.app) as client:
            response = client.post(
                "/v1/sessions/session-1/sync",
                json={"mode": "collection", "timeout_seconds": 901},
            )

        self.assertEqual(response.status_code, 422)
        self.manager.sync.assert_not_called()

    def test_sync_maps_missing_session_to_conflict(self) -> None:
        self.manager.sync.side_effect = AnkiRuntimeUnavailableError("expired")

        with self.assertRaises(HTTPException) as raised:
            _endpoint(self.app, "/v1/sessions/{session_id}/sync")(
                "missing",
                SyncRequest(mode=AnkiSyncMode.COLLECTION, timeout_seconds=5),
            )

        self.assertEqual(raised.exception.status_code, 409)

    def test_sync_maps_read_only_rejection_to_unprocessable(self) -> None:
        self.manager.sync.side_effect = ValueError(
            "read-only Anki sessions cannot synchronize"
        )

        with self.assertRaises(HTTPException) as raised:
            _endpoint(self.app, "/v1/sessions/{session_id}/sync")(
                "source",
                SyncRequest(mode=AnkiSyncMode.COLLECTION, timeout_seconds=5),
            )

        self.assertEqual(raised.exception.status_code, 422)

    def test_generic_invoke_rejects_reserved_sync_action(self) -> None:
        self.manager.invoke.side_effect = ValueError("use sync endpoint")

        with self.assertRaises(HTTPException) as raised:
            _endpoint(self.app, "/v1/sessions/{session_id}/invoke")(
                "session-1",
                InvokeRequest(action="ankiBuilderSyncStart"),
            )

        self.assertEqual(raised.exception.status_code, 422)

    def test_reaper_continues_after_one_cleanup_failure(self) -> None:
        stop = Mock()
        stop.wait.side_effect = [False, False, True]
        self.manager.expire_abandoned_sessions.side_effect = [
            RuntimeError("cleanup failed"),
            ("expired",),
        ]

        with patch.object(gateway_app.logger, "exception") as logged:
            gateway_app._run_session_reaper(
                manager=self.manager,
                stop=stop,
                interval_seconds=5,
            )

        self.assertEqual(self.manager.expire_abandoned_sessions.call_count, 2)
        logged.assert_called_once_with("Anki runtime session reaper failed")

    def test_lifespan_closes_gateway_http_session(self) -> None:
        with TemporaryDirectory() as temp_dir:
            marker = Path(temp_dir) / "gateway-drained"
            marker.write_text("stale", encoding="ascii")

            async def enter_lifespan() -> None:
                async with self.app.router.lifespan_context(self.app):
                    self.session.request.return_value = Mock(
                        status_code=200, content=b"{}", encoding="utf-8", headers={}
                    )
                    self.http_client.execute(ExternalHttpRequest(
                        provider_id="test", operation="lookup", method="GET",
                        url="https://example.invalid", timeout_seconds=1,
                        accepted_statuses=frozenset({200}),
                    ))
                    self.session.close.assert_not_called()
                    self.assertFalse(marker.exists())

            with patch.object(gateway_app, "GATEWAY_DRAIN_MARKER", marker):
                asyncio.run(enter_lifespan())

        self.session.close.assert_called_once_with()

    def test_registration_reset_lanes_do_not_block_each_other_or_health_and_are_joined(self) -> None:
        first_entered = threading.Event()
        other_entered = threading.Event()
        release = threading.Event()

        class Pods:
            def inspect(self, instance_id):
                if instance_id == "registration-1":
                    first_entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test release was not signaled")
                else:
                    other_entered.set()
                return RegistrationWorkload("deployment-uid", False, True, ())

        with TemporaryDirectory() as directory:
            users = canonical_user_adapters(Path(directory) / "profiles.sqlite3")
            config = SimpleNamespace(
                paths=SimpleNamespace(runtime_root=Path(directory)), bot=self.config.bot,
                blocking_work=self.config.blocking_work,
                mutation_work=self.config.mutation_work,
                web=self.config.web,
                registration=RegistrationConfig(tuple(
                    RegistrationInstanceConfig(f"registration-{index}", f"http://desktop-{index}:8765",
                                               f"desktop-{index}", 5900, f"desktop-{index}")
                    for index in range(1, 4)
                ), 300, 10.0, "onboarding"),
            )
            with (
                patch.object(gateway_app, "load_app_config", return_value=config),
                patch.object(gateway_app.RuntimeDatabase, "open", return_value=users.database),
                patch.object(gateway_app, "AnkiRuntimeSessionManager", return_value=self.manager),
                patch(
                    "anki_builder_app.composition.registration_reset."
                    "KubernetesRegistrationPods",
                    return_value=Pods(),
                ),
                patch.object(gateway_app, "GATEWAY_DRAIN_MARKER", Path(directory) / "drained"),
            ):
                app = gateway_app.create_app()
                with TestClient(app) as client:
                    try:
                        self.assertTrue(first_entered.wait(2))
                        self.assertTrue(other_entered.wait(2))
                        self.assertEqual(client.get("/health").status_code, 200)
                    finally:
                        release.set()
            self.assertFalse(any(thread.name.startswith("registration-reset-")
                                 for thread in threading.enumerate()))

    def test_main_runs_uvicorn_with_gateway_configuration(self) -> None:
        application = object()
        config = SimpleNamespace(
            bot=SimpleNamespace(anki_gateway_bind_host="127.0.0.9"),
        )
        with (
            patch.object(gateway_app, "load_app_config", return_value=config),
            patch.object(gateway_app, "create_app", return_value=application),
            patch("uvicorn.run") as run,
        ):
            gateway_app.main()

        run.assert_called_once_with(
            application,
            host="127.0.0.9",
            port=8790,
            access_log=False,
            log_config=None,
        )


def _open_request(
    *,
    priority: int = int(AnkiOperationPriority.BACKGROUND),
    access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL,
    maintenance_owner: str | None = None,
) -> OpenSessionRequest:
    return OpenSessionRequest(
        operation_id="operation-1",
        operation_name="sync",
        runtime_id="primary",
        profile_name="AnkiBuilderUser-123",
        app_user_id=7,
        actor_user_id=123,
        profile_id="profile-1",
        priority=priority,
        access_mode=access_mode,
        maintenance_owner=maintenance_owner,
        profile_sync_state={"syncKey": "secret"},
        unload_on_close=True,
        queue_timeout_seconds=5,
    )


def _endpoint(app, path: str, *, method: str | None = None):
    endpoint = _raw_endpoint(app, path, method=method)
    if not inspect.iscoroutinefunction(endpoint):
        return endpoint

    def call(*args, _endpoint=endpoint, **kwargs):
        return asyncio.run(_endpoint(*args, **kwargs))

    return call


def _raw_endpoint(app, path: str, *, method: str | None = None):
    for route in app.routes:
        if getattr(route, "path", None) == path and (
            method is None or method in getattr(route, "methods", set())
        ):
            return route.endpoint
    raise AssertionError(f"missing route: {path}")


if __name__ == "__main__":
    unittest.main()
