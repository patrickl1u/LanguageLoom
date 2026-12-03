"""Tests for Chinese TTS cache behavior."""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    EDGE_CACHE_VERSION,
    INDEXTTS_CACHE_VERSION,
    WORD_AUDIO_PAD_SECONDS,
    ChineseAudioPipeline,
    ChineseTtsSettings,
)
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.libs.tts import indextts


class ChineseTTSCacheTests(unittest.TestCase):
    """Verify cache reuse and forced regeneration behavior."""

    def test_synthesize_audio_force_refresh_deletes_cached_file(self) -> None:
        calls: list[Path] = []
        pipeline = _pipeline()

        def fake_synthesize(_tts_input: str, out_mp3: Path, **_kwargs) -> bool:
            calls.append(out_mp3)
            out_mp3.write_bytes(b"new")
            return True

        pipeline.index_engine.synthesize_to_mp3.side_effect = fake_synthesize
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            basename = pipeline.audio_basename(
                AudioRequest(
                    language_id="zh",
                    role=AudioRole.WORD,
                    term="test",
                    reading="pin yin",
                ),
                backend="indextts",
                voice=pipeline.indextts_voice(),
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                adapter_version=INDEXTTS_CACHE_VERSION,
            )
            cached_path = output_dir / basename
            cached_path.write_bytes(b"old")

            _tag, path = pipeline.synthesize_audio(
                "test",
                "pin yin",
                output_dir=output_dir,
                force_refresh=True,
            )

            self.assertEqual(path, cached_path)
            self.assertEqual(cached_path.read_bytes(), b"new")
            self.assertEqual(calls, [cached_path])

    def test_synthesize_sentence_reuses_cache_without_force_refresh(self) -> None:
        pipeline = _pipeline()
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            basename = pipeline.audio_basename(
                AudioRequest(
                    language_id="zh",
                    role=AudioRole.SENTENCE,
                    text="\u82e5\u5e72\u95ee\u9898\u4ecd\u7136\u9700\u8981\u8ba8\u8bba\u3002",
                    term="\u82e5\u5e72",
                    reading="ru\xf2 g\u0101n",
                ),
                backend="indextts",
                voice=pipeline.indextts_voice(),
                pad_seconds=0,
                adapter_version=INDEXTTS_CACHE_VERSION,
            )
            cached_path = output_dir / basename
            cached_path.write_bytes(b"old")

            _tag, path = pipeline.synthesize_sentence(
                "\u82e5\u5e72\u95ee\u9898\u4ecd\u7136\u9700\u8981\u8ba8\u8bba\u3002",
                "\u82e5\u5e72",
                "ru\xf2 g\u0101n",
                output_dir=output_dir,
            )

        self.assertEqual(path, cached_path)
        pipeline.index_engine.synthesize_to_mp3.assert_not_called()

    def test_synthesize_sentence_replaces_legacy_cache_lineage(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.side_effect = _write_audio
        request = AudioRequest(
            language_id="zh",
            role=AudioRole.SENTENCE,
            text="sentence",
            term="word",
            reading="reading",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            legacy_path = output_dir / pipeline.audio_basename(
                request,
                backend="indextts",
                voice=pipeline.indextts_voice(),
                pad_seconds=0,
            )
            current_path = output_dir / pipeline.audio_basename(
                request,
                backend="indextts",
                voice=pipeline.indextts_voice(),
                pad_seconds=0,
                adapter_version=INDEXTTS_CACHE_VERSION,
            )
            legacy_path.write_bytes(b"legacy")

            first = pipeline.synthesize_sentence(
                "sentence",
                "word",
                "reading",
                output_dir=output_dir,
            )
            pipeline.index_engine.synthesize_to_mp3.assert_called_once()
            self.assertEqual(
                pipeline.index_engine.synthesize_to_mp3.call_args.kwargs[
                    "emotion_vector"
                ],
                tuple(indextts.EMO_VECTOR),
            )
            pipeline.index_engine.synthesize_to_mp3.reset_mock()
            second = pipeline.synthesize_sentence(
                "sentence",
                "word",
                "reading",
                output_dir=output_dir,
            )

        self.assertEqual(first, second)
        self.assertEqual(first[1], current_path)
        self.assertNotEqual(current_path, legacy_path)
        pipeline.index_engine.synthesize_to_mp3.assert_not_called()

    def test_word_and_raw_bypass_legacy_v2_indextts_cache(self) -> None:
        pipeline = _pipeline()
        pipeline.index_engine.synthesize_to_mp3.side_effect = _write_audio
        word_request = AudioRequest(
            language_id="zh",
            role=AudioRole.WORD,
            term="word",
            reading="reading",
        )
        raw_request = AudioRequest(
            language_id="zh",
            role=AudioRole.RAW,
            text="raw",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            for request, pad_seconds in (
                (word_request, WORD_AUDIO_PAD_SECONDS),
                (raw_request, WORD_AUDIO_PAD_SECONDS),
            ):
                legacy_path = output_dir / pipeline.audio_basename(
                    request,
                    backend="indextts",
                    voice=pipeline.indextts_voice(),
                    pad_seconds=pad_seconds,
                    adapter_version=EDGE_CACHE_VERSION,
                )
                legacy_path.write_bytes(b"legacy")

            _word_tag, word_path = pipeline.synthesize_audio(
                "word",
                "reading",
                output_dir=output_dir,
            )
            _raw_tag, raw_path = pipeline.synthesize_raw(
                "raw",
                output_dir=output_dir,
            )

        expected_word = pipeline.audio_basename(
            word_request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=WORD_AUDIO_PAD_SECONDS,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )
        expected_raw = pipeline.audio_basename(
            raw_request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=WORD_AUDIO_PAD_SECONDS,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )
        self.assertEqual(word_path.name, expected_word)
        self.assertEqual(raw_path.name, expected_raw)
        self.assertEqual(pipeline.index_engine.synthesize_to_mp3.call_count, 2)
        for call in pipeline.index_engine.synthesize_to_mp3.call_args_list:
            self.assertEqual(
                call.kwargs["emotion_vector"],
                tuple(indextts.EMO_VECTOR),
            )

    def test_indextts_and_edge_fallback_cache_names_are_distinct(self) -> None:
        pipeline = _pipeline()
        request = AudioRequest(
            language_id="zh",
            role=AudioRole.SENTENCE,
            text="\u5148\u751f",
        )

        indextts_name = pipeline.audio_basename(
            request,
            backend="indextts",
            voice=pipeline.indextts_voice(),
            pad_seconds=0,
            adapter_version=INDEXTTS_CACHE_VERSION,
        )
        edge_name = pipeline.audio_basename(
            request,
            backend="edge",
            voice=pipeline.settings.edge_voice,
            pad_seconds=0,
        )

        self.assertNotEqual(indextts_name, edge_name)

    def test_transformers_tp_plan_patch_ignores_known_unpack_bug(self) -> None:
        def broken_verify(_expected_keys, _tp_plan):
            raise ValueError("too many values to unpack")

        transformers = types.ModuleType("transformers")
        transformers.__path__ = []
        modeling_utils = types.ModuleType("transformers.modeling_utils")
        modeling_utils.verify_tp_plan = broken_verify
        integrations = types.ModuleType("transformers.integrations")
        integrations.__path__ = []
        tensor_parallel = types.ModuleType("transformers.integrations.tensor_parallel")
        tensor_parallel.verify_tp_plan = broken_verify
        transformers.modeling_utils = modeling_utils
        integrations.tensor_parallel = tensor_parallel

        with patch.dict(
            sys.modules,
            {
                "transformers": transformers,
                "transformers.modeling_utils": modeling_utils,
                "transformers.integrations": integrations,
                "transformers.integrations.tensor_parallel": tensor_parallel,
            },
        ):
            indextts.patch_transformers_tp_plan_bug()

        self.assertIsNone(modeling_utils.verify_tp_plan(["bad_key"], None))


def _pipeline() -> ChineseAudioPipeline:
    index_engine = Mock()
    index_engine.reference_wav_path.return_value = Path("reference.wav")
    index_engine.cache_identity.return_value = "indextts-provenance"
    edge_engine = Mock()
    return ChineseAudioPipeline(
        index_engine,
        edge_engine,
        ChineseTtsSettings(
            edge_fallback_enabled=True,
            sentence_edge_fallback_enabled=False,
            edge_voice="zh-TW-HsiaoChenNeural",
            ffmpeg_path=None,
        ),
        AudioCache(),
    )


def _write_audio(_text: str, output_path: Path, **_kwargs) -> bool:
    output_path.write_bytes(b"audio")
    return True


if __name__ == "__main__":
    unittest.main()
