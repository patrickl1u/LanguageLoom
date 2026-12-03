"""Discord callback gateway for definition review."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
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
class EditDefinitionGateway:
    """Resolve definition behavior for one Discord callback context."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def lookup(self, state: NoteEditState) -> DefinitionLookupResult:
        return self._use(lambda service: service.lookup(state))

    def save(
        self,
        state: NoteEditState,
        override: DefinitionOverride,
        *,
        mutation_id: object,
    ) -> EditMutationResult:
        return self._use(
            lambda service: service.save(
                state,
                override,
                mutation_identity=mutation_identity(mutation_id),
            )
        )

    def _use(
        self,
        operation: Callable[[EditDefinitionService], _ResultT],
    ) -> _ResultT:
        return use_request_service(
            self.container,
            self.context,
            EditDefinitionService,
            operation,
        )
