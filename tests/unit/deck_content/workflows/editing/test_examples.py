"""Example candidates retain metadata through audio editing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
)
from anki_builder_app.deck_content.templates import (
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_LLM,
)
from tests.helpers.editing_services import (
    _editing_services,
    _example_candidate,
    _japanese_state,
    _sentence_language_pack,
)


class ExampleAudioMetadataTests(unittest.TestCase):
    def test_candidate_sentence_preview_preserves_typed_example_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            audio_path = media_dir / "sentences" / "candidate.mp3"
            audio_path.parent.mkdir(parents=True)
            audio_path.write_bytes(b"audio")
            audio_facade = Mock()
            audio_facade.synthesize_sentence.return_value = (
                "[sound:candidate.mp3]",
                audio_path,
            )
            runtime = _editing_services(
                card_template=JapaneseVocabTemplate(),
                language_pack=_sentence_language_pack(),
                audio_facade=audio_facade,
                media_dir=media_dir,
            )
            candidate = _example_candidate("sentence", EXAMPLE_SOURCE_LLM)
            state = _japanese_state()

            preview = runtime.examples.create_sentence_audio_preview(
                state,
                candidate,
            )
            result = runtime.sentence_audio.save_preview(
                state,
                preview,
                mutation_identity=MutationIdentity("example-audio-update"),
            )
            updates = result.fields

        self.assertEqual(preview.sentence_text, "sentence")
        self.assertEqual(preview.example_source, "corpus")
        self.assertEqual(preview.example_flag, "SRC")
        self.assertEqual(preview.example_translation, "example translation")
        self.assertEqual(
            updates["ExampleTranslation"],
            "example translation",
        )
        self.assertNotEqual(preview.audio_path, audio_path)
        self.assertEqual(preview.audio_path.name, audio_path.name)
