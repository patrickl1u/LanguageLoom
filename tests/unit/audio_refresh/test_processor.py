"""Connected refresh processing uses real persistence, gateway ownership and sync."""

from dataclasses import replace
from datetime import timedelta
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest

from anki_builder_app.anki_runtime.models import (
    AnkiOperationPriority,
    AnkiOperationAccessMode,
)
from anki_builder_app.audio.models import AudioResult
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, CHINESE_VOICES
from anki_builder_app.audio_refresh.models import AudioRefreshCounts
from anki_builder_app.audio_refresh.recognition import (
    AudioRecording,
    audio_field_sha256,
)
from anki_builder_app.languages.registry import LanguageRegistry
from anki_builder_app.user_sync.models import AnkiUserSyncWorkKind
from tests.helpers.audio_refresh_runtime import (
    generated_fields,
    processor_fixture,
    seed_note,
    settle_recovery,
)


class AudioRefreshProcessorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.fixture = processor_fixture(Path(self.temporary.name))
        self.refresh = self.fixture.refresh
        self.addCleanup(self.assert_clean_workers)

    def assert_clean_workers(self):
        self.assertEqual(self.fixture.manager.drain_status()["open_sessions"], 0)
        self.assertFalse(
            any(
                thread.name == "audio-refresh-lease" for thread in threading.enumerate()
            )
        )

    def run_note(self):
        job = self.refresh.start()
        self.assertTrue(
            self.fixture.worker.run_once()
        )  # Inventory is its own short quantum.
        self.assertTrue(self.fixture.worker.run_once())
        return self.refresh.repository.get_job(job.id)

    def test_real_pipeline_updates_both_clips_without_anki_lane_during_synthesis(self):
        note_id = seed_note(self.fixture)
        original = dict(self.fixture.backend.fields_by_note[note_id])
        observed_free = []

        def during_synthesis():
            self.assertEqual(self.fixture.manager.drain_status()["open_sessions"], 0)
            job = self.refresh.service.status_for_owner(self.refresh.context)
            with self.fixture.runtime.repository(
                job, operation_id="competing-read", read_only=True
            ) as repository:
                observed_free.append(repository.client.invoke("version"))

        self.fixture.edge.on_synthesize = during_synthesis
        job = self.run_note()
        self.assertEqual(observed_free, [5, 5])
        self.assertEqual(job.state, "waiting_sync")
        self.assertEqual(job.counts, AudioRefreshCounts(updated=2))
        self.assertEqual((job.processed_notes, job.total_notes), (1, 1))
        self.assertEqual(job.sync_state, "pending")
        self.assertEqual(self.fixture.backend.sync_calls, 1)
        self.assertNotIn(
            "ankiBuilderMediaSyncStart",
            [action for action, _ in self.fixture.backend.calls],
        )
        fields = self.fixture.backend.fields_by_note[note_id]
        self.assertEqual(
            {name for name in fields if fields[name] != original[name]},
            {"Audio", "SentenceAudio"},
        )
        self.assertEqual(len(self.fixture.edge.calls), 2)
        self.assertTrue(
            all(
                call[2]["voice"] == CHINESE_DEFAULT_VOICE.settings.voice
                for call in self.fixture.edge.calls
            )
        )
        self.assertTrue(
            all(
                call[2]["deadline_monotonic"] is not None
                for call in self.fixture.edge.calls
            )
        )
        self.assertTrue(
            all(
                operation.priority is AnkiOperationPriority.BACKGROUND
                for operation in self.fixture.transport.operations
            )
        )
        self.assertEqual(
            [operation.access_mode for operation in self.fixture.transport.operations][
                -1
            ],
            AnkiOperationAccessMode.NORMAL,
        )
        self.assertEqual(
            self.refresh.repository.recordings_for_note(job.snapshot, note_id), {}
        )
        recovery = settle_recovery(self.fixture)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].status, "succeeded")
        self.assertFalse(self.fixture.worker.run_once())
        completed = self.refresh.repository.get_job(job.id)
        self.assertEqual(
            (completed.state, completed.sync_state), ("completed", "synchronized")
        )
        self.assertIn(
            "ankiBuilderMediaSyncStart",
            [action for action, _ in self.fixture.backend.calls],
        )
        recordings = self.refresh.repository.recordings_for_note(job.snapshot, note_id)
        self.assertEqual(set(recordings), {"word", "sentence"})
        for role, field in (("word", "Audio"), ("sentence", "SentenceAudio")):
            name = fields[field][7:-1]
            self.assertEqual(
                recordings[role].media_sha256,
                hashlib.sha256(
                    self.fixture.backend.media_by_filename[name]
                ).hexdigest(),
            )
        self.assertEqual(
            list(
                (self.fixture.path / "runtime/operations/audio-refresh").rglob("*.mp3")
            ),
            [],
        )
        self.assertFalse(self.fixture.worker.run_once())

    def test_custom_and_empty_audio_are_preserved_without_tts_or_writes(self):
        note_id = seed_note(
            self.fixture, Audio="[sound:my-recording.mp3]", SentenceAudio=""
        )
        original = dict(self.fixture.backend.fields_by_note[note_id])
        job = self.run_note()
        self.assertEqual(job.counts, AudioRefreshCounts(preserved=2))
        self.assertEqual(self.fixture.edge.calls, [])
        self.assertEqual(self.fixture.backend.fields_by_note[note_id], original)
        self.assertNotIn(
            "updateNoteFields", [action for action, _ in self.fixture.backend.calls]
        )

    def test_current_generated_voice_is_not_synthesized_again(self):
        fields = generated_fields(self.fixture, voice=CHINESE_DEFAULT_VOICE)
        seed_note(self.fixture, **fields)
        job = self.run_note()
        self.assertEqual(job.counts, AudioRefreshCounts(current=2))
        self.assertEqual(self.fixture.edge.calls, [])
        self.assertEqual(self.fixture.backend.sync_calls, 0)

    def test_manual_guard_preserves_audio_with_a_generated_filename(self):
        note_id = seed_note(self.fixture)
        original = dict(self.fixture.backend.fields_by_note[note_id])
        job = self.refresh.start()
        guards = {
            role: AudioRecording(
                "manual",
                "",
                "",
                audio_field_sha256(original[field]),
                "a" * 64,
                "",
                "manual-write-response-was-lost",
            )
            for role, field in (("word", "Audio"), ("sentence", "SentenceAudio"))
        }
        self.refresh.repository.prepare_manual_recordings(job.snapshot, note_id, guards)
        self.assertTrue(self.fixture.worker.run_once())
        self.assertTrue(self.fixture.worker.run_once())
        outcome = self.refresh.repository.get_job(job.id)
        self.assertEqual(outcome.counts, AudioRefreshCounts(preserved=2))
        self.assertEqual(self.fixture.edge.calls, [])
        self.assertEqual(self.fixture.backend.fields_by_note[note_id], original)

    def test_manual_guard_added_during_synthesis_stops_refresh_before_write(self):
        note_id = seed_note(self.fixture)
        original = dict(self.fixture.backend.fields_by_note[note_id])
        filename = original["Audio"][7:-1]
        manual_bytes = b"manual-recording-kept-the-same-sound-tag"

        def manual_edit_during_synthesis():
            job = self.refresh.service.status_for_owner(self.refresh.context)
            self.refresh.repository.prepare_manual_recordings(
                job.snapshot,
                note_id,
                {
                    "word": AudioRecording(
                        "manual",
                        "",
                        "",
                        audio_field_sha256(original["Audio"]),
                        hashlib.sha256(manual_bytes).hexdigest(),
                        "",
                        "concurrent-manual-edit",
                    )
                },
            )
            self.fixture.backend.media_by_filename[filename] = manual_bytes

        self.fixture.edge.on_synthesize = manual_edit_during_synthesis
        outcome = self.run_note()
        self.assertEqual(len(self.fixture.edge.calls), 2)
        self.assertEqual(outcome.counts, AudioRefreshCounts(preserved=2))
        self.assertEqual(self.fixture.backend.fields_by_note[note_id], original)
        self.assertEqual(
            self.fixture.backend.media_by_filename, {filename: manual_bytes}
        )
        actions = [action for action, _ in self.fixture.backend.calls]
        self.assertNotIn("storeMediaFile", actions)
        self.assertNotIn("updateNoteFields", actions)

    def test_profile_deleted_during_synthesis_loses_claim_before_upload(self):
        note_id = seed_note(self.fixture)
        original = dict(self.fixture.backend.fields_by_note[note_id])
        job = self.refresh.start()
        self.assertTrue(self.fixture.worker.run_once())

        def delete_profile():
            self.refresh.users.targets.delete_targets((self.refresh.profile.profile_id,))

        self.fixture.edge.on_synthesize = delete_profile
        self.assertTrue(self.fixture.worker.run_once())
        self.assertIsNone(self.refresh.repository.get_job(job.id))
        self.assertFalse(self.fixture.worker.run_once())
        self.assertEqual(self.fixture.backend.fields_by_note[note_id], original)
        actions = [action for action, _ in self.fixture.backend.calls]
        self.assertNotIn("storeMediaFile", actions)
        self.assertNotIn("updateNoteFields", actions)

    def test_voice_change_during_preflight_cancels_before_any_media_or_note_write(self):
        note_id = seed_note(self.fixture)
        original = dict(self.fixture.backend.fields_by_note[note_id])

        def change_voice(sync_number):
            if sync_number == 1:
                current = self.refresh.settings.read(self.refresh.profile)
                self.refresh.settings.save(
                    self.refresh.context,
                    expected=current,
                    voice_id=CHINESE_VOICES[2].preset_id,
                    example_difficulty=current.example_difficulty,
                    chinese_display=current.chinese_display,
                )

        self.fixture.backend.on_sync = change_voice
        job = self.run_note()
        self.assertEqual(job.state, "cancelled")
        self.assertTrue(job.cancel_requested)
        self.assertEqual(self.fixture.backend.fields_by_note[note_id], original)
        self.assertNotIn(
            "storeMediaFile", [action for action, _ in self.fixture.backend.calls]
        )
        self.assertNotIn(
            "updateNoteFields", [action for action, _ in self.fixture.backend.calls]
        )

    def test_changed_note_revision_preserves_the_concurrent_edit(self):
        note_id = seed_note(self.fixture)
        original_audio = self.fixture.backend.fields_by_note[note_id]["Audio"]
        self.fixture.edge.on_synthesize = lambda: self.fixture.backend.fields_by_note[
            note_id
        ].update(Definition="concurrent manual edit")
        job = self.run_note()
        self.assertEqual(job.counts, AudioRefreshCounts(preserved=2))
        self.assertEqual(
            self.fixture.backend.fields_by_note[note_id]["Definition"],
            "concurrent manual edit",
        )
        self.assertEqual(
            self.fixture.backend.fields_by_note[note_id]["Audio"], original_audio
        )
        self.assertNotIn(
            "storeMediaFile", [action for action, _ in self.fixture.backend.calls]
        )

    def test_failed_synthesis_counts_failed_clips_without_replacing_old_audio(self):
        note_id = seed_note(self.fixture)
        original = dict(self.fixture.backend.fields_by_note[note_id])
        self.fixture.edge.empty = True
        job = self.run_note()
        self.assertEqual(job.state, "completed_with_errors")
        self.assertEqual(job.counts, AudioRefreshCounts(failed=2))
        self.assertEqual(self.fixture.backend.fields_by_note[note_id], original)
        self.assertEqual(self.fixture.backend.sync_calls, 0)

    def test_missing_outside_cache_and_symlink_outputs_never_replace_existing_audio(
        self,
    ):
        for kind in ("missing", "outside", "symlink", "no_path"):
            with self.subTest(kind=kind):
                path = self.fixture.path / kind
                path.mkdir()
                fixture = processor_fixture(path)
                note_id = seed_note(fixture)
                original = dict(fixture.backend.fields_by_note[note_id])
                outside = path / "outside.mp3"
                outside.write_bytes(b"outside-owned-test-file")

                def invalid_synthesis(request, kind=kind, outside=outside):
                    cache = Path(request.output_dir)
                    cache.mkdir(parents=True, exist_ok=True)
                    output = cache / "result.mp3"
                    if kind == "outside":
                        output = outside
                    elif kind == "symlink":
                        output.symlink_to(outside)
                    return AudioResult(
                        f"[sound:{output.name}]",
                        None if kind == "no_path" else output,
                    )

                audio = AudioService(
                    LanguageRegistry(
                        {"zh": SimpleNamespace(synthesize=invalid_synthesis)}
                    )
                )
                processor = replace(fixture.processor, audio=audio)
                worker = replace(fixture.worker, processor=processor)
                job = fixture.refresh.start()
                self.assertTrue(worker.run_once())
                self.assertTrue(worker.run_once())
                outcome = fixture.refresh.repository.get_job(job.id)
                self.assertEqual(outcome.counts, AudioRefreshCounts(failed=2))
                self.assertEqual(fixture.backend.fields_by_note[note_id], original)
                self.assertEqual(fixture.backend.media_by_filename, {})
                self.assertEqual(outside.read_bytes(), b"outside-owned-test-file")
                self.assertEqual(fixture.manager.drain_status()["open_sessions"], 0)

    def test_staged_bytes_survive_cache_overwrite_and_cleanup_preserves_other_files(
        self,
    ):
        note_id = seed_note(self.fixture)
        job = self.refresh.start()
        self.assertTrue(self.fixture.worker.run_once())
        directory = self.fixture.path / "runtime/operations/audio-refresh" / job.id
        directory.mkdir(parents=True)
        unrelated = directory / "zh_tts_unrelated.mp3"
        unrelated.write_bytes(b"retained-for-a-different-operation")
        sibling = directory.parent / "other-job"
        sibling.mkdir()
        other_job = sibling / "keep.mp3"
        other_job.write_bytes(b"another-job")
        expected_audio = []

        def overwrite_cache_after_staging(sync_number):
            if sync_number == 1:
                for _text, path, _settings in self.fixture.edge.calls:
                    expected_audio.append(path.read_bytes())
                    path.write_bytes(b"later-cache-writer")

        self.fixture.backend.on_sync = overwrite_cache_after_staging
        self.assertTrue(self.fixture.worker.run_once())
        outcome = self.refresh.repository.get_job(job.id)
        self.assertEqual(outcome.counts, AudioRefreshCounts(updated=2))
        fields = self.fixture.backend.fields_by_note[note_id]
        actual_audio = [
            self.fixture.backend.media_by_filename[fields[field][7:-1]]
            for field in ("Audio", "SentenceAudio")
        ]
        self.assertEqual(actual_audio, expected_audio)
        self.assertTrue(
            all(
                path.read_bytes() == b"later-cache-writer"
                for _text, path, _settings in self.fixture.edge.calls
            )
        )
        self.assertEqual(list(directory.glob("*.mp3")), [unrelated])
        self.assertEqual(unrelated.read_bytes(), b"retained-for-a-different-operation")
        self.assertEqual(other_job.read_bytes(), b"another-job")

    def test_uncertain_write_keeps_exact_artifacts_and_blocks_blind_replay(self):
        note_id = seed_note(self.fixture)
        self.fixture.backend.fail_update = True
        job = self.run_note()
        self.assertEqual(job.state, "blocked")
        self.assertEqual(job.generation_state, "uncertain")
        self.assertEqual(job.counts.updated, 0)
        directory = self.fixture.path / "runtime/operations/audio-refresh" / job.id
        report = json.loads((directory / "retained.json").read_text())
        self.assertEqual(report["owner"], "audio_refresh_recovery")
        self.assertEqual(report["job_id"], job.id)
        self.assertEqual(
            set(report["artifacts"]), {path.name for path in directory.glob("*.mp3")}
        )
        self.assertEqual(len(report["artifacts"]), 2)
        self.assertNotIn("學習", json.dumps(report))
        self.assertEqual(len(self.fixture.edge.calls), 2)
        self.assertFalse(self.fixture.worker.run_once())
        self.assertEqual(len(self.fixture.edge.calls), 2)
        with self.refresh.users.unit_of_work.open() as work:
            self.assertTrue(
                work.mutation_outcomes.has_unresolved_for_user(job.snapshot.app_user_id)
            )
        self.assertEqual(
            self.refresh.repository.recordings_for_note(job.snapshot, note_id), {}
        )

    def test_postwrite_sync_failure_is_pending_without_losing_committed_audio(self):
        note_id = seed_note(self.fixture)
        original_audio = self.fixture.backend.fields_by_note[note_id]["Audio"]
        self.fixture.backend.fail_sync_number = 2
        job = self.run_note()
        self.assertEqual(self.fixture.backend.sync_calls, 1)
        recovery = settle_recovery(self.fixture)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].status, "pending")
        job = self.refresh.repository.get_job(job.id)
        self.assertEqual(job.counts, AudioRefreshCounts(updated=2))
        self.assertEqual(job.state, "waiting_sync")
        self.assertEqual(job.sync_state, "pending")
        self.assertNotEqual(
            self.fixture.backend.fields_by_note[note_id]["Audio"], original_audio
        )
        # Pending collection verification is not permission to recognize these
        # bytes as generated on a future refresh, even though the local write won.
        self.assertEqual(
            self.refresh.repository.recordings_for_note(job.snapshot, note_id), {}
        )
        self.assertEqual(
            list(
                (self.fixture.path / "runtime/operations/audio-refresh").rglob("*.mp3")
            ),
            [],
        )

    def test_failed_background_postcondition_blocks_later_notes_and_provenance(self):
        first_id = seed_note(self.fixture)
        second_id = seed_note(self.fixture, NoteKey="later-note")
        second_before = dict(self.fixture.backend.fields_by_note[second_id])
        job = self.run_note()
        self.assertEqual((job.processed_notes, job.total_notes), (1, 2))

        def remote_change_during_collection_sync(sync_number):
            if sync_number == 2:
                self.fixture.backend.fields_by_note[first_id]["Audio"] = (
                    "[sound:server-changed.mp3]"
                )

        self.fixture.backend.on_sync = remote_change_during_collection_sync
        recovery = settle_recovery(self.fixture)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].status, "failed")
        self.assertFalse(self.fixture.worker.run_once())
        outcome = self.refresh.repository.get_job(job.id)
        self.assertEqual(
            (outcome.state, outcome.sync_state), ("blocked", "remote_state_conflict")
        )
        self.assertEqual(self.fixture.backend.fields_by_note[second_id], second_before)
        self.assertEqual(
            self.refresh.repository.recordings_for_note(outcome.snapshot, first_id), {}
        )
        self.assertEqual(len(self.fixture.edge.calls), 2)

    def test_verified_collection_allows_next_note_while_media_remains_pending(self):
        first_id = seed_note(self.fixture)
        second_id = seed_note(self.fixture, NoteKey="later-note")
        second_before = dict(self.fixture.backend.fields_by_note[second_id])
        job = self.run_note()
        self.assertTrue(self.fixture.worker.run_once())
        before_proof = self.refresh.repository.get_job(job.id)
        self.assertEqual(before_proof.processed_notes, 1)
        self.assertEqual(self.fixture.backend.sync_calls, 1)
        self.assertEqual(self.fixture.backend.fields_by_note[second_id], second_before)
        self.assertEqual(len(self.fixture.edge.calls), 2)
        self.fixture.backend.media_pending = True
        recovery = settle_recovery(self.fixture)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(
            (recovery[0].status, recovery[0].work_kind),
            ("pending", AnkiUserSyncWorkKind.MEDIA),
        )
        waiting = self.refresh.repository.get_job(job.id)
        self.assertEqual(
            (waiting.state, waiting.sync_state), ("waiting_sync", "media_pending")
        )
        self.assertEqual(self.fixture.backend.fields_by_note[second_id], second_before)
        self.assertEqual(
            len(
                self.refresh.repository.recordings_for_note(waiting.snapshot, first_id)
            ),
            2,
        )
        self.refresh.clock.now += timedelta(seconds=5)
        self.assertTrue(self.fixture.worker.run_once())
        continued = self.refresh.repository.get_job(job.id)
        self.assertEqual((continued.processed_notes, continued.counts.updated), (2, 4))
        self.assertEqual(
            (continued.state, continued.sync_state), ("waiting_sync", "pending")
        )
        self.assertNotEqual(
            self.fixture.backend.fields_by_note[second_id]["Audio"],
            second_before["Audio"],
        )
        self.assertEqual(
            self.refresh.repository.recordings_for_note(continued.snapshot, second_id),
            {},
        )
        self.fixture.backend.media_pending = False
        due = self.fixture.sync_queue.enqueue(
            app_user_id=job.snapshot.app_user_id,
            work_kind=AnkiUserSyncWorkKind.MEDIA,
            delay_seconds=0,
        )
        self.assertEqual(due.id, recovery[0].id)
        continuation = self.fixture.sync_worker.run_once(max_jobs=2)
        self.assertEqual(len(continuation), 2)
        recovered = [
            result for result in continuation
            if result.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
        ]
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0].status, "succeeded")
        media = next(result for result in continuation if result.id == due.id)
        if media.status == "pending":
            # An older media job can be admitted before the newer mutation
            # recovery, and must defer. Re-admit it after recovery, without
            # depending on wall-clock timestamps or sleeping through backoff.
            self.fixture.sync_queue.enqueue(
                app_user_id=job.snapshot.app_user_id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
                delay_seconds=0,
            )
            continuation = settle_recovery(self.fixture)
            self.assertEqual(len(continuation), 1)
            media = continuation[0]
        self.assertEqual((media.id, media.status), (due.id, "succeeded"))
        self.assertFalse(self.fixture.worker.run_once())
        completed = self.refresh.repository.get_job(job.id)
        self.assertEqual(
            (completed.state, completed.sync_state), ("completed", "synchronized")
        )
