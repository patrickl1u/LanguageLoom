"""Discord callback gateway for example selection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.corpora.example_retrieval import CorpusSourceOption
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EditExamplePicker,
    EditExamplePickerLoad,
)
from anki_builder_app.deck_content.workflows.editing.examples import EditExampleService
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

from .scope import use_request_service

_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class EditExampleGateway:
    """Resolve example lookup behavior for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def source_options(self) -> tuple[CorpusSourceOption, ...]:
        return self._use(lambda service: service.source_options())

    def source_label(self, source_filter: str) -> str:
        return self._use(lambda service: service.source_label(source_filter))

    def create_picker(
        self,
        state: NoteEditState,
        source_filter: str = EXAMPLE_SOURCE_ALL,
    ) -> EditExamplePicker:
        return self._use(
            lambda service: service.create_picker(state, source_filter)
        )

    def load_picker_source(
        self,
        state: NoteEditState,
        picker: EditExamplePicker,
        source_filter: str,
    ) -> EditExamplePickerLoad:
        return self._use(
            lambda service: service.load_picker_source(
                state,
                picker,
                source_filter,
            )
        )

    def _use(
        self,
        operation: Callable[[EditExampleService], _ResultT],
    ) -> _ResultT:
        return use_request_service(
            self.container,
            self.context,
            EditExampleService,
            operation,
        )
