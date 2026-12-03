"""Durable manual protection precedes Anki; observations follow known writes."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.audio_refresh.edit_mutation import ProvenanceEditNoteMutationService
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError, MutationCommitState, MutationIdentity,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


class _Repository:
    sync_after_write = True

    def __init__(self, events):
        self.events = events
        self.profile = StudyProfile("target", "Chinese", "runtime", "Deck", "Model", owner_user_id=101)
        self.operation_context = AnkiOperationContext(
            "session", "edit_audio", "runtime", "Collection", "account", 1, 101, "target",
        )
        self.write_error = None

    def sync_full(self):
        self.events.append("sync")

    def ensure_note_revision(self, note_id, revision):
        self.events.append("revision")

    def store_media_path(self, path):
        self.events.append("media")

    def update_note_fields_after_revision_check(self, note_id, fields, *, expected_revision):
        self.events.append("write")
        if self.write_error:
            raise self.write_error
        return "revision-2"


class _Observer:
    def __init__(self, events):
        self.events = events
        self.guard_error = None
        self.record_error = None
        self.observations = []

    def prepare_manual_audio(self, **kwargs):
        self.events.append("guard")
        if self.guard_error:
            raise self.guard_error

    def record_updated_audio(self, **kwargs):
        self.events.append("record")
        self.observations.append(kwargs)
        if self.record_error:
            raise self.record_error


class ProvenanceEditMutationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "audio.mp3"
        self.path.write_bytes(b"synthetic audio")
        self.events = []
        self.repository = _Repository(self.events)
        self.observer = _Observer(self.events)
        self.service = ProvenanceEditNoteMutationService(
            self.repository, ImmediateMutationSyncCoordinator(), self.observer,
        )
        self.state = NoteEditState(
            12, "note", {"Audio": "old", "ExampleFrag": "old example"},
            profile_id="target", revision="revision-1",
        )

    def update(self, *, origin="manual", sync=True):
        return self.service.update_fields(
            self.state, {"Audio": "[sound:audio.mp3]", "ExampleFrag": "new example"},
            [self.path], sync=sync, mutation_identity=MutationIdentity("confirmed"), audio_origin=origin,
        )

    def test_manual_guard_precedes_every_anki_operation_and_record_uses_committed_state(self):
        result = self.update()
        self.assertEqual(self.events, ["guard", "sync", "revision", "media", "write", "sync", "record"])
        observed = self.observer.observations[0]
        self.assertEqual(observed["origin"], "manual")
        self.assertEqual(observed["profile"], self.repository.profile)
        self.assertEqual(observed["operation"], self.repository.operation_context)
        self.assertEqual(observed["state_fields"]["ExampleFrag"], "new example")
        self.assertEqual(observed["mutation"].commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.mutation.identity.operation_id, "confirmed")

    def test_failed_guard_prevents_all_anki_calls(self):
        self.observer.guard_error = OSError("unavailable persistence")
        with self.assertRaises(OSError):
            self.update()
        self.assertEqual(self.events, ["guard"])
        self.assertEqual(self.state.fields["Audio"], "old")

    def test_failed_postcommit_observation_cannot_hide_write_and_guard_remains(self):
        self.observer.record_error = OSError("private provider or card text")
        with self.assertLogs("anki_builder_app.audio_refresh.edit_mutation", level="WARNING") as logs:
            result = self.update()
        self.assertEqual(result.mutation.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(self.state.fields["Audio"], "[sound:audio.mp3]")
        self.assertEqual(self.events.count("write"), 1)
        self.assertEqual(self.events[0], "guard")
        self.assertIn("OSError", logs.output[0])
        self.assertNotIn("private provider or card text", logs.output[0])

    def test_partial_write_retains_prepared_guard_without_generated_publication(self):
        self.repository.write_error = ConnectionResetError("unknown write outcome")
        with self.assertRaises(EditMutationRecoveryRequiredError):
            self.update()
        self.assertEqual(self.events[0], "guard")
        self.assertNotIn("record", self.events)
        self.assertEqual(self.state.fields["Audio"], "old")

    def test_generated_and_uncompleted_compound_edits_publish_only_when_completed(self):
        self.update(origin="generated", sync=False)
        self.assertNotIn("guard", self.events)
        self.assertNotIn("record", self.events)
        self.assertEqual(self.events.count("write"), 1)

    def test_unbound_or_foreign_personal_profile_rejects_manual_write(self):
        self.repository.operation_context = None
        with self.assertRaisesRegex(ValueError, "bound operation"):
            self.update()
        self.assertEqual(self.events, [])
        self.repository.operation_context = AnkiOperationContext(
            "session", "edit_audio", "runtime", "Collection", "account", 1, 101, "target",
        )
        self.state.profile_id = "different-target"
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.update()
        self.assertEqual(self.events, [])

    def test_system_profile_remains_editable_without_refresh_guards(self):
        self.repository.profile = replace(self.repository.profile, owner_user_id=None)
        self.repository.operation_context = None
        self.update()
        self.assertNotIn("guard", self.events)
        self.assertNotIn("record", self.events)
        self.assertEqual(self.events.count("write"), 1)


if __name__ == "__main__":
    unittest.main()
