"""Tests for physical and metadata study-target lifecycle management."""

from __future__ import annotations

from tests.helpers.canonical_users import (
    CanonicalUserAdapters,
    canonical_user_adapters,
)
from tests.helpers.audit_events import read_persisted_audit_events

import tempfile
import unittest
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from pathlib import Path

from anki_builder_app.observability.audit_store import SqliteAuditEventStore
from anki_builder_app.configuration.paths import RuntimePathConfig
from anki_builder_app.deck_content.note_types import (
    default_anki_note_type_registry,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    armed_mutation,
)
from anki_builder_app.deck_content.templates import (
    CardTemplateRegistry,
    ChineseVocabTemplate,
    JapaneseVocabTemplate,
)
from anki_builder_app.libs.anki_connect.fake_client import FakeAnkiConnectClient
from anki_builder_app.study_targets.lifecycle import (
    StudyTargetLifecycleService,
)
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)
from anki_builder_app.study_targets.filesystem import (
    FilesystemStudyTargetRuntimeCleanup,
)
from anki_builder_app.study_targets.ports import StudyTargetRuntimeCleanup
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.user_sync.models import AnkiUserSyncWorkKind
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
)
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
    SqliteCanonicalUnitOfWorkFactory,
)


class StudyTargetLifecycleTests(unittest.TestCase):
    """Verify targets and physical Anki resources change together."""

    def test_create_provisions_then_persists_defaults_and_selects(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, gateway, audit_path = _service(Path(temp_dir))
            _register(users, 123)

            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Chinese Study",
                language_pack_id="chinese",
                deck_name="Chinese::Study",
                lookup_deck_name="Chinese",
                guild_id=456,
                channel_id=789,
            )

            stored = service.profiles.profile_by_id(profile.profile_id)
            selected = service.profiles.selected_profile_for_user(123)
            event = read_persisted_audit_events(
                audit_path,
                event_type="study_target.created",
                limit=1,
            )[0]

        self.assertEqual(profile.profile_id, "discord-123-chinese-study")
        self.assertEqual(stored, profile)
        self.assertEqual(profile.example_difficulty, "beginner")
        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, profile.profile_id)
        self.assertTrue(stored.is_default)
        self.assertEqual(
            [
                params["deck"]
                for action, params in gateway.client.calls
                if action == "createDeck"
            ],
            ["Chinese::Study", "Chinese"],
        )
        self.assertEqual(gateway.contexts[0].profile_id, None)
        self.assertEqual(gateway.contexts[0].profile_name, "AnkiBuilderUser-123")
        self.assertEqual(
            gateway.contexts[0].profile_sync_state,
            {"hostNum": 2, "syncKey": "test-key"},
        )
        self.assertEqual(event.event_type, "study_target.created")
        self.assertEqual(event.guild_id, 456)
        self.assertTrue(event.details["anki_resources_provisioned"])

    def test_create_uses_injected_language_defaults(self) -> None:
        configured_defaults = LanguageProfileDefaults(
            language_pack_id="chinese",
            card_template_id="chinese-vocab-v1",
            source_language="fr",
            target_language="zh-Hant",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Chinese",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, gateway, _audit_path = _service(
                Path(temp_dir),
                target_defaults=StudyTargetDefaults(
                    {"chinese": configured_defaults}
                ),
            )
            _register(users, 123)

            profile = service.create_owned_target(
                discord_user_id=123,
                display_name=" ",
                language_pack_id=" CHINESE ",
                target_id="configured-chinese",
            )

        self.assertEqual(profile.display_name, "Configured Chinese")
        self.assertEqual(profile.deck_name, "Configured Deck")
        self.assertEqual(profile.model_name, "Configured Model")
        self.assertEqual(profile.source_language, "fr")
        self.assertEqual(profile.target_language, "zh-Hant")
        self.assertEqual(profile.example_difficulty, "beginner")
        self.assertIn(
            ("createDeck", {"deck": "Configured Deck"}),
            gateway.client.calls,
        )

    def test_create_does_not_persist_or_select_when_provisioning_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            client = FailingCreateDeckClient()
            service, users, _gateway, audit_path = _service(
                Path(temp_dir),
                client=client,
            )
            _register(users, 123)

            with self.assertRaisesRegex(RuntimeError, "cannot create deck"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Broken",
                    language_pack_id="chinese",
                )

            stored = service.profiles.profile_by_id("discord-123-broken")
            selected = service.profiles.selected_profile_for_user(123)
            events = read_persisted_audit_events(
                audit_path,
                event_type="study_target.create_failed",
            )

        self.assertIsNone(stored)
        self.assertIsNone(selected)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "study_target.create_failed")
        self.assertEqual(events[0].actor_user_id, 123)
        self.assertEqual(events[0].details["error_type"], "RuntimeError")

    def test_create_requires_registration_and_the_assigned_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, _gateway, _audit_path = _service(Path(temp_dir))
            with self.assertRaisesRegex(LookupError, "Complete Anki setup"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Chinese",
                    language_pack_id="chinese",
                )
            users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
                "Unregistered",
            )

            with self.assertRaisesRegex(PermissionError, "Complete Anki setup"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Chinese",
                    language_pack_id="chinese",
                )

            _register(users, 123)
            with self.assertRaisesRegex(PermissionError, "runtime assigned"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Chinese",
                    language_pack_id="chinese",
                    requested_runtime_id="other",
                )

            with self.assertRaisesRegex(ValueError, "target id must contain"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Chinese",
                    language_pack_id="chinese",
                    target_id="../invalid",
                )

    def test_create_first_target_can_unblock_pending_account_or_media_sync(
        self,
    ) -> None:
        for work_kind in (
            AnkiUserSyncWorkKind.ACCOUNT,
            AnkiUserSyncWorkKind.MEDIA,
        ):
            with self.subTest(work_kind=work_kind):
                with tempfile.TemporaryDirectory() as temp_dir:
                    service, users, _gateway, _audit_path = _service(
                        Path(temp_dir)
                    )
                    _register(users, 123)
                    app_user = users.identities.user_for_identity(
                        DISCORD_IDENTITY_PROVIDER,
                        "123",
                    )
                    if app_user is None:
                        raise AssertionError(
                            "registered app user was not persisted"
                        )
                    with service.unit_of_work.open() as work:
                        queued = work.sync_queue.enqueue(
                            app_user_id=app_user.id,
                            work_kind=work_kind,
                        )

                    profile = service.create_owned_target(
                        discord_user_id=123,
                        display_name="First Target",
                        language_pack_id="chinese",
                        target_id="first-target",
                    )

                    with service.unit_of_work.open() as work:
                        jobs = {
                            job.id: job for job in work.sync_queue.list_jobs()
                        }

                self.assertEqual(profile.profile_id, "first-target")
                self.assertEqual(jobs[queued.id].status, "pending")

    def test_create_rejects_duplicate_and_foreign_target_ids(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, _gateway, _audit_path = _service(Path(temp_dir))
            _register(users, 123)
            _register(users, 999)
            service.create_owned_target(
                discord_user_id=123,
                display_name="First",
                language_pack_id="chinese",
                target_id="shared-id",
            )

            with self.assertRaisesRegex(ValueError, "already exists"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Duplicate",
                    language_pack_id="chinese",
                    target_id="shared-id",
                )
            with self.assertRaisesRegex(PermissionError, "not owned"):
                service.create_owned_target(
                    discord_user_id=999,
                    display_name="Foreign",
                    language_pack_id="chinese",
                    target_id="shared-id",
                )

    def test_save_updates_an_owned_target_after_provisioning(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, gateway, audit_path = _service(Path(temp_dir))
            _register(users, 123)
            service.create_owned_target(
                discord_user_id=123,
                display_name="First",
                language_pack_id="japanese",
                target_id="web-123-japanese",
            )

            updated = service.save_owned_target(
                discord_user_id=123,
                display_name="Updated",
                language_pack_id="japanese",
                deck_name="Japanese::Updated",
                model_name="Japanese JSON Vocab",
                target_id="web-123-japanese",
                requested_runtime_id="primary",
            )
            event = read_persisted_audit_events(
                audit_path,
                event_type="study_target.saved",
                limit=1,
            )[0]

        self.assertEqual(updated.display_name, "Updated")
        self.assertEqual(updated.deck_name, "Japanese::Updated")
        self.assertEqual(updated.example_difficulty, "advanced")
        self.assertIn(
            ("createDeck", {"deck": "Japanese::Updated"}),
            gateway.client.calls,
        )
        self.assertEqual(event.event_type, "study_target.saved")
        self.assertTrue(event.details["updated_existing"])

    def test_save_rejects_armed_mutation_after_physical_provisioning(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, gateway, _audit_path = _service(Path(temp_dir))
            _register(users, 123)
            original = service.create_owned_target(
                discord_user_id=123,
                display_name="Original",
                language_pack_id="chinese",
                target_id="armed-save",
            )
            app_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
            )
            if app_user is None:
                raise AssertionError("registered app user was not persisted")
            with service.unit_of_work.open() as work:
                work.mutation_outcomes.arm(
                    armed_mutation(
                        MutationIdentity("armed-before-target-save"),
                        pre_sync=PreWriteSyncOutcome(
                            PreWriteSyncState.SYNCHRONIZED
                        ),
                    ),
                    app_user_id=app_user.id,
                    operation_name="test_target_save",
                )
            calls_before_save = len(gateway.client.calls)

            with self.assertRaisesRegex(ValueError, "mutation is unresolved"):
                service.save_owned_target(
                    discord_user_id=123,
                    display_name="Must Not Persist",
                    language_pack_id="chinese",
                    deck_name="Chinese::Provisioned Only",
                    target_id=original.profile_id,
                )

            retained = service.profiles.profile_by_id(original.profile_id)

        self.assertEqual(retained, original)
        self.assertGreater(len(gateway.client.calls), calls_before_save)

    def test_create_rejects_recovery_aba_after_provisioning(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, gateway, _audit_path = _service(Path(temp_dir))
            _register(users, 123)
            app_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
            )
            if app_user is None:
                raise AssertionError("registered app user was not persisted")
            account = users.accounts.account_for_user(app_user.id)
            if account is None:
                raise AssertionError("registered account was not persisted")

            def attempt_recovery_round_trip() -> None:
                current = users.accounts.account_by_id(account.account_id)
                if current is None:
                    raise AssertionError("registered account disappeared")
                maintenance = replace(
                    current,
                    registration_status="maintenance",
                    sync_status="maintenance",
                )
                users.accounts.upsert_account(maintenance)
                # Recovery cannot finish and republish the account until it
                # acquires the physical lane held by target provisioning.
                if gateway.active_session_count == 0:
                    users.accounts.upsert_account(
                        replace(
                            maintenance,
                            registration_status="registered",
                            sync_status="succeeded",
                        )
                    )

            service = replace(
                service,
                unit_of_work=BeforeNextUnitOfWorkFactory(
                    service.unit_of_work,
                    attempt_recovery_round_trip,
                ),
            )

            with self.assertRaisesRegex(PermissionError, "account changed"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Provisioned But Fenced",
                    language_pack_id="chinese",
                    target_id="maintenance-race",
                )

            stored = service.profiles.profile_by_id("maintenance-race")

        self.assertIsNone(stored)
        self.assertTrue(gateway.client.calls)

    def test_create_rejects_sync_credentials_changed_before_publish(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, gateway, _audit_path = _service(Path(temp_dir))
            _register(users, 123)
            app_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
            )
            if app_user is None:
                raise AssertionError("registered app user was not persisted")
            account = users.accounts.account_for_user(app_user.id)
            if account is None:
                raise AssertionError("registered account was not persisted")

            def rotate_sync_credentials() -> None:
                users.accounts.upsert_account(
                    replace(
                        account,
                        registration_payload_json=(
                            '{"hostNum":3,"syncKey":"rotated-key"}'
                        ),
                    )
                )

            service = replace(
                service,
                unit_of_work=BeforeNextUnitOfWorkFactory(
                    service.unit_of_work,
                    rotate_sync_credentials,
                ),
            )

            with self.assertRaisesRegex(PermissionError, "account changed"):
                service.create_owned_target(
                    discord_user_id=123,
                    display_name="Stale Credentials",
                    language_pack_id="chinese",
                    target_id="credential-race",
                )

            stored = service.profiles.profile_by_id("credential-race")

        self.assertIsNone(stored)
        self.assertTrue(gateway.client.calls)

    def test_delete_reselects_target_cleans_cache_and_retains_anki_deck(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            service, users, gateway, audit_path = _service(root)
            _register(users, 123)
            chinese = service.create_owned_target(
                discord_user_id=123,
                display_name="Chinese",
                language_pack_id="chinese",
                target_id="user-chinese",
            )
            japanese = service.create_owned_target(
                discord_user_id=123,
                display_name="Japanese",
                language_pack_id="japanese",
                target_id="user-japanese",
            )
            chinese_backup = service.create_owned_target(
                discord_user_id=123,
                display_name="Chinese Backup",
                language_pack_id="chinese",
                target_id="user-chinese-backup",
            )
            service.profiles.select_profile_for_user(123, chinese.profile_id)
            runtime_dir = _runtime_paths(root).profile_runtime_dir(
                chinese.profile_id
            )
            runtime_dir.mkdir(parents=True)
            (runtime_dir / "cache.json").write_text("{}", encoding="utf-8")
            calls_before_delete = list(gateway.client.calls)

            result = service.delete_owned_target(
                discord_user_id=123,
                target_id=chinese.profile_id,
            )
            selected = service.profiles.selected_profile_for_user(123)
            deleted = service.profiles.profile_by_id(chinese.profile_id)
            event = read_persisted_audit_events(
                audit_path,
                event_type="study_target.deleted",
                limit=1,
            )[0]

        self.assertEqual(result.profile.profile_id, chinese.profile_id)
        self.assertEqual(result.profile.deck_name, chinese.deck_name)
        self.assertEqual(result.selected_profile, chinese_backup)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, chinese_backup.profile_id)
        self.assertNotEqual(selected.profile_id, japanese.profile_id)
        self.assertIsNone(deleted)
        self.assertFalse(runtime_dir.exists())
        self.assertEqual(gateway.client.calls, calls_before_delete)
        self.assertNotIn(
            "deleteDecks",
            [action for action, _params in gateway.client.calls],
        )
        self.assertTrue(event.details["anki_deck_retained"])
        self.assertEqual(event.details["actor_discord_user_id"], 123)
        self.assertEqual(event.details["owner_discord_user_id"], 123)

    def test_delete_rejects_a_target_owned_by_another_user(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, _gateway, _audit_path = _service(
                Path(temp_dir),
                runtime_cleanup=runtime_cleanup,
            )
            _register(users, 123)
            _register(users, 999)
            with self.assertRaisesRegex(LookupError, "study target not found"):
                service.delete_owned_target(
                    discord_user_id=123,
                    target_id="missing",
                )
            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Private",
                language_pack_id="chinese",
            )

            with self.assertRaisesRegex(PermissionError, "not owned"):
                service.delete_owned_target(
                    discord_user_id=999,
                    target_id=profile.profile_id,
                )
            retained = service.profiles.profile_by_id(profile.profile_id)

        self.assertIsNotNone(retained)
        self.assertEqual(runtime_cleanup.removed_target_ids, [])

    def test_delete_rejects_pending_mutation_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, _gateway, _audit_path = _service(
                Path(temp_dir),
                runtime_cleanup=runtime_cleanup,
            )
            _register(users, 123)
            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Recovery Target",
                language_pack_id="chinese",
                target_id="recovery-target",
            )
            app_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
            )
            if app_user is None:
                raise AssertionError("registered app user was not persisted")
            with service.unit_of_work.open() as work:
                work.sync_queue.enqueue(
                    app_user_id=app_user.id,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                )

            with self.assertRaisesRegex(ValueError, "recovery is pending"):
                service.delete_owned_target(
                    discord_user_id=123,
                    target_id=profile.profile_id,
                )

            retained = service.profiles.profile_by_id(profile.profile_id)

        self.assertEqual(retained, profile)
        self.assertEqual(runtime_cleanup.removed_target_ids, [])

    def test_delete_rejects_an_active_sync_lease(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, _gateway, _audit_path = _service(
                Path(temp_dir),
                runtime_cleanup=runtime_cleanup,
            )
            _register(users, 123)
            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Active Sync Target",
                language_pack_id="chinese",
                target_id="active-sync-target",
            )
            app_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "123",
            )
            if app_user is None:
                raise AssertionError("registered app user was not persisted")
            with service.unit_of_work.open() as work:
                work.sync_queue.enqueue(app_user_id=app_user.id)
            with service.unit_of_work.open() as work:
                claimed = work.sync_queue.claim_next()
            if claimed is None:
                raise AssertionError("sync job was not claimed")

            with self.assertRaisesRegex(ValueError, "synchronization is active"):
                service.delete_owned_target(
                    discord_user_id=123,
                    target_id=profile.profile_id,
                )

            retained = service.profiles.profile_by_id(profile.profile_id)

        self.assertEqual(retained, profile)
        self.assertEqual(runtime_cleanup.removed_target_ids, [])

    def test_delete_last_target_rejects_unfinished_account_and_media_sync(
        self,
    ) -> None:
        for work_kind in (
            AnkiUserSyncWorkKind.ACCOUNT,
            AnkiUserSyncWorkKind.MEDIA,
        ):
            with self.subTest(work_kind=work_kind):
                with tempfile.TemporaryDirectory() as temp_dir:
                    runtime_cleanup = RecordingRuntimeCleanup()
                    service, users, _gateway, _audit_path = _service(
                        Path(temp_dir),
                        runtime_cleanup=runtime_cleanup,
                    )
                    _register(users, 123)
                    profile = service.create_owned_target(
                        discord_user_id=123,
                        display_name="Only Target",
                        language_pack_id="chinese",
                        target_id="only-target",
                    )
                    app_user = users.identities.user_for_identity(
                        DISCORD_IDENTITY_PROVIDER,
                        "123",
                    )
                    if app_user is None:
                        raise AssertionError(
                            "registered app user was not persisted"
                        )
                    with service.unit_of_work.open() as work:
                        queued = work.sync_queue.enqueue(
                            app_user_id=app_user.id,
                            work_kind=work_kind,
                        )

                    with self.assertRaisesRegex(
                        ValueError,
                        "synchronization is pending",
                    ):
                        service.delete_owned_target(
                            discord_user_id=123,
                            target_id=profile.profile_id,
                        )

                    retained = service.profiles.profile_by_id(profile.profile_id)
                    with service.unit_of_work.open() as work:
                        jobs = {
                            job.id: job for job in work.sync_queue.list_jobs()
                        }

                self.assertEqual(retained, profile)
                self.assertEqual(jobs[queued.id].status, "pending")
                self.assertEqual(runtime_cleanup.removed_target_ids, [])

    def test_delete_rechecks_ownership_inside_the_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, _gateway, _audit_path = _service(
                Path(temp_dir),
                runtime_cleanup=runtime_cleanup,
            )
            _register(users, 123)
            _register(users, 999)
            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Racing Target",
                language_pack_id="chinese",
                target_id="racing-target",
            )
            original_target = users.targets.target_by_id(profile.profile_id)
            foreign_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "999",
            )
            if original_target is None or foreign_user is None:
                raise AssertionError("race setup was not persisted")
            foreign_account = users.accounts.account_for_user(foreign_user.id)
            if foreign_account is None:
                raise AssertionError("foreign account was not persisted")

            def recreate_for_foreign_user() -> None:
                users.targets.delete_targets((profile.profile_id,))
                users.targets.upsert_target(
                    replace(
                        original_target,
                        app_user_id=foreign_user.id,
                        anki_account_id=foreign_account.account_id,
                    )
                )

            service = replace(
                service,
                unit_of_work=BeforeNextUnitOfWorkFactory(
                    service.unit_of_work,
                    recreate_for_foreign_user,
                ),
            )

            with self.assertRaises(PermissionError):
                service.delete_owned_target(
                    discord_user_id=123,
                    target_id=profile.profile_id,
                )

            retained = users.targets.target_by_id(profile.profile_id)

        self.assertIsNotNone(retained)
        self.assertEqual(retained.app_user_id, foreign_user.id)
        self.assertEqual(
            retained.anki_account_id,
            foreign_account.account_id,
        )
        self.assertEqual(runtime_cleanup.removed_target_ids, [])

    def test_delete_preserves_a_selection_changed_before_the_transaction(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, _gateway, _audit_path = _service(
                Path(temp_dir),
                runtime_cleanup=runtime_cleanup,
            )
            _register(users, 123)
            target_a = service.create_owned_target(
                discord_user_id=123,
                display_name="Target A",
                language_pack_id="chinese",
                target_id="target-a",
            )
            target_c = service.create_owned_target(
                discord_user_id=123,
                display_name="Target C",
                language_pack_id="chinese",
                target_id="target-c",
            )
            target_b = service.create_owned_target(
                discord_user_id=123,
                display_name="Target B",
                language_pack_id="chinese",
                target_id="target-b",
            )
            service.profiles.select_profile_for_user(123, target_a.profile_id)
            default_profile = (
                service.profiles.default_profile_for_user_language(
                    123,
                    "chinese",
                )
            )
            if default_profile is None:
                raise AssertionError("default target was not persisted")
            self.assertEqual(default_profile.profile_id, target_b.profile_id)
            profiles = service.profiles
            service = replace(
                service,
                unit_of_work=BeforeNextUnitOfWorkFactory(
                    service.unit_of_work,
                    lambda: profiles.select_profile_for_user(
                        123,
                        target_c.profile_id,
                    ),
                ),
            )

            result = service.delete_owned_target(
                discord_user_id=123,
                target_id=target_a.profile_id,
            )

            selected = profiles.selected_profile_for_user(123)
            deleted = profiles.profile_by_id(target_a.profile_id)

        self.assertIsNone(deleted)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, target_c.profile_id)
        self.assertIsNotNone(result.selected_profile)
        self.assertEqual(
            result.selected_profile.profile_id,
            target_c.profile_id,
        )
        self.assertEqual(
            runtime_cleanup.removed_target_ids,
            [target_a.profile_id],
        )

    def test_delete_does_not_clean_runtime_state_when_commit_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, _gateway, _audit_path = _service(
                Path(temp_dir),
                runtime_cleanup=runtime_cleanup,
            )
            unit_of_work = FailingCommitUnitOfWorkFactory(
                service.unit_of_work
            )
            service = replace(service, unit_of_work=unit_of_work)
            _register(users, 123)
            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Chinese",
                language_pack_id="chinese",
            )
            unit_of_work.fail_commits = True

            with self.assertRaisesRegex(RuntimeError, "commit failed"):
                service.delete_owned_target(
                    discord_user_id=123,
                    target_id=profile.profile_id,
                )

            retained = service.profiles.profile_by_id(profile.profile_id)

        self.assertIsNotNone(retained)
        self.assertEqual(runtime_cleanup.removed_target_ids, [])

    def test_admin_delete_records_actor_repairs_owner_selection_and_retains_deck(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime_cleanup = RecordingRuntimeCleanup()
            service, users, gateway, audit_path = _service(
                root,
                runtime_cleanup=runtime_cleanup,
            )
            _register(users, 1)
            _register(users, 123)
            deleted_profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Chinese",
                language_pack_id="chinese",
                target_id="user-chinese",
            )
            replacement = service.create_owned_target(
                discord_user_id=123,
                display_name="Chinese Backup",
                language_pack_id="chinese",
                target_id="user-chinese-backup",
            )
            service.profiles.select_profile_for_user(
                123,
                deleted_profile.profile_id,
            )
            calls_before_delete = list(gateway.client.calls)

            result = service.delete_target_as_admin(
                administrator_discord_user_id=1,
                operator_session="admin-session",
                owner_discord_user_id=123,
                target_id=deleted_profile.profile_id,
            )
            selected = service.profiles.selected_profile_for_user(123)
            removed = service.profiles.profile_by_id(
                deleted_profile.profile_id
            )
            event = read_persisted_audit_events(
                audit_path,
                event_type="study_target.deleted_by_admin",
                limit=1,
            )[0]

        self.assertEqual(
            result.profile.profile_id,
            deleted_profile.profile_id,
        )
        self.assertEqual(result.profile.deck_name, deleted_profile.deck_name)
        self.assertEqual(result.selected_profile, replacement)
        self.assertEqual(selected, replacement)
        self.assertIsNone(removed)
        self.assertEqual(
            runtime_cleanup.removed_target_ids,
            [deleted_profile.profile_id],
        )
        self.assertEqual(gateway.client.calls, calls_before_delete)
        self.assertEqual(event.event_type, "study_target.deleted_by_admin")
        self.assertEqual(event.actor_user_id, 1)
        self.assertEqual(event.details["actor_discord_user_id"], 1)
        self.assertEqual(event.details["owner_discord_user_id"], 123)
        self.assertTrue(event.details["anki_deck_retained"])

    def test_admin_delete_enforces_declared_owner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service, users, _gateway, audit_path = _service(Path(temp_dir))
            _register(users, 1)
            _register(users, 123)
            _register(users, 999)
            profile = service.create_owned_target(
                discord_user_id=123,
                display_name="Private",
                language_pack_id="chinese",
            )

            with self.assertRaisesRegex(PermissionError, "not owned"):
                service.delete_target_as_admin(
                    administrator_discord_user_id=1,
                    operator_session="admin-session",
                    owner_discord_user_id=999,
                    target_id=profile.profile_id,
                )
            retained = service.profiles.profile_by_id(profile.profile_id)
            events = read_persisted_audit_events(
                audit_path,
                event_type="study_target.deleted_by_admin",
            )

        self.assertIsNotNone(retained)
        self.assertEqual(events, ())


class RecordingGateway:
    def __init__(self, client: FakeAnkiConnectClient) -> None:
        self.client = client
        self.contexts = []
        self.active_session_count = 0

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        self.active_session_count += 1
        try:
            yield self.client
        finally:
            self.active_session_count -= 1


class FailingCreateDeckClient(FakeAnkiConnectClient):
    def invoke(self, action, params=None, **kwargs):
        if action == "createDeck":
            raise RuntimeError("cannot create deck")
        return super().invoke(action, params, **kwargs)


class RecordingRuntimeCleanup:
    def __init__(self) -> None:
        self.removed_target_ids: list[str] = []

    def remove_target(self, target_id: str) -> None:
        self.removed_target_ids.append(target_id)


class BeforeNextUnitOfWorkFactory:
    """Run one committed mutation immediately before the next unit of work."""

    def __init__(
        self,
        delegate: CanonicalUnitOfWorkFactory,
        before_open: Callable[[], None],
    ) -> None:
        self.delegate = delegate
        self.before_open: Callable[[], None] | None = before_open

    def open(self) -> AbstractContextManager[CanonicalUnitOfWork]:
        before_open = self.before_open
        self.before_open = None
        if before_open is not None:
            before_open()
        return self.delegate.open()


class FailingCommitUnitOfWorkFactory:
    def __init__(self, delegate) -> None:
        self.delegate = delegate
        self.fail_commits = False

    @contextmanager
    def open(self):
        with self.delegate.open() as work:
            yield work
            if self.fail_commits:
                raise RuntimeError("commit failed")


def _service(
    root: Path,
    *,
    client: FakeAnkiConnectClient | None = None,
    runtime_cleanup: StudyTargetRuntimeCleanup | None = None,
    target_defaults: StudyTargetDefaults | None = None,
) -> tuple[
    StudyTargetLifecycleService,
    CanonicalUserAdapters,
    RecordingGateway,
    Path,
]:
    database_path = root / "profiles.sqlite3"
    users = canonical_user_adapters(database_path)
    profiles = users.profile_repository()
    gateway = RecordingGateway(client or FakeAnkiConnectClient())
    audit = SqliteAuditEventStore(users.database)
    paths = _runtime_paths(root)
    provisioner = StudyTargetProvisioner(
        card_templates=CardTemplateRegistry(
            {
                "chinese-vocab-v1": ChineseVocabTemplate(),
                "japanese-vocab-v1": JapaneseVocabTemplate(),
            }
        ),
        note_types=default_anki_note_type_registry(),
    )
    service = StudyTargetLifecycleService(
        identities=users.identities,
        accounts=users.accounts,
        profiles=profiles,
        unit_of_work=SqliteCanonicalUnitOfWorkFactory(users.database),
        gateway=gateway,
        provisioner=provisioner,
        audit_logger=audit,
        runtime_cleanup=(
            runtime_cleanup
            if runtime_cleanup is not None
            else FilesystemStudyTargetRuntimeCleanup(paths)
        ),
        target_defaults=(
            target_defaults
            if target_defaults is not None
            else default_study_target_defaults()
        ),
    )
    return service, users, gateway, database_path


def _runtime_paths(root: Path) -> RuntimePathConfig:
    return RuntimePathConfig(
        workspace_root=root,
        data_dir=root / "data",
        runtime_root=root / "runtime",
        media_dir=root / "runtime" / "media",
        default_image_map_json=root / "data" / "image_map.json",
    )


def _register(
    users: CanonicalUserAdapters,
    discord_user_id: int,
) -> None:
    app_user = users.identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        f"User {int(discord_user_id)}",
    )
    users.accounts.upsert_account(
        AnkiAccount(
            account_id=f"user-{app_user.id}",
            app_user_id=app_user.id,
            display_label=f"User {int(discord_user_id)}",
            anki_runtime_id="primary",
            anki_profile_name=f"AnkiBuilderUser-{int(discord_user_id)}",
            registration_status="registered",
            sync_status="succeeded",
            last_sync_at="",
            last_sync_error="",
            registration_payload_json='{"hostNum":2,"syncKey":"test-key"}',
            created_at="",
            updated_at="",
        )
    )


if __name__ == "__main__":
    unittest.main()
