"""Discord callback gateway for note query and presentation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.templates import CardTemplate, ParsedTemplateFields
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

from .scope import use_request_service

_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class EditNoteQueryGateway:
    """Resolve note-query behavior for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def card_template_for_state(self, state: NoteEditState) -> CardTemplate:
        return self._use(lambda service: service.card_template_for_state(state))

    def template_values(self, state: NoteEditState) -> ParsedTemplateFields:
        return self._use(lambda service: service.template_values(state))

    def format_edit_card(self, state: NoteEditState) -> str:
        return self._use(lambda service: service.format_edit_card(state))

    def find_split_siblings(self, state: NoteEditState) -> list[NoteEditState]:
        return self._use(lambda service: service.find_split_siblings(state))

    def _use(
        self,
        operation: Callable[[EditNoteQueryService], _ResultT],
    ) -> _ResultT:
        return use_request_service(
            self.container,
            self.context,
            EditNoteQueryService,
            operation,
        )
