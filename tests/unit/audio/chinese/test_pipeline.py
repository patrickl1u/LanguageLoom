"""Tests for configured Chinese TTS pipeline behavior."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import Mock

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    CHINESE_EMOTION_VECTOR,
    EDGE_CACHE_VERSION,
    INDEXTTS_CACHE_VERSION,
    ChineseAudioPipeline,
    ChineseTtsSettings,
)
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.tts.indextts import EMO_VECTOR
from anki_builder_app.libs.tts.edge_tts import EdgeTtsError
from anki_builder_app.libs.tts.priority import TtsBusyError, TtsPriority


class ChineseAudioPipelineTests(unittest.TestCase):
    def test_strict_index_voice_never_falls_back_for_any_role(self) -> None:
        for method in ("synthesize_audio", "synthesize_sentence", "synthesize_raw"):
            for missing_provenance in (False, True):
                with self.subTest(method=method, missing_provenance=missing_provenance), TemporaryDirectory() as directory:
                    pipeline = _pipeline()
                    pipeline.index_engine.synthesize_to_mp3.return_value = False
                    if missing_provenance:
                        pipeline.index_engine.cache_identity.side_effect = OSError("missing reference")
                    result = getattr(pipeline, method)(
                        "private text", output_dir=directory,
                        priority=TtsPriority.BACKGROUND, strict_voice=True,
                        deadline_monotonic=123.0,
                    )
                    self.assertEqual(result, ("", None))
                    pipeline.edge_engine.synthesize_to_mp3.assert_not_called()
                    if not missing_provenance:
                        kwargs = pipeline.index_engine.synthesize_to_mp3.call_args.kwargs
                        self.assertEqual(kwargs["priority"], TtsPriority.BACKGROUND)
                        self.assertEqual(kwargs["deadline_monotonic"], 123.0)
                        self.assertFalse(kwargs["edge_fallback_enabled"])

    def test_busy_background_never_falls_back_or_publishes_output(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.side_effect = TtsBusyError("not admitted")
        with TemporaryDirectory() as directory:
            with self.assertRaises(TtsBusyError):
                pipeline.synthesize_audio("term", "reading", output_dir=directory,
                                          priority=TtsPriority.BACKGROUND, strict_voice=True)
            self.assertEqual(list(Path(directory).iterdir()), [])
        pipeline.edge_engine.synthesize_to_mp3.assert_not_called()

    def test_strict_background_reuses_existing_audio_and_logs_no_card_text(self) -> None:
        for method in ("synthesize_audio", "synthesize_sentence", "synthesize_raw"):
            with self.subTest(method=method), TemporaryDirectory() as directory:
                pipeline = _pipeline()
                pipeline.index_engine.synthesize_to_mp3.side_effect = _write_audio
                output = StringIO()
                with redirect_stdout(output):
                    first = getattr(pipeline, method)("private synthetic card text", output_dir=directory,
                                                     priority=TtsPriority.BACKGROUND, strict_voice=True)
                    second = getattr(pipeline, method)("private synthetic card text", output_dir=directory,
                                                      priority=TtsPriority.BACKGROUND, strict_voice=True)
                self.assertEqual(first, second)
                self.assertIsNotNone(first[1])
                pipeline.index_engine.synthesize_to_mp3.assert_called_once()
                pipeline.edge_engine.synthesize_to_mp3.assert_not_called()
                self.assertNotIn("private synthetic card text", output.getvalue())

    def test_background_pronunciation_hints_do_not_emit_chinese_terms_or_readings(self) -> None:
        for role in ("word", "sentence"):
            with self.subTest(role=role), TemporaryDirectory() as directory:
                pipeline = _pipeline()
                pipeline.index_engine.synthesize_to_mp3.side_effect = _write_audio
                captured = StringIO()
                with redirect_stdout(captured):
                    if role == "word":
                        result = pipeline.synthesize_audio("認同", "ren2 tong2", output_dir=directory,
                                                           priority=TtsPriority.BACKGROUND, strict_voice=True)
                    else:
                        result = pipeline.synthesize_sentence("我認同。", "認同", "ren2 tong2", directory,
                                                              priority=TtsPriority.BACKGROUND, strict_voice=True)
                self.assertIsNotNone(result[1])
                for private_value in ("認同", "认同", "ren2", "REN2", "tong2", "我"):
                    self.assertNotIn(private_value, captured.getvalue())

    def test_word_falls_back_to_configured_edge_voice(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.return_value = False
        pipeline.edge_engine.synthesize_to_mp3.side_effect = _write_audio
        with TemporaryDirectory() as temp_dir:
            sound_field, path = pipeline.synthesize_audio(
                "word",
                "reading",
                output_dir=temp_dir,
            )

        self.assertTrue(sound_field.startswith("[sound:"))
        self.assertIsNotNone(path)
        edge_call = pipeline.edge_engine.synthesize_to_mp3.call_args
        self.assertEqual(edge_call.args[0], "word")
        self.assertEqual(edge_call.kwargs["voice"], "configured-zh-voice")
        self.assertEqual(edge_call.kwargs["ffmpeg_path"], "configured-ffmpeg")

    def test_missing_cache_provenance_preserves_word_and_raw_edge_fallback(self) -> None:
        for role in ("word", "raw"):
            with self.subTest(role=role):
                pipeline = _pipeline()
                pipeline.index_engine.cache_identity.side_effect = ValueError(
                    "configured reference is missing"
                )
                pipeline.edge_engine.synthesize_to_mp3.side_effect = _write_audio
                with TemporaryDirectory() as temp_dir:
                    if role == "word":
                        result = pipeline.synthesize_audio(
                            "word",
                            output_dir=temp_dir,
                        )
                    else:
                        result = pipeline.synthesize_raw(
                            "raw",
                            output_dir=temp_dir,
                        )

                self.assertIsNotNone(result[1])
                pipeline.index_engine.synthesize_to_mp3.assert_not_called()
                pipeline.edge_engine.synthesize_to_mp3.assert_called_once()

    def test_missing_cache_provenance_keeps_sentence_fallback_disabled(self) -> None:
        pipeline = _pipeline(sentence_edge_fallback_enabled=False)
        pipeline.index_engine.cache_identity.side_effect = OSError(
            "configured reference cannot be read"
        )

        with self.assertLogs(
            "anki_builder_app.audio.chinese.pipeline",
            level="WARNING",
        ) as captured, TemporaryDirectory() as temp_dir:
            result = pipeline.synthesize_sentence("sentence", output_dir=temp_dir)

        self.assertEqual(result, ("", None))
        pipeline.index_engine.synthesize_to_mp3.assert_not_called()
        pipeline.edge_engine.synthesize_to_mp3.assert_not_called()
        self.assertTrue(
            any("disabled to preserve" in message for message in captured.output)
        )

    def test_edge_failure_is_logged_and_returns_empty_audio(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.return_value = False
        pipeline.edge_engine.synthesize_to_mp3.side_effect = _edge_failure()

        with self.assertLogs(
            "anki_builder_app.audio.chinese.pipeline",
            level="WARNING",
        ) as captured:
            with TemporaryDirectory() as temp_dir:
                result = pipeline.synthesize_audio(
                    "word",
                    "reading",
                    output_dir=temp_dir,
                )

        self.assertEqual(result, ("", None))
        self.assertIn("Chinese Edge TTS synthesis failed", captured.output[0])
        self.assertIn("kind=unavailable", captured.output[0])
        self.assertIn("retryable=True", captured.output[0])

    def test_unexpected_edge_failure_propagates(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.return_value = False
        pipeline.edge_engine.synthesize_to_mp3.side_effect = OSError("disk failed")

        with TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(OSError, "disk failed"):
                pipeline.synthesize_audio(
                    "word",
                    "reading",
                    output_dir=temp_dir,
                )

    def test_deadline_reaches_edge_fallback(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.return_value = False
        pipeline.edge_engine.synthesize_to_mp3.side_effect = _write_audio

        with TemporaryDirectory() as temp_dir:
            pipeline.synthesize_raw(
                "word",
                output_dir=temp_dir,
                deadline_monotonic=123.0,
            )

        self.assertEqual(
            pipeline.edge_engine.synthesize_to_mp3.call_args.kwargs[
                "deadline_monotonic"
            ],
            123.0,
        )

    def test_sentence_returns_indextts_result_without_edge(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.side_effect = _write_audio
        with TemporaryDirectory() as temp_dir:
            sound_field, path = pipeline.synthesize_sentence(
                "sentence",
                term="word",
                pinyin="reading",
                output_dir=temp_dir,
            )

        self.assertTrue(sound_field.startswith("[sound:"))
        self.assertIsNotNone(path)
        pipeline.edge_engine.synthesize_to_mp3.assert_not_called()
        self.assertEqual(
            pipeline.index_engine.synthesize_to_mp3.call_args.kwargs[
                "emotion_vector"
            ],
            tuple(EMO_VECTOR),
        )

    def test_word_uses_emotion_aware_indextts_cache_contract(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.side_effect = _write_audio
        request = AudioRequest(
            language_id="zh",
            role=AudioRole.WORD,
            term="word",
            reading="reading",
        )
        expected_basename = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0.6,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )
        legacy_basename = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0.6,
            adapter_version=EDGE_CACHE_VERSION,
        )

        with TemporaryDirectory() as temp_dir:
            _sound_field, path = pipeline.synthesize_audio(
                "word",
                "reading",
                output_dir=temp_dir,
            )

        self.assertIsNotNone(path)
        self.assertEqual(path.name, expected_basename)
        self.assertNotEqual(expected_basename, legacy_basename)
        self.assertEqual(
            pipeline.index_engine.synthesize_to_mp3.call_args.kwargs[
                "emotion_vector"
            ],
            tuple(EMO_VECTOR),
        )

    def test_indextts_cache_lineage_includes_emotion_fingerprint(self) -> None:
        pipeline = _pipeline()
        request = AudioRequest(
            language_id="zh",
            role=AudioRole.SENTENCE,
            text="sentence",
            term="word",
            reading="reading",
        )

        legacy_basename = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0,
            adapter_version=EDGE_CACHE_VERSION,
        )
        current_basename = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )

        self.assertEqual(CHINESE_EMOTION_VECTOR, tuple(EMO_VECTOR))
        self.assertTrue(INDEXTTS_CACHE_VERSION.startswith("3-emotion-"))
        self.assertNotEqual(current_basename, legacy_basename)

    def test_indextts_cache_lineage_changes_with_backend_provenance(self) -> None:
        pipeline = _pipeline()
        request = AudioRequest(
            language_id="zh",
            role=AudioRole.RAW,
            text="sentence",
        )
        first = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )
        pipeline.index_engine.cache_identity.return_value = "different-provenance"
        second = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )

        self.assertNotEqual(first, second)

    def test_sentence_falls_back_to_edge_and_reuses_edge_cache(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.return_value = False
        pipeline.edge_engine.synthesize_to_mp3.side_effect = _write_audio
        with self.assertLogs(
            "anki_builder_app.audio.chinese.pipeline",
            level="WARNING",
        ) as captured:
            with TemporaryDirectory() as temp_dir:
                first = pipeline.synthesize_sentence("sentence", output_dir=temp_dir)
                pipeline.edge_engine.synthesize_to_mp3.reset_mock()
                second = pipeline.synthesize_sentence("sentence", output_dir=temp_dir)

        self.assertEqual(first, second)
        pipeline.edge_engine.synthesize_to_mp3.assert_not_called()
        self.assertEqual(len(captured.output), 2)
        self.assertIn("cannot preserve", captured.output[0])

    def test_sentence_refuses_edge_when_emotion_contract_is_required(self) -> None:
        pipeline = _pipeline(sentence_edge_fallback_enabled=False)
        pipeline.index_engine.synthesize_to_mp3.return_value = False

        with self.assertLogs(
            "anki_builder_app.audio.chinese.pipeline",
            level="WARNING",
        ) as captured:
            with TemporaryDirectory() as temp_dir:
                result = pipeline.synthesize_sentence(
                    "sentence",
                    output_dir=temp_dir,
                )

        self.assertEqual(result, ("", None))
        self.assertIn("disabled to preserve", captured.output[0])
        self.assertFalse(
            pipeline.index_engine.synthesize_to_mp3.call_args.kwargs[
                "edge_fallback_enabled"
            ]
        )
        pipeline.edge_engine.synthesize_to_mp3.assert_not_called()

    def test_raw_falls_back_to_edge(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.return_value = False
        pipeline.edge_engine.synthesize_to_mp3.side_effect = _write_audio
        with TemporaryDirectory() as temp_dir:
            sound_field, path = pipeline.synthesize_raw(" raw ", output_dir=temp_dir)

        self.assertTrue(sound_field.startswith("[sound:"))
        self.assertIsNotNone(path)
        self.assertEqual(
            pipeline.edge_engine.synthesize_to_mp3.call_args.args[0],
            " raw ",
        )
        self.assertEqual(
            pipeline.index_engine.synthesize_to_mp3.call_args.kwargs[
                "emotion_vector"
            ],
            tuple(EMO_VECTOR),
        )

    def test_blank_inputs_and_html_normalization_do_not_call_engines(self) -> None:
        pipeline = _pipeline()

        self.assertEqual(pipeline.synthesize_raw(" "), ("", None))
        self.assertEqual(pipeline.synthesize_sentence(" "), ("", None))
        self.assertEqual(
            pipeline.strip_html_for_tts("&lt;literal&gt;<b>word</b>"),
            "word",
        )
        pipeline.index_engine.synthesize_to_mp3.assert_not_called()
        pipeline.edge_engine.synthesize_to_mp3.assert_not_called()

    def test_settings_require_edge_voice(self) -> None:
        with self.assertRaisesRegex(ValueError, "edge_voice"):
            ChineseTtsSettings(
                edge_fallback_enabled=True,
                sentence_edge_fallback_enabled=False,
                edge_voice=" ",
                ffmpeg_path=None,
            )


def _pipeline(
    *,
    sentence_edge_fallback_enabled: bool = True,
) -> ChineseAudioPipeline:
    index_engine = Mock()
    index_engine.reference_wav_path.return_value = Path("reference.wav")
    index_engine.cache_identity.return_value = "indextts-provenance"
    edge_engine = Mock()
    return ChineseAudioPipeline(
        index_engine,
        edge_engine,
        ChineseTtsSettings(
            edge_fallback_enabled=True,
            sentence_edge_fallback_enabled=sentence_edge_fallback_enabled,
            edge_voice="configured-zh-voice",
            ffmpeg_path="configured-ffmpeg",
        ),
        AudioCache(),
    )


def _write_audio(_text: str, output_path: Path, **_kwargs) -> bool:
    output_path.write_bytes(b"audio")
    return True


def _edge_failure() -> EdgeTtsError:
    return EdgeTtsError(
        provider_id="edge_tts",
        operation="synthesize",
        kind=ExternalCallFailureKind.UNAVAILABLE,
        message="unavailable",
        retryable=True,
    )


if __name__ == "__main__":
    unittest.main()
