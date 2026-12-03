"""Tests for explicit configured audio construction."""

from __future__ import annotations

import unittest
from pathlib import Path

from anki_builder_app.audio.factory import (
    create_chinese_audio_pipeline,
    create_configured_audio_registry,
    create_edge_tts_engine,
    create_index_tts_backend,
    create_local_index_tts_engine,
)
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.languages.chinese.audio import ChineseAudioAdapter
from anki_builder_app.languages.ja.audio import JapaneseAudioAdapter


MODEL_REVISION = "1" * 40
SOURCE_REVISION = "2" * 40


class _IndexBackend:
    def reference_wav_path(self) -> Path:
        return Path("speaker.wav")

    def cache_identity(self) -> str:
        return "indextts-provenance"

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        del edge_fallback_enabled
        return self

    def synthesize_to_mp3(
        self,
        tts_input: str,
        out_mp3: Path,
        *,
        ffmpeg_path: str | None,
        log_prefix: str,
        pad_seconds: float = 0,
        edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
    ) -> bool:
        del (
            tts_input,
            out_mp3,
            ffmpeg_path,
            log_prefix,
            pad_seconds,
            edge_fallback_enabled,
            emotion_vector,
        )
        return False


class AudioFactoryTests(unittest.TestCase):
    def test_factory_maps_typed_config_into_language_adapters(self) -> None:
        tts_config = load_app_config(
            values={
                "INDEXTTS_ENABLED": "true",
                "INDEXTTS_DIR": "index-tts",
                "INDEXTTS_CHECKPOINT_DIR": "checkpoints",
                "REFERENCE_WAV": "speaker.wav",
                "INDEXTTS_MODEL_REPO": "owner/model",
                "INDEXTTS_MODEL_REVISION": MODEL_REVISION,
                "INDEXTTS_SOURCE_REVISION": SOURCE_REVISION,
                "INDEXTTS_REQUIRED_FILES": "config.yaml,weights.bin",
                "INDEXTTS_USE_FP16": "true",
                "INDEXTTS_EDGE_FALLBACK": "false",
                "CHINESE_SENTENCE_EDGE_FALLBACK": "true",
                "EDGE_TTS_TIMEOUT_SECONDS": "9",
                "CHINESE_EDGE_TTS_VOICE": "zh-voice",
                "JAPANESE_EDGE_TTS_VOICE": "ja-voice",
                "FFMPEG_PATH": "ffmpeg-bin",
            }
        ).tts

        edge_client = object()
        edge_engine = create_edge_tts_engine(tts_config, edge_client)
        index_backend = _IndexBackend()
        registry = create_configured_audio_registry(
            tts_config,
            edge_engine,
            index_backend,
        )
        chinese = registry.get("zh")
        japanese = registry.get("ja")

        self.assertIsInstance(chinese, ChineseAudioAdapter)
        self.assertIs(chinese.pipeline.index_engine, index_backend)
        self.assertFalse(chinese.pipeline.settings.edge_fallback_enabled)
        self.assertTrue(chinese.pipeline.settings.sentence_edge_fallback_enabled)
        self.assertEqual(chinese.pipeline.settings.edge_voice, "zh-voice")
        self.assertEqual(chinese.pipeline.edge_engine.settings.timeout_seconds, 9.0)
        self.assertIsInstance(japanese, JapaneseAudioAdapter)
        self.assertEqual(japanese.voice, "ja-voice")
        self.assertEqual(japanese.ffmpeg_path, "ffmpeg-bin")
        self.assertIs(chinese.pipeline.edge_engine, edge_engine)
        self.assertIs(japanese.edge_engine, edge_engine)
        self.assertIs(edge_engine.client, edge_client)

    def test_chinese_pipeline_requires_explicit_config(self) -> None:
        tts_config = load_app_config(values={}).tts

        edge_engine = create_edge_tts_engine(tts_config, object())
        index_backend = _IndexBackend()
        pipeline = create_chinese_audio_pipeline(
            tts_config,
            edge_engine,
            index_backend,
        )

        self.assertIs(pipeline.index_engine, index_backend)
        self.assertEqual(pipeline.settings.edge_voice, "zh-TW-HsiaoChenNeural")

    def test_local_engine_and_worker_client_have_distinct_construction_paths(self) -> None:
        tts_config = load_app_config(
            values={
                "INDEXTTS_ENABLED": "true",
                "INDEXTTS_WORKER_URL": "http://worker:9999",
                "INDEXTTS_WORKER_TIMEOUT_SECONDS": "17",
                "REFERENCE_WAV": "speaker.wav",
            }
        ).tts

        local_engine = create_local_index_tts_engine(tts_config)
        worker_client = create_index_tts_backend(tts_config, object())

        self.assertEqual(local_engine.settings.mode, "true")
        self.assertEqual(local_engine.settings.model_repo, tts_config.indextts_model_repo)
        self.assertEqual(
            local_engine.settings.model_revision,
            tts_config.indextts_model_revision,
        )
        self.assertEqual(
            local_engine.settings.source_revision,
            tts_config.indextts_source_revision,
        )
        self.assertEqual(worker_client.settings.worker_url, "http://worker:9999")
        self.assertEqual(worker_client.settings.timeout_seconds, 17.0)
        self.assertEqual(worker_client.reference_wav_path(), Path("speaker.wav"))
        self.assertEqual(worker_client.settings.model_repo, tts_config.indextts_model_repo)

    def test_factories_require_explicit_edge_dependencies(self) -> None:
        tts_config = load_app_config(values={}).tts

        with self.assertRaises(TypeError):
            create_edge_tts_engine(tts_config)
        with self.assertRaises(TypeError):
            create_chinese_audio_pipeline(tts_config)
        with self.assertRaises(TypeError):
            create_configured_audio_registry(tts_config)


if __name__ == "__main__":
    unittest.main()
