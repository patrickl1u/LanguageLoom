"""Integration tests across the Anki repository and browse workflow."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.deck_content.templates import CardTemplate, EditStateFieldMap
from anki_builder_app.deck_content.workflows.browse_notes import (
    BrowseNoteSort,
    BrowseNotesQuery,
    BrowseNotesWorkflow,
)
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.study_profiles.models import StudyProfile


class BrowseNotesIntegrationTests(unittest.TestCase):
    def test_repository_queries_feed_filter_pagination_and_owned_detail(self) -> None:
        client = _Client()
        profile = StudyProfile(
            profile_id="integrated",
            display_name="Integrated",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Integrated Model",
        )
        repository = AnkiNoteRepository(
            profile=profile,
            client=client,
            required_fields=("Key", "Expression", "Meaning", "Sample"),
            note_key_field="Key",
            audit_logger=Mock(),
            audit_context=AuditContext(operation_id="test-operation", profile_id=profile.profile_id),
            operation_id="browse-test",
        )
        workflow = BrowseNotesWorkflow(
            repository=repository,
            card_template=_template(),
            profile_id=profile.profile_id,
        )

        page = workflow.browse(
            "Deck",
            BrowseNotesQuery(
                search="shared",
                sort=BrowseNoteSort.LABEL_ASC,
                page_size=10,
            ),
        )
        note = workflow.note(2, "Deck")

        self.assertEqual([item.note_id for item in page.items], [2, 3])
        self.assertEqual(note.display_label, "Beta")
        self.assertEqual(note.profile_id, "integrated")
        find_queries = [params["query"] for action, params in client.calls if action == "findNotes"]
        self.assertEqual(
            find_queries,
            [
                'deck:"Deck" note:"Integrated Model"',
                'deck:"Deck" note:"Integrated Model" nid:2',
            ],
        )


class _Factory:
    def __init__(self, client: object) -> None:
        self.client = client

    def create(self):
        return self.client


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def invoke(self, action: str, params: dict | None = None):
        payload = params or {}
        self.calls.append((action, payload))
        if action == "findNotes":
            return [2] if "nid:2" in payload["query"] else [1, 2, 3]
        if action == "notesInfo":
            return [_row(note_id) for note_id in payload["notes"]]
        raise AssertionError(action)


def _template() -> CardTemplate:
    return CardTemplate(
        template_id="integrated",
        required_fields=("Key", "Expression", "Meaning", "Sample"),
        note_key_field="Key",
        lookup_fields=("Expression",),
        edit_state_fields=EditStateFieldMap(primary="Expression"),
        definition_field="Meaning",
        example_field="Sample",
    )


def _row(note_id: int) -> dict:
    values = {
        1: ("Alpha", "first", "example"),
        2: ("Beta", "shared definition", "example"),
        3: ("Gamma", "third", "shared example"),
    }
    expression, meaning, sample = values[note_id]
    fields = {
        "Key": f"key-{note_id}",
        "Expression": expression,
        "Meaning": meaning,
        "Sample": sample,
    }
    return {
        "noteId": note_id,
        "fields": {name: {"value": value} for name, value in fields.items()},
    }


if __name__ == "__main__":
    unittest.main()
