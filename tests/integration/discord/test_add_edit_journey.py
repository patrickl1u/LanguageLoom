"""Vertical add-to-edit integration coverage for Discord card workflows."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.content.dictionaries import chinese as chinese_dictionary
from anki_builder_app.content.images.image_map import NullImageMapRepository
from anki_builder_app.deck_content.candidate_helpers import parse_terms
from anki_builder_app.deck_content.models import QueuePositioningBatch
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
)
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.add_card_undo import (
    AddCardUndoWorkflow,
    AddUndoConflictError,
)
from anki_builder_app.deck_content.workflows.note_lookup import EditLookupWorkflow
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_unsplit import (
    SelectiveUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
)
from anki_builder_app.interfaces.discord.workflows.add_card_undo import (
    AddCardsActionView,
)
from anki_builder_app.libs.anki_connect import AnkiNoteRepository
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.language_packs import chinese_language_pack
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator

REQUESTED = "\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86"
CANONICAL = "\u738b\u516b\u770b\u7da0\u8c46\u2014\u2014\u5c0d\u4e0a\u773c\u4e86"


class AddEditJourneyIntegrationTests(unittest.TestCase):
    """Prove user input identity survives persistence into exact-note editing."""

    def test_confirmed_dictionary_identity_adds_and_opens_the_receipt_note(
        self,
    ) -> None:
        self.assertEqual(
            parse_terms(
                f"{REQUESTED}, literal comma\n{CANONICAL}\n{REQUESTED}, literal comma\n"
            ),
            [f"{REQUESTED}, literal comma", CANONICAL],
        )
        preview_workflow, add_workflow, repository, client, preparation = _workflow()
        self.assertIsInstance(preparation, DictionaryMatchConfirmation)
        confirmation = preparation
        preview = preview_workflow.confirm_dictionary_match(
            confirmation,
            use_suggested=True,
        )
        summary = add_workflow.upsert_unsplit(
            preview,
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(summary.parsed_terms, [CANONICAL])
        self.assertEqual(summary.added, 1)
        self.assertIsNotNone(summary.undo_receipt)
        receipt = summary.undo_receipt
        self.assertEqual(receipt.profile_id, "profile-selective")
        self.assertEqual([note.note_id for note in receipt.created_notes], [1001])
        self.assertEqual(client.fields_by_note[1001]["Traditional"], CANONICAL)

        lookup = EditLookupWorkflow(
            profile=repository.profile,
            repository=repository,
            card_template=ChineseVocabTemplate(),
            language_pack=preview_workflow.language_pack,
        )
        client.actions.clear()
        notes = lookup.find_notes_by_ids(
            tuple(note.note_id for note in receipt.created_notes)
        )

        self.assertEqual([note.note_id for note in notes], [1001])
        self.assertEqual(notes[0].fields["Traditional"], CANONICAL)
        self.assertEqual(client.actions, ["notesInfo"])

        view = AddCardsActionView(
            object(),
            DiscordRequestContext(user_id=123, guild_id=456),
            receipt,
        )
        intruder = _Interaction(user_id=999)
        self.assertFalse(asyncio.run(view.interaction_check(intruder)))
        self.assertEqual(
            intruder.response.messages,
            [{"content": "Not your add-card session.", "ephemeral": True}],
        )
        view.stop()

        wrong_profile_receipt = replace(receipt, profile_id="different-profile")
        with self.assertRaisesRegex(
            AddUndoConflictError,
            "different study profile",
        ):
            AddCardUndoWorkflow(
                repository=repository,
                mutation_identity=MutationIdentity("wrong-profile-undo"),
                sync_coordinator=ImmediateMutationSyncCoordinator(),
            ).undo(wrong_profile_receipt)


def _workflow() -> tuple[
    SelectiveSensePreviewWorkflow,
    SelectiveUnsplitAddWorkflow,
    AnkiNoteRepository,
    "_StatefulAnkiClient",
    DictionaryMatchConfirmation,
]:
    profile = StudyProfile(
        profile_id="profile-selective",
        display_name="Selective Chinese",
        anki_runtime_id="primary",
        deck_name="Chinese::Selected",
        model_name="Chinese JSON Vocab+++",
    )
    template = ChineseVocabTemplate()
    client = _StatefulAnkiClient()
    repository = AnkiNoteRepository(
        profile=profile,
        client=client,
        required_fields=template.required_fields,
        note_key_field=template.note_key_field,
        audit_logger=Mock(spec=AuditEventSink),
        audit_context=AuditContext(operation_id="test-operation", profile_id=profile.profile_id, actor_user_id=123),
        operation_id="add-edit-journey",
    )
    language_pack = chinese_language_pack()
    informative_entry = {
        "lang_code": "zh",
        "word": CANONICAL,
        "pos": "phrase",
        "senses": [{"glosses": ["to find something mutually agreeable"]}],
        "sounds": [{"zh_pron": "wang2 ba1 kan4 lv4 dou4"}],
    }
    fetch_entries = Mock(
        side_effect=lambda term: [informative_entry] if term == CANONICAL else []
    )
    language_pack.kaikki_source.fetch_entries = fetch_entries
    audio = Mock()
    audio.synthesize_word.return_value = ("", None)
    audio.synthesize_sentence.return_value = ("", None)
    audio.strip_html_for_tts.side_effect = lambda value: value
    examples = Mock()
    examples.find.return_value = None

    with (
        patch.object(
            chinese_dictionary.cc_s2t, "convert", side_effect=lambda value: value
        ),
        patch.object(
            chinese_dictionary.cc_t2s, "convert", side_effect=lambda value: value
        ),
    ):
        preview_workflow = SelectiveSensePreviewWorkflow(
            repository_sessions=_RepositorySessions(repository),
            card_template=template,
            language_pack=language_pack,
            definition_lookup_provider=Mock(),
            example_difficulty=profile.example_difficulty,
        )
        add_workflow = SelectiveUnsplitAddWorkflow(
            profile=profile,
            repository_sessions=_RepositorySessions(repository),
            card_template=template,
            positioning_services=_PositioningServices(
                _NoopPositioningService()
            ),
            language_pack=language_pack,
            audio_facade=audio,
            image_repository=NullImageMapRepository(),
            media_dir=Path("runtime/test-media"),
            example_provider=examples,
            sense_fallback_provider=Mock(),
            mutation_identity=MutationIdentity("add-edit-journey"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )
        resolved = preview_workflow.prepare_add_preview(REQUESTED)

    if not isinstance(resolved, DictionaryMatchConfirmation):
        raise AssertionError("expected heuristic dictionary confirmation")
    return preview_workflow, add_workflow, repository, client, resolved


class _NoopPositioningService:
    def position_by_frequency(
        self, _targets: object, *, action: str
    ) -> QueuePositioningBatch:
        del action
        return QueuePositioningBatch()


class _RepositorySessions:
    def __init__(self, repository: AnkiNoteRepository) -> None:
        self.repository = repository

    @contextmanager
    def open(self):
        yield self.repository


class _PositioningServices:
    def __init__(self, service: _NoopPositioningService) -> None:
        self.service = service

    def create(self, _repository: AnkiNoteRepository) -> _NoopPositioningService:
        return self.service


class _StatefulAnkiClient:
    def __init__(self) -> None:
        self.fields_by_note: dict[int, dict[str, str]] = {}
        self.actions: list[str] = []

    def ensure_ready(
        self,
        deck_name: str,
        model_name: str,
        required_fields: tuple[str, ...] | None = None,
    ) -> None:
        del deck_name, model_name, required_fields

    def build_note_index(
        self,
        deck_name: str,
        model_name: str,
        note_key_field: str,
    ) -> dict[str, object]:
        del deck_name, model_name, note_key_field
        return {}

    def can_add_notes(self, notes: list[dict]) -> list[bool]:
        return [True] * len(notes)

    def add_notes(self, notes: list[dict]) -> list[int]:
        note_ids = list(range(1001, 1001 + len(notes)))
        for note_id, note in zip(note_ids, notes, strict=True):
            self.fields_by_note[note_id] = dict(note["fields"])
        return note_ids

    def note_card_ids(self, note_id: int) -> list[int]:
        return [note_id + 1000]

    def invoke(self, action: str, params: dict | None = None) -> object:
        self.actions.append(action)
        if action == "findNotes":
            return []
        if action == "notesInfo":
            note_ids = (params or {}).get("notes", [])
            return [
                {
                    "noteId": note_id,
                    "cards": [note_id + 1000],
                    "fields": {
                        name: {"value": value}
                        for name, value in self.fields_by_note[note_id].items()
                    },
                }
                for note_id in note_ids
                if note_id in self.fields_by_note
            ]
        return None

    def sync_full(self) -> None:
        return None


class _Interaction:
    def __init__(self, *, user_id: int) -> None:
        self.user = SimpleNamespace(id=user_id)
        self.response = _Response()


class _Response:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []

    async def send_message(
        self,
        content: str,
        *,
        ephemeral: bool = False,
    ) -> None:
        self.messages.append({"content": content, "ephemeral": ephemeral})


if __name__ == "__main__":
    unittest.main()
