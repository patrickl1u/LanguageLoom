"""Tests for optimistic edits with independent post-write sync outcomes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
    MutationIdentity,
    PostWriteSyncState,
    PreWriteSyncRetryableError,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    EditMediaUnavailableError,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from tests.helpers.editing_services import (
    _editing_services,
)
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


class _Repository:
    sync_after_write = True

    def __init__(self) -> None:
        self.revision_error: Exception | None = None
        self.write_error: Exception | None = None
        self.pre_sync_error: Exception | None = None
        self.post_sync_error: Exception | None = None
        self.update_calls = 0
        self.sync_calls = 0
        self.events: list[str] = []
        self.stored_media: list[str] = []
        self.media_error: Exception | None = None

    def store_media_path(self, path: Path) -> None:
        if self.media_error is not None:
            raise self.media_error
        self.stored_media.append(path.name)

    def ensure_note_revision(self, note_id: int, expected_revision: str) -> None:
        del note_id, expected_revision
        self.events.append("ensure_revision")
        if self.revision_error is not None:
            raise self.revision_error

    def update_note_fields_after_revision_check(
        self,
        note_id: int,
        fields: dict[str, str],
        *,
        expected_revision: str,
    ) -> str:
        self.update_calls += 1
        self.events.append("update")
        if self.write_error is not None:
            raise self.write_error
        return "revision-2"

    def store_media_data(self, filename: str, data: str) -> None:
        del data
        self.events.append("store_media")
        self.stored_media.append(filename)

    def sync_full(self) -> None:
        self.sync_calls += 1
        self.events.append("sync")
        if self.sync_calls == 1 and self.pre_sync_error is not None:
            raise self.pre_sync_error
        if self.sync_calls > 1 and self.post_sync_error is not None:
            raise self.post_sync_error


class EditNoteMutationTests(unittest.TestCase):
    def test_all_media_must_be_readable_and_nonempty_before_any_anki_operation(self):
        with TemporaryDirectory() as directory:
            good, bad = Path(directory) / "good.mp3", Path(directory) / "bad.mp3"
            good.write_bytes(b"audio")
            for invalid in ("missing", "empty", "directory", "unreadable"):
                with self.subTest(invalid=invalid):
                    repository = _Repository()
                    state = _state()
                    service = EditNoteMutationService(repository, ImmediateMutationSyncCoordinator())
                    if invalid == "empty":
                        bad.touch()
                    elif invalid == "directory":
                        bad.unlink()
                        bad.mkdir()
                    elif invalid == "unreadable":
                        bad.rmdir()
                        bad.write_bytes(b"audio")
                    original_open = Path.open

                    def open_media(path, *args, invalid=invalid, original_open=original_open, **kwargs):
                        if invalid == "unreadable" and path == bad:
                            raise PermissionError("private path")
                        return original_open(path, *args, **kwargs)

                    with patch.object(Path, "open", open_media), self.assertRaises(EditMediaUnavailableError):
                        service.update_fields(state, {"Audio": "[sound:bad.mp3]"}, [good, bad], mutation_identity=MutationIdentity("missing"))
                    self.assertEqual(repository.events, [])
                    self.assertEqual(repository.stored_media, [])
                    self.assertEqual(state.fields, {"Definition": "old"})

    def test_media_disappearing_during_sync_cannot_write_note_fields(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audio.mp3"
            path.write_bytes(b"audio")
            repository = _Repository()
            repository.media_error = FileNotFoundError("removed after validation")
            service = EditNoteMutationService(repository, ImmediateMutationSyncCoordinator())
            with self.assertRaises(EditMutationRecoveryRequiredError):
                service.update_fields(_state(), {"Audio": "[sound:audio.mp3]"}, [path], mutation_identity=MutationIdentity("race"))
            self.assertEqual(repository.update_calls, 0)
            self.assertEqual(repository.sync_calls, 1)

    def test_sync_transport_failure_preserves_committed_fields_and_revision(self) -> None:
        repository = _Repository()
        repository.post_sync_error = ConnectionResetError("lost sync response")
        state = _state()
        service = EditNoteMutationService(
            repository=repository,
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        result = service.update_fields(
            state,
            {"Definition": "new"},
            mutation_identity=MutationIdentity("edit-1"),
        )

        self.assertEqual(state.fields["Definition"], "new")
        self.assertEqual(state.revision, "revision-2")
        self.assertEqual(result.fields, {"Definition": "new"})
        self.assertEqual(result.mutation.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(repository.update_calls, 1)
        self.assertEqual(repository.sync_calls, 2)
        self.assertEqual(
            repository.events,
            ["sync", "ensure_revision", "update", "sync"],
        )

    def test_preflight_failure_prevents_every_edit_mutation(self) -> None:
        repository = _Repository()
        repository.pre_sync_error = ConnectionResetError("offline")
        state = _state()
        service = EditNoteMutationService(
            repository=repository,
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        with self.assertRaises(PreWriteSyncRetryableError):
            service.update_fields(
                state,
                {"Definition": "new"},
                mutation_identity=MutationIdentity("edit-preflight-blocked"),
            )

        self.assertEqual(repository.events, ["sync"])
        self.assertEqual(repository.update_calls, 0)
        self.assertEqual(state.fields["Definition"], "old")
        self.assertEqual(state.revision, "revision-1")

    def test_precommit_failure_still_raises_and_does_not_post_sync(self) -> None:
        repository = _Repository()
        repository.revision_error = RuntimeError("revision conflict")
        state = _state()
        service = EditNoteMutationService(
            repository=repository,
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        with self.assertRaisesRegex(RuntimeError, "revision conflict"):
            service.update_fields(
                state,
                {"Definition": "new"},
                mutation_identity=MutationIdentity("edit-2"),
            )

        self.assertEqual(state.fields["Definition"], "old")
        self.assertEqual(state.revision, "revision-1")
        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(repository.events, ["sync", "ensure_revision"])

    def test_media_write_then_field_failure_is_blocked_without_post_write_sync(
        self,
    ) -> None:
        repository = _Repository()
        repository.write_error = ConnectionResetError("private transport detail")
        state = _state()
        coordinator = ImmediateMutationSyncCoordinator()
        service = EditNoteMutationService(
            repository=repository,
            sync_coordinator=coordinator,
        )

        with self.assertRaises(EditMutationRecoveryRequiredError) as raised:
            service.update_image_field(
                state,
                "Image",
                "new.png",
                b"image",
                mutation_identity=MutationIdentity("edit-media-partial"),
            )

        self.assertEqual(repository.stored_media, ["new.png"])
        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(coordinator.arm_calls, 1)
        self.assertEqual(coordinator.block_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )
        self.assertIn("Do not retry", str(raised.exception))
        self.assertNotIn("private transport detail", str(raised.exception))


def _state() -> NoteEditState:
    return NoteEditState(
        note_id=7,
        note_key="note-key",
        revision="revision-1",
        fields={"Definition": "old"},
        template_id="template",
    )


class EditMutationMediaTests(unittest.TestCase):
    def test_update_fields_stores_existing_media_and_respects_sync_flag(self) -> None:
        repository = Mock()
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        runtime = _editing_services(repository=repository)
        with tempfile.TemporaryDirectory() as temp_dir:
            existing = Path(temp_dir) / "audio.mp3"
            existing.write_bytes(b"audio")

            state = _state()
            runtime.mutations.update_fields(
                state,
                {"Definition": "updated"},
                [existing],
                sync=False,
                mutation_identity=MutationIdentity("update-fields"),
            )

        repository.store_media_path.assert_called_once_with(existing)
        repository.update_note_fields_after_revision_check.assert_called_once_with(
            state.note_id,
            {"Definition": "updated"},
            expected_revision="revision-1",
        )
        self.assertEqual(state.revision, "revision-2")
        repository.sync_full.assert_called_once_with()
