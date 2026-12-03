"""Tests for the guarded, resumable study-target clone service."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import base64
from dataclasses import replace
from fnmatch import fnmatch
import hashlib
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from anki_builder_app.administration import study_target_clone as clone_service
from anki_builder_app.administration.errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationNotFoundError,
    AdministrationValidationError,
)
from anki_builder_app.administration.study_target_clone import (
    StudyTargetCloneRequest,
    StudyTargetCloneService,
)
from anki_builder_app.anki_runtime import (
    AnkiOperationAccessMode,
    AnkiOperationContext,
)
from anki_builder_app.libs.anki_connect.models import MediaStoreReceipt
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.models import AnkiUserSyncWorkKind
from anki_builder_app.users import AnkiAccount, AppUser


def _ample_disk_usage(_path: Path) -> SimpleNamespace:
    return SimpleNamespace(free=10 * 1024**3)


class StudyTargetCloneServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = _UserState()
        self.source = _SourceClient()
        self.destination = _DestinationClient()
        self.gateway = _Gateway(self.source, self.destination)
        self.audit = _Audit()
        self.service = StudyTargetCloneService(
            unit_of_work=_UnitOfWorkFactory(self.state),
            gateway=self.gateway,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            operation_root=Path(self.temporary.name),
            batch_size=1,
            disk_usage=_ample_disk_usage,
        )
        self.request = _request()

    def test_preflight_reads_source_without_sync_state_or_write_capability(self) -> None:
        result = self.service.preflight(self.request)

        self.assertEqual(result.source_note_count, 2)
        self.assertEqual(result.source_card_count, 2)
        self.assertEqual(result.source_media_count, 1)
        self.assertEqual(result.clone_note_count, 2)
        self.assertEqual(
            result.required_confirmation,
            self.request.required_apply_confirmation,
        )
        source_contexts = [
            context
            for context in self.gateway.contexts
            if context.profile_name == "Source Profile"
        ]
        self.assertTrue(source_contexts)
        self.assertTrue(
            all(
                context.access_mode is AnkiOperationAccessMode.READ_ONLY
                and context.profile_sync_state is None
                for context in source_contexts
            )
        )
        destination_context = next(
            context
            for context in self.gateway.contexts
            if context.profile_name == "Destination Profile"
        )
        self.assertEqual(
            destination_context.access_mode,
            AnkiOperationAccessMode.READ_ONLY,
        )
        self.assertIsNone(destination_context.profile_sync_state)
        self.assertEqual(self.destination.sync_calls, [])

    def test_source_snapshot_rejects_mutation_fences_after_lane_entry(self) -> None:
        cases = (
            ("active_lease", "synchronization is active"),
            ("unresolved_mutation_users", "unresolved Anki mutation"),
            ("mutation_recovery_users", "mutation recovery is unfinished"),
        )
        for attribute, message in cases:
            with self.subTest(fence=attribute):
                state = _UserState()
                source = _SourceClient()
                gateway = _Gateway(source, _DestinationClient())
                service = StudyTargetCloneService(
                    unit_of_work=_UnitOfWorkFactory(state),  # type: ignore[arg-type]
                    gateway=gateway,  # type: ignore[arg-type]
                    audit=_Audit(),  # type: ignore[arg-type]
                    operation_root=Path(self.temporary.name) / attribute,
                    batch_size=1,
                    disk_usage=_ample_disk_usage,
                )

                def arm_fence(
                    context: AnkiOperationContext,
                    *,
                    current_state: _UserState = state,
                    current_attribute: str = attribute,
                ) -> None:
                    if context.profile_name == "Source Profile":
                        if current_attribute == "active_lease":
                            current_state.active_lease = True
                        else:
                            getattr(current_state, current_attribute).add(4)

                gateway.after_open = arm_fence
                with self.assertRaisesRegex(AdministrationBusyError, message):
                    service.preflight(self.request)

                self.assertEqual(source.actions, [])
                self.assertEqual(state.discarded_mutation_users, [])

    def test_apply_clones_fresh_notes_preserves_selection_and_queues_media(self) -> None:
        request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        result = self.service.apply(request)

        self.assertEqual(result.cloned_note_count, 2)
        self.assertEqual(result.cloned_card_count, 2)
        self.assertTrue(result.target_enabled)
        self.assertTrue(result.destination_collection_synced)
        self.assertTrue(result.media_sync_enqueued)
        self.assertTrue(result.source_verified_unchanged)
        clone = self.state.targets[request.destination_target_id]
        self.assertTrue(clone.enabled)
        self.assertFalse(clone.default_for_language)
        self.assertEqual(clone.app_user_id, 5)
        self.assertEqual(self.state.selections[5], "destination-current")
        self.assertEqual(len(self.destination.notes), 2)
        self.assertEqual(
            {row["fields"]["NoteKey"]["value"] for row in self.destination.notes.values()},
            {"key-one", "key-two"},
        )
        self.assertTrue(
            all(
                str(row["deckName"]).startswith("Canary::Chinese")
                for row in self.destination.notes.values()
            )
        )
        self.assertEqual(len(self.destination.media), 1)
        clone_media_name = next(iter(self.destination.media))
        self.assertTrue(clone_media_name.startswith("anki_clone_"))
        self.assertEqual(self.destination.media[clone_media_name], b"audio-content")
        self.assertEqual(self.destination.sync_calls, [False, False])
        self.assertTrue(
            any(
                context.access_mode is AnkiOperationAccessMode.MAINTENANCE
                for context in self.gateway.contexts
                if context.profile_name == "Destination Profile"
            )
        )
        self.assertEqual(len(self.state.queue), 1)
        self.assertEqual(self.state.queue[0]["work_kind"], AnkiUserSyncWorkKind.MEDIA)
        self.assertEqual(self.source.write_actions, [])

    def test_apply_reconciles_note_committed_before_transport_failure(self) -> None:
        request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.destination.fail_after_first_add = True

        with self.assertRaisesRegex(RuntimeError, "unknown add outcome"):
            self.service.apply(request)

        self.assertEqual(len(self.destination.notes), 1)
        self.assertFalse(self.state.targets[request.destination_target_id].enabled)
        self.destination.fail_after_first_add = False

        result = self.service.apply(request)

        self.assertEqual(result.cloned_note_count, 2)
        self.assertEqual(len(self.destination.notes), 2)
        self.assertEqual(self.destination.add_calls, 2)

    def test_apply_requires_exact_confirmation_before_opening_gateway(self) -> None:
        with self.assertRaises(AdministrationValidationError):
            self.service.apply(self.request)

        self.assertEqual(self.gateway.contexts, [])

    def test_cleanup_refuses_selected_clone_without_mutating_anki(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        self.state.selections[5] = self.request.destination_target_id
        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )
        sync_count = len(self.destination.sync_calls)

        with self.assertRaises(AdministrationConflictError):
            self.service.cleanup(cleanup_request)

        self.assertEqual(len(self.destination.notes), 2)
        self.assertEqual(len(self.destination.sync_calls), sync_count)

    def test_cleanup_deletes_only_clone_namespace_and_preserves_selection(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        self.destination.media["ordinary-user-file.mp3"] = b"keep"
        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )

        result = self.service.cleanup(cleanup_request)

        self.assertEqual(result.deleted_note_count, 2)
        self.assertEqual(result.deleted_media_count, 1)
        self.assertTrue(result.cleanup_completed)
        self.assertEqual(self.destination.notes, {})
        self.assertEqual(self.destination.media, {"ordinary-user-file.mp3": b"keep"})
        self.assertNotIn(self.request.destination_target_id, self.state.targets)
        self.assertEqual(self.state.selections[5], "destination-current")
        self.assertEqual(len(self.state.queue), 2)

    def test_cleanup_rejects_mutation_fences_before_physical_deletion(self) -> None:
        cases = (
            ("active_lease", "synchronization is active"),
            ("unresolved_mutation_users", "unresolved Anki mutation"),
            ("mutation_recovery_users", "mutation recovery is unfinished"),
        )
        for attribute, message in cases:
            with self.subTest(fence=attribute):
                state = _UserState()
                source = _SourceClient()
                destination = _DestinationClient()
                gateway = _Gateway(source, destination)
                service = StudyTargetCloneService(
                    unit_of_work=_UnitOfWorkFactory(state),  # type: ignore[arg-type]
                    gateway=gateway,  # type: ignore[arg-type]
                    audit=_Audit(),  # type: ignore[arg-type]
                    operation_root=(
                        Path(self.temporary.name) / f"cleanup-{attribute}"
                    ),
                    batch_size=1,
                    disk_usage=_ample_disk_usage,
                )
                service.apply(
                    replace(
                        self.request,
                        confirmation=self.request.required_apply_confirmation,
                    )
                )
                expected_notes = dict(destination.notes)
                expected_media = dict(destination.media)
                expected_decks = set(destination.decks)
                sync_count = len(destination.sync_calls)

                def arm_fence(
                    context: AnkiOperationContext,
                    *,
                    current_state: _UserState = state,
                    current_attribute: str = attribute,
                ) -> None:
                    if context.operation_name.endswith("_cleanup"):
                        if current_attribute == "active_lease":
                            current_state.active_lease = True
                        else:
                            getattr(current_state, current_attribute).add(5)

                gateway.after_open = arm_fence
                with self.assertRaisesRegex(AdministrationBusyError, message):
                    service.cleanup(
                        replace(
                            self.request,
                            confirmation=self.request.required_cleanup_confirmation,
                        )
                    )

                self.assertEqual(destination.notes, expected_notes)
                self.assertEqual(destination.media, expected_media)
                self.assertEqual(destination.decks, expected_decks)
                self.assertEqual(len(destination.sync_calls), sync_count)
                self.assertFalse(state.targets[self.request.destination_target_id].enabled)
                self.assertEqual(state.accounts[5].registration_status, "maintenance")
                self.assertEqual(
                    state.accounts[5].sync_status,
                    clone_service._clone_maintenance_owner(self.request),
                )
                self.assertEqual(state.discarded_mutation_users, [])

    def test_cleanup_publication_rechecks_fence_inside_cleanup_lane(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )

        def arm_after_cleanup_sync(context: AnkiOperationContext) -> None:
            if context.operation_name.endswith("_cleanup"):
                self.destination.after_next_sync = (
                    lambda: self.state.mutation_recovery_users.add(5)
                )

        self.gateway.after_open = arm_after_cleanup_sync

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "destination Anki mutation recovery is unfinished",
        ):
            self.service.cleanup(cleanup_request)

        self.assertEqual(self.destination.notes, {})
        self.assertEqual(self.destination.media, {})
        self.assertIn(self.request.destination_target_id, self.state.targets)
        self.assertFalse(self.state.targets[self.request.destination_target_id].enabled)
        self.assertEqual(self.state.accounts[5].registration_status, "maintenance")
        self.assertEqual(len(self.state.queue), 1)
        self.assertEqual(self.state.discarded_mutation_users, [])

    def test_cleanup_rejects_recovery_owned_maintenance(self) -> None:
        self.service.apply(
            replace(
                self.request,
                confirmation=self.request.required_apply_confirmation,
            )
        )
        self.state.accounts[5] = replace(
            self.state.accounts[5],
            registration_status="maintenance",
            sync_status="maintenance:profile_recovery:recovery-operation",
        )
        expected_notes = dict(self.destination.notes)
        expected_media = dict(self.destination.media)
        context_count = len(self.gateway.contexts)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "maintenance is owned by another operation",
        ):
            self.service.cleanup(
                replace(
                    self.request,
                    confirmation=self.request.required_cleanup_confirmation,
                )
            )

        self.assertEqual(len(self.gateway.contexts), context_count)
        self.assertEqual(self.destination.notes, expected_notes)
        self.assertEqual(self.destination.media, expected_media)
        self.assertTrue(self.state.targets[self.request.destination_target_id].enabled)

    def test_pre_sync_failure_leaves_maintenance_fence_and_no_clone_writes(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.destination.fail_next_sync = True

        with self.assertRaisesRegex(RuntimeError, "pre-sync failed"):
            self.service.apply(apply_request)

        self.assertEqual(self.state.accounts[5].registration_status, "maintenance")
        self.assertNotIn(self.request.destination_target_id, self.state.targets)
        self.assertEqual(self.destination.notes, {})
        self.assertEqual(
            self.state.accounts[5].sync_status,
            clone_service._clone_maintenance_owner(self.request),
        )
        self.assertEqual(self.state.queue, [])

    def test_apply_resumes_only_its_own_maintenance_fence(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.destination.fail_next_sync = True
        with self.assertRaisesRegex(RuntimeError, "pre-sync failed"):
            self.service.apply(apply_request)

        self.assertEqual(
            self.state.accounts[5].sync_status,
            clone_service._clone_maintenance_owner(self.request),
        )

        result = self.service.apply(apply_request)

        self.assertTrue(result.target_enabled)
        self.assertEqual(self.state.accounts[5].registration_status, "registered")
        self.assertEqual(self.state.accounts[5].sync_status, "media_pending")

    def test_apply_resume_rejects_generic_and_recovery_owned_maintenance(self) -> None:
        foreign_owners = (
            "maintenance",
            "maintenance:profile_recovery:recovery-operation",
        )
        for foreign_owner in foreign_owners:
            with self.subTest(owner=foreign_owner):
                state = _UserState()
                source = _SourceClient()
                destination = _DestinationClient()
                gateway = _Gateway(source, destination)
                service = StudyTargetCloneService(
                    unit_of_work=_UnitOfWorkFactory(state),  # type: ignore[arg-type]
                    gateway=gateway,  # type: ignore[arg-type]
                    audit=_Audit(),  # type: ignore[arg-type]
                    operation_root=(
                        Path(self.temporary.name)
                        / hashlib.sha256(foreign_owner.encode()).hexdigest()
                    ),
                    batch_size=1,
                    disk_usage=_ample_disk_usage,
                )
                apply_request = replace(
                    self.request,
                    confirmation=self.request.required_apply_confirmation,
                )

                def arm_unresolved(
                    context: AnkiOperationContext,
                    *,
                    current_state: _UserState = state,
                ) -> None:
                    if context.operation_name.endswith("_pre_sync"):
                        current_state.unresolved_mutation_users.add(5)

                gateway.after_open = arm_unresolved
                with self.assertRaises(AdministrationBusyError):
                    service.apply(apply_request)
                gateway.after_open = None
                state.unresolved_mutation_users.clear()
                state.accounts[5] = replace(
                    state.accounts[5],
                    registration_status="maintenance",
                    sync_status=foreign_owner,
                )
                context_count = len(gateway.contexts)

                with self.assertRaisesRegex(
                    AdministrationConflictError,
                    "maintenance is owned by another operation",
                ):
                    service.apply(apply_request)

                self.assertEqual(len(gateway.contexts), context_count)
                self.assertEqual(destination.sync_calls, [])
                self.assertEqual(destination.notes, {})
                self.assertEqual(state.discarded_mutation_users, [])

    def test_active_lease_after_lane_entry_aborts_before_destination_pre_sync(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        def acquire_lease(context: AnkiOperationContext) -> None:
            if context.operation_name.endswith("_pre_sync"):
                self.state.active_lease = True

        self.gateway.after_open = acquire_lease

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "destination synchronization is active",
        ):
            self.service.apply(apply_request)

        self.assertEqual(self.destination.sync_calls, [])
        self.assertEqual(self.state.accounts[5].registration_status, "maintenance")
        self.assertEqual(
            self.state.accounts[5].sync_status,
            clone_service._clone_maintenance_owner(self.request),
        )
        self.assertNotIn(self.request.destination_target_id, self.state.targets)
        self.assertEqual(self.destination.notes, {})
        self.assertEqual(self.destination.media, {})

    def test_sync_lease_race_aborts_before_destination_writes(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.destination.after_next_sync = lambda: setattr(
            self.state,
            "active_lease",
            True,
        )

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "destination synchronization is active",
        ):
            self.service.apply(apply_request)

        self.assertEqual(self.destination.sync_calls, [False])
        self.assertEqual(self.state.accounts[5].registration_status, "maintenance")
        self.assertNotIn(self.request.destination_target_id, self.state.targets)
        self.assertEqual(self.destination.notes, {})
        self.assertEqual(self.destination.media, {})

    def test_destination_pre_sync_rejects_unresolved_mutation_without_discard(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        def arm_unresolved(context: AnkiOperationContext) -> None:
            if context.operation_name.endswith("_pre_sync"):
                self.state.unresolved_mutation_users.add(5)

        self.gateway.after_open = arm_unresolved

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "destination has an unresolved Anki mutation",
        ):
            self.service.apply(apply_request)

        self.assertEqual(self.destination.sync_calls, [])
        self.assertNotIn(self.request.destination_target_id, self.state.targets)
        self.assertEqual(self.destination.notes, {})
        self.assertEqual(self.destination.media, {})
        self.assertEqual(self.state.discarded_mutation_users, [])

    def test_destination_write_rejects_new_mutation_recovery_without_discard(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        def arm_recovery(context: AnkiOperationContext) -> None:
            if context.operation_name.endswith("_create_decks"):
                self.state.mutation_recovery_users.add(5)

        self.gateway.after_open = arm_recovery

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "destination Anki mutation recovery is unfinished",
        ):
            self.service.apply(apply_request)

        self.assertEqual(self.destination.sync_calls, [False])
        self.assertEqual(self.destination.decks, {"Current"})
        self.assertEqual(self.destination.notes, {})
        self.assertEqual(self.destination.media, {})
        self.assertFalse(self.state.targets[self.request.destination_target_id].enabled)
        self.assertEqual(self.state.discarded_mutation_users, [])

    def test_final_publication_rechecks_mutation_fence_inside_post_sync_lane(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        def arm_after_post_sync(context: AnkiOperationContext) -> None:
            if context.operation_name.endswith("_post_sync"):
                self.destination.after_next_sync = (
                    lambda: self.state.unresolved_mutation_users.add(5)
                )

        self.gateway.after_open = arm_after_post_sync

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "destination has an unresolved Anki mutation",
        ):
            self.service.apply(apply_request)

        self.assertEqual(self.destination.sync_calls, [False, False])
        self.assertEqual(len(self.destination.notes), 2)
        self.assertFalse(self.state.targets[self.request.destination_target_id].enabled)
        self.assertEqual(self.state.accounts[5].registration_status, "maintenance")
        self.assertEqual(self.state.queue, [])
        self.assertEqual(self.state.discarded_mutation_users, [])

    def test_source_drift_before_publication_leaves_clone_disabled(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        def mutate_source() -> None:
            fields = self.source.rows[10]["fields"]
            assert isinstance(fields, dict)
            text = fields["Text"]
            assert isinstance(text, dict)
            text["value"] = "changed after destination copy [sound:voice.mp3]"

        self.destination.after_next_cards_info = mutate_source

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "source collection changed during clone operation",
        ):
            self.service.apply(apply_request)

        self.assertFalse(self.state.targets[self.request.destination_target_id].enabled)
        self.assertEqual(self.state.accounts[5].registration_status, "maintenance")
        self.assertEqual(self.state.queue, [])

    def test_cleanup_after_pre_sync_failure_needs_no_second_sync(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.destination.fail_next_sync = True
        with self.assertRaisesRegex(RuntimeError, "pre-sync failed"):
            self.service.apply(apply_request)

        cleanup_request = replace(
            self.request,
            expected_clone_note_count=0,
            expected_clone_card_count=0,
            confirmation=self.request.required_cleanup_confirmation,
        )
        result = self.service.cleanup(cleanup_request)

        self.assertTrue(result.cleanup_completed)
        self.assertFalse(result.destination_collection_synced)
        self.assertEqual(self.state.accounts[5].registration_status, "registered")
        self.assertEqual(self.destination.sync_calls, [])

    def test_cleanup_accepts_user_added_note_inside_exact_canary_scope(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        [added_id] = self.destination.add_notes(
            [
                {
                    "deckName": "Canary::Chinese",
                    "modelName": "Chinese Model",
                    "fields": {
                        "NoteKey": "operator-added",
                        "Text": "test card",
                        "Audio": "",
                    },
                    "tags": ["canary-test"],
                }
            ]
        )
        self.assertIsNotNone(added_id)
        cleanup_request = replace(
            self.request,
            expected_clone_note_count=3,
            expected_clone_card_count=3,
            confirmation=self.request.required_cleanup_confirmation,
        )

        result = self.service.cleanup(cleanup_request)

        self.assertEqual(result.deleted_note_count, 3)
        self.assertEqual(self.destination.notes, {})

    def test_cleanup_refuses_original_note_moved_outside_canary_scope(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        escaped_note_id = min(self.destination.notes)
        self.destination.notes[escaped_note_id]["deckName"] = "Current"
        cleanup_request = replace(
            self.request,
            expected_clone_note_count=1,
            expected_clone_card_count=1,
            confirmation=self.request.required_cleanup_confirmation,
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "escaped the canary deck scope",
        ):
            self.service.cleanup(cleanup_request)

        self.assertEqual(len(self.destination.notes), 2)

    def test_status_rejects_wrong_optional_source_fingerprint(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "content fingerprint does not match",
        ):
            self.service.status(
                replace(self.request, expected_content_fingerprint="0" * 64)
            )

    def test_operation_files_are_private(self) -> None:
        self.service.preflight(self.request)

        [operation_directory] = list(Path(self.temporary.name).iterdir())
        self.assertEqual(
            stat.S_IMODE(operation_directory.stat().st_mode),
            0o700,
        )
        self.assertEqual(
            stat.S_IMODE((operation_directory / "operation.lock").stat().st_mode),
            0o600,
        )

    def test_cleanup_and_status_survive_retired_source_account_and_target(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        self.state.accounts.pop(4)
        self.state.targets.pop("source-target")

        status = self.service.status(self.request)
        self.assertFalse(status.source_matches_journal)
        self.assertTrue(status.physical_verified)

        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )
        result = self.service.cleanup(cleanup_request)

        self.assertTrue(result.cleanup_completed)
        self.assertEqual(self.destination.notes, {})

    def test_staging_refuses_media_over_explicit_byte_cap_before_write(self) -> None:
        service = StudyTargetCloneService(
            unit_of_work=_UnitOfWorkFactory(self.state),  # type: ignore[arg-type]
            gateway=self.gateway,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            operation_root=Path(self.temporary.name),
            batch_size=1,
            max_staged_media_bytes=len(b"audio-content") - 1,
            min_staging_free_bytes=0,
            disk_usage=_ample_disk_usage,
        )
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "configured byte limit",
        ):
            service.apply(apply_request)

        self.assertEqual(self.destination.media, {})
        operation_directory = next(Path(self.temporary.name).iterdir())
        media_directory = operation_directory / "media"
        self.assertEqual(list(media_directory.iterdir()), [])

    def test_staging_refuses_write_that_would_consume_filesystem_reserve(self) -> None:
        content_size = len(b"audio-content")
        service = StudyTargetCloneService(
            unit_of_work=_UnitOfWorkFactory(self.state),  # type: ignore[arg-type]
            gateway=self.gateway,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            operation_root=Path(self.temporary.name),
            batch_size=1,
            max_staged_media_bytes=content_size,
            min_staging_free_bytes=10,
            disk_usage=lambda _path: SimpleNamespace(free=content_size + 9),
        )
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "filesystem reserve",
        ):
            service.apply(apply_request)

        self.assertEqual(self.destination.media, {})

    def test_destination_copy_requires_headroom_for_second_media_copy(self) -> None:
        content_size = len(b"audio-content")
        free_values = iter((10_000, content_size + 9))
        service = StudyTargetCloneService(
            unit_of_work=_UnitOfWorkFactory(self.state),  # type: ignore[arg-type]
            gateway=self.gateway,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            operation_root=Path(self.temporary.name),
            batch_size=1,
            max_staged_media_bytes=content_size,
            min_staging_free_bytes=10,
            disk_usage=lambda _path: SimpleNamespace(free=next(free_values)),
        )
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "destination media copy",
        ):
            service.apply(apply_request)

        self.assertEqual(self.destination.media, {})
        operation_directory = next(Path(self.temporary.name).iterdir())
        journal = (operation_directory / "journal.json").read_text(encoding="utf-8")
        self.assertIn(f'"planned_media_bytes":{content_size}', journal)
        self.assertIn(f'"staged_media_bytes":{content_size}', journal)

    def test_apply_recovers_publication_committed_before_journal_checkpoint(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        original_write = self.service._write_journal
        crash_enabled = True

        def crash_after_publication(request, journal):  # type: ignore[no-untyped-def]
            if crash_enabled and journal.get("completed"):
                raise RuntimeError("crash after publication")
            original_write(request, journal)

        self.service._write_journal = crash_after_publication  # type: ignore[method-assign]
        with self.assertRaisesRegex(RuntimeError, "crash after publication"):
            self.service.apply(apply_request)
        self.assertTrue(self.state.targets[self.request.destination_target_id].enabled)
        self.assertEqual(self.state.accounts[5].registration_status, "registered")

        crash_enabled = False
        sync_calls_before_resume = list(self.destination.sync_calls)
        # Other users can produce arbitrarily many jobs before an operator resumes.
        self.state.queue.extend(
            {"app_user_id": 1000 + index, "work_kind": AnkiUserSyncWorkKind.MEDIA}
            for index in range(200)
        )
        result = self.service.apply(apply_request)

        self.assertEqual(self.destination.sync_calls, sync_calls_before_resume)
        self.assertTrue(result.target_enabled)
        self.assertEqual(len(self.destination.notes), 2)
        self.assertEqual(len(self.state.queue), 201)

    def test_cleanup_recovers_commit_before_journal_checkpoint(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )
        original_write = self.service._write_journal
        crash_enabled = True

        def crash_after_cleanup(request, journal):  # type: ignore[no-untyped-def]
            if crash_enabled and journal.get("cleanup_completed"):
                raise RuntimeError("crash after cleanup commit")
            original_write(request, journal)

        self.service._write_journal = crash_after_cleanup  # type: ignore[method-assign]
        with self.assertRaisesRegex(RuntimeError, "crash after cleanup commit"):
            self.service.cleanup(cleanup_request)
        self.assertNotIn(self.request.destination_target_id, self.state.targets)
        self.assertEqual(self.destination.notes, {})

        crash_enabled = False
        sync_calls_before_resume = list(self.destination.sync_calls)
        # Other users can produce arbitrarily many jobs before an operator resumes.
        self.state.queue.extend(
            {"app_user_id": 1000 + index, "work_kind": AnkiUserSyncWorkKind.MEDIA}
            for index in range(200)
        )
        result = self.service.cleanup(cleanup_request)

        self.assertEqual(self.destination.sync_calls, sync_calls_before_resume)
        self.assertTrue(result.cleanup_completed)
        self.assertEqual(result.deleted_note_count, 2)

    def test_cleanup_resumes_after_ambiguous_partial_note_delete(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )
        self.destination.fail_after_next_delete = True

        with self.assertRaisesRegex(RuntimeError, "unknown delete outcome"):
            self.service.cleanup(cleanup_request)
        self.assertEqual(len(self.destination.notes), 1)

        result = self.service.cleanup(cleanup_request)

        self.assertTrue(result.cleanup_completed)
        self.assertEqual(result.deleted_note_count, 2)
        self.assertEqual(self.destination.notes, {})

    def test_cleanup_refuses_clone_media_referenced_outside_canary(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        clone_media_name = next(iter(self.destination.media))
        self.destination.add_notes(
            [
                {
                    "deckName": "Current",
                    "modelName": "Chinese Model",
                    "fields": {
                        "NoteKey": "outside-reference",
                        "Text": f"[sound:{clone_media_name}]",
                        "Audio": "",
                    },
                    "tags": [],
                }
            ]
        )
        cleanup_request = replace(
            self.request,
            confirmation=self.request.required_cleanup_confirmation,
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "referenced outside",
        ):
            self.service.cleanup(cleanup_request)

        self.assertEqual(len(self.destination.notes), 3)
        self.assertIn(clone_media_name, self.destination.media)

    def test_progress_reports_bounded_phases_without_payload_content(self) -> None:
        events: list[tuple[str, int, int]] = []
        service = StudyTargetCloneService(
            unit_of_work=_UnitOfWorkFactory(self.state),
            gateway=self.gateway,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            operation_root=Path(self.temporary.name),
            batch_size=1,
            session_batch_size=1,
            progress=lambda phase, completed, total: events.append(
                (phase, completed, total)
            ),
            disk_usage=_ample_disk_usage,
        )
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )

        service.apply(apply_request)

        self.assertIn(("source_media", 1, 1), events)
        self.assertIn(("destination_media", 1, 1), events)
        self.assertIn(("destination_notes", 2, 2), events)
        self.assertIn(("source_verify", 2, 2), events)
        self.assertTrue(all(len(event) == 3 for event in events))

    def test_status_is_side_effect_free_before_start(self) -> None:
        result = self.service.status(self.request)

        self.assertEqual(result.phase, "not_started")
        self.assertEqual(self.gateway.contexts, [])

    def test_constructor_rejects_unsafe_batch_and_capacity_settings(self) -> None:
        invalid_options = (
            ({"batch_size": 0}, "batch size"),
            ({"session_batch_size": 0}, "session batch size"),
            ({"max_staged_media_bytes": 0}, "staged media bytes"),
            ({"min_staging_free_bytes": -1}, "staging free bytes"),
        )
        for options, message in invalid_options:
            with self.subTest(options=options), self.assertRaisesRegex(
                ValueError,
                message,
            ):
                StudyTargetCloneService(
                    unit_of_work=_UnitOfWorkFactory(self.state),  # type: ignore[arg-type]
                    gateway=self.gateway,  # type: ignore[arg-type]
                    audit=self.audit,  # type: ignore[arg-type]
                    operation_root=Path(self.temporary.name),
                    **options,  # type: ignore[arg-type]
                )

    def test_request_validation_rejects_unsafe_operator_assertions(self) -> None:
        cases = (
            (replace(self.request, source_discord_user_id=0), "user ids"),
            (
                replace(
                    self.request,
                    destination_discord_user_id=self.request.source_discord_user_id,
                ),
                "users must differ",
            ),
            (replace(self.request, destination_display_name=" "), "display name"),
            (
                replace(
                    self.request,
                    destination_target_id=self.request.expected_source_target_id,
                ),
                "target ids must differ",
            ),
            (
                replace(
                    self.request,
                    destination_deck_name=self.request.expected_source_deck_name,
                ),
                "deck names must differ",
            ),
            (
                replace(self.request, expected_destination_model_name="Other"),
                "model names must match",
            ),
            (replace(self.request, expected_source_note_count=0), "must be positive"),
            (replace(self.request, expected_clone_card_count=-1), "cannot be negative"),
            (
                replace(self.request, expected_content_fingerprint="BAD"),
                "lowercase SHA-256",
            ),
        )
        for request, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                AdministrationValidationError,
                message,
            ):
                self.service.preflight(request)
        self.assertEqual(self.gateway.contexts, [])

    def test_cleanup_requires_confirmation_counts_and_existing_journal(self) -> None:
        with self.assertRaisesRegex(AdministrationValidationError, "confirmation"):
            self.service.cleanup(self.request)
        with self.assertRaisesRegex(AdministrationValidationError, "exact current"):
            self.service.cleanup(
                replace(
                    self.request,
                    expected_clone_note_count=None,
                    confirmation=self.request.required_cleanup_confirmation,
                )
            )
        with self.assertRaisesRegex(AdministrationNotFoundError, "journal"):
            self.service.cleanup(
                replace(
                    self.request,
                    confirmation=self.request.required_cleanup_confirmation,
                )
            )

    def test_preflight_rejects_repository_identity_and_lease_conflicts(self) -> None:
        mutations = (
            (lambda: self.state.users.pop("111"), AdministrationNotFoundError, "registered"),
            (lambda: setattr(self.state, "active_lease", True), AdministrationBusyError, "active"),
            (
                lambda: self.state.targets.pop("source-target"),
                AdministrationNotFoundError,
                "source study target",
            ),
            (
                lambda: self.state.selections.__setitem__(5, "source-target"),
                AdministrationConflictError,
                "selected study target",
            ),
            (
                lambda: self.state.targets.__setitem__(
                    "destination-current",
                    replace(self.state.targets["destination-current"], app_user_id=4),
                ),
                AdministrationConflictError,
                "ownership",
            ),
            (
                lambda: self.state.targets.__setitem__(
                    "destination-current",
                    replace(
                        self.state.targets["destination-current"],
                        anki_account_id="other",
                    ),
                ),
                AdministrationConflictError,
                "account",
            ),
            (
                lambda: self.state.targets.__setitem__(
                    "canary-target",
                    _target("canary-target", 5, "destination-account", "Canary::Chinese", enabled=False),
                ),
                AdministrationConflictError,
                "already exists",
            ),
        )
        for mutate, exception, message in mutations:
            with self.subTest(message=message):
                state = _UserState()
                service = StudyTargetCloneService(
                    unit_of_work=_UnitOfWorkFactory(state),  # type: ignore[arg-type]
                    gateway=_Gateway(_SourceClient(), _DestinationClient()),  # type: ignore[arg-type]
                    audit=_Audit(),  # type: ignore[arg-type]
                    operation_root=Path(self.temporary.name) / message.replace(" ", "-"),
                    batch_size=1,
                )
                self.state = state
                mutate()
                with self.assertRaisesRegex(exception, message):
                    service.preflight(self.request)

    def test_preflight_rejects_destination_schema_and_existing_deck(self) -> None:
        original_invoke = self.destination.invoke
        cases = (
            ("modelNames", [], "note model is missing"),
            ("modelFieldNames", ["NoteKey"], "model fields differ"),
            ("deckNames", ["Current", "Canary::Chinese"], "deck already exists"),
        )
        for action, result, message in cases:
            with self.subTest(action=action):
                self.gateway.contexts.clear()

                def invoke(
                    name: str,
                    params: object = None,
                    *,
                    target_action: str = action,
                    target_result: object = result,
                    **kwargs: object,
                ) -> object:
                    if name == target_action:
                        return target_result
                    return original_invoke(name, params, **kwargs)

                with patch.object(self.destination, "invoke", side_effect=invoke):
                    with self.assertRaisesRegex(AdministrationConflictError, message):
                        self.service.preflight(self.request)

    def test_apply_is_idempotent_and_cannot_restart_after_cleanup(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        first = self.service.apply(apply_request)
        second = self.service.apply(apply_request)
        self.assertEqual(first, second)
        self.assertEqual(self.destination.add_calls, 2)

        self.service.cleanup(
            replace(
                self.request,
                confirmation=self.request.required_cleanup_confirmation,
            )
        )
        with self.assertRaisesRegex(AdministrationConflictError, "cannot be applied"):
            self.service.apply(apply_request)

    def test_status_verifies_live_source_and_cleaned_physical_scope(self) -> None:
        apply_request = replace(
            self.request,
            confirmation=self.request.required_apply_confirmation,
        )
        self.service.apply(apply_request)
        status = self.service.status(self.request)
        self.assertTrue(status.source_matches_journal)
        self.assertTrue(status.physical_verified)

        self.service.cleanup(
            replace(
                self.request,
                confirmation=self.request.required_cleanup_confirmation,
            )
        )
        cleaned = self.service.status(self.request)
        self.assertTrue(cleaned.physical_verified)
        self.assertEqual(cleaned.destination_note_count, 0)

    def test_account_and_target_guards_reject_changed_ownership_or_shape(self) -> None:
        account = self.state.accounts[4]
        account_cases = (
            (replace(account, app_user_id=5), 4, "Source Profile", "ownership"),
            (replace(account, registration_status="retired"), 4, "Source Profile", "registered"),
            (account, 4, "Other Profile", "profile name"),
        )
        for candidate, user_id, profile_name, message in account_cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                AdministrationConflictError,
                message,
            ):
                clone_service._assert_registered_account(
                    candidate,
                    user_id,
                    profile_name,
                )

        source = self.state.targets["source-target"]
        source_cases = (
            (replace(source, anki_account_id="other"), "account"),
            (replace(source, deck_name="Other"), "deck"),
            (replace(source, model_name="Other"), "model"),
            (replace(source, enabled=False), "disabled"),
        )
        for candidate, message in source_cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                AdministrationConflictError,
                message,
            ):
                clone_service._assert_source_target(self.request, candidate, account)

        clone = _target(
            "canary-target",
            5,
            "destination-account",
            "Canary::Chinese",
            enabled=False,
        )
        with self.assertRaisesRegex(AdministrationConflictError, "does not match"):
            clone_service._assert_clone_target(
                self.request,
                replace(clone, default_for_language=True),
                5,
                "destination-account",
            )

    def test_staged_media_record_validation_rejects_each_integrity_mismatch(self) -> None:
        media_dir = Path(self.temporary.name) / "media-validation"
        media_dir.mkdir()
        path = media_dir / "clone.mp3"
        path.write_bytes(b"content")
        valid = {
            "destination_filename": "clone.mp3",
            "sha256": clone_service._sha256_file(path),
            "size": len(b"content"),
        }
        self.assertTrue(
            self.service._staged_file_valid(media_dir, valid, "clone.mp3")
        )
        invalid_records = (
            ({**valid, "destination_filename": "other.mp3"}, "clone.mp3"),
            ({**valid, "sha256": "bad"}, "clone.mp3"),
            ({**valid, "size": True}, "clone.mp3"),
            (valid, "missing.mp3"),
        )
        for record, destination in invalid_records:
            with self.subTest(record=record, destination=destination):
                self.assertFalse(
                    self.service._staged_file_valid(
                        media_dir,
                        record,
                        destination,
                    )
                )

    def test_journal_envelope_and_storage_reject_tampering(self) -> None:
        with self.assertRaisesRegex(AdministrationConflictError, "version"):
            self.service._assert_journal_envelope(self.request, {})
        with self.assertRaisesRegex(AdministrationConflictError, "request fingerprint"):
            self.service._assert_journal_envelope(
                self.request,
                {"version": clone_service._JOURNAL_VERSION},
            )
        with self.assertRaisesRegex(AdministrationConflictError, "maintenance owner"):
            self.service._assert_journal_envelope(
                self.request,
                {
                    "version": clone_service._JOURNAL_VERSION,
                    "request_fingerprint": clone_service._request_fingerprint(
                        self.request
                    ),
                },
            )

        directory = self.service._operation_directory(self.request)
        directory.mkdir()
        journal_path = directory / "journal.json"
        journal_path.write_text("not json", encoding="utf-8")
        with self.assertRaisesRegex(AdministrationConflictError, "unreadable"):
            self.service._read_journal(self.request)
        journal_path.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(AdministrationConflictError, "invalid"):
            self.service._read_journal(self.request)

        with self.assertRaisesRegex(AdministrationValidationError, "target id"):
            self.service._operation_directory(
                replace(self.request, destination_target_id="...")
            )

    def test_staging_cleanup_and_operation_lock_reject_unsafe_entries(self) -> None:
        operation_directory = self.service._operation_directory(self.request)
        media_directory = operation_directory / "media"
        media_directory.mkdir(parents=True)
        (media_directory / "unexpected").mkdir()
        with self.assertRaisesRegex(AdministrationConflictError, "unexpected entry"):
            self.service._discard_staged_media(self.request)

        other_request = replace(self.request, destination_target_id="locked-target")
        with self.service._operation_lock(other_request, create_directory=True):
            with self.assertRaisesRegex(AdministrationBusyError, "already running"):
                with self.service._operation_lock(
                    other_request,
                    create_directory=True,
                ):
                    self.fail("the nested lock unexpectedly succeeded")

        insecure_path = Path(self.temporary.name) / "plain-file"
        insecure_path.write_text("not a directory", encoding="utf-8")
        with self.assertRaisesRegex(AdministrationConflictError, "secure directory"):
            clone_service._secure_directory(insecure_path)

    def test_clone_journal_scalar_helpers_reject_malformed_values(self) -> None:
        cases = (
            (clone_service._id_list, ([True], "ids"), "identifier list"),
            (clone_service._id_list, ([1, 1], "ids"), "duplicate"),
            (clone_service._positive_int, (0, "id"), "invalid"),
            (clone_service._nonnegative_int, (-1, "count"), "invalid"),
            (clone_service._string_list, ([1], "names"), "invalid"),
            (clone_service._mapping_dict, ({1: "value"}, "map"), "invalid"),
            (
                clone_service._staged_media_bytes,
                ({"file": "invalid"},),
                "metadata",
            ),
            (
                clone_service._staged_media_bytes,
                ({"file": {"size": True}},),
                "size",
            ),
            (
                clone_service._disk_free_bytes,
                (SimpleNamespace(free=True),),
                "capacity probe",
            ),
        )
        for function, args, message in cases:
            with self.subTest(function=function.__name__), self.assertRaisesRegex(
                AdministrationConflictError,
                message,
            ):
                function(*args)

        self.assertEqual(clone_service._json_text("not-json"), "not-json")
        self.assertEqual(clone_service._json_text('{"b":2,"a":1}'), '{"a":1,"b":2}')

    def test_media_store_batches_validate_staging_and_anki_results(self) -> None:
        first = Path(self.temporary.name) / "first.mp3"
        second = Path(self.temporary.name) / "second.mp3"
        first.write_bytes(b"first")
        second.write_bytes(b"second")

        def record(path: Path) -> dict[str, object]:
            content = path.read_bytes()
            return {
                "sha256": clone_service._sha256_file(path),
                "size": len(content),
            }

        entries = [
            ("first.mp3", first, record(first)),
            ("second.mp3", second, record(second)),
        ]
        calls: list[list[str]] = []

        def store_media_batch(
            payloads: list[tuple[str, bytes]],
        ) -> list[MediaStoreReceipt]:
            filenames = [filename for filename, _content in payloads]
            calls.append(filenames)
            return [
                MediaStoreReceipt(
                    filename=filename,
                    size=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    absent_at_preflight=True,
                )
                for filename, content in payloads
            ]

        client = SimpleNamespace(store_media_batch=store_media_batch)
        clone_service._store_media_batches(  # type: ignore[arg-type]
            client,
            entries,
            max_actions=1,
        )
        self.assertEqual(calls, [["first.mp3"], ["second.mp3"]])

        with self.assertRaisesRegex(AdministrationConflictError, "staged media changed"):
            clone_service._store_media_batches(  # type: ignore[arg-type]
                client,
                [("first.mp3", first, {"sha256": "0" * 64, "size": 5})],
            )
        invalid_client = SimpleNamespace(store_media_batch=lambda _payloads: [])
        with self.assertRaisesRegex(AdministrationConflictError, "media-store response"):
            clone_service._store_media_batches(  # type: ignore[arg-type]
                invalid_client,
                [entries[0]],
            )


class _UserState:
    def __init__(self) -> None:
        self.users = {
            "111": AppUser(4, "source", "active", "", ""),
            "222": AppUser(5, "destination", "active", "", ""),
        }
        self.accounts = {
            4: _account(4, "source-account", "Source Profile", "source"),
            5: _account(5, "destination-account", "Destination Profile", "dest"),
        }
        self.targets = {
            "source-target": _target(
                "source-target",
                4,
                "source-account",
                "Chinese",
                enabled=True,
            ),
            "destination-current": _target(
                "destination-current",
                5,
                "destination-account",
                "Current",
                enabled=True,
            ),
        }
        self.selections = {4: "source-target", 5: "destination-current"}
        self.queue: list[dict[str, object]] = []
        self.active_lease = False
        self.unresolved_mutation_users: set[int] = set()
        self.mutation_recovery_users: set[int] = set()
        self.discarded_mutation_users: list[int] = []


class _UnitOfWorkFactory:
    def __init__(self, state: _UserState) -> None:
        self.state = state

    def open(self) -> _UnitOfWork:
        return _UnitOfWork(self.state)


class _UnitOfWork:
    def __init__(self, state: _UserState) -> None:
        self.identities = _Identities(state)
        self.accounts = _Accounts(state)
        self.targets = _Targets(state)
        self.sync_queue = _Queue(state)
        self.mutation_outcomes = _MutationOutcomes(state)

    def __enter__(self) -> _UnitOfWork:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _Identities:
    def __init__(self, state: _UserState) -> None:
        self.state = state

    def user_for_identity(self, provider: str, subject: str) -> AppUser | None:
        self._provider = provider
        return self.state.users.get(subject)


class _Accounts:
    def __init__(self, state: _UserState) -> None:
        self.state = state

    def account_for_user(self, user_id: int) -> AnkiAccount | None:
        return self.state.accounts.get(user_id)

    def upsert_account(self, account: AnkiAccount) -> AnkiAccount:
        assert account.app_user_id is not None
        self.state.accounts[account.app_user_id] = account
        return account

    def update_registration_payload(self, user_id: int, payload: str) -> AnkiAccount:
        updated = replace(self.state.accounts[user_id], registration_payload_json=payload)
        self.state.accounts[user_id] = updated
        return updated

    def record_account_sync_result(
        self,
        user_id: int,
        status: str,
        error_text: str = "",
    ) -> None:
        self.state.accounts[user_id] = replace(
            self.state.accounts[user_id],
            sync_status=status,
            last_sync_error=error_text,
        )


class _Targets:
    def __init__(self, state: _UserState) -> None:
        self.state = state

    def target_by_id(self, target_id: str) -> StudyTarget | None:
        return self.state.targets.get(target_id)

    def selected_target(self, user_id: int) -> StudyTarget | None:
        target_id = self.state.selections.get(user_id)
        target = self.state.targets.get(target_id or "")
        return target if target is not None and target.enabled else None

    def upsert_target(self, target: StudyTarget) -> StudyTarget:
        self.state.targets[target.target_id] = target
        return target

    def delete_targets(self, target_ids: tuple[str, ...]) -> None:
        for target_id in target_ids:
            self.state.targets.pop(target_id, None)


class _Queue:
    def __init__(self, state: _UserState) -> None:
        self.state = state

    def enqueue(self, **values: object) -> object:
        self.state.queue.append(dict(values))
        return object()

    def has_active_lease(self, app_user_id: int) -> bool:
        return self.state.active_lease

    def has_unfinished_mutation_recovery(self, app_user_id: int) -> bool:
        return app_user_id in self.state.mutation_recovery_users

    def has_media_job_for_reconciliation(self, app_user_id: int) -> bool:
        return any(
            values["app_user_id"] == app_user_id
            and values["work_kind"] is AnkiUserSyncWorkKind.MEDIA
            for values in self.state.queue
        )


class _MutationOutcomes:
    def __init__(self, state: _UserState) -> None:
        self.state = state

    def has_unresolved_for_user(self, app_user_id: int) -> bool:
        return app_user_id in self.state.unresolved_mutation_users

    def discard_blocked_for_user(self, app_user_id: int) -> tuple[object, ...]:
        self.state.discarded_mutation_users.append(app_user_id)
        return ()


class _Gateway:
    def __init__(self, source: _SourceClient, destination: _DestinationClient) -> None:
        self.source = source
        self.destination = destination
        self.contexts: list[AnkiOperationContext] = []
        self.after_open: Callable[[AnkiOperationContext], None] | None = None

    @contextmanager
    def open_session(self, context: AnkiOperationContext):
        self.contexts.append(context)
        if self.after_open is not None:
            self.after_open(context)
        profile_name = context.profile_name
        yield self.source if profile_name == "Source Profile" else self.destination


class _SourceClient:
    def __init__(self) -> None:
        self.write_actions: list[str] = []
        self.actions: list[str] = []
        self.rows = {
            10: _note_row(
                10,
                100,
                "key-one",
                "one [sound:voice.mp3]",
                "Chinese",
            ),
            11: _note_row(
                11,
                101,
                "key-two",
                "two",
                "Chinese::HSK",
            ),
        }

    def invoke(self, action: str, params: object = None, **kwargs: object) -> object:
        self.actions.append(action)
        if action == "modelNames":
            return ["Chinese Model"]
        if action == "modelFieldNames":
            return ["NoteKey", "Text", "Audio"]
        if action == "findNotes":
            return [10, 11]
        if action == "multi":
            assert isinstance(params, dict)
            actions = params["actions"]
            assert isinstance(actions, list)
            return [
                base64.b64encode(
                    self.retrieve_media_file(action["params"]["filename"]) or b""
                ).decode("ascii")
                for action in actions
            ]
        raise AssertionError(f"unexpected source action: {action}")

    def notes_info(self, note_ids: list[int]) -> list[dict[str, object]]:
        return [dict(self.rows[note_id]) for note_id in note_ids]

    def cards_info(self, card_ids: list[int]) -> list[dict[str, object]]:
        by_card = {
            int(row["cards"][0]): {
                "cardId": int(row["cards"][0]),
                "note": note_id,
                "modelName": "Chinese Model",
                "deckName": row["deckName"],
            }
            for note_id, row in self.rows.items()
        }
        return [by_card[card_id] for card_id in card_ids]

    def retrieve_media_file(self, filename: str) -> bytes | None:
        return b"audio-content" if filename == "voice.mp3" else None


class _DestinationClient:
    def __init__(self) -> None:
        self.notes: dict[int, dict[str, object]] = {}
        self.media: dict[str, bytes] = {}
        self.decks = {"Current"}
        self.next_note_id = 1000
        self.sync_calls: list[bool] = []
        self.add_calls = 0
        self.fail_after_first_add = False
        self.fail_next_sync = False
        self.after_next_sync = None
        self.after_next_cards_info = None
        self.fail_after_next_delete = False

    def invoke(self, action: str, params: object = None, **kwargs: object) -> object:
        values = params if isinstance(params, dict) else {}
        if action == "modelNames":
            return ["Chinese Model"]
        if action == "modelFieldNames":
            return ["NoteKey", "Text", "Audio"]
        if action == "deckNames":
            return sorted(self.decks)
        if action == "createDeck":
            self.decks.add(str(values["deck"]))
            return len(self.decks)
        if action == "findNotes":
            query = str(values.get("query") or "")
            if not query:
                return sorted(self.notes)
            if "Canary::Chinese" not in query:
                return []
            return sorted(
                note_id
                for note_id, row in self.notes.items()
                if str(row["deckName"]) == "Canary::Chinese"
                or str(row["deckName"]).startswith("Canary::Chinese::")
            )
        if action == "getMediaFilesNames":
            pattern = str(values.get("pattern") or "*")
            return sorted(name for name in self.media if fnmatch(name, pattern))
        if action == "deleteMediaFile":
            self.media.pop(str(values["filename"]), None)
            return True
        if action == "deleteDecks":
            for deck in values["decks"]:
                self.decks.discard(str(deck))
            return None
        if action == "ankiBuilderExportSyncState":
            return {"syncKey": "dest", "syncUser": "canary"}
        if action == "multi":
            actions = values["actions"]
            assert isinstance(actions, list)
            results: list[object] = []
            for nested in actions:
                nested_action = nested["action"]
                nested_params = nested["params"]
                if nested_action == "retrieveMediaFile":
                    content = self.media.get(nested_params["filename"])
                    results.append(
                        False
                        if content is None
                        else base64.b64encode(content).decode("ascii")
                    )
                elif nested_action == "storeMediaFile":
                    filename = nested_params["filename"]
                    self.media[filename] = base64.b64decode(nested_params["data"])
                    results.append(filename)
                else:
                    raise AssertionError(f"unexpected multi action: {nested_action}")
            return results
        raise AssertionError(f"unexpected destination action: {action}")

    def sync_collection(self, *, include_media: bool, timeout_seconds: float) -> None:
        if self.fail_next_sync:
            self.fail_next_sync = False
            raise RuntimeError("pre-sync failed")
        self.sync_calls.append(include_media)
        if self.after_next_sync is not None:
            callback = self.after_next_sync
            self.after_next_sync = None
            callback()

    def notes_info(self, note_ids: list[int]) -> list[dict[str, object]]:
        return [dict(self.notes[note_id]) for note_id in note_ids if note_id in self.notes]

    def cards_info(self, card_ids: list[int]) -> list[dict[str, object]]:
        rows = {
            int(note["cards"][0]): {
                "cardId": int(note["cards"][0]),
                "note": note_id,
                "modelName": note["modelName"],
                "deckName": note["deckName"],
            }
            for note_id, note in self.notes.items()
        }
        result = [rows[card_id] for card_id in card_ids]
        if self.after_next_cards_info is not None:
            callback = self.after_next_cards_info
            self.after_next_cards_info = None
            callback()
        return result

    def add_notes(self, notes: list[dict[str, object]]) -> list[int | None]:
        self.add_calls += 1
        result: list[int | None] = []
        for payload in notes:
            note_id = self.next_note_id
            self.next_note_id += 1
            fields = payload["fields"]
            assert isinstance(fields, dict)
            deck_name = str(payload["deckName"])
            tags = payload["tags"]
            assert isinstance(tags, list)
            self.notes[note_id] = {
                "noteId": note_id,
                "cards": [note_id + 10_000],
                "modelName": payload["modelName"],
                "deckName": deck_name,
                "fields": {
                    name: {"value": value, "order": index}
                    for index, (name, value) in enumerate(fields.items())
                },
                "tags": list(tags),
            }
            self.decks.add(deck_name)
            result.append(note_id)
        if self.fail_after_first_add:
            raise RuntimeError("unknown add outcome")
        return result

    def store_media_path(self, path: Path, filename: str | None = None) -> None:
        self.media[filename or path.name] = path.read_bytes()

    def store_media_batch(
        self,
        entries: list[tuple[str, bytes]],
    ) -> list[MediaStoreReceipt]:
        receipts: list[MediaStoreReceipt] = []
        for filename, content in entries:
            existing = self.media.get(filename)
            if existing is not None and existing != content:
                raise RuntimeError("destination media collision")
        for filename, content in entries:
            absent_at_preflight = filename not in self.media
            self.media.setdefault(filename, content)
            receipts.append(
                MediaStoreReceipt(
                    filename=filename,
                    size=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    absent_at_preflight=absent_at_preflight,
                )
            )
        return receipts

    def retrieve_media_file(self, filename: str) -> bytes | None:
        return self.media.get(filename)

    def delete_notes(self, note_ids: list[int]) -> None:
        for note_id in note_ids:
            self.notes.pop(note_id, None)
        if self.fail_after_next_delete:
            self.fail_after_next_delete = False
            raise RuntimeError("unknown delete outcome")


class _Audit:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def record(self, event_type: str, **values: object) -> object:
        self.events.append((event_type, values))
        return object()


def _request() -> StudyTargetCloneRequest:
    return StudyTargetCloneRequest(
        source_discord_user_id=111,
        destination_discord_user_id=222,
        expected_source_profile_name="Source Profile",
        expected_source_target_id="source-target",
        expected_source_deck_name="Chinese",
        expected_source_model_name="Chinese Model",
        expected_source_note_count=2,
        expected_source_card_count=2,
        expected_destination_profile_name="Destination Profile",
        expected_destination_current_target_id="destination-current",
        destination_target_id="canary-target",
        destination_display_name="Chinese Canary",
        destination_deck_name="Canary::Chinese",
        expected_destination_model_name="Chinese Model",
        expected_source_media_count=1,
        expected_clone_note_count=2,
        expected_clone_card_count=2,
    )


def _account(
    user_id: int,
    account_id: str,
    profile_name: str,
    sync_key: str,
) -> AnkiAccount:
    return AnkiAccount(
        account_id=account_id,
        app_user_id=user_id,
        display_label=profile_name,
        anki_runtime_id="primary",
        anki_profile_name=profile_name,
        registration_status="registered",
        sync_status="succeeded",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json=f'{{"syncKey":"{sync_key}"}}',
        created_at="",
        updated_at="",
    )


def _target(
    target_id: str,
    user_id: int,
    account_id: str,
    deck_name: str,
    *,
    enabled: bool,
) -> StudyTarget:
    return StudyTarget(
        target_id=target_id,
        app_user_id=user_id,
        anki_account_id=account_id,
        display_name=target_id,
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        deck_name=deck_name,
        lookup_deck_name=deck_name,
        model_name="Chinese Model",
        enabled=enabled,
        default_for_language=target_id != "canary-target",
        guild_id=None,
        channel_id=None,
        created_at="",
        updated_at="",
    )


def _note_row(
    note_id: int,
    card_id: int,
    note_key: str,
    text: str,
    deck_name: str,
) -> dict[str, object]:
    return {
        "noteId": note_id,
        "cards": [card_id],
        "modelName": "Chinese Model",
        "deckName": deck_name,
        "fields": {
            "NoteKey": {"value": note_key, "order": 0},
            "Text": {"value": text, "order": 1},
            "Audio": {"value": "", "order": 2},
        },
        "tags": ["source-tag"],
    }


if __name__ == "__main__":
    unittest.main()
