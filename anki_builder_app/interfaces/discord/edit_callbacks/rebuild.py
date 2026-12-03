"""Discord callback gateway for note rebuild operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    mutation_identity,
)
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

from .scope import use_request_service

_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class EditRebuildGateway:
    """Resolve rebuild behavior for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def create_preview(self, state: NoteEditState) -> RebuildPreview:
        return self._use(lambda service: service.create_preview(state))

    def save_preview(
        self,
        state: NoteEditState,
        preview: RebuildPreview,
        *,
        preserve_definition: bool = False,
        mutation_id: object,
    ) -> EditMutationResult:
        return self._use(
            lambda service: service.save_preview(
                state,
                preview,
                preserve_definition=preserve_definition,
                mutation_identity=mutation_identity(mutation_id),
            )
        )

    def discard_preview(
        self,
        preview: RebuildPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self._use(
            lambda service: service.discard_preview(
                preview,
                protected_paths=protected_paths,
            )
        )

    def delete_replaced_note_audio(
        self,
        state: NoteEditState,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self._use(
            lambda service: service.delete_replaced_note_audio(
                state,
                protected_paths=protected_paths,
            )
        )

    def _use(
        self,
        operation: Callable[[EditRebuildService], _ResultT],
    ) -> _ResultT:
        return use_request_service(
            self.container,
            self.context,
            EditRebuildService,
            operation,
        )
