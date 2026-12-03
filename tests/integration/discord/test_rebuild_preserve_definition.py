"""Tests for rebuild save field preservation."""

from __future__ import annotations

import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.media import delete_audio_file
from anki_builder_app.deck_content.workflows.rebuild import preserve_definition_fields


class RebuildPreserveDefinitionTests(unittest.TestCase):
    def test_preserves_definition_fields_only(self) -> None:
        new_fields = {
            "Definition": "new definition",
            "DefinitionFlag": "",
            "DefinitionSource": "wiktionary",
            "Pinyin": "xin1",
        }
        existing_fields = {
            "Definition": "old definition",
            "DefinitionFlag": "LLM-generated",
            "DefinitionSource": "llm",
            "Pinyin": "jiu4",
        }

        result = preserve_definition_fields(new_fields, existing_fields, ChineseVocabTemplate())

        self.assertEqual(result["Definition"], "old definition")
        self.assertEqual(result["DefinitionFlag"], "LLM-generated")
        self.assertEqual(result["DefinitionSource"], "llm")
        self.assertEqual(result["Pinyin"], "xin1")

    def test_does_not_mutate_rebuilt_fields(self) -> None:
        new_fields = {"Definition": "new definition"}

        result = preserve_definition_fields(
            new_fields,
            {"Definition": "old definition"},
            ChineseVocabTemplate(),
        )

        self.assertEqual(new_fields["Definition"], "new definition")
        self.assertEqual(result["Definition"], "old definition")

    def test_delete_audio_file_skips_protected_cached_file(self) -> None:
        with TemporaryDirectory() as tmp:
            media_dir = Path(tmp)
            audio_path = media_dir / "same.mp3"
            audio_path.write_bytes(b"audio")

            with redirect_stdout(StringIO()):
                delete_audio_file("[sound:same.mp3]", [media_dir], protected_paths=[audio_path])

            self.assertTrue(audio_path.exists())

    def test_delete_audio_file_removes_unprotected_cached_file(self) -> None:
        with TemporaryDirectory() as tmp:
            media_dir = Path(tmp)
            audio_path = media_dir / "old.mp3"
            audio_path.write_bytes(b"audio")

            with redirect_stdout(StringIO()):
                delete_audio_file("[sound:old.mp3]", [media_dir], protected_paths=[])

            self.assertFalse(audio_path.exists())


if __name__ == "__main__":
    unittest.main()
