"""Tests for the explicit language-aware audio facade."""

from __future__ import annotations

from pathlib import Path
import unittest

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.models import AudioRequest, AudioResult, AudioRole
from anki_builder_app.libs.tts.priority import TtsPriority


class RecordingAudioService:
    """Record facade requests without loading a TTS backend."""

    def __init__(self) -> None:
        self.requests: list[AudioRequest] = []
        self.strip_calls: list[tuple[str, str]] = []

    def synthesize(self, request: AudioRequest) -> AudioResult:
        self.requests.append(request)
        return AudioResult(sound_field="[sound:result.mp3]", path=Path("result.mp3"))

    def strip_html_for_tts(self, language_id: str, text: str) -> str:
        self.strip_calls.append((language_id, text))
        return "plain text"


class AudioSynthesisFacadeTests(unittest.TestCase):
    """Verify the facade forwards explicit language-scoped requests."""

    def setUp(self) -> None:
        self.service = RecordingAudioService()
        self.facade = AudioSynthesisFacade(self.service, "ja")

    def test_synthesize_word_forwards_all_request_values(self) -> None:
        result = self.facade.synthesize_word(
            "\u732b",
            "neko",
            Path("word-media"),
            force_refresh=True,
        )

        self.assertEqual(result, ("[sound:result.mp3]", Path("result.mp3")))
        self.assertEqual(
            self.service.requests,
            [
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.WORD,
                    term="\u732b",
                    reading="neko",
                    output_dir=Path("word-media"),
                    force_refresh=True,
                )
            ],
        )

    def test_synthesize_sentence_and_raw_use_explicit_language(self) -> None:
        self.facade.synthesize_sentence(
            "\u732b\u304c\u3044\u308b",
            "\u732b",
            "neko",
            "sentence-media",
            force_refresh=True,
        )
        self.facade.synthesize_raw("\u8aad\u307f\u4e0a\u3052", Path("raw-media"))

        self.assertEqual(
            self.service.requests,
            [
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.SENTENCE,
                    text="\u732b\u304c\u3044\u308b",
                    term="\u732b",
                    reading="neko",
                    output_dir="sentence-media",
                    force_refresh=True,
                ),
                AudioRequest(
                    language_id="ja",
                    role=AudioRole.RAW,
                    text="\u8aad\u307f\u4e0a\u3052",
                    output_dir=Path("raw-media"),
                ),
            ],
        )

    def test_strip_html_uses_explicit_language(self) -> None:
        self.assertEqual(self.facade.strip_html_for_tts("<b>text</b>"), "plain text")
        self.assertEqual(self.service.strip_calls, [("ja", "<b>text</b>")])

    def test_background_voice_policy_reaches_every_role_without_force_refresh(self) -> None:
        self.facade.synthesize_word("term", "reading", priority=TtsPriority.BACKGROUND, strict_voice=True)
        self.facade.synthesize_sentence("sentence", "term", "reading", "audio", priority=TtsPriority.BACKGROUND, strict_voice=True)
        self.facade.synthesize_raw("raw", priority=TtsPriority.BACKGROUND, strict_voice=True)

        self.assertEqual([request.role for request in self.service.requests], list(AudioRole))
        for request in self.service.requests:
            self.assertEqual(request.priority, TtsPriority.BACKGROUND)
            self.assertTrue(request.strict_voice)
            self.assertFalse(request.force_refresh)


if __name__ == "__main__":
    unittest.main()
