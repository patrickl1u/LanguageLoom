"""Recognize normal generated audio without touching a model or unknown media."""

from dataclasses import replace
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    ChineseAudioPipeline,
    ChineseTtsSettings,
)
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, CHINESE_VOICES
from anki_builder_app.audio_refresh.recognition import (
    AudioRecording,
    EDGE_RECIPE,
    INDEX_RECIPE,
    LEGACY_INDEX_RECIPE,
    audio_field_sha256,
    audio_request_sha256,
    index_recipe,
    recognize_audio,
    record_generated_audio,
    standard_audio_requests,
)
from anki_builder_app.deck_content.templates import ParsedTemplateFields
from anki_builder_app.languages.chinese.audio import ChineseAudioAdapter
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.libs.tts.priority import TtsPriority


INDEX_IDENTITY = "indextts-provenance-v1-" + "a" * 64


class _Index:
    def cache_identity(self):
        return INDEX_IDENTITY

    def synthesize_to_mp3(self, text, path, **kwargs):
        path.write_bytes(b"index-generated-audio")
        return True


class _Edge:
    def synthesize_to_mp3(self, text, path, **kwargs):
        path.write_bytes(b"edge-generated-audio")
        return True


def _adapter():
    return ChineseAudioAdapter(
        ChineseAudioPipeline(
            _Index(),
            _Edge(),
            ChineseTtsSettings(True, True, "zh-TW-YunJheNeural", None),
            AudioCache(),
        )
    )


def _requests():
    return standard_audio_requests(
        ChineseLanguagePack(Mock(), Mock(), Mock(), Mock()),
        ParsedTemplateFields("synthetic", "學習", "学习", "verb", "xué xí", "學習"),
        example_html="我在<b>學習</b>。",
    )


class AudioRecognitionTests(unittest.TestCase):
    def test_normal_requests_reuse_language_preparation_without_dictionary_io(self):
        ports = [Mock() for _ in range(4)]
        requests = standard_audio_requests(
            ChineseLanguagePack(*ports),
            ParsedTemplateFields("synthetic", "學習", "学习", "verb", "xué xí", "學習"),
            example_html="我在<b>学习</b>。",
        )
        self.assertEqual(requests[AudioRole.WORD].term, "學習")
        self.assertEqual(requests[AudioRole.WORD].reading, "xué xí")
        self.assertEqual(requests[AudioRole.SENTENCE].text, "我在学习。")
        self.assertEqual(requests[AudioRole.SENTENCE].term, "学习")
        self.assertEqual(requests[AudioRole.SENTENCE].reading, "xué xí")
        for port in ports:
            self.assertEqual(port.mock_calls, [])

    def test_all_supported_voices_and_roles_match_real_generation_keys(self):
        adapter = _adapter()
        for preset in CHINESE_VOICES:
            for role, request in _requests().items():
                with (
                    self.subTest(voice=preset.preset_id, role=role),
                    TemporaryDirectory() as directory,
                ):
                    output = adapter.synthesize(
                        replace(request, preset=preset, output_dir=directory)
                    )
                    recognition = recognize_audio(
                        request, output.sound_field, index_voice_identity=INDEX_IDENTITY
                    )
                    self.assertTrue(recognition.eligible, recognition.reason)
                    self.assertEqual(recognition.voice_id, preset.preset_id)
                    self.assertEqual(
                        recognition.recipe_id,
                        index_recipe(INDEX_IDENTITY) if preset == CHINESE_INDEX_VOICE else EDGE_RECIPE,
                    )

    def test_existing_cache_requires_actual_media_bytes_and_preserves_replaced_audio(
        self,
    ):
        request = _requests()[AudioRole.WORD]
        with TemporaryDirectory() as directory:
            output = _adapter().synthesize(
                replace(request, preset=CHINESE_VOICES[0], output_dir=directory)
            )
            expected = hashlib.sha256(output.path.read_bytes()).hexdigest()
            pending = recognize_audio(
                request, output.sound_field, cache_dir=Path(directory)
            )
            self.assertFalse(pending.eligible)
            self.assertEqual(pending.reason, "media_verification_required")
            self.assertEqual(pending.required_media_sha256, expected)
            matched = recognize_audio(
                request,
                output.sound_field,
                cache_dir=Path(directory),
                observed_media_sha256=expected,
            )
            self.assertTrue(matched.eligible)
            changed = recognize_audio(
                request,
                output.sound_field,
                cache_dir=Path(directory),
                observed_media_sha256="b" * 64,
            )
            self.assertFalse(changed.eligible)
            self.assertEqual(changed.reason, "media_changed")

    def test_missing_cache_preserves_legacy_support_but_symlink_cache_is_not_trusted(
        self,
    ):
        request = _requests()[AudioRole.WORD]
        with TemporaryDirectory() as directory:
            output = _adapter().synthesize(
                replace(request, preset=CHINESE_VOICES[0], output_dir=directory)
            )
            output.path.unlink()
            self.assertTrue(
                recognize_audio(
                    request, output.sound_field, cache_dir=Path(directory)
                ).eligible
            )
            target = Path(directory) / "imported.mp3"
            target.write_bytes(b"user-audio")
            output.path.symlink_to(target)
            result = recognize_audio(
                request, output.sound_field, cache_dir=Path(directory)
            )
            self.assertEqual(result.reason, "unavailable_cache_evidence")
            self.assertFalse(result.eligible)

    def test_manual_overrides_changed_inputs_and_multiple_tags_are_preserved(self):
        adapter = _adapter()
        with TemporaryDirectory() as directory:
            for role, request in _requests().items():
                normal = adapter.synthesize(
                    replace(request, preset=CHINESE_VOICES[0], output_dir=directory)
                )
                manual = adapter.synthesize(
                    AudioRequest(
                        language_id="zh",
                        role=AudioRole.RAW,
                        text="different spoken text",
                        output_dir=directory,
                        preset=CHINESE_VOICES[0],
                    )
                )
                pinyin_override = adapter.synthesize(
                    replace(
                        request,
                        reading="manual pronunciation",
                        preset=CHINESE_VOICES[0],
                        output_dir=directory,
                    )
                )
                changed = (
                    replace(request, term="改變")
                    if role == AudioRole.WORD
                    else replace(request, text="另一個句子。")
                )
                for current, field in (
                    (request, manual.sound_field),
                    (request, pinyin_override.sound_field),
                    (changed, normal.sound_field),
                    (request, normal.sound_field * 2),
                    (request, "[sound:zh_tts_0000000000000000.mp3]"),
                ):
                    with self.subTest(role=role, field=field):
                        self.assertFalse(recognize_audio(current, field).eligible)

    def test_explicit_manual_or_imported_provenance_overrides_matching_filename(self):
        request = _requests()[AudioRole.WORD]
        with TemporaryDirectory() as directory:
            output = _adapter().synthesize(
                replace(request, preset=CHINESE_VOICES[0], output_dir=directory)
            )
            digest = hashlib.sha256(output.path.read_bytes()).hexdigest()
            for origin in ("manual", "imported"):
                record = AudioRecording(
                    origin,
                    "",
                    "",
                    audio_field_sha256(output.sound_field),
                    digest,
                    "",
                    "confirmed-1",
                )
                result = recognize_audio(
                    request,
                    output.sound_field,
                    recording=record,
                    observed_media_sha256=digest,
                )
                self.assertFalse(result.eligible)
                self.assertEqual(result.reason, "manual_or_imported")

    def test_generated_provenance_binds_request_field_and_actual_media(self):
        request = _requests()[AudioRole.SENTENCE]
        with TemporaryDirectory() as directory:
            output = _adapter().synthesize(
                replace(request, preset=CHINESE_VOICES[0], output_dir=directory)
            )
            digest = hashlib.sha256(output.path.read_bytes()).hexdigest()
            record = record_generated_audio(
                request,
                output.sound_field,
                voice_id=CHINESE_VOICES[0].preset_id,
                recipe_id=EDGE_RECIPE,
                media_sha256=digest,
                mutation_id="confirmed-2",
            )
            self.assertTrue(
                recognize_audio(
                    request,
                    output.sound_field,
                    recording=record,
                    observed_media_sha256=digest,
                ).eligible
            )
            self.assertEqual(
                recognize_audio(request, output.sound_field, recording=record).reason,
                "media_verification_required",
            )
            for changed_request, changed_field in (
                (replace(request, text="Changed"), output.sound_field),
                (request, "[sound:other.mp3]"),
            ):
                result = recognize_audio(
                    changed_request,
                    changed_field,
                    recording=record,
                    observed_media_sha256=digest,
                )
                self.assertFalse(result.eligible)
                self.assertEqual(result.reason, "stale_recording")
            unknown = replace(record, recipe_id="future-recipe")
            self.assertEqual(
                recognize_audio(request, output.sound_field, recording=unknown).reason,
                "unknown_recorded_recipe",
            )
            replaced = recognize_audio(
                request,
                output.sound_field,
                recording=record,
                observed_media_sha256="b" * 64,
            )
            self.assertEqual(replaced.reason, "media_changed")

    def test_known_pre_emotion_index_recipe_needs_exact_model_reference_identity(self):
        for role, request in _requests().items():
            filename = AudioCache().filename(
                replace(request, voice=INDEX_IDENTITY),
                engine_id="indextts-edge",
                adapter_version="2",
                backend="indextts",
                pad_seconds=0.6 if role == AudioRole.WORD else 0,
            )
            field = f"[sound:{filename}]"
            matched = recognize_audio(
                request, field, index_voice_identity=INDEX_IDENTITY
            )
            self.assertTrue(matched.eligible)
            self.assertEqual(matched.recipe_id, f"{LEGACY_INDEX_RECIPE}:{INDEX_IDENTITY}")
            self.assertFalse(recognize_audio(request, field).eligible)
            self.assertFalse(
                recognize_audio(
                    request,
                    field,
                    index_voice_identity="indextts-provenance-v1-" + "b" * 64,
                ).eligible
            )

    def test_semantic_fingerprint_does_not_change_with_voice_or_scheduling(self):
        request = _requests()[AudioRole.WORD]
        self.assertEqual(
            audio_request_sha256(request),
            audio_request_sha256(
                replace(
                    request,
                    preset=CHINESE_VOICES[1],
                    priority=TtsPriority.BACKGROUND,
                    output_dir="different",
                    deadline_monotonic=1.0,
                    strict_voice=True,
                )
            ),
        )
        self.assertNotEqual(
            audio_request_sha256(request),
            audio_request_sha256(replace(request, reading="different")),
        )

    def test_recorded_index_identity_can_be_refreshed_but_never_mistaken_for_current(self):
        request = _requests()[AudioRole.WORD]
        field = "[sound:previously-recorded.mp3]"
        digest = "b" * 64
        old_recipe = index_recipe(INDEX_IDENTITY)
        new_identity = "indextts-provenance-v1-" + "c" * 64
        record = record_generated_audio(
            request, field, voice_id=CHINESE_INDEX_VOICE.preset_id,
            recipe_id=old_recipe, media_sha256=digest, mutation_id="confirmed-3",
        )
        matched = recognize_audio(request, field, recording=record,
                                  observed_media_sha256=digest, index_voice_identity=new_identity)
        self.assertTrue(matched.eligible)
        self.assertEqual(matched.recipe_id, old_recipe)
        self.assertNotEqual(matched.recipe_id, index_recipe(new_identity))
        legacy = replace(record, recipe_id=INDEX_RECIPE)
        legacy_match = recognize_audio(request, field, recording=legacy, observed_media_sha256=digest)
        self.assertTrue(legacy_match.eligible)
        self.assertNotEqual(legacy_match.recipe_id, index_recipe(new_identity))
        with self.assertRaises(ValueError):
            index_recipe("unknown-reference")

    def test_ambiguous_and_unsupported_inputs_remain_untouched(self):
        pack = Mock(pack_id="japanese")
        self.assertEqual(standard_audio_requests(
            pack, ParsedTemplateFields("key", "word", "word", "", "reading", "word"),
            example_html="text",
        ), {})
        pack.generated_word_audio_input.assert_not_called()
        pack.generated_sentence_audio_input.assert_not_called()
        for request in (
            AudioRequest("zh", AudioRole.WORD, term="word"),
            AudioRequest("zh", AudioRole.SENTENCE, text="text"),
            AudioRequest("ja", AudioRole.WORD, term="word", reading="reading"),
            AudioRequest("zh", AudioRole.RAW, text="text"),
        ):
            self.assertFalse(
                recognize_audio(request, "[sound:zh_tts_0000000000000000.mp3]").eligible
            )


if __name__ == "__main__":
    unittest.main()
