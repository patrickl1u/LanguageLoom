"""Tests for explicit TTS dependencies in missing-media repair."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from scripts.repair_anki_missing_media import (
    _generate_word_audio,
    _strict_word_audio,
)


class RepairAnkiMissingMediaTests(unittest.TestCase):
    def test_fallback_generation_uses_injected_pipeline(self) -> None:
        pipeline = Mock()
        pipeline.synthesize_audio.return_value = (
            "[sound:word.mp3]",
            Path("word.mp3"),
        )
        note = SimpleNamespace(traditional="word", simplified="", pinyin="reading")
        args = SimpleNamespace(
            allow_fallback=True,
            word_audio_dir="words",
            force_refresh=True,
        )

        result = _generate_word_audio(note, args, pipeline)

        self.assertEqual(result, ("[sound:word.mp3]", Path("word.mp3")))
        pipeline.synthesize_audio.assert_called_once_with(
            "word",
            "reading",
            output_dir="words",
            force_refresh=True,
        )

    def test_strict_generation_uses_configured_index_engine(self) -> None:
        pipeline = Mock()
        pipeline.settings.ffmpeg_path = "configured-ffmpeg"

        def synthesize(_text, output_path, **_kwargs):
            output_path.write_bytes(b"audio")
            return True

        pipeline.index_engine.synthesize_to_mp3.side_effect = synthesize
        with TemporaryDirectory() as temp_dir:
            args = SimpleNamespace(word_audio_dir=temp_dir, force_refresh=False)

            sound_field, path = _strict_word_audio(
                "word",
                "reading",
                args,
                pipeline,
            )

        self.assertTrue(sound_field.startswith("[sound:"))
        self.assertIsNotNone(path)
        call = pipeline.index_engine.synthesize_to_mp3.call_args
        self.assertEqual(call.kwargs["ffmpeg_path"], "configured-ffmpeg")
        self.assertFalse(call.kwargs["edge_fallback_enabled"])


if __name__ == "__main__":
    unittest.main()
