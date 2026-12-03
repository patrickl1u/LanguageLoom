"""Sentence-generation admission and retained-preview contracts."""
from pathlib import Path
import unittest

from anki_builder_app.deck_content.workflows.editing.models import SentenceAudioPreview
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound, SentencePreviewGenerationInProgressError,
    SentencePreviewNotCurrentError,
)
from tests.helpers.edit_sessions import build_edit_session_services


from anki_builder_app.interfaces.discord.edit_sessions.models import (SentencePreviewSaveInProgressError)
from tests.helpers.edit_session_fixtures import (
    fixture_state,
    fixture_sentence_preview,
)


def preview(name):
    return SentenceAudioPreview(name, name, name, "custom", "", f"[sound:{name}]", Path(name), "")


class SentenceGenerationTests(unittest.TestCase):
    def test_claim_blocks_conflicts_preserves_previous_and_is_session_scoped(self):
        services = build_edit_session_services()
        first, other = services.core.create_many(
            (NoteEditState(1, "one", {}, "rev"), NoteEditState(2, "two", {}, "rev")), user_id=123, guild_id=None,
        )
        service = services.sentence_audio
        original = preview("original")
        _, old = service.set(first, original)
        claim = service.begin_generation(first, revision=old.revision)
        for action in (lambda: service.begin_generation(first), lambda: service.set(first, preview("racing")),
                       lambda: service.clear(first, old.revision), lambda: service.begin_save(first, old.revision)):
            with self.assertRaises(SentencePreviewGenerationInProgressError):
                action()
        self.assertIsNone(service.clear_if_current(first, old.revision))
        other_claim = service.begin_generation(other)
        service.finish_generation(other, other_claim, preview("independent"))
        service.cancel_generation(first, claim)
        self.assertIs(service.get(first, old.revision).preview, original)
        retry = service.begin_generation(first)
        service.cancel_generation(first, claim)  # A late cancel cannot release a newer operation.
        with self.assertRaises(SentencePreviewNotCurrentError):
            service.finish_generation(first, claim, preview("stale"))
        previous, current = service.finish_generation(first, retry, preview("replacement"))
        self.assertEqual(previous, old)
        self.assertGreater(current.revision, old.revision)

    def test_expired_session_rejects_provider_completion(self):
        services = build_edit_session_services()
        session = services.core.create(NoteEditState(1, "one", {}, "rev"), user_id=123, guild_id=None)
        claim = services.sentence_audio.begin_generation(session)
        services.core.discard(session)
        with self.assertRaises(EditSessionNotFound):
            services.sentence_audio.finish_generation(session, claim, preview("late"))


class SentenceAudioRevisionTests(unittest.TestCase):
    def test_sentence_preview_revisions_reject_stale_views(self) -> None:
        repository = build_edit_session_services(id_factory=lambda: "edit")
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        first = fixture_sentence_preview("first.mp3")
        second = fixture_sentence_preview("second.mp3")

        previous, current = repository.sentence_audio.set(session_id, first)
        self.assertIsNone(previous)
        self.assertEqual(current.revision, 1)
        self.assertIs(
            repository.sentence_audio.get(session_id, current.revision).preview,
            first,
        )

        replaced, latest = repository.sentence_audio.replace(
            session_id,
            current.revision,
            second,
        )
        self.assertIs(replaced.preview, first)
        self.assertEqual(latest.revision, 2)
        self.assertIs(latest.preview, second)
        with self.assertRaisesRegex(SentencePreviewNotCurrentError, "stale"):
            repository.sentence_audio.get(session_id, current.revision)
        self.assertIsNone(
            repository.sentence_audio.clear_if_current(
                session_id,
                current.revision,
            )
        )
        self.assertIs(
            repository.sentence_audio.get(session_id, latest.revision).preview,
            second,
        )

        self.assertIs(
            repository.sentence_audio.begin_save(session_id, latest.revision),
            second,
        )
        with self.assertRaisesRegex(SentencePreviewSaveInProgressError, "being saved"):
            repository.sentence_audio.get(session_id, latest.revision)
        self.assertIsNone(
            repository.sentence_audio.clear_if_current(
                session_id,
                latest.revision,
            )
        )
        repository.sentence_audio.cancel_save(session_id, latest.revision)

        cleared = repository.sentence_audio.clear(session_id, latest.revision)
        self.assertIs(cleared, second)
        with self.assertRaisesRegex(
            SentencePreviewNotCurrentError, "no sentence audio preview"
        ):
            repository.sentence_audio.get(session_id, latest.revision)

    def test_setting_sentence_preview_supersedes_existing_revision(self) -> None:
        repository = build_edit_session_services(id_factory=lambda: "edit")
        session_id = repository.core.create(fixture_state(1), user_id=1, guild_id=None)
        first = repository.sentence_audio.set(
            session_id,
            fixture_sentence_preview("first.mp3"),
        )[1]

        previous, second = repository.sentence_audio.set(
            session_id,
            fixture_sentence_preview("second.mp3"),
        )

        self.assertEqual(previous, first)
        self.assertEqual(second.revision, 2)
        repository.sentence_audio.begin_save(session_id, second.revision)
        with self.assertRaisesRegex(SentencePreviewSaveInProgressError, "being saved"):
            repository.sentence_audio.set(
                session_id,
                fixture_sentence_preview("blocked.mp3"),
            )
        repository.sentence_audio.finish_save(session_id, second.revision)
        with self.assertRaisesRegex(
            SentencePreviewNotCurrentError, "no sentence audio preview"
        ):
            repository.sentence_audio.get(session_id, second.revision)

        third = repository.sentence_audio.set(
            session_id,
            fixture_sentence_preview("third.mp3"),
        )[1]
        self.assertIs(
            repository.sentence_audio.clear_if_current(session_id, third.revision),
            third.preview,
        )
