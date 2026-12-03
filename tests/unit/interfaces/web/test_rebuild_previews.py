"""Tests for session-bound web rebuild preview storage."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import patch

from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.interfaces.web.rebuild_previews import WebRebuildPreviewRepository


class WebRebuildPreviewRepositoryTests(unittest.TestCase):
    def test_resolve_and_consume_require_exact_owner_context(self) -> None:
        discarded: list[RebuildPreview] = []
        repository = WebRebuildPreviewRepository()
        preview = _preview("new")
        token = repository.register(
            session_id=" session ",
            profile_id=" profile ",
            deck_name=" Deck ",
            note_id=42,
            note_revision=" revision-42 ",
            preview=preview,
            discard_preview=discarded.append,
        )

        self.assertIsNone(
            repository.resolve(
                token,
                session_id="other",
                profile_id="profile",
                deck_name="Deck",
                note_id=42,
            )
        )
        resolved = repository.resolve(
            token,
            session_id="session",
            profile_id="profile",
            deck_name="Deck",
            note_id=42,
        )
        consumed = repository.consume(
            token,
            session_id="session",
            profile_id="profile",
            deck_name="Deck",
            note_id=42,
        )

        self.assertIsNotNone(resolved)
        self.assertIs(resolved.preview, preview)
        self.assertEqual(resolved.note_revision, "revision-42")
        self.assertIs(consumed.preview, preview)
        self.assertIsNone(
            repository.consume(
                token,
                session_id="session",
                profile_id="profile",
                deck_name="Deck",
                note_id=42,
            )
        )
        self.assertEqual(discarded, [])

    def test_replacement_capacity_and_expiration_discard_generated_previews(self) -> None:
        clock = _Clock()
        discarded: list[RebuildPreview] = []
        repository = WebRebuildPreviewRepository(
            max_entries=2,
            max_age_seconds=10,
            clock=clock,
        )

        first = _register(repository, _preview("first"), discarded, note_id=1)
        replacement = _register(repository, _preview("replacement"), discarded, note_id=1)
        second = _register(repository, _preview("second"), discarded, note_id=2)
        _register(repository, _preview("third"), discarded, note_id=3)

        self.assertNotEqual(first, replacement)
        self.assertEqual(
            [preview.fields["Field"] for preview in discarded],
            ["first", "replacement"],
        )
        clock.value = 11
        self.assertIsNone(
            repository.resolve(
                second,
                session_id="session",
                profile_id="profile",
                deck_name="Deck",
                note_id=2,
            )
        )
        self.assertEqual(
            [preview.fields["Field"] for preview in discarded],
            ["first", "replacement", "second", "third"],
        )

    def test_constructor_and_registration_validate_storage_identity(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_entries"):
            WebRebuildPreviewRepository(max_entries=0)
        with self.assertRaisesRegex(ValueError, "max_age_seconds"):
            WebRebuildPreviewRepository(max_age_seconds=0)

        repository = WebRebuildPreviewRepository()
        values = {
            "session_id": "session",
            "profile_id": "profile",
            "deck_name": "Deck",
            "note_id": 42,
            "note_revision": "revision-42",
            "preview": _preview("new"),
            "discard_preview": lambda preview: None,
        }
        for key, value, message in (
            ("session_id", " ", "session id"),
            ("profile_id", " ", "profile id"),
            ("deck_name", " ", "deck name"),
            ("note_id", 0, "note id"),
            ("note_revision", " ", "note revision"),
        ):
            with self.subTest(key=key):
                invalid = dict(values)
                invalid[key] = value
                with self.assertRaisesRegex(ValueError, message):
                    repository.register(**invalid)

    def test_cleanup_failure_does_not_break_replacement(self) -> None:
        repository = WebRebuildPreviewRepository(max_entries=1)

        _register(
            repository,
            _preview("first"),
            [],
            note_id=1,
            discard=lambda preview: (_ for _ in ()).throw(RuntimeError("cleanup failed")),
        )
        with self.assertLogs(
            "anki_builder_app.interfaces.web.rebuild_previews",
            level="ERROR",
        ) as logs:
            token = _register(repository, _preview("second"), [], note_id=2)

        self.assertTrue(token)
        self.assertIn("preview cleanup failed", logs.output[0])

    def test_close_discards_all_current_previews_once(self) -> None:
        discarded: list[RebuildPreview] = []
        repository = WebRebuildPreviewRepository()
        _register(repository, _preview("first"), discarded, note_id=1)
        _register(repository, _preview("second"), discarded, note_id=2)

        repository.close()
        repository.close()

        self.assertEqual(
            [preview.fields["Field"] for preview in discarded],
            ["first", "second"],
        )

    def test_token_generation_retries_a_collision(self) -> None:
        repository = WebRebuildPreviewRepository()
        with patch(
            "anki_builder_app.interfaces.web.rebuild_previews.secrets.token_urlsafe",
            side_effect=("duplicate", "duplicate", "unique"),
        ):
            first = _register(repository, _preview("first"), [], note_id=1)
            second = _register(repository, _preview("second"), [], note_id=2)

        self.assertEqual(first, "duplicate")
        self.assertEqual(second, "unique")


class _Clock:
    value = 0.0

    def __call__(self) -> float:
        return self.value


def _register(
    repository: WebRebuildPreviewRepository,
    preview: RebuildPreview,
    discarded: list[RebuildPreview],
    *,
    note_id: int,
    discard=None,
) -> str:
    return repository.register(
        session_id="session",
        profile_id="profile",
        deck_name="Deck",
        note_id=note_id,
        note_revision=f"revision-{note_id}",
        preview=preview,
        discard_preview=discard or discarded.append,
    )


def _preview(value: str) -> RebuildPreview:
    return RebuildPreview(
        field_updates=(("Field", value),),
        word_audio_path=Path("word.mp3"),
        sentence_audio_path=None,
        original_word_audio_field="",
        original_sentence_audio_field="",
        alt_form_patches=(),
    )


if __name__ == "__main__":
    unittest.main()
