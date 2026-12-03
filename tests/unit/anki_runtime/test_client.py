"""Tests for the gateway-fenced Anki client boundary."""

from __future__ import annotations

import json
import asyncio
import unittest
from dataclasses import replace
from unittest.mock import patch

from anki_builder_app.anki_runtime.admission import AnkiAdmissionWaitBudget

from anki_builder_app.anki_runtime.client import (
    GATEWAY_SYNC_ABORT_GRACE_SECONDS,
    GATEWAY_SYNC_ACTION,
    GATEWAY_SYNC_TIMEOUT_SECONDS,
    AnkiGatewayClientFactory,
    AnkiGatewaySessionClient,
    new_operation_id,
)
from anki_builder_app.anki_runtime.errors import (
    AnkiBusyError,
    AnkiAdmissionTimeoutError,
    AnkiRuntimeUnavailableError,
    AnkiSyncError,
)
from anki_builder_app.anki_runtime.models import (
    GATEWAY_READ_ONLY_ACTIONS,
    GATEWAY_RESERVED_SYNC_ACTIONS,
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncErrorCode,
    AnkiSyncMode,
    validate_gateway_anki_action,
)
from anki_builder_app.external.calls import (
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.libs.anki_connect import AnkiConnectError

from tests.helpers.anki_runtime_client import (
    _failure,
)


def _response(payload: object) -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=200,
        body=json.dumps(payload).encode(),
        encoding="utf-8",
        headers=(),
    )


def _invalid_json_response() -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=200,
        body=b"invalid json",
        encoding="utf-8",
        headers=(),
    )


class _HttpClient:
    def __init__(self, *results: ExternalHttpResponse | BaseException) -> None:
        self.results = list(results)
        self.requests: list[object] = []

    def execute(self, request):
        self.requests.append(request)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class AnkiGatewaySessionClientTests(unittest.TestCase):
    def test_invoke_sends_fenced_session_request(self) -> None:
        http = _HttpClient(_response({"result": {"version": 6}, "error": None}))
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway:8790/",
            session_id="session-1",
            http_client=http,
            timeout_seconds=12,
        )

        result = client.invoke(
            " version ",
            {"scope": "test"},
            timeout_seconds=4,
            deadline_monotonic=99,
        )

        self.assertEqual(result, {"version": 6})
        request = http.requests[0]
        self.assertEqual(
            request.url,
            "http://gateway:8790/v1/sessions/session-1/invoke",
        )
        self.assertEqual(request.timeout_seconds, 4)
        self.assertEqual(request.deadline_monotonic, 99)
        self.assertEqual(
            request.json_body,
            {
                "action": "version",
                "params": {"scope": "test"},
                "timeout_seconds": 4,
            },
        )

    def test_invoke_rejects_malformed_gateway_payload(self) -> None:
        for payload in (
            [],
            {},
            {"value": 6},
            {"result": 6},
            {"result": None, "error": "failed"},
            {
                "result": None,
                "error": {
                    "action": "other",
                    "kind": "rejected",
                    "message": "failed",
                    "retryable": False,
                    "status_code": None,
                },
            },
        ):
            with self.subTest(payload=payload):
                client = AnkiGatewaySessionClient(
                    gateway_url="http://gateway",
                    session_id="session",
                    http_client=_HttpClient(_response(payload)),
                    timeout_seconds=5,
                )
                with self.assertRaises(AnkiRuntimeUnavailableError):
                    client.invoke("version")

    def test_invoke_restores_typed_anki_connect_failure(self) -> None:
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(
                _response(
                    {
                        "result": None,
                        "error": {
                            "action": "deckNames",
                            "kind": "rejected",
                            "message": (
                                "ordinary collection sync requires "
                                "server-authoritative recovery: required=4"
                            ),
                            "retryable": False,
                            "status_code": None,
                        },
                    }
                )
            ),
            timeout_seconds=5,
        )

        with self.assertRaises(AnkiConnectError) as raised:
            client.invoke("deckNames")

        self.assertEqual(
            str(raised.exception),
            "ordinary collection sync requires server-authoritative "
            "recovery: required=4",
        )
        self.assertEqual(
            raised.exception.kind,
            ExternalCallFailureKind.REJECTED,
        )
        self.assertFalse(raised.exception.retryable)

    def test_invoke_rejects_every_gateway_reserved_sync_action(self) -> None:
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(),
            timeout_seconds=5,
        )

        for action in GATEWAY_RESERVED_SYNC_ACTIONS:
            with self.subTest(action=action), self.assertRaises(ValueError):
                client.invoke(action)

    def test_invoke_rejects_normalized_and_nested_reserved_sync_actions(self) -> None:
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(),
            timeout_seconds=5,
        )

        with self.assertRaisesRegex(ValueError, "sync action 'sync'"):
            client.invoke(" sync ")
        for action in ("ankiBuilderSyncStart", "ankiBuilderFullUploadStart"):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(
                    ValueError,
                    action,
                ),
            ):
                client.invoke(
                    "multi",
                    {
                        "actions": [
                            {
                                "action": " multi ",
                                "params": {
                                    "actions": [
                                        {"action": f" {action} "},
                                    ]
                                },
                            }
                        ]
                    },
                )

        with self.assertRaisesRegex(ValueError, "shutdown action"):
            client.invoke("ankiBuilderBeginDrain")

    def test_read_only_session_allows_only_bounded_source_reads(self) -> None:
        allowed_actions = sorted(GATEWAY_READ_ONLY_ACTIONS)
        self.assertTrue(
            {
                "deckNames",
                "findCards",
                "findNotes",
                "modelNames",
            }.issubset(GATEWAY_READ_ONLY_ACTIONS)
        )
        http = _HttpClient(
            *(
                _response({"result": action, "error": None})
                for action in allowed_actions
            ),
            _response({"result": [5, []], "error": None}),
        )
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="source",
            http_client=http,
            timeout_seconds=5,
            access_mode=AnkiOperationAccessMode.READ_ONLY,
        )

        for action in allowed_actions:
            with self.subTest(action=action):
                self.assertEqual(client.invoke(action), action)
        self.assertEqual(
            client.invoke(
                "multi",
                {
                    "actions": [
                        {"action": "version"},
                        {
                            "action": "multi",
                            "params": {
                                "actions": [
                                    {"action": "findNotes", "params": {"query": ""}},
                                ]
                            },
                        },
                    ]
                },
            ),
            [5, []],
        )

    def test_read_only_session_rejects_writes_sync_and_malformed_multi(self) -> None:
        http = _HttpClient()
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="source",
            http_client=http,
            timeout_seconds=5,
            access_mode=AnkiOperationAccessMode.READ_ONLY,
        )

        rejected_calls: tuple[tuple[str, dict[str, object]], ...] = (
            ("suspend", {"cards": [101]}),
            ("unsuspend", {"cards": [101]}),
            ("multi", {"actions": [
                {"action": "areSuspended", "params": {"cards": [101]}},
                {"action": "suspend", "params": {"cards": [101]}},
            ]}),
            ("addNotes", {"notes": []}),
            ("createDeck", {"deck": "Clone"}),
            ("storeMediaFile", {"filename": "test.mp3", "data": ""}),
            ("ankiBuilderLoadExistingProfile", {"profileName": "User 1"}),
            (
                "multi",
                {
                    "actions": [
                        {"action": "version"},
                        {"action": "deleteNotes", "params": {"notes": [1]}},
                    ]
                },
            ),
            ("multi", {}),
            ("multi", {"actions": [None]}),
            ("multi", {"actions": [{}]}),
        )
        for action, params in rejected_calls:
            with (
                self.subTest(action=action, params=params),
                self.assertRaises(ValueError),
            ):
                client.invoke(action, params)
        with self.assertRaisesRegex(ValueError, "cannot synchronize"):
            client.sync(AnkiSyncMode.COLLECTION)

        self.assertEqual(http.requests, [])

    def test_read_only_card_state_refresh_reads_exact_suspension_states(self) -> None:
        http = _HttpClient(_response({"result": [True, False], "error": None}))
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway", session_id="preview-read",
            http_client=http, timeout_seconds=5,
            access_mode=AnkiOperationAccessMode.READ_ONLY,
        )

        self.assertEqual(client.are_cards_suspended([101, 102, 101]), {101: True, 102: False})
        self.assertEqual(len(http.requests), 1)
        self.assertEqual(http.requests[0].json_body["action"], "areSuspended")
        self.assertEqual(http.requests[0].json_body["params"], {"cards": [101, 102]})

    def test_session_client_requires_typed_access_mode(self) -> None:
        with self.assertRaisesRegex(TypeError, "AnkiOperationAccessMode"):
            AnkiGatewaySessionClient(
                gateway_url="http://gateway",
                session_id="source",
                http_client=_HttpClient(),
                timeout_seconds=5,
                access_mode="read_only",  # type: ignore[arg-type]
            )

    def test_sync_posts_mode_and_returns_terminal_result(self) -> None:
        http = _HttpClient(
            _response(
                {
                    "job_id": "job-1",
                    "mode": "collection_and_media",
                    "result": {
                        "mode": "normal",
                        "sync_output": {"host_number": 31},
                    },
                    "error": None,
                }
            )
        )
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=http,
            timeout_seconds=5,
        )

        result = client.sync(
            AnkiSyncMode.COLLECTION_AND_MEDIA,
            timeout_seconds=25,
        )

        request = http.requests[0]
        self.assertEqual(result.job_id, "job-1")
        self.assertEqual(result.mode, AnkiSyncMode.COLLECTION_AND_MEDIA)
        self.assertEqual(result.result["sync_output"], {"host_number": 31})
        self.assertEqual(request.operation, GATEWAY_SYNC_ACTION)
        self.assertEqual(
            request.url,
            "http://gateway/v1/sessions/session/sync",
        )
        self.assertEqual(
            request.timeout_seconds,
            25 + GATEWAY_SYNC_ABORT_GRACE_SECONDS,
        )
        self.assertEqual(
            request.json_body,
            {
                "mode": "collection_and_media",
                "timeout_seconds": 25,
            },
        )

    def test_application_sync_methods_select_explicit_modes(self) -> None:
        responses = tuple(
            _response(
                {
                    "job_id": f"job-{index}",
                    "mode": mode,
                    "result": {"mode": "normal", "sync_output": {}},
                    "error": None,
                }
            )
            for index, mode in enumerate(
                (
                    "collection",
                    "collection_and_media",
                    "full_download",
                    "server_download_collection",
                    "server_download_media",
                    "collection",
                    "media",
                ),
                start=1,
            )
        )
        http = _HttpClient(*responses)
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=http,
            timeout_seconds=5,
        )

        self.assertIsNone(
            client.sync_collection(include_media=False, timeout_seconds=20)
        )
        self.assertIsNone(
            client.sync_collection(include_media=True, timeout_seconds=30)
        )
        self.assertIsNone(client.download_full_sync(timeout_seconds=40))
        collection_recovery = client.download_recovery_collection(timeout_seconds=45)
        media_recovery = client.download_recovery_media(timeout_seconds=50)
        self.assertIsNone(client.sync_full())
        self.assertIsNone(client.sync_media(timeout_seconds=10))

        self.assertEqual(
            collection_recovery.mode,
            AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
        )
        self.assertEqual(
            media_recovery.mode,
            AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
        )
        self.assertIs(
            http.requests[4].json_body["reset_local_media"],
            False,
        )

        self.assertEqual(
            [request.json_body["mode"] for request in http.requests],
            [
                "collection",
                "collection_and_media",
                "full_download",
                "server_download_collection",
                "server_download_media",
                "collection",
                "media",
            ],
        )
        self.assertEqual(
            http.requests[-2].json_body["timeout_seconds"],
            GATEWAY_SYNC_TIMEOUT_SECONDS,
        )

    def test_recovery_media_sync_requires_prior_reset_transition(self) -> None:
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(),
            timeout_seconds=5,
        )

        with self.assertRaisesRegex(ValueError, "reset_local_media=false"):
            client.sync(AnkiSyncMode.SERVER_DOWNLOAD_MEDIA)

        with self.assertRaisesRegex(ValueError, "reset_local_media=false"):
            client.sync(
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                reset_local_media=True,
            )

        with self.assertRaisesRegex(ValueError, "only valid"):
            client.sync(
                AnkiSyncMode.COLLECTION,
                reset_local_media=False,
            )

    def test_recovery_media_resume_transmits_no_reset(self) -> None:
        http = _HttpClient(
            _response(
                {
                    "job_id": "job-resume",
                    "mode": "server_download_media",
                    "result": {"mode": "server_download_media"},
                    "error": None,
                }
            )
        )
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=http,
            timeout_seconds=5,
        )

        result = client.download_recovery_media(timeout_seconds=50)

        self.assertEqual(result.mode, AnkiSyncMode.SERVER_DOWNLOAD_MEDIA)
        self.assertIs(http.requests[0].json_body["reset_local_media"], False)

    def test_typed_recovery_media_reset_uses_fenced_invoke_surface(self) -> None:
        proof = {
            "local_media_empty": True,
            "local_media_reset": True,
            "media_database_removed": True,
            "network_accessed": False,
        }
        http = _HttpClient(_response({"result": proof, "error": None}))
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=http,
            timeout_seconds=5,
        )

        self.assertEqual(client.reset_recovery_media(), proof)
        self.assertEqual(
            http.requests[0].json_body,
            {
                "action": "ankiBuilderServerDownloadMediaReset",
                "params": {},
                "timeout_seconds": 5,
            },
        )

    def test_typed_registration_reset_uses_the_fenced_invoke_surface(self) -> None:
        http = _HttpClient(
            _response({"result": {"reset": True}, "error": None}),
        )
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=http,
            timeout_seconds=5,
        )

        self.assertEqual(client.reset_registration(), {"reset": True})

        self.assertEqual(len(http.requests), 1)
        self.assertEqual(
            http.requests[0].url,
            "http://gateway/v1/sessions/session/invoke",
        )
        self.assertEqual(
            http.requests[0].json_body,
            {
                "action": "ankiBuilderResetRegistration",
                "params": {},
                "timeout_seconds": 5,
            },
        )

    def test_sync_restores_typed_terminal_failure(self) -> None:
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(
                _response(
                    {
                        "job_id": "job-1",
                        "mode": "collection",
                        "result": None,
                        "error": {
                            "code": "full_sync_required",
                            "message": "full sync required",
                            "retryable": False,
                            "runtime_quarantined": False,
                        },
                    }
                )
            ),
            timeout_seconds=5,
        )

        with self.assertRaises(AnkiSyncError) as raised:
            client.sync(AnkiSyncMode.COLLECTION, timeout_seconds=10)

        self.assertEqual(raised.exception.job_id, "job-1")
        self.assertEqual(
            raised.exception.code,
            AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
        )
        self.assertFalse(raised.exception.retryable)
        self.assertFalse(raised.exception.runtime_quarantined)

    def test_sync_rejects_invalid_input_transport_and_payloads(self) -> None:
        client = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(),
            timeout_seconds=5,
        )
        with self.assertRaises(TypeError):
            client.sync("collection", timeout_seconds=10)  # type: ignore[arg-type]
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                client.sync(AnkiSyncMode.COLLECTION, timeout_seconds=timeout)

        transport = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(_failure(503)),
            timeout_seconds=5,
        )
        with self.assertRaises(AnkiRuntimeUnavailableError):
            transport.sync(AnkiSyncMode.COLLECTION, timeout_seconds=10)

        malformed_payloads = (
            [],
            {},
            {
                "job_id": "job-1",
                "mode": "collection",
                "result": None,
                "error": None,
            },
            {
                "job_id": "job-1",
                "mode": "full_download",
                "result": {},
                "error": None,
            },
            {
                "job_id": "job-1",
                "mode": "collection",
                "result": None,
                "error": "failed",
            },
            {
                "job_id": "job-1",
                "mode": "collection",
                "result": None,
                "error": {
                    "code": None,
                    "message": "failed",
                    "retryable": False,
                    "runtime_quarantined": False,
                },
            },
            {
                "job_id": "job-1",
                "mode": "collection",
                "result": None,
                "error": {
                    "code": "not_a_sync_error",
                    "message": "failed",
                    "retryable": False,
                    "runtime_quarantined": False,
                },
            },
        )
        for payload in malformed_payloads:
            with self.subTest(payload=payload):
                malformed = AnkiGatewaySessionClient(
                    gateway_url="http://gateway",
                    session_id="session",
                    http_client=_HttpClient(_response(payload)),
                    timeout_seconds=5,
                )
                with self.assertRaises(AnkiRuntimeUnavailableError):
                    malformed.sync(
                        AnkiSyncMode.COLLECTION,
                        timeout_seconds=10,
                    )

        invalid_json = AnkiGatewaySessionClient(
            gateway_url="http://gateway",
            session_id="session",
            http_client=_HttpClient(_invalid_json_response()),
            timeout_seconds=5,
        )
        with self.assertRaises(AnkiRuntimeUnavailableError):
            invalid_json.sync(AnkiSyncMode.COLLECTION, timeout_seconds=10)


class AnkiGatewayClientFactoryTests(unittest.TestCase):
    def test_action_validation_rejects_invalid_read_only_multi_shapes(self) -> None:
        invalid_params: tuple[dict[str, object] | None, ...] = (
            None,
            {},
            {"actions": [None]},
            {"actions": [{}]},
            {"actions": [{"action": "   "}]},
        )

        for params in invalid_params:
            with self.subTest(params=params), self.assertRaises(ValueError):
                validate_gateway_anki_action(
                    "multi",
                    params,
                    access_mode=AnkiOperationAccessMode.READ_ONLY,
                )

    def test_action_validation_allows_opaque_normal_multi_shapes(self) -> None:
        recursive_params: dict[str, object] = {}
        recursive_params["actions"] = [{"action": "multi", "params": recursive_params}]
        accepted_params: tuple[dict[str, object] | None, ...] = (
            None,
            {},
            {"actions": [None]},
            {"actions": [{}]},
            {"actions": [{"action": "   "}]},
            recursive_params,
        )

        for index, params in enumerate(accepted_params):
            with self.subTest(index=index):
                self.assertEqual(
                    validate_gateway_anki_action("multi", params),
                    "multi",
                )

    def test_action_validation_rejects_invalid_top_level_arguments(self) -> None:
        with self.assertRaisesRegex(ValueError, "action is required"):
            validate_gateway_anki_action("   ", None)
        with self.assertRaisesRegex(TypeError, "AnkiOperationAccessMode"):
            validate_gateway_anki_action(
                "version",
                None,
                access_mode="normal",  # type: ignore[arg-type]
            )

    def test_operation_context_requires_typed_access_mode(self) -> None:
        with self.assertRaisesRegex(TypeError, "AnkiOperationAccessMode"):
            _context(access_mode="read_only")  # type: ignore[arg-type]

    def test_live_session_opens_invokes_and_always_closes(self) -> None:
        http = _HttpClient(
            _response({"session_id": "session-1"}),
            _response({"result": 6, "error": None}),
            _response(None),
        )
        factory = _factory(http)

        with factory.open_session(_context()) as client:
            self.assertEqual(client.invoke("version"), 6)

        self.assertEqual(
            [request.operation for request in http.requests],
            ["open_session", "version", "close_session"],
        )
        open_request = http.requests[0]
        self.assertEqual(
            open_request.json_body,
            {
                "operation_id": "operation-1",
                "operation_name": "test",
                "runtime_id": "primary",
                "profile_name": "AnkiBuilderUser-123",
                "account_id": "account-7",
                "app_user_id": 7,
                "actor_user_id": 123,
                "profile_id": "profile-1",
                "priority": int(AnkiOperationPriority.BACKGROUND),
                "profile_load_mode": AnkiProfileLoadMode.CREATE_OR_LOAD.value,
                "access_mode": AnkiOperationAccessMode.NORMAL.value,
                "maintenance_owner": None,
                "profile_sync_state": {"syncKey": "secret"},
                "unload_on_close": True,
                "queue_timeout_seconds": 3,
            },
        )
        self.assertEqual(http.requests[2].method, "DELETE")

    def test_read_only_access_mode_is_sent_and_enforced_by_session_client(self) -> None:
        http = _HttpClient(
            _response({"session_id": "session-1"}),
            _response(None),
        )
        factory = _factory(http)
        context = _context(access_mode=AnkiOperationAccessMode.READ_ONLY)

        with factory.open_session(context) as client:
            with self.assertRaisesRegex(ValueError, "read-only"):
                client.invoke("addNotes", {"notes": []})

        self.assertEqual(
            [request.operation for request in http.requests],
            ["open_session", "close_session"],
        )
        self.assertEqual(
            http.requests[0].json_body["access_mode"],
            AnkiOperationAccessMode.READ_ONLY.value,
        )

    def test_maintenance_access_mode_is_sent_and_retains_write_capability(self) -> None:
        http = _HttpClient(
            _response({"session_id": "session-1"}),
            _response({"result": None, "error": None}),
            _response(None),
        )
        factory = _factory(http)
        context = _context(
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner="maintenance:test:operation-1",
        )

        with factory.open_session(context) as client:
            self.assertIsNone(client.invoke("createDeck", {"deck": "Clone"}))

        self.assertEqual(
            [request.operation for request in http.requests],
            ["open_session", "createDeck", "close_session"],
        )
        self.assertEqual(
            http.requests[0].json_body["access_mode"],
            AnkiOperationAccessMode.MAINTENANCE.value,
        )
        self.assertEqual(
            http.requests[0].json_body["maintenance_owner"],
            "maintenance:test:operation-1",
        )

    def test_context_manager_closes_after_workflow_exception(self) -> None:
        http = _HttpClient(
            _response({"session_id": "session-1"}),
            _response(None),
        )
        factory = _factory(http)

        with self.assertRaisesRegex(RuntimeError, "workflow failed"):
            with factory.open_session(_context()):
                raise RuntimeError("workflow failed")

        self.assertEqual(http.requests[-1].operation, "close_session")

    def test_dry_run_uses_fake_client_without_http(self) -> None:
        http = _HttpClient()
        factory = _factory(http, dry_run=True)

        with factory.open_session(_context()) as client:
            self.assertEqual(client.url, "fake://primary")
            self.assertEqual(client.invoke("version"), 5)

        self.assertEqual(http.requests, [])

    def test_open_classifies_busy_and_unavailable_gateway_failures(self) -> None:
        factory = _factory(_HttpClient(_failure(429)))
        with self.assertRaises(AnkiBusyError):
            with factory.open_session(_context()):
                pass
        for status_code in (408, 409, 500, 503):
            with self.subTest(status_code=status_code):
                factory = _factory(_HttpClient(_failure(status_code)))
                with self.assertRaises(AnkiRuntimeUnavailableError):
                    with factory.open_session(_context()):
                        pass

        factory = _factory(_HttpClient(_failure(500)))
        with self.assertRaises(AnkiRuntimeUnavailableError):
            with factory.open_session(_context()):
                pass

    def test_open_rejects_missing_or_malformed_session_id(self) -> None:
        for payload in ([], {}, {"session_id": ""}, {"session_id": 5}):
            with self.subTest(payload=payload):
                factory = _factory(_HttpClient(_response(payload)))
                with self.assertRaises(AnkiRuntimeUnavailableError):
                    with factory.open_session(_context()):
                        pass

    def test_close_failure_does_not_mask_completed_work(self) -> None:
        http = _HttpClient(
            _response({"session_id": "session-1"}),
            _failure(503),
        )
        factory = _factory(http)

        with factory.open_session(_context()):
            pass

        self.assertEqual(http.requests[-1].operation, "close_session")

    def test_operation_ids_are_nonempty_and_unique(self) -> None:
        first = new_operation_id()
        second = new_operation_id()

        self.assertTrue(first)
        self.assertNotEqual(first, second)

    def test_interactive_retries_only_admission_with_shrinking_budget(self) -> None:
        clock = _AdmissionClock()
        http = _TimedAdmissionHttp(
            clock,
            (3, _failure(429)),
            (0, _response({"session_id": "admitted"})),
            (0, _response(None)),
        )
        budget = AnkiAdmissionWaitBudget(max_wait_seconds=5, clock=clock, sleep=clock.sleep)
        context = replace(_context(), priority=AnkiOperationPriority.INTERACTIVE)
        with _factory(http).open_session(context, admission=budget):
            pass
        opens = [r for r in http.requests if r.operation == "open_session"]
        self.assertEqual([r.json_body["queue_timeout_seconds"] for r in opens], [3, 1])
        self.assertEqual([r.json_body["operation_id"] for r in opens], ["operation-1"] * 2)
        self.assertEqual([r.timeout_seconds for r in opens], [13, 11])
        self.assertEqual([r.deadline_monotonic for r in opens], [113, 115])
        self.assertEqual(budget.remaining_seconds, 1)
        self.assertEqual(http.requests[-1].operation, "close_session")

    def test_admission_exhaustion_does_not_yield_or_start_another_attempt(self) -> None:
        clock = _AdmissionClock()
        http = _TimedAdmissionHttp(clock, (2, _failure(429)))
        budget = AnkiAdmissionWaitBudget(max_wait_seconds=2, clock=clock, sleep=clock.sleep)
        with self.assertRaises(AnkiAdmissionTimeoutError):
            with _factory(http).open_session(
                replace(_context(), priority=AnkiOperationPriority.INTERACTIVE),
                admission=budget,
            ):
                self.fail("timed out admission must not yield a client")
        self.assertEqual([r.operation for r in http.requests], ["open_session"])

    def test_unavailable_ambiguous_and_malformed_admission_is_never_retried(self) -> None:
        for response in (
            _failure(408), _failure(409), _failure(503), _failure(500),
            _invalid_json_response(), _response({"session_id": ""}),
        ):
            with self.subTest(response_type=type(response).__name__):
                http = _HttpClient(response)
                with self.assertRaises(AnkiRuntimeUnavailableError):
                    with _factory(http).open_session(
                        replace(_context(), priority=AnkiOperationPriority.INTERACTIVE),
                        admission=AnkiAdmissionWaitBudget(),
                    ):
                        self.fail("unavailable admission must not yield")
                self.assertEqual(len(http.requests), 1)

    def test_background_and_non_opted_in_requests_do_not_retry(self) -> None:
        for context, budget in (
            (_context(), AnkiAdmissionWaitBudget()),
            (replace(_context(), priority=AnkiOperationPriority.INTERACTIVE), AnkiAdmissionWaitBudget(retry_enabled=False)),
        ):
            with self.subTest(priority=context.priority, enabled=budget.retry_enabled):
                http = _HttpClient(_failure(429))
                with self.assertRaises(AnkiBusyError):
                    with _factory(http).open_session(context, admission=budget):
                        pass
                self.assertEqual(len(http.requests), 1)

    def test_budget_does_not_replay_admitted_work_and_accepts_deferred_close(self) -> None:
        http = _HttpClient(
            _response({"session_id": "admitted"}),
            replace(_response(None), status_code=202),
        )
        with self.assertRaisesRegex(RuntimeError, "write outcome"):
            with _factory(http).open_session(
                replace(_context(), priority=AnkiOperationPriority.INTERACTIVE),
                admission=AnkiAdmissionWaitBudget(),
            ):
                raise RuntimeError("write outcome requires recovery")
        self.assertEqual([r.operation for r in http.requests], ["open_session", "close_session"])
        self.assertEqual(http.requests[-1].accepted_statuses, frozenset({202, 204, 404}))

    def test_client_construction_failure_still_closes_admitted_session(self) -> None:
        http = _HttpClient(_response({"session_id": "admitted"}), _response(None))
        with patch("anki_builder_app.anki_runtime.client.AnkiGatewaySessionClient", side_effect=ValueError("settings")):
            with self.assertRaisesRegex(ValueError, "settings"):
                with _factory(http).open_session(_context()):
                    pass
        self.assertEqual([r.operation for r in http.requests], ["open_session", "close_session"])

    def test_progress_cancellation_closes_known_session_before_propagating(self) -> None:
        def progress(event):
            if event.state == "acquired":
                raise asyncio.CancelledError()

        http = _HttpClient(_response({"session_id": "admitted"}), _response(None))
        with self.assertRaises(asyncio.CancelledError):
            with _factory(http).open_session(
                replace(_context(), priority=AnkiOperationPriority.INTERACTIVE),
                admission=AnkiAdmissionWaitBudget(progress=progress),
            ):
                self.fail("cancelled handoff must not yield a client")
        self.assertEqual([r.operation for r in http.requests], ["open_session", "close_session"])

    def test_foreground_attempt_cannot_exceed_thirty_seconds(self) -> None:
        http = _HttpClient(_response({"session_id": "admitted"}), _response(None))
        factory = AnkiGatewayClientFactory(
            gateway_url="http://gateway:8790", http_client=http,
            timeout_seconds=10, queue_timeout_seconds=300, dry_run=False,
        )
        with factory.open_session(
            replace(_context(), priority=AnkiOperationPriority.INTERACTIVE),
            admission=AnkiAdmissionWaitBudget(),
        ):
            pass
        self.assertEqual(http.requests[0].json_body["queue_timeout_seconds"], 30)


class _AdmissionClock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds


class _TimedAdmissionHttp(_HttpClient):
    def __init__(self, clock: _AdmissionClock, *results: tuple[float, object]) -> None:
        super().__init__(*(response for _elapsed, response in results))
        self.clock = clock
        self.elapsed = [elapsed for elapsed, _response in results]

    def execute(self, request):
        self.clock.value += self.elapsed.pop(0)
        return super().execute(request)


def _factory(
    http: _HttpClient,
    *,
    dry_run: bool = False,
) -> AnkiGatewayClientFactory:
    return AnkiGatewayClientFactory(
        gateway_url="http://gateway:8790/",
        http_client=http,
        timeout_seconds=10,
        queue_timeout_seconds=3,
        dry_run=dry_run,
    )


def _context(
    *,
    access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL,
    maintenance_owner: str | None = None,
) -> AnkiOperationContext:
    return AnkiOperationContext(
        operation_id="operation-1",
        operation_name="test",
        runtime_id="primary",
        profile_name="AnkiBuilderUser-123",
        account_id="account-7",
        app_user_id=7,
        actor_user_id=123,
        profile_id="profile-1",
        priority=AnkiOperationPriority.BACKGROUND,
        access_mode=access_mode,
        maintenance_owner=maintenance_owner,
        profile_sync_state={"syncKey": "secret"},
    )


if __name__ == "__main__":
    unittest.main()
