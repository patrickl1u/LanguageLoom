"""Discord callback gateway for direct note field and media mutation."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    mutation_identity,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

from .scope import use_request_service


@dataclass(frozen=True)
class EditNoteMutationGateway:
    """Resolve direct note mutations for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def update_image_field(
        self,
        state: NoteEditState,
        field_name: str,
        filename: str,
        image_data: bytes,
        *,
        mutation_id: object,
    ) -> EditMutationResult:
        return use_request_service(
            self.container,
            self.context,
            EditNoteMutationService,
            lambda service: service.update_image_field(
                state,
                field_name,
                filename,
                image_data,
                mutation_identity=mutation_identity(mutation_id),
            ),
        )
