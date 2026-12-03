"""Manual preservation and generated provenance at real canonical persistence."""

from dataclasses import replace
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.models import AudioRole
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE
from anki_builder_app.audio_refresh.provenance import SqliteAudioProvenanceRecorder
from anki_builder_app.audio_refresh.recognition import (
    audio_field_sha256, audio_request_sha256, recognize_audio, standard_audio_requests,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState, MutationIdentity, PostWriteSyncOutcome, PostWriteSyncState,
    PreWriteSyncOutcome, PreWriteSyncState, pending_mutation,
)
from anki_builder_app.deck_content.templates import CardTemplateRegistry, ChineseVocabTemplate
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from tests.helpers.audio_refresh import refresh_fixture


class AudioProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.fixture = refresh_fixture(self.root / "canonical.sqlite3")
        self.profile = self.fixture.profile
        self.settings = self.fixture.settings.read(self.profile)
        self.snapshot = self.fixture.service.snapshot_for_owner(
            self.fixture.context, expected_settings=self.settings,
        )
        self.operation = AnkiOperationContext(
            "session-one", "edit_audio", self.snapshot.runtime_id,
            self.snapshot.anki_profile_name, self.snapshot.account_id,
            self.snapshot.app_user_id, self.profile.owner_user_id, self.profile.profile_id,
        )
        self.template = ChineseVocabTemplate()
        self.pack = ChineseLanguagePack(Mock(), Mock(), Mock(), Mock())
        self.index = Mock()
        self.index.cache_identity.return_value = "indextts-provenance-v1-" + "a" * 64
        self.recorder = SqliteAudioProvenanceRecorder(
            self.fixture.users.unit_of_work,
            CardTemplateRegistry({self.template.template_id: self.template}),
            LanguagePackRegistry({"chinese": self.pack}), self.index,
            self.fixture.settings, self.fixture.users.profile_repository(),
        )
        self.fields = {
            "Traditional": "學習", "Simplified": "学习", "Pinyin": "xué xí",
            "ExampleFrag": "我在<b>學習</b>。", "Audio": "", "SentenceAudio": "",
        }

    def asset(self, role, *, state_fields=None):
        fields = self.fields if state_fields is None else state_fields
        request = standard_audio_requests(
            self.pack, self.template.parse_existing_fields(fields), example_html=fields["ExampleFrag"],
        )[role]
        filename = AudioCache().filename(
            replace(request, voice=CHINESE_DEFAULT_VOICE.settings.voice),
            engine_id="indextts-edge", adapter_version="2", backend="edge",
            pad_seconds=0.6 if role is AudioRole.WORD else 0,
        )
        path = self.root / filename
        path.write_bytes(b"synthetic-generated-audio")
        return request, f"[sound:{filename}]", path

    def mutation(self, identity="committed", *, persist=True):
        result = replace(pending_mutation(
            MutationIdentity(identity), pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
        ), sync=PostWriteSyncOutcome(PostWriteSyncState.SYNCHRONIZED))
        if persist:
            with self.fixture.users.unit_of_work.open() as work:
                work.mutation_outcomes.record(
                    result, app_user_id=self.snapshot.app_user_id, operation_name="edit_audio",
                )
        return result

    def record(self, field, tag, path, *, origin="generated", mutation=None, state_fields=None, operation=None):
        state = dict(self.fields if state_fields is None else state_fields)
        state[field] = tag
        self.recorder.record_updated_audio(
            profile=self.profile, operation=operation or self.operation, note_id=12,
            state_fields=state, fields={field: tag}, paths=[path],
            mutation=mutation or self.mutation(), origin=origin,
        )

    def test_only_exact_known_generation_is_recorded_as_generated(self):
        for role, field in ((AudioRole.WORD, "Audio"), (AudioRole.SENTENCE, "SentenceAudio")):
            request, tag, path = self.asset(role)
            self.record(field, tag, path)
            recording = self.fixture.repository.recordings_for_note(self.snapshot, 12)[role.value]
            self.assertEqual(recording.origin, "generated")
            self.assertEqual(recording.voice_id, CHINESE_DEFAULT_VOICE.preset_id)
            self.assertEqual(recording.field_sha256, audio_field_sha256(tag))
            self.assertEqual(recording.request_sha256, audio_request_sha256(request))
            self.assertEqual(recording.media_sha256, hashlib.sha256(path.read_bytes()).hexdigest())
        self.index.load_model.assert_not_called()
        self.index.synthesize_to_mp3.assert_not_called()

    def test_explicit_manual_origin_preserves_even_normal_filename_and_bytes(self):
        request, tag, path = self.asset(AudioRole.WORD)
        self.record("Audio", tag, path, origin="manual")
        recording = self.fixture.repository.recordings_for_note(self.snapshot, 12)["word"]
        self.assertEqual(recording.origin, "manual")
        self.assertEqual(recording.request_sha256, "")
        self.assertFalse(recognize_audio(request, tag, recording=recording).eligible)

    def test_changed_inputs_and_unknown_media_are_conservatively_manual(self):
        _request, tag, path = self.asset(AudioRole.SENTENCE)
        state = dict(self.fields, ExampleFrag="Changed after preparation")
        self.record("SentenceAudio", tag, path, state_fields=state)
        recording = self.fixture.repository.recordings_for_note(self.snapshot, 12)["sentence"]
        self.assertEqual(recording.origin, "manual")
        unknown = self.root / "uploaded.mp3"
        unknown.write_bytes(b"custom recording")
        self.record("Audio", "[sound:uploaded.mp3]", unknown)
        self.assertEqual(self.fixture.repository.recordings_for_note(self.snapshot, 12)["word"].origin, "manual")

    def test_generated_sentence_uses_fields_after_confirmed_example_change(self):
        state = dict(self.fields, ExampleFrag="大家在<b>學習</b>。")
        request, tag, path = self.asset(AudioRole.SENTENCE, state_fields=state)
        self.record("SentenceAudio", tag, path, state_fields=state)
        recording = self.fixture.repository.recordings_for_note(self.snapshot, 12)["sentence"]
        self.assertEqual(recording.origin, "generated")
        self.assertEqual(recording.request_sha256, audio_request_sha256(request))

    def test_no_generated_provenance_without_canonical_committed_outcome(self):
        _request, tag, path = self.asset(AudioRole.WORD)
        for state in (MutationCommitState.ARMED, MutationCommitState.NO_CHANGES):
            self.record("Audio", tag, path, mutation=replace(self.mutation(persist=False), commit_state=state))
            self.assertEqual(self.fixture.repository.recordings_for_note(self.snapshot, 12), {})
        with self.assertRaisesRegex(ValueError, "confirmed owned local commit"):
            self.record("Audio", tag, path, mutation=self.mutation(persist=False))
        self.assertEqual(self.fixture.repository.recordings_for_note(self.snapshot, 12), {})

    def test_manual_guard_survives_missing_commit_and_only_matches_exact_field(self):
        request, tag, path = self.asset(AudioRole.WORD)
        self.recorder.prepare_manual_audio(
            profile=self.profile, operation=self.operation, note_id=12,
            fields={"Audio": tag}, paths=[path], mutation_identity=MutationIdentity("before-write"),
        )
        guards = self.fixture.repository.manual_guards_for_note(self.snapshot, 12)["word"]
        self.assertEqual(len(guards), 1)
        self.assertEqual(guards[0].media_sha256, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(self.fixture.repository.recordings_for_note(self.snapshot, 12), {})
        self.assertFalse(recognize_audio(request, tag, manual_guards=guards).eligible)
        changed_fields = dict(self.fields, Pinyin="xue3 xi2")
        changed_request, changed_tag, _path = self.asset(AudioRole.WORD, state_fields=changed_fields)
        self.assertTrue(recognize_audio(changed_request, changed_tag, manual_guards=guards).eligible)
        self.index.cache_identity.assert_not_called()

    def test_guard_preparation_rejects_incomplete_media_before_persistence(self):
        _request, tag, path = self.asset(AudioRole.WORD)
        path.unlink()
        with self.assertRaises(ValueError):
            self.recorder.prepare_manual_audio(
                profile=self.profile, operation=self.operation, note_id=12,
                fields={"Audio": tag}, paths=[path], mutation_identity=MutationIdentity("missing"),
            )
        self.assertEqual(self.fixture.repository.manual_guards_for_note(self.snapshot, 12), {})

    def test_changed_physical_collection_is_not_given_old_note_provenance(self):
        _request, tag, path = self.asset(AudioRole.WORD)
        outcome = self.mutation()
        account = self.fixture.users.accounts.account_for_user(self.snapshot.app_user_id)
        self.fixture.users.accounts.upsert_account(replace(account, anki_profile_name="Different collection"))
        self.record("Audio", tag, path, mutation=outcome)
        self.assertEqual(self.fixture.repository.recordings_for_note(self.snapshot, 12), {})
        with self.assertRaisesRegex(ValueError, "current bound target"):
            self.recorder.prepare_manual_audio(
                profile=self.profile, operation=self.operation, note_id=12,
                fields={"Audio": tag}, paths=[path], mutation_identity=MutationIdentity("stale"),
            )

    def test_unbound_or_foreign_operation_cannot_record_or_prepare_guards(self):
        _request, tag, path = self.asset(AudioRole.WORD)
        for changes in (
            {"app_user_id": None}, {"app_user_id": self.snapshot.app_user_id + 100},
            {"account_id": "other-account"}, {"runtime_id": "other-runtime"},
            {"profile_name": "other-profile"}, {"profile_id": "other-target"},
        ):
            operation = replace(self.operation, **changes)
            self.record("Audio", tag, path, operation=operation)
            with self.assertRaises(ValueError):
                self.recorder.prepare_manual_audio(
                    profile=self.profile, operation=operation, note_id=12,
                    fields={"Audio": tag}, paths=[path], mutation_identity=MutationIdentity("foreign"),
                )
        self.assertEqual(self.fixture.repository.recordings_for_note(self.snapshot, 12), {})
        self.assertEqual(self.fixture.repository.manual_guards_for_note(self.snapshot, 12), {})


if __name__ == "__main__":
    unittest.main()
