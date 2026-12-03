"""Tests for Discord-only practice audio helpers."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock

from anki_builder_app.practice.domain.models import PracticeCard
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService


class PracticeAudioServiceTests(unittest.TestCase):
    def test_example_audio_uses_card_sentence_context(self) -> None:
        tts = Mock()
        tts.synthesize_sentence_audio.return_value = Path("example.mp3")
        service = PracticeAudioService(tts)
        card = _card(example=" example ", traditional="traditional", simplified="simplified")

        self.assertEqual(service.synthesize_example_audio(card), Path("example.mp3"))
        tts.synthesize_sentence_audio.assert_called_once_with(
            " example ", term="traditional", pinyin="pin1 yin1"
        )

    def test_example_audio_falls_back_to_simplified_term_and_skips_blank_example(self) -> None:
        tts = Mock()
        service = PracticeAudioService(tts)

        self.assertIsNone(service.synthesize_example_audio(_card(example=" ")))
        tts.synthesize_sentence_audio.assert_not_called()
        service.synthesize_example_audio(_card(example="sentence", traditional=""))
        self.assertEqual(tts.synthesize_sentence_audio.call_args.kwargs["term"], "simplified")

    def test_text_audio_strips_text_and_uses_label(self) -> None:
        tts = Mock()
        tts.synthesize_sentence_audio.return_value = Path("text.mp3")
        service = PracticeAudioService(tts)

        self.assertIsNone(service.synthesize_text_audio(" "))
        self.assertEqual(service.synthesize_text_audio(" passage ", label="reading"), Path("text.mp3"))
        tts.synthesize_sentence_audio.assert_called_once_with("passage", term="reading", pinyin="")


def _card(
    *,
    example: str,
    traditional: str = "traditional",
    simplified: str = "simplified",
) -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="1",
        traditional=traditional,
        simplified=simplified,
        pos="n",
        pinyin="pin1 yin1",
        definition_html="definition",
        definition_text="definition",
        example_html=example,
        example_text=example,
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()
