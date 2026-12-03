"""Tests for request-scoped edit workflow helpers."""

from __future__ import annotations

import unittest
from typing import Any

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.note_lookup import EditLookupWorkflow
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.workflows.request_edit_cards import (
    find_edit_notes_and_callback_scope,
    find_edit_notes_by_ids_and_callback_scope,
)
from anki_builder_app.study_profiles.models import StudyProfile


TRAD_WUSHI = "\u52d9\u5be6"
SIMP_WUSHI = "\u52a1\u5b9e"


class RequestEditCardsTests(unittest.TestCase):
    """Verify edit lookups retain a profile-locked callback scope."""

    def test_find_notes_returns_provider_locked_to_resolved_profile(self) -> None:
        note = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={},
            template_id=ChineseVocabTemplate().template_id,
        )
        profile = StudyProfile(
            profile_id="selected-profile",
            display_name="Selected Profile",
            anki_runtime_id="primary",
            deck_name="Chinese::Selected",
            model_name="Selected Model",
        )
        container = FakeContainer(profile=profile, notes=[note])
        context = DiscordRequestContext(user_id=123, guild_id=456, channel_id=789)

        notes, callback_scope = find_edit_notes_and_callback_scope(
            container,
            context,
            TRAD_WUSHI,
        )

        self.assertEqual(notes, [note])
        self.assertIsInstance(callback_scope, DiscordEditCallbackScope)
        self.assertEqual(container.request_contexts[0].profile_id, None)
        self.assertEqual(container.workflow_words, [TRAD_WUSHI])

        query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.assertEqual(query.format_edit_card(note), "rendered:1")

        self.assertEqual(container.request_contexts[-1].profile_id, "selected-profile")
        self.assertEqual(container.request_contexts[-1].user_id, 123)
        self.assertEqual(container.runtime_render_count, 1)
        self.assertTrue(container.runtime_scope_active_during_render)
        self.assertEqual(container.active_scope_depth, 0)

    def test_find_notes_by_ids_uses_receipt_order_and_resolved_profile(self) -> None:
        notes = [
            NoteEditState(
                note_id=12,
                note_key="s2",
                revision="test-revision",
                fields={},
                template_id=ChineseVocabTemplate().template_id,
            ),
            NoteEditState(
                note_id=11,
                note_key="s1",
                revision="test-revision",
                fields={},
                template_id=ChineseVocabTemplate().template_id,
            ),
        ]
        profile = StudyProfile(
            profile_id="selected-profile",
            display_name="Selected Profile",
            anki_runtime_id="primary",
            deck_name="Chinese::Selected",
            model_name="Selected Model",
        )
        container = FakeContainer(profile=profile, notes=notes)
        context = DiscordRequestContext(
            user_id=123,
            guild_id=456,
            channel_id=789,
            profile_id="selected-profile",
        )

        found, callback_scope = find_edit_notes_by_ids_and_callback_scope(
            container,
            context,
            (12, 11),
        )

        self.assertEqual(found, notes)
        self.assertEqual(container.workflow_note_ids, [(12, 11)])
        self.assertEqual(callback_scope.context.profile_id, "selected-profile")
        self.assertEqual(callback_scope.context.user_id, 123)


class FakeContainer:
    def __init__(self, profile: StudyProfile, notes: list[NoteEditState]) -> None:
        self.profile = profile
        self.notes = notes
        self.request_contexts: list[DiscordRequestContext] = []
        self.workflow_words: list[str] = []
        self.workflow_note_ids: list[tuple[int, ...]] = []
        self.runtime_render_count = 0
        self.active_scope_depth = 0
        self.runtime_scope_active_during_render = False

    def __call__(self, context: dict[type, Any]) -> FakeRequestScope:
        request_context = context[DiscordRequestContext]
        self.request_contexts.append(request_context)
        return FakeRequestScope(self, request_context)


class FakeRequestScope:
    def __init__(self, container: FakeContainer, context: DiscordRequestContext) -> None:
        self.container = container
        self.context = context

    def __enter__(self) -> FakeRequestScope:
        self.container.active_scope_depth += 1
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.container.active_scope_depth -= 1
        return None

    def get(self, dependency: type) -> object:
        if dependency is EditLookupWorkflow:
            return FakeLookupWorkflow(self.container)
        if dependency is StudyProfile:
            return self.container.profile
        if dependency is EditNoteQueryService:
            return FakeEditNoteQuery(self.container)
        raise AssertionError(f"unexpected dependency: {dependency!r}")


class FakeLookupWorkflow:
    def __init__(self, container: FakeContainer) -> None:
        self.container = container

    def find_notes_by_lookup_term(self, word: str) -> list[NoteEditState]:
        self.container.workflow_words.append(word)
        return self.container.notes

    def find_notes_by_ids(self, note_ids: tuple[int, ...]) -> list[NoteEditState]:
        self.container.workflow_note_ids.append(note_ids)
        return self.container.notes


class FakeEditNoteQuery:
    def __init__(self, container: FakeContainer) -> None:
        self.container = container

    def format_edit_card(self, state: NoteEditState) -> str:
        self.container.runtime_render_count += 1
        self.container.runtime_scope_active_during_render = self.container.active_scope_depth > 0
        return f"rendered:{state.note_id}"


if __name__ == "__main__":
    unittest.main()
