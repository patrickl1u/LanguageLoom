"""Discord callback gateway for word-audio editing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar
from anki_builder_app.audio.editing import AudioEditContext

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.editing.models import WordAudioPreview
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    mutation_identity,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

from .scope import use_request_service

_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class EditWordAudioGateway:
    """Resolve word-audio behavior for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    @property
    def edit_context(self) -> AudioEditContext:
        return self._use(lambda service: service.edit_context)

    def create_preview(
        self,
        state: NoteEditState,
        pronunciation_text: str,
        *,
        context: AudioEditContext,
    ) -> WordAudioPreview:
        return self._use(
            lambda service: service.create_preview(state, pronunciation_text, context=context)
        )

    def save_preview(
        self,
        state: NoteEditState,
        preview: WordAudioPreview,
        *,
        mutation_id: object,
    ) -> EditMutationResult:
        return self._use(
            lambda service: service.save_preview(
                state,
                preview,
                mutation_identity=mutation_identity(mutation_id),
            )
        )

    def discard_preview(
        self,
        preview: WordAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self._use(
            lambda service: service.discard_preview(
                preview,
                protected_paths=protected_paths,
            )
        )

    def _use(
        self,
        operation: Callable[[EditWordAudioService], _ResultT],
    ) -> _ResultT:
        return use_request_service(
            self.container,
            self.context,
            EditWordAudioService,
            operation,
        )
