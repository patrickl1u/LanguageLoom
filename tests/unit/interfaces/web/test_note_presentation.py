"""Tests for shared web note and audio presentation."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

from anki_builder_app.interfaces.web.media_tokens import (
    AnkiMediaReference,
    WebMediaTokenRepository,
)
from anki_builder_app.interfaces.web.note_presentation import (
    audio_previews,
    first_sound_filename,
)


class NotePresentationTests(unittest.TestCase):
    def test_audio_previews_register_only_populated_template_fields(self) -> None:
        template = SimpleNamespace(
            word_audio_field="Audio",
            sentence_audio_field="SentenceAudio",
        )
        media_tokens = WebMediaTokenRepository()

        previews = audio_previews(
            {"Audio": "[sound:word.mp3]", "SentenceAudio": ""},
            template,
            "profile",
            media_tokens,
        )

        self.assertEqual(len(previews), 1)
        self.assertEqual(previews[0]["filename"], "word.mp3")
        token = previews[0]["url"].rsplit("/", 1)[-1]
        self.assertEqual(
            media_tokens.anki_reference(token),
            AnkiMediaReference(profile_id="profile", filename="word.mp3"),
        )

        empty_template = SimpleNamespace(
            word_audio_field=None,
            sentence_audio_field=None,
        )
        self.assertEqual(
            audio_previews({}, empty_template, "profile", media_tokens),
            [],
        )

    def test_sound_filename_handles_present_and_missing_tags(self) -> None:
        self.assertEqual(
            first_sound_filename("before [sound: file.mp3 ] after"),
            "file.mp3",
        )
        self.assertEqual(first_sound_filename("none"), "")


if __name__ == "__main__":
    unittest.main()
