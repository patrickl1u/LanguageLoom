"""Discord callback gateway for sentence-audio editing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar
from anki_builder_app.audio.editing import AudioEditContext

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.edit_examples import EditExampleCandidate
from anki_builder_app.deck_content.workflows.editing.examples import EditExampleService
from anki_builder_app.deck_content.workflows.editing.models import SentenceAudioPreview
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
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
class EditSentenceAudioGateway:
    """Resolve sentence-audio behavior for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    @property
    def edit_context(self) -> AudioEditContext:
        return self._use(lambda service: service.edit_context)

    def create_preview(
        self,
        state: NoteEditState,
        sentence_text: str,
        *,
        example_source: str,
        example_flag: str = "",
    ) -> SentenceAudioPreview:
        return self._use(
            lambda service: service.create_preview(
                state,
                sentence_text,
                example_source=example_source,
                example_flag=example_flag,
            )
        )

    def replace_text(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
        sentence_text: str,
    ) -> SentenceAudioPreview:
        return self._use(
            lambda service: service.replace_text(state, preview, sentence_text)
        )

    def replace_pronunciation(
        self,
        preview: SentenceAudioPreview,
        pronunciation_text: str,
        *,
        context: AudioEditContext,
    ) -> SentenceAudioPreview:
        return self._use(
            lambda service: service.replace_pronunciation(
                preview,
                pronunciation_text,
                context=context,
            )
        )

    def save_preview(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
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
        preview: SentenceAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self._use(
            lambda service: service.discard_preview(
                preview,
                protected_paths=protected_paths,
            )
        )

    def create_candidate_preview(
        self,
        state: NoteEditState,
        candidate: EditExampleCandidate,
    ) -> SentenceAudioPreview:
        return use_request_service(
            self.container,
            self.context,
            EditExampleService,
            lambda service: service.create_sentence_audio_preview(
                state,
                candidate,
            ),
        )

    def strip_html_for_tts(self, text: str) -> str:
        return self._use(lambda service: service.strip_html_for_tts(text))

    def _use(
        self,
        operation: Callable[[EditSentenceAudioService], _ResultT],
    ) -> _ResultT:
        return use_request_service(
            self.container,
            self.context,
            EditSentenceAudioService,
            operation,
        )
