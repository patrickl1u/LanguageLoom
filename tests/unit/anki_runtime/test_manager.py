"""Tests for gateway-owned Anki runtime session serialization."""

from __future__ import annotations

from tests.helpers.canonical_users import CanonicalDatabaseTemplate

import hashlib
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.anki_runtime.errors import (
    AnkiBusyError,
    AnkiRuntimeUnavailableError,
    AnkiSyncError,
)
from anki_builder_app.anki_runtime.manager import (
    AnkiRuntimeSessionManager,
    AnkiSessionCloseResult,
    _RuntimeLane,
    _acquire_invoke_lock,
    _parse_current_sync_snapshot,
    _parse_sync_snapshot,
    _terminal_sync_result,
)
from anki_builder_app.users.profile_names import IDLE_ANKI_PROFILE_NAME
from anki_builder_app.anki_runtime.models import (
    ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
    ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
    ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
    ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
    GATEWAY_READ_ONLY_ACTIONS,
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiRecoveryDestinationAuthorization,
    AnkiSyncErrorCode,
    AnkiSyncMode,
)
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.anki_connect import AnkiConnectError
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.users import (
    AnkiAccount,
    AnkiRuntime,
)


class RecordingClient:
    def __init__(self, url: str) -> None:
        self.url = url
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.profile_switch_statuses = [True]
        self.failures: dict[str, list[AnkiConnectError]] = {}
        self.responses: dict[str, list[object]] = {}

    def invoke(
        self,
        action: str,
        params=None,
        *,
        timeout_seconds=None,
        deadline_monotonic=None,
    ):
        del timeout_seconds, deadline_monotonic
        payload = dict(params or {})
        self.calls.append((action, payload))
        failures = self.failures.get(action)
        if failures:
            raise failures.pop(0)
        responses = self.responses.get(action)
        if responses:
            response = responses.pop(0)
            if (
                isinstance(response, dict)
                and response.get("job_id") == "ignored"
                and isinstance(payload.get("jobId"), str)
            ):
                return {**response, "job_id": payload["jobId"]}
            return response
        if action == "ankiBuilderProfileSwitchStatus":
            ready = (
                self.profile_switch_statuses.pop(0)
                if len(self.profile_switch_statuses) > 1
                else self.profile_switch_statuses[0]
            )
            return {
                "ready": ready,
                "background_operations": 0 if ready else 1,
                "media_syncing": False,
            }
        return 5 if action == "version" else None


class _Factory:
    def __init__(self, client: RecordingClient) -> None:
        self.client = client

    def create(self) -> RecordingClient:
        return self.client


class RecordingFactoryBuilder:
    def __init__(self) -> None:
        self.clients: dict[str, RecordingClient] = {}

    def for_url(self, url: str) -> _Factory:
        return _Factory(self.clients.setdefault(url, RecordingClient(url)))


class _RecoveryDestinationAuthorizations:
    def __init__(self) -> None:
        self.authorization: AnkiRecoveryDestinationAuthorization | None = None

    def active_destination_authorization(
        self,
        app_user_id: int,
    ) -> AnkiRecoveryDestinationAuthorization | None:
        authorization = self.authorization
        if authorization is None or authorization.app_user_id != app_user_id:
            return None
        return authorization


class AnkiRuntimeSessionManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.database_template = CanonicalDatabaseTemplate(cls)

    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.users = self.database_template.copy(
            Path(self.temp_dir.name) / "profiles.sqlite3"
        )
        self.users.runtimes.upsert_runtime(_runtime("runtime-a", "http://anki-a:8765"))
        self.users.runtimes.upsert_runtime(_runtime("runtime-b", "http://anki-b:8765"))
        user = self.users.identities.create_user("Runtime User")
        self.assertEqual(user.id, 1)
        self.users.accounts.upsert_account(
            AnkiAccount(
                account_id="account-1",
                app_user_id=user.id,
                display_label="Runtime User",
                anki_runtime_id="runtime-a",
                anki_profile_name="AnkiBuilderUser-123",
                registration_status="registered",
                sync_status="idle",
                last_sync_at="",
                last_sync_error="",
                registration_payload_json="{}",
                created_at="",
                updated_at="",
            )
        )
        self.users.targets.upsert_target(
            StudyTarget(
                target_id="profile-a",
                app_user_id=user.id,
                anki_account_id="account-1",
                display_name="Runtime Target",
                source_language="en",
                target_language="zh",
                language_pack_id="chinese",
                card_template_id="chinese-vocab-v1",
                deck_name="Runtime Deck",
                lookup_deck_name="Runtime Deck",
                model_name="Chinese JSON Vocab+++",
                enabled=True,
                default_for_language=True,
                guild_id=None,
                channel_id=None,
                created_at="",
                updated_at="",
            )
        )
        self.factories = RecordingFactoryBuilder()
        self.recovery_destinations = _RecoveryDestinationAuthorizations()
        self.manager = AnkiRuntimeSessionManager(
            runtimes=self.users.runtimes,
            accounts=self.users.accounts,
            targets=self.users.targets,
            recovery_destinations=self.recovery_destinations,
            client_factories=self.factories,
            idle_profile_name=IDLE_ANKI_PROFILE_NAME,
            idle_timeout_seconds=5.0,
            profile_switch_timeout_seconds=0.05,
            profile_switch_poll_seconds=0.001,
            sync_abort_timeout_seconds=1,
        )

    def test_session_loads_profile_and_unloads_before_releasing_lane(self) -> None:
        session_id = self.manager.open_session(
            _context("one", "runtime-a", profile_name="AnkiBuilderUser-123"),
            queue_timeout_seconds=0.1,
        )
        self.assertEqual(
            self.manager.invoke(session_id, "version", None, timeout_seconds=None), 5
        )
        self.assertTrue(self.manager.close_session(session_id))

        client = self.factories.clients["http://anki-a:8765"]
        self.assertEqual(
            client.calls,
            [
                ("ankiBuilderProfileSwitchStatus", {}),
                (
                    "ankiBuilderLoadUserProfile",
                    {"profileName": "AnkiBuilderUser-123"},
                ),
                ("ankiBuilderProfileSwitchStatus", {}),
                ("version", {}),
                ("ankiBuilderProfileSwitchStatus", {}),
                (
                    "ankiBuilderUnloadToIdle",
                    {"profileName": IDLE_ANKI_PROFILE_NAME},
                ),
                ("ankiBuilderProfileSwitchStatus", {}),
            ],
        )

    def test_drain_latch_waits_for_admitted_invoke_and_rejects_new_work(
        self,
    ) -> None:
        session_id = self.manager.open_session(
            _context("drain", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        original_invoke = client.invoke
        invoke_started = threading.Event()
        release_invoke = threading.Event()
        failures: list[BaseException] = []

        def blocked_invoke(action, params=None, **kwargs):
            if action == "addNotes":
                invoke_started.set()
                release_invoke.wait(timeout=2)
            return original_invoke(action, params, **kwargs)

        client.invoke = blocked_invoke  # type: ignore[method-assign]

        def invoke_admitted_work() -> None:
            try:
                self.manager.invoke(
                    session_id,
                    "addNotes",
                    {"notes": []},
                    timeout_seconds=2,
                )
            except BaseException as exc:
                failures.append(exc)

        worker = threading.Thread(target=invoke_admitted_work)
        worker.start()
        self.assertTrue(invoke_started.wait(timeout=1))

        self.assertEqual(
            self.manager.begin_drain(),
            {
                "draining": True,
                "drained": False,
                "active_operations": 1,
                "open_sessions": 1,
            },
        )
        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "draining for shutdown",
        ):
            self.manager.invoke(
                session_id,
                "version",
                None,
                timeout_seconds=1,
            )
        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "draining for shutdown",
        ):
            self.manager.open_session(
                _context("late", "runtime-a"),
                queue_timeout_seconds=0.1,
            )

        release_invoke.set()
        worker.join(timeout=1)

        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(
            self.manager.drain_status(),
            {
                "draining": True,
                "drained": True,
                "active_operations": 0,
                "open_sessions": 1,
            },
        )
        self.assertEqual(self.manager.runtime_readiness("runtime-a"), "unavailable")
        self.assertTrue(self.manager.close_session(session_id))

    def test_existing_only_session_never_creates_a_physical_profile(self) -> None:
        base = _context(
            "existing",
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )
        context = AnkiOperationContext(
            operation_id=base.operation_id,
            operation_name=base.operation_name,
            runtime_id=base.runtime_id,
            profile_name=base.profile_name,
            account_id=base.account_id,
            app_user_id=base.app_user_id,
            actor_user_id=base.actor_user_id,
            profile_id=base.profile_id,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
        )

        session_id = self.manager.open_session(
            context,
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)

        client = self.factories.clients["http://anki-a:8765"]
        self.assertEqual(
            client.calls[:2],
            [
                ("ankiBuilderProfileSwitchStatus", {}),
                (
                    "ankiBuilderLoadExistingProfile",
                    {"profileName": "AnkiBuilderUser-123"},
                ),
            ],
        )

    def test_session_unloads_to_the_configured_resident_profile(self) -> None:
        factories = RecordingFactoryBuilder()
        manager = AnkiRuntimeSessionManager(
            runtimes=self.users.runtimes,
            accounts=self.users.accounts,
            targets=self.users.targets,
            recovery_destinations=self.recovery_destinations,
            client_factories=factories,
            idle_profile_name="User 1",
        )

        session_id = manager.open_session(
            _context("resident", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        manager.close_session(session_id)

        self.assertEqual(
            factories.clients["http://anki-a:8765"].calls[-2:],
            [
                ("ankiBuilderUnloadToIdle", {"profileName": "User 1"}),
                ("ankiBuilderProfileSwitchStatus", {}),
            ],
        )

    def test_user_one_profile_remains_fenced_to_its_canonical_owner(self) -> None:
        self.users.accounts.upsert_account(
            AnkiAccount(
                account_id="account-1",
                app_user_id=1,
                display_label="Main Owner",
                anki_runtime_id="runtime-a",
                anki_profile_name="User 1",
                registration_status="registered",
                sync_status="idle",
                last_sync_at="",
                last_sync_error="",
                registration_payload_json="{}",
                created_at="",
                updated_at="",
            )
        )
        owner_context = AnkiOperationContext(
            operation_id="main-owner",
            operation_name="test",
            runtime_id="runtime-a",
            profile_name="User 1",
            account_id="account-1",
            app_user_id=1,
            actor_user_id=111111111111111111,
            profile_id=None,
        )
        session_id = self.manager.open_session(
            owner_context,
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)

        other_user = self.users.identities.create_user("Other User")
        unauthorized_context = AnkiOperationContext(
            operation_id="other-user",
            operation_name="test",
            runtime_id="runtime-a",
            profile_name="User 1",
            account_id="account-1",
            app_user_id=other_user.id,
            actor_user_id=120000000000000101,
            profile_id=None,
        )
        with self.assertRaisesRegex(PermissionError, "not owned by this user"):
            self.manager.open_session(
                unauthorized_context,
                queue_timeout_seconds=0.1,
            )

    def test_disabled_target_is_rejected_before_opening_any_collection(self) -> None:
        target = self.users.targets.target_by_id("profile-a")
        self.users.targets.upsert_target(replace(target, enabled=False))
        with self.assertRaisesRegex(PermissionError, "disabled"):
            self.manager.open_session(
                _context("stale-edit", "runtime-a", profile_name="AnkiBuilderUser-123"),
                queue_timeout_seconds=0.1,
            )
        self.assertEqual(self.factories.clients, {})

    def test_session_applies_sync_state_before_loading_profile(self) -> None:
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_payload_json='{"syncKey":"secret"}',
            )
        )
        context = _context(
            "sync",
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )
        context = AnkiOperationContext(
            operation_id=context.operation_id,
            operation_name=context.operation_name,
            runtime_id=context.runtime_id,
            profile_name=context.profile_name,
            account_id=context.account_id,
            app_user_id=context.app_user_id,
            actor_user_id=context.actor_user_id,
            profile_id=context.profile_id,
            priority=AnkiOperationPriority.BACKGROUND,
            profile_sync_state={"syncKey": "secret"},
        )

        session_id = self.manager.open_session(
            context,
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)

        client = self.factories.clients["http://anki-a:8765"]
        self.assertEqual(
            client.calls[:2],
            [
                ("ankiBuilderProfileSwitchStatus", {}),
                (
                    "ankiBuilderLoadUserProfile",
                    {
                        "profileName": "AnkiBuilderUser-123",
                        "syncState": {"syncKey": "secret"},
                    },
                ),
            ],
        )

    def test_maintenance_account_allows_only_approved_operator_sessions(self) -> None:
        normal = _context(
            "normal-during-maintenance",
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )
        maintenance = replace(
            normal,
            operation_id="maintenance",
            operation_name="study_target_clone_destination_apply",
            actor_user_id=None,
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner="maintenance:study_target_clone:test",
        )
        recovery = replace(
            maintenance,
            operation_id="recovery",
            operation_name=ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
            runtime_id="runtime-b",
            maintenance_owner="maintenance:profile_recovery:test",
        )
        for blocked in (maintenance, recovery):
            with self.assertRaisesRegex(PermissionError, "cannot enter maintenance"):
                self.manager.open_session(blocked, queue_timeout_seconds=0.1)

        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_status="maintenance",
                sync_status=maintenance.maintenance_owner or "",
            )
        )

        with self.assertRaisesRegex(PermissionError, "under maintenance"):
            self.manager.open_session(normal, queue_timeout_seconds=0.1)

        session_id = self.manager.open_session(
            maintenance,
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)
        with self.assertRaisesRegex(PermissionError, "another operation"):
            self.manager.open_session(recovery, queue_timeout_seconds=0.1)

        owned_account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(owned_account)
        self.users.accounts.upsert_account(
            replace(
                owned_account,
                sync_status=recovery.maintenance_owner or "",
            )
        )
        self.recovery_destinations.authorization = _recovery_authorization(recovery)
        session_id = self.manager.open_session(
            recovery,
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)
        with self.assertRaisesRegex(PermissionError, "another operation"):
            self.manager.open_session(maintenance, queue_timeout_seconds=0.1)

        for invalid in (
            replace(maintenance, actor_user_id=123),
            replace(maintenance, operation_name="unrelated_admin_operation"),
        ):
            with self.subTest(context=invalid), self.assertRaises(PermissionError):
                self.manager.open_session(invalid, queue_timeout_seconds=0.1)

    def test_maintenance_session_requires_registered_account_binding(self) -> None:
        maintenance = replace(
            _context("maintenance", "runtime-a"),
            operation_name="study_target_clone_destination_apply",
            actor_user_id=None,
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner="maintenance:study_target_clone:test",
        )
        with self.assertRaisesRegex(PermissionError, "require an account id"):
            self.manager.open_session(maintenance, queue_timeout_seconds=0.1)

        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(account, registration_status="pending")
        )
        bound_maintenance = replace(
            maintenance,
            profile_name="AnkiBuilderUser-123",
            account_id="account-1",
            app_user_id=1,
            profile_id="profile-a",
        )
        with self.assertRaisesRegex(PermissionError, "cannot enter maintenance"):
            self.manager.open_session(
                bound_maintenance,
                queue_timeout_seconds=0.1,
            )

    def test_normal_sessions_require_live_registered_account_state(self) -> None:
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        normal = _context(
            "normal-after-disable",
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )

        for registration_status in ("disabled", "pending", "syncing"):
            with self.subTest(registration_status=registration_status):
                self.users.accounts.upsert_account(
                    replace(account, registration_status=registration_status)
                )
                with self.assertRaisesRegex(PermissionError, "not registered"):
                    self.manager.open_session(normal, queue_timeout_seconds=0.1)

        self.users.accounts.upsert_account(
            replace(account, registration_status="syncing")
        )
        initial_sync = replace(
            normal,
            operation_name=ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
            actor_user_id=None,
            priority=AnkiOperationPriority.BACKGROUND,
        )
        session_id = self.manager.open_session(
            initial_sync,
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)

    def test_admitted_session_revalidates_after_account_enters_maintenance(
        self,
    ) -> None:
        accounts = self.users.accounts
        factories = self.factories

        class EnterMaintenanceFactories:
            def for_url(self, url: str) -> _Factory:
                # Client construction happens after lane admission. Change the
                # account at this external port, after the first authorization
                # check, without racing a worker against a one-second deadline.
                account = accounts.account_by_id("account-1")
                assert account is not None
                accounts.upsert_account(
                    replace(account, registration_status="maintenance")
                )
                return factories.for_url(url)

        self.manager.client_factories = EnterMaintenanceFactories()
        context = _context(
            "admitted-normal",
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )
        with self.assertRaisesRegex(PermissionError, "under maintenance"):
            self.manager.open_session(context, queue_timeout_seconds=30)

        # A newly admitted request must revalidate before any profile load or
        # other Anki operation, even if it was authorized before admission.
        client = factories.clients["http://anki-a:8765"]
        self.assertEqual(client.calls, [])

    def test_approved_operator_sessions_keep_hard_lease_but_expire_when_idle(
        self,
    ) -> None:
        contexts = (
            replace(
                _context(
                    "source",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                    access_mode=AnkiOperationAccessMode.READ_ONLY,
                ),
                operation_name="study_target_clone_source_read",
                actor_user_id=None,
            ),
            replace(
                _context(
                    "destination",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                operation_name="study_target_clone_destination_apply",
                actor_user_id=None,
                access_mode=AnkiOperationAccessMode.MAINTENANCE,
                maintenance_owner="maintenance:study_target_clone:lease",
            ),
            replace(
                _context(
                    "profile-recovery",
                    "runtime-b",
                    profile_name="AnkiBuilderUser-123",
                ),
                operation_name=ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
                actor_user_id=None,
                access_mode=AnkiOperationAccessMode.MAINTENANCE,
                maintenance_owner="maintenance:profile_recovery:lease",
            ),
        )

        for context in contexts:
            with self.subTest(access_mode=context.access_mode):
                if context.access_mode is AnkiOperationAccessMode.MAINTENANCE:
                    account = self.users.accounts.account_by_id("account-1")
                    self.assertIsNotNone(account)
                    self.users.accounts.upsert_account(
                        replace(
                            account,
                            registration_status="maintenance",
                            sync_status=context.maintenance_owner or "",
                        )
                    )
                if (
                    context.operation_name
                    == ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME
                ):
                    self.recovery_destinations.authorization = _recovery_authorization(
                        context
                    )
                session_id = self.manager.open_session(
                    context,
                    queue_timeout_seconds=0.1,
                )
                session = self.manager._sessions[session_id]
                session.opened_monotonic -= self.manager.hard_timeout_seconds + 1
                keepalive_action = (
                    "modelNames"
                    if context.operation_name
                    == ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME
                    else "version"
                )
                keepalive_result = None if keepalive_action == "modelNames" else 5

                self.assertEqual(self.manager.expire_abandoned_sessions(), ())
                self.assertEqual(
                    self.manager.invoke(
                        session_id,
                        keepalive_action,
                        None,
                        timeout_seconds=1,
                    ),
                    keepalive_result,
                )
                session.last_used_monotonic -= self.manager.idle_timeout_seconds + 1
                with self.assertRaisesRegex(
                    AnkiRuntimeUnavailableError,
                    "expired",
                ):
                    self.manager.invoke(
                        session_id,
                        keepalive_action,
                        None,
                        timeout_seconds=1,
                    )
                self.manager.close_session(session_id)
                if context.access_mode is AnkiOperationAccessMode.MAINTENANCE:
                    account = self.users.accounts.account_by_id("account-1")
                    self.assertIsNotNone(account)
                    self.users.accounts.upsert_account(
                        replace(
                            account,
                            registration_status="registered",
                            sync_status="succeeded",
                        )
                    )

    def test_profile_switch_waits_before_and_after_loading_profile(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.profile_switch_statuses = [True, False, False, True]

        session_id = self.manager.open_session(
            _context(
                "wait-for-profile",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )

        self.assertEqual(
            [action for action, _params in client.calls[:5]],
            [
                "ankiBuilderProfileSwitchStatus",
                "ankiBuilderLoadUserProfile",
                "ankiBuilderProfileSwitchStatus",
                "ankiBuilderProfileSwitchStatus",
                "ankiBuilderProfileSwitchStatus",
            ],
        )
        self.manager.close_session(session_id)

    def test_profile_load_retries_a_retryable_transport_reset(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.failures["ankiBuilderLoadUserProfile"] = [
            _anki_failure("ankiBuilderLoadUserProfile", retryable=True)
        ]

        session_id = self.manager.open_session(
            _context(
                "retry-profile-load",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )

        load_call = (
            "ankiBuilderLoadUserProfile",
            {"profileName": "AnkiBuilderUser-123"},
        )
        self.assertEqual(client.calls.count(load_call), 2)
        self.manager.close_session(session_id)

    def test_profile_readiness_retries_a_retryable_transport_reset(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.failures["ankiBuilderProfileSwitchStatus"] = [
            _anki_failure("ankiBuilderProfileSwitchStatus", retryable=True)
        ]

        session_id = self.manager.open_session(
            _context(
                "retry-profile-readiness",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )

        self.assertEqual(
            [action for action, _params in client.calls].count(
                "ankiBuilderProfileSwitchStatus"
            ),
            3,
        )
        self.manager.close_session(session_id)

    def test_profile_load_retry_exhaustion_releases_runtime_lane(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.failures["ankiBuilderLoadUserProfile"] = [
            _anki_failure("ankiBuilderLoadUserProfile", retryable=True)
            for _ in range(1000)
        ]

        clock = _Clock()
        with patch(
            "anki_builder_app.anki_runtime.manager.time.monotonic", clock.monotonic
        ), patch(
            "anki_builder_app.anki_runtime.manager.time.sleep", clock.sleep
        ), self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "profile control action exceeded its deadline",
        ):
            self.manager.open_session(
                _context(
                    "exhaust-profile-load",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                queue_timeout_seconds=0.1,
            )

        self.assertGreater(
            [action for action, _params in client.calls].count(
                "ankiBuilderLoadUserProfile"
            ),
            3,
        )
        self.assertAlmostEqual(clock.value, self.manager.profile_switch_timeout_seconds)
        client.failures.clear()
        session_id = self.manager.open_session(
            _context(
                "after-profile-transport-failure",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)

    def test_profile_load_recovers_after_restart_beyond_three_attempts(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.failures["ankiBuilderLoadUserProfile"] = [
            _anki_failure("ankiBuilderLoadUserProfile", retryable=True)
            for _ in range(5)
        ]
        self.manager.profile_switch_timeout_seconds = 15
        self.manager.profile_switch_poll_seconds = 0.1
        clock = _Clock()
        with patch(
            "anki_builder_app.anki_runtime.manager.time.monotonic", clock.monotonic
        ), patch(
            "anki_builder_app.anki_runtime.manager.time.sleep", clock.sleep
        ):
            session_id = self.manager.open_session(
                _context("restart-recovery", "runtime-a", profile_name="AnkiBuilderUser-123"),
                queue_timeout_seconds=0.1,
            )
            self.assertGreater(clock.value, 1)
            self.assertLess(clock.value, 15)
            self.manager.close_session(session_id)
        self.assertEqual(
            [action for action, _ in client.calls].count("ankiBuilderLoadUserProfile"), 6
        )
        self.assertTrue(all(action in {
            "ankiBuilderProfileSwitchStatus", "ankiBuilderLoadUserProfile",
            "ankiBuilderUnloadToIdle", "ankiBuilderSyncCurrent",
        } for action, _ in client.calls))

    def test_client_factory_failure_releases_runtime_lane(self) -> None:
        with (
            patch.object(
                self.factories,
                "for_url",
                side_effect=RuntimeError("factory unavailable"),
            ),
            self.assertRaisesRegex(RuntimeError, "factory unavailable"),
        ):
            self.manager.open_session(
                _context("factory-failure", "runtime-a"),
                queue_timeout_seconds=0.1,
            )

        session_id = self.manager.open_session(
            _context("after-factory-failure", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        self.assertEqual(
            self.manager.close_session(session_id),
            AnkiSessionCloseResult.COMPLETED,
        )

    def test_runtime_lifecycle_logs_are_content_free_and_render_diagnostics(
        self,
    ) -> None:
        operation_id = "private-operation-correlation"
        context = _context(
            operation_id,
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )
        correlation = f"sha256:{hashlib.sha256(operation_id.encode()).hexdigest()}"

        with self.assertLogs(
            "anki_builder_app.anki_runtime.manager",
            level="INFO",
        ) as logged:
            session_id = self.manager.open_session(
                context,
                queue_timeout_seconds=0.1,
            )
            self.assertEqual(
                self.manager.close_session(session_id),
                AnkiSessionCloseResult.COMPLETED,
            )

        output = "\n".join(logged.output)
        self.assertIn(
            "lane admitted runtime=runtime-a "
            f"operation={correlation} priority=interactive waited_seconds=",
            output,
        )
        self.assertIn(
            "ownership released runtime=runtime-a "
            f"operation={correlation} priority=interactive held_seconds=",
            output,
        )
        self.assertIn("cleanup_outcome=completed", output)
        self.assertIn("cleanup_type=profile_unload", output)
        self.assertNotIn(operation_id, output)
        self.assertNotIn("AnkiBuilderUser-123", output)
        self.assertNotIn("account-1", output)

    def test_profile_control_does_not_retry_a_rejected_action(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.failures["ankiBuilderLoadUserProfile"] = [
            _anki_failure("ankiBuilderLoadUserProfile", retryable=False)
        ]

        with self.assertRaises(AnkiRuntimeUnavailableError):
            self.manager.open_session(
                _context(
                    "reject-profile-load",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                queue_timeout_seconds=0.1,
            )

        self.assertEqual(
            [action for action, _params in client.calls].count(
                "ankiBuilderLoadUserProfile"
            ),
            1,
        )

    def test_unload_retries_a_retryable_transport_reset_before_release(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        session_id = self.manager.open_session(
            _context(
                "retry-profile-unload",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        client.failures["ankiBuilderUnloadToIdle"] = [
            _anki_failure("ankiBuilderUnloadToIdle", retryable=True)
        ]

        self.assertTrue(self.manager.close_session(session_id))

        unload_call = (
            "ankiBuilderUnloadToIdle",
            {"profileName": IDLE_ANKI_PROFILE_NAME},
        )
        self.assertEqual(client.calls.count(unload_call), 2)

    def test_profile_switch_timeout_releases_runtime_lane(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.profile_switch_statuses = [False]

        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "deadline",
        ):
            self.manager.open_session(
                _context(
                    "profile-timeout",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                queue_timeout_seconds=0.1,
            )

        client.profile_switch_statuses = [True]
        session_id = self.manager.open_session(
            _context(
                "after-profile-timeout",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(session_id)

    def test_profile_switch_rejects_invalid_addon_readiness(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        original_invoke = client.invoke

        def invalid_status(action, params=None, **kwargs):
            if action == "ankiBuilderProfileSwitchStatus":
                client.calls.append((action, dict(params or {})))
                return {"ready": "yes"}
            return original_invoke(action, params, **kwargs)

        client.invoke = invalid_status

        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "invalid profile-switch readiness",
        ):
            self.manager.open_session(
                _context(
                    "invalid-profile-status",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                queue_timeout_seconds=0.1,
            )

    def test_profile_switch_wait_configuration_must_be_positive_and_finite(
        self,
    ) -> None:
        common = {
            "runtimes": self.users.runtimes,
            "accounts": self.users.accounts,
            "targets": self.users.targets,
            "recovery_destinations": self.recovery_destinations,
            "client_factories": self.factories,
            "idle_profile_name": IDLE_ANKI_PROFILE_NAME,
        }
        for field, value in (
            ("profile_switch_timeout_seconds", 0.0),
            ("profile_switch_timeout_seconds", float("inf")),
            ("profile_switch_poll_seconds", 0.0),
            ("profile_switch_poll_seconds", float("nan")),
            ("sync_poll_interval_seconds", 0.0),
            ("sync_poll_interval_seconds", float("inf")),
            ("sync_abort_timeout_seconds", 0.0),
            ("sync_abort_timeout_seconds", float("nan")),
        ):
            with (
                self.subTest(field=field, value=value),
                self.assertRaisesRegex(
                    ValueError,
                    "positive and finite",
                ),
            ):
                AnkiRuntimeSessionManager(**common, **{field: value})

    def test_session_can_release_registration_runtime_without_profile_cleanup(
        self,
    ) -> None:
        context = _context("registration", "runtime-a")
        context = AnkiOperationContext(
            operation_id=context.operation_id,
            operation_name=context.operation_name,
            runtime_id=context.runtime_id,
            profile_name=None,
            account_id=None,
            app_user_id=context.app_user_id,
            actor_user_id=context.actor_user_id,
            profile_id=None,
            unload_on_close=False,
        )

        session_id = self.manager.open_session(
            context,
            queue_timeout_seconds=0.1,
        )
        self.manager.invoke(session_id, "version", None, timeout_seconds=None)
        self.manager.close_session(session_id)

        client = self.factories.clients["http://anki-a:8765"]
        self.assertEqual(client.calls, [("version", {})])

    def test_profile_load_rejects_an_account_owned_by_another_user(self) -> None:
        context = _context(
            "wrong-owner",
            "runtime-a",
            profile_name="AnkiBuilderUser-123",
        )
        context = AnkiOperationContext(
            operation_id=context.operation_id,
            operation_name=context.operation_name,
            runtime_id=context.runtime_id,
            profile_name=context.profile_name,
            account_id=context.account_id,
            app_user_id=999,
            actor_user_id=context.actor_user_id,
            profile_id=context.profile_id,
        )

        with self.assertRaisesRegex(PermissionError, "not owned"):
            self.manager.open_session(context, queue_timeout_seconds=0.1)

    def test_profile_load_rejects_a_different_physical_profile(self) -> None:
        context = _context(
            "wrong-profile",
            "runtime-a",
            profile_name="AnkiBuilderUser-456",
        )

        with self.assertRaisesRegex(PermissionError, "another profile"):
            self.manager.open_session(context, queue_timeout_seconds=0.1)

    def test_profile_load_requires_an_account_binding(self) -> None:
        context = AnkiOperationContext(
            operation_id="missing-account",
            operation_name="test",
            runtime_id="runtime-a",
            profile_name="AnkiBuilderUser-123",
            account_id=None,
            app_user_id=1,
            actor_user_id=123,
            profile_id="profile-a",
        )

        with self.assertRaisesRegex(PermissionError, "account id"):
            self.manager.open_session(context, queue_timeout_seconds=0.1)

    def test_same_runtime_rejects_second_session_after_bounded_wait(self) -> None:
        first = self.manager.open_session(
            _context("first", "runtime-a"),
            queue_timeout_seconds=0.1,
        )

        with self.assertRaisesRegex(
            AnkiBusyError,
            "handling another operation",
        ):
            self.manager.open_session(
                _context("second", "runtime-a"),
                queue_timeout_seconds=0.02,
            )

        self.manager.close_session(first)

    def test_lane_cannot_admit_after_its_deadline(self) -> None:
        lane = _RuntimeLane(active_session_id="holder")
        clock = _Clock()

        def release_after_deadline(timeout: float | None = None) -> bool:
            lane.active_session_id = None
            clock.value += float(timeout or 0.0) + 0.001
            return True

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch.object(
                lane.condition,
                "wait",
                side_effect=release_after_deadline,
            ),
            self.assertRaises(AnkiBusyError),
        ):
            lane.acquire(
                session_id="late",
                priority=AnkiOperationPriority.INTERACTIVE,
                timeout_seconds=0.1,
                aging_seconds=15.0,
            )

        self.assertIsNone(lane.active_session_id)
        self.assertEqual(lane.waiters, [])

    def test_background_waiter_ages_to_effective_interactive_fifo(self) -> None:
        self.assertEqual(self.manager.background_aging_seconds, 15.0)
        lane = _RuntimeLane(active_session_id="holder")
        background_acquired: list[str] = []
        interactive_acquired: list[str] = []

        def acquire_background() -> None:
            lane.acquire(
                session_id="background",
                priority=AnkiOperationPriority.BACKGROUND,
                timeout_seconds=1,
                aging_seconds=0.02,
            )
            background_acquired.append("background")

        def acquire_interactive() -> None:
            lane.acquire(
                session_id="interactive",
                priority=AnkiOperationPriority.INTERACTIVE,
                timeout_seconds=1,
                aging_seconds=0.02,
            )
            interactive_acquired.append("interactive")

        background = threading.Thread(target=acquire_background)
        background.start()
        deadline = time.monotonic() + 0.5
        while len(lane.waiters) != 1 and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(len(lane.waiters), 1)
        time.sleep(0.025)
        interactive = threading.Thread(target=acquire_interactive)
        interactive.start()
        deadline = time.monotonic() + 0.5
        while len(lane.waiters) != 2 and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(len(lane.waiters), 2)

        lane.release("holder")
        background.join(timeout=0.5)
        self.assertEqual(background_acquired, ["background"])
        self.assertEqual(interactive_acquired, [])

        lane.release("background")
        interactive.join(timeout=0.5)
        self.assertEqual(interactive_acquired, ["interactive"])
        lane.release("interactive")

    def test_different_runtimes_can_be_owned_at_the_same_time(self) -> None:
        first = self.manager.open_session(
            _context("first", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        second = self.manager.open_session(
            _context("second", "runtime-b"),
            queue_timeout_seconds=0.1,
        )

        self.assertEqual(
            self.manager.invoke(first, "version", None, timeout_seconds=None), 5
        )
        self.assertEqual(
            self.manager.invoke(second, "version", None, timeout_seconds=None), 5
        )
        self.manager.close_session(first)
        self.manager.close_session(second)

    def test_bulk_positioning_keeps_other_user_out_through_write_and_sync(self) -> None:
        first_context = _context("bulk-first", "runtime-a", profile_name="AnkiBuilderUser-123")
        second_user = self.users.identities.create_user("Second user")
        self.users.accounts.upsert_account(replace(
            self.users.accounts.account_by_id("account-1"),
            account_id="account-2", app_user_id=second_user.id,
            anki_profile_name="AnkiBuilderUser-456",
        ))
        self.users.targets.upsert_target(replace(
            self.users.targets.target_by_id("profile-a"), target_id="profile-b",
            app_user_id=second_user.id, anki_account_id="account-2",
        ))
        second_context = replace(
            first_context, operation_id="bulk-second", account_id="account-2",
            app_user_id=second_user.id, actor_user_id=456,
            profile_name="AnkiBuilderUser-456", profile_id="profile-b",
        )
        for fail_write in (False, True):
            with self.subTest(fail_write=fail_write):
                first = self.manager.open_session(first_context, queue_timeout_seconds=1)
                client = self.factories.clients["http://anki-a:8765"]
                original_invoke = client.invoke
                writing, release_write = threading.Event(), threading.Event()
                syncing, release_sync = threading.Event(), threading.Event()
                failures = []
                profile = [first_context.profile_name]
                # Identical card IDs in two independent collections must never mix.
                dues = {first_context.profile_name: 1, second_context.profile_name: 2}
                writes = []

                def invoke(
                    action, params=None, *, profile=profile, writes=writes,
                    writing=writing, release_write=release_write, fail_write=fail_write,
                    dues=dues, syncing=syncing, release_sync=release_sync,
                    original_invoke=original_invoke, **kwargs,
                ):
                    if action == "ankiBuilderLoadUserProfile":
                        profile[0] = params["profileName"]
                    if action == "ankiBuilderSetNewCardDueValues":
                        writes.append(profile[0])
                        if profile[0] == first_context.profile_name:
                            writing.set()
                            if not release_write.wait(3):
                                raise AssertionError("bulk test release missing")
                            if fail_write:
                                raise _anki_failure(action, retryable=False)
                        dues[profile[0]] = params["updates"][0]["due"]
                        return {"updated_count": 1}
                    if action == "ankiBuilderSyncStart":
                        syncing.set()
                        if not release_sync.wait(3):
                            raise AssertionError("sync test release missing")
                        return _sync_snapshot(
                            params["jobId"], "collection", "complete", terminal=True,
                            result={"mode": "normal", "sync_output": {"required": 0}},
                        )
                    return original_invoke(action, params, **kwargs)

                client.invoke = invoke

                def first_operation(first=first, failures=failures):
                    try:
                        self.manager.invoke(first, "ankiBuilderSetNewCardDueValues",
                                            {"updates": [{"card": 1, "due": 7}]}, timeout_seconds=3)
                        self.manager.sync(first, AnkiSyncMode.COLLECTION, timeout_seconds=3)
                    except BaseException as exc:
                        failures.append(exc)
                    finally:
                        self.manager.close_session(first)

                worker = threading.Thread(target=first_operation)
                worker.start()
                try:
                    self.assertTrue(writing.wait(2))
                    with self.assertRaises(AnkiBusyError):
                        self.manager.open_session(second_context, queue_timeout_seconds=0.01)
                    self.assertEqual(profile[0], first_context.profile_name)
                    release_write.set()
                    if not fail_write:
                        self.assertTrue(syncing.wait(2))
                        with self.assertRaises(AnkiBusyError):
                            self.manager.open_session(second_context, queue_timeout_seconds=0.01)
                        self.assertEqual(profile[0], first_context.profile_name)
                    release_sync.set()
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(len(failures), int(fail_write))
                    second = self.manager.open_session(second_context, queue_timeout_seconds=1)
                    try:
                        self.manager.invoke(second, "ankiBuilderSetNewCardDueValues",
                                            {"updates": [{"card": 1, "due": 8}]}, timeout_seconds=1)
                    finally:
                        self.manager.close_session(second)
                    self.assertEqual(dues[first_context.profile_name], 1 if fail_write else 7)
                    self.assertEqual(dues[second_context.profile_name], 8)
                    self.assertEqual(writes, [first_context.profile_name, second_context.profile_name])
                finally:
                    release_write.set()
                    release_sync.set()
                    worker.join(4)
                    client.invoke = original_invoke
                    self.manager.close_session(first)
                self.assertFalse(worker.is_alive())

    def test_readiness_validates_ankiconnect_and_profile_addon(self) -> None:
        state = self.manager.runtime_readiness("runtime-a")

        self.assertEqual(state, "ready")
        client = self.factories.clients["http://anki-a:8765"]
        self.assertEqual(
            client.calls,
            [
                ("version", {}),
                ("ankiBuilderListProfiles", {}),
            ],
        )

    def test_readiness_treats_an_owned_runtime_lane_as_busy_and_healthy(self) -> None:
        session_id = self.manager.open_session(
            _context("active", "runtime-a"),
            queue_timeout_seconds=0.1,
        )

        state = self.manager.runtime_readiness("runtime-a")
        self.manager.close_session(session_id)

        self.assertEqual(state, "busy")

    def test_readiness_reports_runtime_invocation_failure(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()

        def fail(*_args, **_kwargs):
            raise RuntimeError("offline")

        client.invoke = fail

        self.assertEqual(
            self.manager.runtime_readiness("runtime-a"),
            "unavailable",
        )

    def test_sync_owns_job_through_media_terminal_state(self) -> None:
        session_id = self.manager.open_session(
            _context("sync", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses = {
            "ankiBuilderSyncStart": [
                _sync_snapshot("ignored", "collection_and_media", "collection")
            ],
            "ankiBuilderSyncStatus": [
                _sync_snapshot("ignored", "collection_and_media", "media"),
                _sync_snapshot(
                    "ignored",
                    "collection_and_media",
                    "complete",
                    terminal=True,
                    result={"mode": "normal", "sync_output": {"required": 0}},
                ),
            ],
        }

        result = self.manager.sync(
            session_id,
            AnkiSyncMode.COLLECTION_AND_MEDIA,
            timeout_seconds=5,
        )

        start_call = next(
            call for call in client.calls if call[0] == "ankiBuilderSyncStart"
        )
        job_id = str(start_call[1]["jobId"])
        self.assertTrue(job_id)
        self.assertIs(start_call[1]["syncMedia"], True)
        status_calls = [
            call for call in client.calls if call[0] == "ankiBuilderSyncStatus"
        ]
        self.assertEqual(
            status_calls,
            [
                ("ankiBuilderSyncStatus", {"jobId": job_id}),
                ("ankiBuilderSyncStatus", {"jobId": job_id}),
            ],
        )
        self.assertEqual(result.job_id, job_id)
        self.assertEqual(result.mode, AnkiSyncMode.COLLECTION_AND_MEDIA)
        self.assertEqual(result.result["mode"], "normal")
        self.manager.close_session(session_id)

    def test_media_only_uses_owned_job_without_collection_start(self) -> None:
        session_id = self.manager.open_session(
            _context("media-only", "runtime-a"), queue_timeout_seconds=0.1
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses = {
            "ankiBuilderMediaSyncStart": [_sync_snapshot("ignored", "media", "media")],
            "ankiBuilderSyncStatus": [_sync_snapshot(
                "ignored", "media", "complete", terminal=True,
                result={"mode": "media", "sync_output": {}},
            )],
        }
        result = self.manager.sync(session_id, AnkiSyncMode.MEDIA, timeout_seconds=10)
        self.assertEqual(result.mode, AnkiSyncMode.MEDIA)
        self.assertNotIn("ankiBuilderSyncStart", [action for action, _ in client.calls])
        self.manager.close_session(session_id)

    def test_sync_revalidates_account_before_starting_remote_job(self) -> None:
        session_id = self.manager.open_session(
            _context(
                "sync-before-maintenance",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        calls_before_sync = list(client.calls)
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(account, registration_status="maintenance")
        )

        with self.assertRaisesRegex(PermissionError, "under maintenance"):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=5,
            )

        self.assertEqual(client.calls, calls_before_sync)
        self.assertFalse(
            any(action.startswith("ankiBuilderSync") for action, _ in client.calls)
        )
        self.manager.close_session(session_id)

    def test_invoke_revalidates_account_before_any_anki_action(self) -> None:
        session_id = self.manager.open_session(
            _context(
                "invoke-before-maintenance",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        calls_before_invoke = list(client.calls)
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_status="maintenance",
                sync_status="maintenance:profile_recovery:concurrent",
            )
        )

        with self.assertRaisesRegex(PermissionError, "under maintenance"):
            self.manager.invoke(
                session_id,
                "version",
                None,
                timeout_seconds=5,
            )

        self.assertEqual(client.calls, calls_before_invoke)
        self.manager.close_session(session_id)

    def test_sync_rejects_credentials_changed_after_session_open(self) -> None:
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_payload_json='{"syncKey":"old"}',
            )
        )
        context = replace(
            _context(
                "sync-before-credential-change",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            profile_sync_state={"syncKey": "old"},
        )
        session_id = self.manager.open_session(context, queue_timeout_seconds=0.1)
        client = self.factories.clients["http://anki-a:8765"]
        calls_before_sync = list(client.calls)
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_payload_json='{"syncKey":"new"}',
            )
        )

        with self.assertRaisesRegex(PermissionError, "credentials changed"):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=5,
            )

        self.assertEqual(client.calls, calls_before_sync)
        self.manager.close_session(session_id)

    def test_full_download_sync_uses_dedicated_start_action(self) -> None:
        context = replace(
            _context(
                "download",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            operation_name=ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
            actor_user_id=None,
            priority=AnkiOperationPriority.BACKGROUND,
        )
        session_id = self.manager.open_session(
            context,
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses["findNotes"] = [[]]
        client.responses["ankiBuilderFullDownloadStart"] = [
            _sync_snapshot(
                "ignored",
                "full_download",
                "complete",
                terminal=True,
                result={"mode": "full_download", "sync_output": {}},
            )
        ]

        result = self.manager.sync(
            session_id,
            AnkiSyncMode.FULL_DOWNLOAD,
            timeout_seconds=5,
        )

        start_call = next(
            call for call in client.calls if call[0] == "ankiBuilderFullDownloadStart"
        )
        self.assertEqual(set(start_call[1]), {"jobId"})
        self.assertEqual(result.mode, AnkiSyncMode.FULL_DOWNLOAD)
        self.manager.close_session(session_id)

    def test_retired_full_upload_string_cannot_reach_sync_control(self) -> None:
        session_id = self.manager.open_session(
            _context("retired-upload", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        calls_before = list(client.calls)

        with self.assertRaisesRegex(ValueError, "AnkiSyncMode"):
            self.manager.sync(
                session_id,
                "full_upload",  # type: ignore[arg-type]
                timeout_seconds=5,
            )

        self.assertEqual(client.calls, calls_before)
        self.manager.close_session(session_id)

    def test_full_download_refuses_nonempty_or_non_account_normal_sessions(
        self,
    ) -> None:
        contexts = (
            replace(
                _context(
                    "nonempty-account",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                operation_name=ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
                actor_user_id=None,
                priority=AnkiOperationPriority.BACKGROUND,
            ),
            replace(
                _context(
                    "mutation",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                operation_name=ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
                actor_user_id=None,
                priority=AnkiOperationPriority.BACKGROUND,
            ),
            replace(
                _context(
                    "media",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                operation_name=ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
                actor_user_id=None,
                priority=AnkiOperationPriority.BACKGROUND,
            ),
        )

        for index, context in enumerate(contexts):
            with self.subTest(operation=context.operation_name):
                session_id = self.manager.open_session(
                    context,
                    queue_timeout_seconds=0.1,
                )
                client = self.factories.clients["http://anki-a:8765"]
                calls_before = len(client.calls)
                if index == 0:
                    client.responses["findNotes"] = [[101]]
                with self.assertRaisesRegex(ValueError, "full download"):
                    self.manager.sync(
                        session_id,
                        AnkiSyncMode.FULL_DOWNLOAD,
                        timeout_seconds=5,
                    )
                new_calls = client.calls[calls_before:]
                self.assertNotIn(
                    "ankiBuilderFullDownloadStart",
                    [action for action, _params in new_calls],
                )
                self.manager.close_session(session_id)

    def test_recovery_maintenance_uses_download_only_collection_and_media_modes(
        self,
    ) -> None:
        maintenance_owner = "maintenance:profile_recovery:download"
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_status="maintenance",
                sync_status=maintenance_owner,
            )
        )
        context = replace(
            _context(
                "server-download-recovery",
                "runtime-b",
                profile_name="AnkiBuilderUser-123",
            ),
            operation_name=ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
            actor_user_id=None,
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner=maintenance_owner,
        )
        with self.assertRaisesRegex(
            PermissionError,
            "maintenance Anki operations cannot have a user actor",
        ):
            self.manager.open_session(
                replace(
                    context,
                    operation_id="server-download-recovery-user-actor",
                    actor_user_id=123,
                ),
                queue_timeout_seconds=0.1,
            )

        with self.assertRaisesRegex(PermissionError, "exact active destination"):
            self.manager.open_session(context, queue_timeout_seconds=0.1)
        self.recovery_destinations.authorization = _recovery_authorization(context)
        with self.assertRaisesRegex(PermissionError, "exact active destination"):
            self.manager.open_session(
                replace(context, runtime_id="runtime-a"),
                queue_timeout_seconds=0.1,
            )

        session_id = self.manager.open_session(context, queue_timeout_seconds=0.1)
        client = self.factories.clients["http://anki-b:8765"]
        client.responses["ankiBuilderServerDownloadCollectionStart"] = [
            _sync_snapshot(
                "ignored",
                "server_download_collection",
                "complete",
                terminal=True,
                result={
                    "mode": "server_download_collection",
                    "sync_output": _collection_sync_output(),
                },
            )
        ]
        client.responses["ankiBuilderServerDownloadMediaStart"] = [
            _sync_snapshot(
                "ignored",
                "server_download_media",
                "complete",
                terminal=True,
                result={
                    "mode": "server_download_media",
                    "sync_output": _media_sync_output(),
                },
            )
        ]
        media_reset_proof = {
            "local_media_empty": True,
            "local_media_reset": True,
            "media_database_removed": True,
            "network_accessed": False,
        }
        client.responses["ankiBuilderServerDownloadMediaReset"] = [media_reset_proof]

        calls_before_rejected_action = list(client.calls)
        for action, params in (
            ("ankiBuilderResetRegistration", None),
            ("addNotes", {"notes": []}),
            ("version", None),
        ):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(
                    ValueError,
                    "not allowed in server-download recovery maintenance",
                ),
            ):
                self.manager.invoke(
                    session_id,
                    action,
                    params,
                    timeout_seconds=5,
                )
        self.assertEqual(client.calls, calls_before_rejected_action)
        self.assertIsNone(
            self.manager.invoke(session_id, "modelNames", None, timeout_seconds=5)
        )
        self.assertIsNone(
            self.manager.invoke(
                session_id,
                "ankiBuilderExportSyncState",
                None,
                timeout_seconds=5,
            )
        )
        self.assertEqual(
            self.manager.invoke(
                session_id,
                "ankiBuilderServerDownloadMediaReset",
                None,
                timeout_seconds=5,
            ),
            media_reset_proof,
        )
        calls_before_ordinary_sync = list(client.calls)
        for mode in (
            AnkiSyncMode.COLLECTION,
            AnkiSyncMode.COLLECTION_AND_MEDIA,
            AnkiSyncMode.FULL_DOWNLOAD,
        ):
            with (
                self.subTest(mode=mode),
                self.assertRaisesRegex(
                    ValueError,
                    "only dedicated server-download sync modes",
                ),
            ):
                self.manager.sync(session_id, mode, timeout_seconds=5)
        self.assertEqual(client.calls, calls_before_ordinary_sync)

        collection_result = self.manager.sync(
            session_id,
            AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
            timeout_seconds=5,
        )
        media_result = self.manager.sync(
            session_id,
            AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            reset_local_media=False,
            timeout_seconds=5,
        )

        self.assertEqual(
            collection_result.mode,
            AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
        )
        self.assertEqual(media_result.mode, AnkiSyncMode.SERVER_DOWNLOAD_MEDIA)
        media_starts = [
            params
            for action, params in client.calls
            if action == "ankiBuilderServerDownloadMediaStart"
        ]
        self.assertEqual(
            [params["resetLocalMedia"] for params in media_starts], [False]
        )
        self.assertNotIn("findNotes", [action for action, _params in client.calls])
        self.assertNotIn("ankiBuilderSyncStart", [action for action, _ in client.calls])
        self.manager.close_session(session_id)

    def test_non_recovery_maintenance_retains_ordinary_sync_capability(self) -> None:
        maintenance_owner = "maintenance:study_target_clone:test"
        account = self.users.accounts.account_by_id("account-1")
        self.assertIsNotNone(account)
        assert account is not None
        self.users.accounts.upsert_account(
            replace(
                account,
                registration_status="maintenance",
                sync_status=maintenance_owner,
            )
        )
        context = replace(
            _context(
                "clone-maintenance",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            operation_name="study_target_clone_destination_apply",
            actor_user_id=None,
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner=maintenance_owner,
        )
        session_id = self.manager.open_session(context, queue_timeout_seconds=0.1)
        client = self.factories.clients["http://anki-a:8765"]
        client.responses["ankiBuilderSyncStart"] = [
            _sync_snapshot(
                "ignored",
                "collection",
                "complete",
                terminal=True,
                result={"mode": "normal", "sync_output": {"required": 0}},
            )
        ]

        self.assertIsNone(
            self.manager.invoke(
                session_id,
                "addNotes",
                {"notes": []},
                timeout_seconds=5,
            )
        )
        result = self.manager.sync(
            session_id,
            AnkiSyncMode.COLLECTION,
            timeout_seconds=5,
        )

        self.assertEqual(result.mode, AnkiSyncMode.COLLECTION)
        self.assertIn("ankiBuilderSyncStart", [action for action, _ in client.calls])
        self.manager.close_session(session_id)

    def test_server_download_modes_reject_non_recovery_sessions(self) -> None:
        session_id = self.manager.open_session(
            _context("ordinary", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        calls_before = list(client.calls)

        for mode in (
            AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
            AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
        ):
            with (
                self.subTest(mode=mode),
                self.assertRaisesRegex(
                    ValueError,
                    "recovery maintenance",
                ),
            ):
                self.manager.sync(
                    session_id,
                    mode,
                    reset_local_media=(
                        False if mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA else None
                    ),
                    timeout_seconds=5,
                )

        self.assertEqual(client.calls, calls_before)
        self.manager.close_session(session_id)

    def test_registration_reset_rejects_normal_and_nested_calls(self) -> None:
        normal_session = self.manager.open_session(
            _context(
                "normal-reset",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        calls_before = list(client.calls)

        for action, params in (
            ("ankiBuilderResetRegistration", None),
            (
                "multi",
                {
                    "actions": [
                        {"action": "ankiBuilderResetRegistration"},
                    ]
                },
            ),
        ):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(
                    ValueError,
                    "registration reset",
                ),
            ):
                self.manager.invoke(
                    normal_session,
                    action,
                    params,
                    timeout_seconds=5,
                )
        with self.assertRaisesRegex(ValueError, "standalone maintenance boundary"):
            self.manager.invoke(
                normal_session,
                "ankiBuilderServerDownloadMediaReset",
                None,
                timeout_seconds=5,
            )
        with self.assertRaisesRegex(ValueError, "gateway sync endpoint"):
            self.manager.invoke(
                normal_session,
                "multi",
                {
                    "actions": [
                        {"action": "ankiBuilderServerDownloadMediaReset"},
                    ]
                },
                timeout_seconds=5,
            )
        self.assertEqual(client.calls, calls_before)
        self.manager.close_session(normal_session)

        registration_runtime_id = "registration:test-reset"
        self.users.runtimes.upsert_runtime(
            _runtime(registration_runtime_id, "http://registration.example:8765")
        )
        registration_session = self.manager.open_session(
            _context("registration-reset", registration_runtime_id),
            queue_timeout_seconds=0.1,
        )
        self.assertIsNone(
            self.manager.invoke(
                registration_session,
                "ankiBuilderResetRegistration",
                None,
                timeout_seconds=5,
            )
        )
        self.manager.close_session(registration_session)

    def test_terminal_sync_failure_preserves_typed_error(self) -> None:
        session_id = self.manager.open_session(
            _context("sync", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses["ankiBuilderSyncStart"] = [
            _sync_snapshot(
                "ignored",
                "collection",
                "failed",
                terminal=True,
                error={
                    "code": "full_sync_required",
                    "message": "full download required",
                },
            )
        ]

        with (
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=5,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.FULL_SYNC_REQUIRED)
        self.assertFalse(raised.exception.retryable)
        self.manager.close_session(session_id)

    def test_sync_start_retries_only_retryable_transport_failure_with_same_id(
        self,
    ) -> None:
        session_id = self.manager.open_session(
            _context("lost-start-response", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=True)
        ]
        client.responses["ankiBuilderSyncStart"] = [
            _sync_snapshot(
                "ignored",
                "collection",
                "complete",
                terminal=True,
                result={"mode": "normal", "sync_output": {"required": 0}},
            )
        ]
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
        ):
            result = self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=5,
            )

        start_calls = [
            call for call in client.calls if call[0] == "ankiBuilderSyncStart"
        ]
        self.assertEqual(len(start_calls), 2)
        self.assertEqual(start_calls[0][1], start_calls[1][1])
        self.assertEqual(result.job_id, start_calls[0][1]["jobId"])
        self.manager.close_session(session_id)

    def test_sync_start_does_not_retry_nontransport_rejection(self) -> None:
        session_id = self.manager.open_session(
            _context("rejected-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            AnkiConnectError(
                action="ankiBuilderSyncStart",
                kind=ExternalCallFailureKind.REJECTED,
                message="sync job is already active",
                retryable=True,
            )
        ]

        with self.assertRaises(AnkiSyncError) as raised:
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=5,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.START_REJECTED)
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(
            [call[0] for call in client.calls].count("ankiBuilderSyncStart"),
            1,
        )
        self.assertEqual(
            [call[0] for call in client.calls].count("ankiBuilderSyncCurrent"),
            1,
        )
        self.manager.close_session(session_id)

    def test_profile_open_aborts_active_sync_orphan_before_loading(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.profile_switch_statuses = [False, True, True]
        client.responses = {
            "ankiBuilderSyncCurrent": [
                _sync_snapshot("orphan-job", "collection_and_media", "media")
            ],
            "ankiBuilderSyncAbort": [
                _sync_snapshot(
                    "orphan-job",
                    "collection_and_media",
                    "aborting",
                )
            ],
            "ankiBuilderSyncStatus": [
                _sync_snapshot(
                    "orphan-job",
                    "collection_and_media",
                    "cancelled",
                    terminal=True,
                    error={"code": "cancelled", "message": "cancelled"},
                )
            ],
        }

        session_id = self.manager.open_session(
            _context(
                "recover-orphan",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )

        actions = [action for action, _params in client.calls]
        self.assertEqual(
            actions[:6],
            [
                "ankiBuilderProfileSwitchStatus",
                "ankiBuilderSyncCurrent",
                "ankiBuilderSyncAbort",
                "ankiBuilderSyncStatus",
                "ankiBuilderProfileSwitchStatus",
                "ankiBuilderLoadUserProfile",
            ],
        )
        self.assertEqual(
            next(
                params
                for action, params in client.calls
                if action == "ankiBuilderSyncAbort"
            ),
            {"jobId": "orphan-job"},
        )
        self.manager.close_session(session_id)

    def test_profile_open_does_not_abort_terminal_sync_snapshot(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.profile_switch_statuses = [False, True, True]
        client.responses["ankiBuilderSyncCurrent"] = [
            _sync_snapshot(
                "finished-job",
                "collection",
                "complete",
                terminal=True,
                result={"mode": "normal", "sync_output": {"required": 0}},
            )
        ]

        session_id = self.manager.open_session(
            _context(
                "observe-terminal",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )

        actions = [action for action, _params in client.calls]
        self.assertIn("ankiBuilderSyncCurrent", actions)
        self.assertNotIn("ankiBuilderSyncAbort", actions)
        self.manager.close_session(session_id)

    def test_profile_open_quarantines_unstoppable_sync_orphan(self) -> None:
        client = self.factories.for_url("http://anki-a:8765").create()
        client.profile_switch_statuses = [False]
        active = _sync_snapshot("stuck-job", "collection", "aborting")
        client.responses = {
            "ankiBuilderSyncCurrent": [active],
            "ankiBuilderSyncAbort": [active],
            "ankiBuilderSyncStatus": [active],
        }
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaisesRegex(
                AnkiRuntimeUnavailableError,
                "orphaned Anki sync could not be stopped safely",
            ),
        ):
            self.manager.open_session(
                _context(
                    "stuck-orphan",
                    "runtime-a",
                    profile_name="AnkiBuilderUser-123",
                ),
                queue_timeout_seconds=0.1,
            )

        self.assertEqual(self.manager.runtime_readiness("runtime-a"), "unavailable")
        with self.assertRaisesRegex(AnkiRuntimeUnavailableError, "quarantined"):
            self.manager.open_session(
                _context("blocked-after-orphan", "runtime-a"),
                queue_timeout_seconds=0.1,
            )

    def test_deadline_aborts_and_waits_for_terminal_cancellation(self) -> None:
        session_id = self.manager.open_session(
            _context("sync", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses = {
            "ankiBuilderSyncStart": [
                _sync_snapshot("ignored", "collection", "collection")
            ],
            "ankiBuilderSyncStatus": [
                _sync_snapshot(
                    "ignored",
                    "collection",
                    "cancelled",
                    terminal=True,
                    error={"code": "cancelled", "message": "cancelled"},
                ),
            ],
            "ankiBuilderSyncAbort": [
                _sync_snapshot("ignored", "collection", "aborting")
            ],
        }
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.DEADLINE_EXCEEDED)
        self.assertTrue(raised.exception.retryable)
        abort_call = next(
            call for call in client.calls if call[0] == "ankiBuilderSyncAbort"
        )
        self.assertTrue(abort_call[1]["jobId"])
        self.manager.close_session(session_id)

    def test_deadline_accepts_sync_that_completes_during_abort(self) -> None:
        session_id = self.manager.open_session(
            _context("complete-during-abort", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses = {
            "ankiBuilderSyncStart": [
                _sync_snapshot("ignored", "collection", "collection")
            ],
            "ankiBuilderSyncAbort": [
                _sync_snapshot(
                    "ignored",
                    "collection",
                    "complete",
                    terminal=True,
                    result={"mode": "normal", "sync_output": {"required": 0}},
                )
            ],
        }
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
        ):
            result = self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(result.result["sync_output"], {"required": 0})
        self.manager.close_session(session_id)

    def test_deadline_preserves_failure_reported_during_abort(self) -> None:
        session_id = self.manager.open_session(
            _context("fail-during-abort", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses = {
            "ankiBuilderSyncStart": [
                _sync_snapshot("ignored", "collection", "collection")
            ],
            "ankiBuilderSyncAbort": [
                _sync_snapshot(
                    "ignored",
                    "collection",
                    "failed",
                    terminal=True,
                    error={
                        "code": "collection_sync_failed",
                        "message": "server rejected collection",
                    },
                )
            ],
        }
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(
            raised.exception.code,
            AnkiSyncErrorCode.COLLECTION_SYNC_FAILED,
        )
        self.manager.close_session(session_id)

    def test_lost_sync_start_without_active_job_reports_deadline(self) -> None:
        session_id = self.manager.open_session(
            _context("lost-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=True)
        ]
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.DEADLINE_EXCEEDED)
        self.assertFalse(raised.exception.runtime_quarantined)
        self.manager.close_session(session_id)

    def test_lost_sync_start_returns_matching_terminal_job(self) -> None:
        session_id = self.manager.open_session(
            _context("lost-terminal-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=True)
        ]
        client.responses["ankiBuilderSyncCurrent"] = [
            _sync_snapshot(
                "job-1",
                "collection",
                "complete",
                terminal=True,
                result={"mode": "normal", "sync_output": {"required": 0}},
            )
        ]
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.secrets.token_urlsafe",
                return_value="job-1",
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
        ):
            result = self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(result.job_id, "job-1")
        self.manager.close_session(session_id)

    def test_lost_sync_start_aborts_matching_active_job(self) -> None:
        session_id = self.manager.open_session(
            _context("lost-active-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=True)
        ]
        client.responses["ankiBuilderSyncCurrent"] = [
            _sync_snapshot("job-1", "collection", "collection")
        ]
        client.responses["ankiBuilderSyncAbort"] = [
            _sync_snapshot(
                "job-1",
                "collection",
                "cancelled",
                terminal=True,
                error={"code": "cancelled", "message": "cancelled"},
            )
        ]
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.secrets.token_urlsafe",
                return_value="job-1",
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.DEADLINE_EXCEEDED)
        self.manager.close_session(session_id)

    def test_lost_sync_start_quarantines_uninspectable_runtime(self) -> None:
        session_id = self.manager.open_session(
            _context("lost-uninspectable-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=True)
        ]
        client.failures["ankiBuilderSyncCurrent"] = [
            _anki_failure("ankiBuilderSyncCurrent", retryable=True)
            for _ in range(1000)
        ]
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.ABORT_FAILED)
        self.assertTrue(raised.exception.runtime_quarantined)
        self.manager.close_session(session_id)

    def test_rejected_start_recovers_active_job_after_abort_call_fails(self) -> None:
        session_id = self.manager.open_session(
            _context("rejected-active-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=False)
        ]
        client.responses["ankiBuilderSyncCurrent"] = [
            _sync_snapshot("active-job", "collection", "collection")
        ]
        client.failures["ankiBuilderSyncAbort"] = [
            _anki_failure("ankiBuilderSyncAbort", retryable=True)
        ]
        client.responses["ankiBuilderSyncStatus"] = [
            _sync_snapshot(
                "active-job",
                "collection",
                "cancelled",
                terminal=True,
                error={"code": "cancelled", "message": "cancelled"},
            )
        ]

        with self.assertRaises(AnkiSyncError) as raised:
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.START_REJECTED)
        self.assertFalse(raised.exception.runtime_quarantined)
        self.manager.close_session(session_id)

    def test_rejected_start_quarantines_uninspectable_runtime(self) -> None:
        session_id = self.manager.open_session(
            _context("rejected-uninspectable-start", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderSyncStart"] = [
            _anki_failure("ankiBuilderSyncStart", retryable=False)
        ]
        client.failures["ankiBuilderSyncCurrent"] = [
            _anki_failure("ankiBuilderSyncCurrent", retryable=True)
            for _ in range(1000)
        ]

        clock = _Clock()
        with patch(
            "anki_builder_app.anki_runtime.manager.time.monotonic", clock.monotonic
        ), patch(
            "anki_builder_app.anki_runtime.manager.time.sleep", clock.sleep
        ), self.assertRaises(AnkiSyncError) as raised:
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.ABORT_FAILED)
        self.assertTrue(raised.exception.runtime_quarantined)
        self.manager.close_session(session_id)

    def test_unconfirmed_abort_quarantines_runtime_and_skips_profile_unload(
        self,
    ) -> None:
        session_id = self.manager.open_session(
            _context("sync", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses["ankiBuilderSyncStart"] = [
            _sync_snapshot("ignored", "collection", "collection")
        ]
        clock = _Clock()

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=clock.monotonic,
            ),
            patch(
                "anki_builder_app.anki_runtime.manager.time.sleep",
                side_effect=clock.sleep,
            ),
            self.assertRaises(AnkiSyncError) as raised,
        ):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=0.1,
            )

        self.assertEqual(raised.exception.code, AnkiSyncErrorCode.ABORT_FAILED)
        self.assertTrue(raised.exception.runtime_quarantined)
        self.assertEqual(self.manager.runtime_readiness("runtime-a"), "unavailable")
        self.assertTrue(self.manager.close_session(session_id))
        unloads = [
            call for call in client.calls if call[0] == "ankiBuilderUnloadToIdle"
        ]
        self.assertEqual(unloads, [])
        with self.assertRaisesRegex(AnkiRuntimeUnavailableError, "quarantined"):
            self.manager.open_session(
                _context("blocked", "runtime-a"),
                queue_timeout_seconds=0.1,
            )

    def test_generic_invoke_rejects_all_sync_control_actions(self) -> None:
        session_id = self.manager.open_session(
            _context("raw", "runtime-a"),
            queue_timeout_seconds=0.1,
        )

        for action in (
            "sync",
            "ankiBuilderSync",
            "ankiBuilderFullDownload",
            "ankiBuilderFullUpload",
            "ankiBuilderSyncStart",
            "ankiBuilderFullDownloadStart",
            "ankiBuilderFullUploadStart",
            "ankiBuilderSyncCurrent",
            "ankiBuilderSyncStatus",
            "ankiBuilderSyncAbort",
            "ankiBuilderBeginDrain",
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.manager.invoke(
                    session_id,
                    action,
                    None,
                    timeout_seconds=1,
                )
        self.manager.close_session(session_id)

    def test_generic_invoke_normalizes_action_and_rejects_nested_sync(self) -> None:
        session_id = self.manager.open_session(
            _context("raw-nested", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]

        self.assertEqual(
            self.manager.invoke(
                session_id,
                " version ",
                None,
                timeout_seconds=1,
            ),
            5,
        )
        self.assertEqual(client.calls[-1], ("version", {}))
        before_rejected = list(client.calls)
        for action in ("sync", "ankiBuilderFullUploadStart"):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(
                    ValueError,
                    action,
                ),
            ):
                self.manager.invoke(
                    session_id,
                    "multi",
                    {
                        "actions": [
                            {
                                "action": "multi",
                                "params": {
                                    "actions": [{"action": f" {action} "}],
                                },
                            }
                        ]
                    },
                    timeout_seconds=1,
                )
        self.assertEqual(client.calls, before_rejected)
        self.manager.close_session(session_id)

    def test_read_only_session_allows_only_bounded_source_reads(self) -> None:
        session_id = self.manager.open_session(
            _context(
                "source-read",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
                access_mode=AnkiOperationAccessMode.READ_ONLY,
            ),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]

        for action in sorted(GATEWAY_READ_ONLY_ACTIONS):
            with self.subTest(action=action):
                self.manager.invoke(
                    session_id,
                    action,
                    None,
                    timeout_seconds=1,
                )
        self.manager.invoke(
            session_id,
            "multi",
            {
                "actions": [
                    {"action": "version"},
                    {
                        "action": "multi",
                        "params": {
                            "actions": [
                                {"action": "findNotes", "params": {"query": ""}}
                            ]
                        },
                    },
                ]
            },
            timeout_seconds=1,
        )
        before_rejected = list(client.calls)

        for action in (
            "suspend",
            "unsuspend",
            "addNotes",
            "createDeck",
            "deleteNotes",
            "storeMediaFile",
            "ankiBuilderLoadExistingProfile",
            "ankiBuilderUnloadToIdle",
        ):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(
                    ValueError,
                    "read-only",
                ),
            ):
                self.manager.invoke(
                    session_id,
                    action,
                    None,
                    timeout_seconds=1,
                )
        with self.assertRaisesRegex(ValueError, "read-only"):
            self.manager.invoke(
                session_id,
                "multi",
                {
                    "actions": [
                        {"action": "version"},
                        {"action": "updateNoteFields"},
                    ]
                },
                timeout_seconds=1,
            )
        with self.assertRaisesRegex(ValueError, "cannot synchronize"):
            self.manager.sync(
                session_id,
                AnkiSyncMode.COLLECTION,
                timeout_seconds=1,
            )

        self.assertEqual(client.calls, before_rejected)
        self.manager.close_session(session_id)

    def test_read_only_preview_suspension_query_reaches_anki_without_mutation(self) -> None:
        session_id = self.manager.open_session(
            _context(
                "preview-read", "runtime-a", profile_name="AnkiBuilderUser-123",
                access_mode=AnkiOperationAccessMode.READ_ONLY,
            ), queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.responses["areSuspended"] = [[True, False]]
        before_read = list(client.calls)
        try:
            self.assertEqual(
                self.manager.invoke(session_id, "areSuspended", {"cards": [101, 102]},
                                    timeout_seconds=1),
                [True, False],
            )
            self.assertEqual(client.calls, before_read + [("areSuspended", {"cards": [101, 102]})])
            before_rejected = list(client.calls)
            with self.assertRaisesRegex(ValueError, "read-only"):
                self.manager.invoke(session_id, "multi", {"actions": [
                    {"action": "areSuspended", "params": {"cards": [101]}},
                    {"action": "unsuspend", "params": {"cards": [101]}},
                ]}, timeout_seconds=1)
            self.assertEqual(client.calls, before_rejected)
        finally:
            self.manager.close_session(session_id)

    def test_invoke_lock_wait_honors_deadline_without_late_execution(self) -> None:
        session_id = self.manager.open_session(
            _context("invoke-lock-timeout", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        session = self.manager._sessions[session_id]
        client = self.factories.clients["http://anki-a:8765"]
        before_timeout = list(client.calls)
        session.invoke_lock.acquire()
        try:
            with self.assertRaisesRegex(
                AnkiRuntimeUnavailableError,
                "deadline elapsed before execution",
            ):
                self.manager.invoke(
                    session_id,
                    "version",
                    None,
                    timeout_seconds=0.01,
                )
        finally:
            session.invoke_lock.release()

        time.sleep(0.02)
        self.assertEqual(client.calls, before_timeout)
        self.manager.close_session(session_id)

    def test_invoke_lock_releases_when_deadline_elapses_during_acquire(self) -> None:
        class DeadlineCrossingLock:
            def __init__(self) -> None:
                self.released = False

            def acquire(self, *, timeout: float) -> bool:
                self.asserted_timeout = timeout
                return True

            def release(self) -> None:
                self.released = True

        session_id = self.manager.open_session(
            _context("deadline-crossing-lock", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        session = self.manager._sessions[session_id]
        lock = DeadlineCrossingLock()
        session.invoke_lock = lock  # type: ignore[assignment]

        with (
            patch(
                "anki_builder_app.anki_runtime.manager.time.monotonic",
                side_effect=(0.0, 1.0),
            ),
            self.assertRaisesRegex(
                AnkiRuntimeUnavailableError,
                "deadline elapsed before execution",
            ),
        ):
            _acquire_invoke_lock(session, deadline_monotonic=1.0)

        self.assertEqual(lock.asserted_timeout, 1.0)
        self.assertTrue(lock.released)
        session.invoke_lock = threading.Lock()
        self.manager.close_session(session_id)

    def test_active_session_is_rejected_after_runtime_quarantine(self) -> None:
        session_id = self.manager.open_session(
            _context("quarantined-active", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        self.manager._quarantine_runtime("runtime-a", reason="unsafe sync state")

        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "unsafe sync state",
        ):
            self.manager.invoke(
                session_id,
                "version",
                None,
                timeout_seconds=1,
            )

        self.manager.close_session(session_id)

    def test_sync_lock_wait_returns_typed_deadline_without_starting_job(self) -> None:
        session_id = self.manager.open_session(
            _context("sync-lock-timeout", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        session = self.manager._sessions[session_id]
        client = self.factories.clients["http://anki-a:8765"]
        before_timeout = list(client.calls)
        session.invoke_lock.acquire()
        try:
            with self.assertRaises(AnkiSyncError) as raised:
                self.manager.sync(
                    session_id,
                    AnkiSyncMode.COLLECTION,
                    timeout_seconds=0.01,
                )
        finally:
            session.invoke_lock.release()

        self.assertEqual(
            raised.exception.code,
            AnkiSyncErrorCode.DEADLINE_EXCEEDED,
        )
        self.assertTrue(raised.exception.retryable)
        time.sleep(0.02)
        self.assertEqual(client.calls, before_timeout)
        self.manager.close_session(session_id)

    def test_sync_and_invoke_deadlines_must_be_positive_and_finite(self) -> None:
        for timeout in (0.0, -1.0, float("inf"), float("nan")):
            with (
                self.subTest(sync_timeout=timeout),
                self.assertRaisesRegex(
                    ValueError,
                    "sync timeout",
                ),
            ):
                self.manager.sync(
                    "missing",
                    AnkiSyncMode.COLLECTION,
                    timeout_seconds=timeout,
                )

        session_id = self.manager.open_session(
            _context("invalid-invoke-timeout", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        for timeout in (0.0, float("nan")):
            with (
                self.subTest(invoke_timeout=timeout),
                self.assertRaisesRegex(
                    ValueError,
                    "invocation timeout",
                ),
            ):
                self.manager.invoke(
                    session_id,
                    "version",
                    None,
                    timeout_seconds=timeout,
                )
        with self.assertRaisesRegex(ValueError, "invocation deadline"):
            self.manager.invoke(
                session_id,
                "version",
                None,
                timeout_seconds=None,
                deadline_monotonic=float("inf"),
            )
        self.manager.close_session(session_id)

    def test_current_sync_snapshot_parser_rejects_invalid_identity(self) -> None:
        invalid_snapshots: tuple[tuple[object, str], ...] = (
            ([], "invalid current sync snapshot"),
            ({}, "invalid current sync job id"),
            ({"job_id": "job-1"}, "invalid current sync operation"),
            (
                {"job_id": "job-1", "operation": "unknown"},
                "unknown current sync operation",
            ),
        )

        for snapshot, message in invalid_snapshots:
            with (
                self.subTest(snapshot=snapshot),
                self.assertRaisesRegex(AnkiRuntimeUnavailableError, message),
            ):
                _parse_current_sync_snapshot(snapshot)

    def test_sync_snapshot_parser_rejects_malformed_state_shapes(self) -> None:
        valid_error: dict[str, object] = {
            "code": "collection_sync_failed",
            "message": "failed",
        }
        invalid_snapshots = (
            (
                _sync_snapshot("other", "collection", "collection"),
                "mismatched sync snapshot",
            ),
            (
                _sync_snapshot("job-1", "collection", "unknown"),
                "invalid sync phase",
            ),
            (
                {
                    **_sync_snapshot("job-1", "collection", "collection"),
                    "terminal": None,
                },
                "invalid sync terminal flag",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "collection",
                    result=1,  # type: ignore[arg-type]
                ),
                "invalid sync result",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "collection",
                    error="failed",  # type: ignore[arg-type]
                ),
                "invalid sync error",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "failed",
                    terminal=True,
                    error={"code": 1, "message": "failed"},
                ),
                "invalid sync error",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "failed",
                    terminal=True,
                    error={"code": "unknown", "message": "failed"},
                ),
                "unknown sync error code",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "failed",
                    terminal=True,
                    error={"code": "collection_sync_failed", "message": " "},
                ),
                "empty sync error",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "complete",
                    terminal=True,
                ),
                "inconsistent completed sync snapshot",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "failed",
                    terminal=True,
                    result={"mode": "normal", "sync_output": {}},
                    error=valid_error,
                ),
                "inconsistent failed sync snapshot",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "collection",
                    terminal=True,
                ),
                "nonterminal sync phase as terminal",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "complete",
                    result={"mode": "normal", "sync_output": {}},
                ),
                "inconsistent nonterminal sync snapshot",
            ),
        )

        for snapshot, message in invalid_snapshots:
            with (
                self.subTest(snapshot=snapshot),
                self.assertRaisesRegex(AnkiRuntimeUnavailableError, message),
            ):
                _parse_sync_snapshot(
                    snapshot,
                    job_id="job-1",
                    expected_mode=AnkiSyncMode.COLLECTION,
                )

    def test_terminal_sync_result_rejects_nonterminal_snapshot(self) -> None:
        snapshot = _parse_sync_snapshot(
            _sync_snapshot("job-1", "collection", "collection"),
            job_id="job-1",
            expected_mode=AnkiSyncMode.COLLECTION,
        )

        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "invalid terminal sync state",
        ):
            _terminal_sync_result(snapshot, AnkiSyncMode.COLLECTION)

    def test_recovery_sync_proofs_require_download_only_terminal_evidence(
        self,
    ) -> None:
        cases = (
            (
                AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
                {
                    **_collection_sync_output(),
                    "upload": True,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
                {
                    **_collection_sync_output(),
                    "unexpected": True,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
                {
                    key: value
                    for key, value in _collection_sync_output().items()
                    if key != "full_download_completed"
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "local_media_empty_before_sync": True,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "media_download_completed": False,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "unexpected": True,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "media_upload_request_count": 1,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "local_pending_upload_count": 1,
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "media_transport_transcript_sha256": "not-a-digest",
                },
            ),
            (
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                {
                    **_media_sync_output(),
                    "terminal_media_progress": {"checked": "done"},
                },
            ),
        )

        for mode, sync_output in cases:
            with (
                self.subTest(mode=mode, sync_output=sync_output),
                self.assertRaisesRegex(
                    AnkiRuntimeUnavailableError,
                    "invalid completed sync result",
                ),
            ):
                _parse_sync_snapshot(
                    _sync_snapshot(
                        "job-1",
                        mode.value,
                        "complete",
                        terminal=True,
                        result={
                            "mode": mode.value,
                            "sync_output": sync_output,
                        },
                    ),
                    job_id="job-1",
                    expected_mode=mode,
                )

        resumed = _parse_sync_snapshot(
            _sync_snapshot(
                "job-resumed-media",
                AnkiSyncMode.SERVER_DOWNLOAD_MEDIA.value,
                "complete",
                terminal=True,
                result={
                    "mode": AnkiSyncMode.SERVER_DOWNLOAD_MEDIA.value,
                    "sync_output": _media_sync_output(reset_local_media=False),
                },
            ),
            job_id="job-resumed-media",
            expected_mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
        )
        self.assertTrue(resumed.terminal)

    def test_sync_snapshot_parser_rejects_cross_mode_and_gateway_owned_states(
        self,
    ) -> None:
        invalid_snapshots = (
            (
                _sync_snapshot("job-1", "collection", "media"),
                "phase that does not match",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "complete",
                    terminal=True,
                    result={"mode": "full_download", "sync_output": {}},
                ),
                "invalid completed sync result",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "complete",
                    terminal=True,
                    result={"mode": "full_upload", "sync_output": {}},
                ),
                "invalid completed sync result",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "cancelled",
                    terminal=True,
                    error={
                        "code": "collection_sync_failed",
                        "message": "wrong code",
                    },
                ),
                "mismatched terminal sync error",
            ),
            (
                _sync_snapshot(
                    "job-1",
                    "collection",
                    "failed",
                    terminal=True,
                    error={
                        "code": "abort_failed",
                        "message": "gateway-only code",
                    },
                ),
                "gateway-owned sync error code",
            ),
        )

        for snapshot, message in invalid_snapshots:
            with (
                self.subTest(snapshot=snapshot),
                self.assertRaisesRegex(
                    AnkiRuntimeUnavailableError,
                    message,
                ),
            ):
                _parse_sync_snapshot(
                    snapshot,
                    job_id="job-1",
                    expected_mode=AnkiSyncMode.COLLECTION,
                )

    def test_sync_snapshot_parser_rejects_retired_full_upload_phase(self) -> None:
        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "invalid sync phase",
        ):
            _parse_sync_snapshot(
                _sync_snapshot("job-1", "full_download", "full_upload"),
                job_id="job-1",
                expected_mode=AnkiSyncMode.FULL_DOWNLOAD,
            )

    def test_current_sync_parser_rejects_retired_full_upload_operation(self) -> None:
        with self.assertRaisesRegex(
            AnkiRuntimeUnavailableError,
            "unknown current sync operation",
        ):
            _parse_current_sync_snapshot(
                _sync_snapshot("job-1", "full_upload", "collection"),
            )

    def test_waiter_acquires_lane_after_first_session_closes(self) -> None:
        first = self.manager.open_session(
            _context("first", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        acquired: list[str] = []

        def wait_for_lane() -> None:
            acquired.append(
                self.manager.open_session(
                    _context("second", "runtime-a"),
                    queue_timeout_seconds=0.5,
                )
            )

        thread = threading.Thread(target=wait_for_lane)
        thread.start()
        time.sleep(0.03)
        self.manager.close_session(first)
        thread.join(timeout=1.0)

        self.assertFalse(thread.is_alive())
        self.assertEqual(len(acquired), 1)
        self.manager.close_session(acquired[0])

    def test_serializes_1_5_and_20_users_on_one_runtime(self) -> None:
        for user_count in (1, 5, 20):
            with self.subTest(user_count=user_count):
                barrier = threading.Barrier(user_count)
                state_lock = threading.Lock()
                active_owners = 0
                max_active_owners = 0
                completed: list[int] = []
                failures: list[BaseException] = []

                def use_runtime(
                    index: int,
                    barrier: threading.Barrier = barrier,
                    user_count: int = user_count,
                    state_lock: threading.Lock = state_lock,
                    completed: list[int] = completed,
                    failures: list[BaseException] = failures,
                ) -> None:
                    nonlocal active_owners, max_active_owners
                    try:
                        barrier.wait(timeout=2)
                        session_id = self.manager.open_session(
                            _context(f"load-{user_count}-{index}", "runtime-a"),
                            queue_timeout_seconds=2,
                        )
                        with state_lock:
                            active_owners += 1
                            max_active_owners = max(
                                max_active_owners,
                                active_owners,
                            )
                        self.manager.invoke(
                            session_id,
                            "version",
                            None,
                            timeout_seconds=None,
                        )
                        time.sleep(0.002)
                        with state_lock:
                            active_owners -= 1
                        self.manager.close_session(session_id)
                        completed.append(index)
                    except BaseException as exc:
                        failures.append(exc)

                threads = [
                    threading.Thread(target=use_runtime, args=(index,))
                    for index in range(user_count)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=5)

                self.assertEqual(failures, [])
                self.assertEqual(len(completed), user_count)
                self.assertEqual(max_active_owners, 1)
                self.assertTrue(all(not thread.is_alive() for thread in threads))

    def test_serializes_concurrent_invocations_within_one_session(self) -> None:
        session_id = self.manager.open_session(
            _context("shared-session", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        original_invoke = client.invoke
        barrier = threading.Barrier(5)
        state_lock = threading.Lock()
        active_invocations = 0
        max_active_invocations = 0
        failures: list[BaseException] = []

        def slow_invoke(action, params=None, **kwargs):
            nonlocal active_invocations, max_active_invocations
            if action != "version":
                return original_invoke(action, params, **kwargs)
            with state_lock:
                active_invocations += 1
                max_active_invocations = max(
                    max_active_invocations,
                    active_invocations,
                )
            try:
                time.sleep(0.01)
                return original_invoke(action, params, **kwargs)
            finally:
                with state_lock:
                    active_invocations -= 1

        client.invoke = slow_invoke

        def invoke() -> None:
            try:
                barrier.wait(timeout=1)
                self.manager.invoke(
                    session_id,
                    "version",
                    None,
                    timeout_seconds=None,
                )
            except BaseException as exc:
                failures.append(exc)

        threads = [threading.Thread(target=invoke) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=1)

        self.assertEqual(failures, [])
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(max_active_invocations, 1)
        self.manager.close_session(session_id)

    def test_expired_session_is_unloaded_and_its_token_is_rejected(self) -> None:
        session_id = self.manager.open_session(
            _context("one", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        session = self.manager._sessions[session_id]
        session.last_used_monotonic -= self.manager.idle_timeout_seconds + 1

        self.assertEqual(self.manager.expire_abandoned_sessions(), (session_id,))
        with self.assertRaises(AnkiRuntimeUnavailableError):
            self.manager.invoke(session_id, "version", None, timeout_seconds=None)

    def test_close_defers_until_last_in_flight_operation_releases_ownership(
        self,
    ) -> None:
        session_id = self.manager.open_session(
            _context(
                "deferred-close",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        original_invoke = client.invoke
        invoke_started = threading.Event()
        release_invoke = threading.Event()
        unload_started = threading.Event()
        release_unload = threading.Event()
        failures: list[BaseException] = []

        def blocked_invoke(action, params=None, **kwargs):
            if action == "addNotes":
                invoke_started.set()
                release_invoke.wait(timeout=2)
            elif action == "ankiBuilderUnloadToIdle":
                unload_started.set()
                release_unload.wait(timeout=2)
            return original_invoke(action, params, **kwargs)

        client.invoke = blocked_invoke  # type: ignore[method-assign]

        def invoke_admitted_work() -> None:
            try:
                self.manager.invoke(
                    session_id,
                    "addNotes",
                    {"notes": []},
                    timeout_seconds=2,
                )
            except BaseException as exc:
                failures.append(exc)

        worker = threading.Thread(target=invoke_admitted_work)
        worker.start()
        self.assertTrue(invoke_started.wait(timeout=1))

        self.assertEqual(
            self.manager.close_session(session_id),
            AnkiSessionCloseResult.PENDING,
        )
        self.assertEqual(
            self.manager.close_session(session_id),
            AnkiSessionCloseResult.PENDING,
        )
        with self.assertRaisesRegex(AnkiRuntimeUnavailableError, "closing"):
            self.manager.invoke(
                session_id,
                "version",
                None,
                timeout_seconds=0.1,
            )

        release_invoke.set()
        self.assertTrue(unload_started.wait(timeout=1))
        self.assertEqual(self.manager.drain_status()["active_operations"], 1)
        self.assertEqual(self.manager.drain_status()["open_sessions"], 1)

        release_unload.set()
        worker.join(timeout=1)

        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(self.manager.drain_status()["active_operations"], 0)
        self.assertEqual(self.manager.drain_status()["open_sessions"], 0)
        self.assertEqual(
            self.manager.close_session(session_id),
            AnkiSessionCloseResult.MISSING,
        )
        replacement = self.manager.open_session(
            _context("after-deferred-close", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(replacement)

    def test_deferred_cleanup_failure_does_not_mask_workload_failure(self) -> None:
        session_id = self.manager.open_session(
            _context(
                "deferred-close-failures",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        original_invoke = client.invoke
        invoke_started = threading.Event()
        release_invoke = threading.Event()
        failures: list[BaseException] = []
        client.failures["ankiBuilderUnloadToIdle"] = [
            _anki_failure("ankiBuilderUnloadToIdle", retryable=False)
        ]

        def failing_invoke(action, params=None, **kwargs):
            if action == "addNotes":
                invoke_started.set()
                release_invoke.wait(timeout=2)
                raise RuntimeError("workload failed")
            return original_invoke(action, params, **kwargs)

        client.invoke = failing_invoke  # type: ignore[method-assign]

        def invoke_admitted_work() -> None:
            try:
                self.manager.invoke(
                    session_id,
                    "addNotes",
                    {"notes": []},
                    timeout_seconds=2,
                )
            except BaseException as exc:
                failures.append(exc)

        worker = threading.Thread(target=invoke_admitted_work)
        worker.start()
        self.assertTrue(invoke_started.wait(timeout=1))
        self.assertEqual(
            self.manager.close_session(session_id),
            AnkiSessionCloseResult.PENDING,
        )

        with self.assertLogs(
            "anki_builder_app.anki_runtime.manager",
            level="WARNING",
        ) as logged:
            release_invoke.set()
            worker.join(timeout=1)

        self.assertFalse(worker.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], RuntimeError)
        self.assertEqual(str(failures[0]), "workload failed")
        self.assertTrue(
            any(
                "Deferred Anki runtime session cleanup failed" in line
                for line in logged.output
            )
        )
        replacement = self.manager.open_session(
            _context("after-deferred-cleanup-failure", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(replacement)

    def test_reaper_isolates_one_session_cleanup_failure(self) -> None:
        failing = self.manager.open_session(
            _context(
                "reaper-failing",
                "runtime-a",
                profile_name="AnkiBuilderUser-123",
            ),
            queue_timeout_seconds=0.1,
        )
        succeeding = self.manager.open_session(
            _context("reaper-succeeding", "runtime-b"),
            queue_timeout_seconds=0.1,
        )
        client = self.factories.clients["http://anki-a:8765"]
        client.failures["ankiBuilderUnloadToIdle"] = [
            _anki_failure("ankiBuilderUnloadToIdle", retryable=False)
        ]
        self.manager._sessions[failing].last_used_monotonic -= (
            self.manager.idle_timeout_seconds + 1
        )
        self.manager._sessions[succeeding].last_used_monotonic -= (
            self.manager.idle_timeout_seconds + 1
        )

        with self.assertLogs(
            "anki_builder_app.anki_runtime.manager",
            level="WARNING",
        ) as logged:
            expired = self.manager.expire_abandoned_sessions()

        self.assertEqual(expired, (succeeding,))
        self.assertTrue(
            any(
                "Anki abandoned-session cleanup failed" in line
                for line in logged.output
            )
        )
        first_replacement = self.manager.open_session(
            _context("after-failed-reaping", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        second_replacement = self.manager.open_session(
            _context("after-successful-reaping", "runtime-b"),
            queue_timeout_seconds=0.1,
        )
        self.manager.close_session(first_replacement)
        self.manager.close_session(second_replacement)

    def test_process_loss_expiry_releases_lane_to_waiter(self) -> None:
        abandoned = self.manager.open_session(
            _context("abandoned", "runtime-a"),
            queue_timeout_seconds=0.1,
        )
        acquired: list[str] = []

        waiter = threading.Thread(
            target=lambda: acquired.append(
                self.manager.open_session(
                    _context("replacement", "runtime-a"),
                    queue_timeout_seconds=0.5,
                )
            )
        )
        waiter.start()
        deadline = time.monotonic() + 0.5
        while (
            not self.manager._lanes["runtime-a"].waiters and time.monotonic() < deadline
        ):
            time.sleep(0.001)
        self.assertTrue(self.manager._lanes["runtime-a"].waiters)
        session = self.manager._sessions[abandoned]
        session.last_used_monotonic -= self.manager.idle_timeout_seconds + 1

        self.assertEqual(self.manager.expire_abandoned_sessions(), (abandoned,))
        waiter.join(timeout=1)

        self.assertFalse(waiter.is_alive())
        self.assertEqual(len(acquired), 1)
        self.manager.close_session(acquired[0])


def _runtime(runtime_id: str, url: str) -> AnkiRuntime:
    return AnkiRuntime(
        runtime_id=runtime_id,
        display_name=runtime_id,
        anki_connect_url=url,
        enabled=True,
        created_at="",
        updated_at="",
    )


def _anki_failure(action: str, *, retryable: bool) -> AnkiConnectError:
    return AnkiConnectError(
        action=action,
        kind=(
            ExternalCallFailureKind.UNAVAILABLE
            if retryable
            else ExternalCallFailureKind.REJECTED
        ),
        message="transient connection reset" if retryable else "rejected",
        retryable=retryable,
    )


def _context(
    operation_id: str,
    runtime_id: str,
    *,
    profile_name: str | None = None,
    access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL,
) -> AnkiOperationContext:
    account_id = "account-1" if profile_name is not None else None
    return AnkiOperationContext(
        operation_id=operation_id,
        operation_name="test",
        runtime_id=runtime_id,
        profile_name=profile_name,
        account_id=account_id,
        app_user_id=1,
        actor_user_id=123,
        profile_id="profile-a" if account_id is not None else None,
        priority=AnkiOperationPriority.INTERACTIVE,
        access_mode=access_mode,
    )


def _recovery_authorization(
    context: AnkiOperationContext,
) -> AnkiRecoveryDestinationAuthorization:
    assert context.app_user_id is not None
    assert context.account_id is not None
    assert context.profile_name is not None
    assert context.profile_id is not None
    assert context.maintenance_owner is not None
    return AnkiRecoveryDestinationAuthorization(
        schema_version=2,
        app_user_id=context.app_user_id,
        operation_id=context.operation_id,
        maintenance_owner=context.maintenance_owner,
        account_id=context.account_id,
        source_runtime_id="runtime-a",
        destination_runtime_id=context.runtime_id,
        profile_name=context.profile_name,
        target_id=context.profile_id,
        phase="authorized",
    )


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def monotonic(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds


def _collection_sync_output() -> dict[str, object]:
    return {
        "collection_blocked_upload_request_count": 0,
        "collection_download_request_count": 1,
        "collection_transport_transcript_sha256": "0" * 64,
        "collection_upload_request_count": 0,
        "download_only_transport": "loopback-collection-route-allowlist-v1",
        "full_download_completed": True,
        "ordinary_sync": False,
        "upload": False,
    }


def _media_sync_output(
    *,
    reset_local_media: bool = False,
) -> dict[str, object]:
    return {
        "download_only_transport": "loopback-media-route-allowlist-v1",
        "local_media_empty_before_sync": reset_local_media,
        "local_media_reset": reset_local_media,
        "local_pending_upload_count": 0,
        "media_begin_request_count": 1,
        "media_blocked_upload_request_count": 0,
        "media_changes_request_count": 1,
        "media_download_completed": True,
        "media_download_request_count": 0,
        "media_sanity_request_count": 0,
        "media_transport_transcript_sha256": "b" * 64,
        "media_upload_request_count": 0,
        "ordinary_sync": False,
        "terminal_media_progress": {
            "added": "",
            "checked": "",
            "removed": "",
        },
        "upload": False,
    }


def _sync_snapshot(
    job_id: str,
    operation: str,
    phase: str,
    *,
    terminal: bool = False,
    result: dict[str, object] | None = None,
    error: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "job_id": job_id,
        "operation": operation,
        "phase": phase,
        "terminal": terminal,
        "result": result,
        "error": error,
    }


if __name__ == "__main__":
    unittest.main()
