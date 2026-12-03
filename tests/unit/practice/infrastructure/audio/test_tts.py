"""Tests for the practice TTS adapter."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService


class PracticeTTSServiceTests(unittest.TestCase):
    def test_audio_facade_receives_normalized_arguments(self) -> None:
        output_dir = Path(tempfile.gettempdir()) / "practice-audio"
        audio_path = output_dir / "audio.mp3"
        facade = Mock(spec=AudioSynthesisFacade)
        facade.synthesize_word.return_value = ("[sound:word.mp3]", audio_path)
        facade.synthesize_sentence.return_value = ("[sound:sentence.mp3]", audio_path)
        facade.synthesize_raw.return_value = ("[sound:raw.mp3]", audio_path)
        service = PracticeTTSService(output_dir, facade)

        self.assertEqual(service.synthesize_word_audio(" word ", "pin1"), audio_path)
        self.assertEqual(service.synthesize_sentence_audio(" sentence ", "term", "pin1"), audio_path)
        self.assertEqual(service.synthesize_raw_audio(" raw "), audio_path)
        facade.synthesize_word.assert_called_once_with(
            trad="word", pinyin="pin1", output_dir=str(output_dir)
        )
        facade.synthesize_sentence.assert_called_once_with(
            sentence="sentence", term="term", pinyin="pin1", output_dir=str(output_dir)
        )
        facade.synthesize_raw.assert_called_once_with(text="raw", output_dir=str(output_dir))

    def test_blank_inputs_skip_audio_facade(self) -> None:
        facade = Mock(spec=AudioSynthesisFacade)
        service = PracticeTTSService(Path("audio"), facade)

        self.assertIsNone(service.synthesize_word_audio(" "))
        self.assertIsNone(service.synthesize_sentence_audio(" "))
        self.assertIsNone(service.synthesize_raw_audio(" "))
        facade.synthesize_word.assert_not_called()
        facade.synthesize_sentence.assert_not_called()
        facade.synthesize_raw.assert_not_called()


if __name__ == "__main__":
    unittest.main()
