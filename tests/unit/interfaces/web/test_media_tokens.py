"""Tests for bounded web media-token storage."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import patch

from anki_builder_app.interfaces.web.media_tokens import (
    AnkiMediaReference,
    WebMediaTokenRepository,
)


class WebMediaTokenRepositoryTests(unittest.TestCase):
    def test_preview_and_anki_tokens_resolve_independently(self) -> None:
        repository = WebMediaTokenRepository()
        preview_path = Path("/tmp/preview.mp3")

        preview_token = repository.register_preview(preview_path)
        anki_token = repository.register_anki("profile", "word.mp3")

        self.assertEqual(repository.preview_path(preview_token), preview_path)
        self.assertEqual(
            repository.anki_reference(anki_token),
            AnkiMediaReference(profile_id="profile", filename="word.mp3"),
        )
        self.assertIsNone(repository.preview_path(anki_token))
        self.assertIsNone(repository.anki_reference(preview_token))

    def test_tokens_expire_and_oldest_entries_are_evicted(self) -> None:
        now = [10.0]
        repository = WebMediaTokenRepository(
            max_entries=2,
            max_age_seconds=5,
            clock=lambda: now[0],
        )
        first = repository.register_preview(Path("first"))
        second = repository.register_preview(Path("second"))
        third = repository.register_preview(Path("third"))

        self.assertIsNone(repository.preview_path(first))
        self.assertEqual(repository.preview_path(second), Path("second"))
        self.assertEqual(repository.preview_path(third), Path("third"))

        now[0] = 16.0
        self.assertIsNone(repository.preview_path(second))
        self.assertIsNone(repository.preview_path(third))

    def test_invalid_retention_configuration_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_entries"):
            WebMediaTokenRepository(max_entries=0)
        with self.assertRaisesRegex(ValueError, "max_age_seconds"):
            WebMediaTokenRepository(max_age_seconds=0)

    def test_token_collisions_are_regenerated(self) -> None:
        repository = WebMediaTokenRepository()

        with patch(
            "anki_builder_app.interfaces.web.media_tokens.secrets.token_urlsafe",
            side_effect=["same", "same", "different"],
        ):
            first = repository.register_preview(Path("first"))
            second = repository.register_preview(Path("second"))

        self.assertEqual(first, "same")
        self.assertEqual(second, "different")


if __name__ == "__main__":
    unittest.main()
