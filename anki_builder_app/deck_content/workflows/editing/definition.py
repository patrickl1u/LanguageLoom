"""Profile-scoped definition lookup and reviewed persistence."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.content.definition_lookup import (
    DefinitionLookupProvider,
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.deck_content.workflows.edit_definition import (
    definition_update_fields,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationIdentity,
)
from anki_builder_app.languages import LanguagePack

from .note_mutation import EditNoteMutationService
from .note_query import EditNoteQueryService


@dataclass(frozen=True)
class EditDefinitionService:
    """Look up and save reviewed note definitions."""

    query: EditNoteQueryService
    mutations: EditNoteMutationService
    language_pack: LanguagePack
    definition_lookup_provider: DefinitionLookupProvider

    def lookup(self, state: NoteEditState) -> DefinitionLookupResult:
        values = self.query.template_values(state)
        lookup_terms = self.language_pack.example_lookup_terms(
            values.primary,
            values.secondary,
            values.primary,
        )
        return self.definition_lookup_provider.lookup(
            term=values.primary or values.secondary or state.display_label,
            primary=values.primary,
            secondary=values.secondary,
            part_of_speech=values.part_of_speech,
            lookup_terms=tuple(lookup_terms),
        )

    def save(
        self,
        state: NoteEditState,
        override: DefinitionOverride,
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        fields = definition_update_fields(
            self.query.card_template_for_state(state),
            override,
        )
        return self.mutations.update_fields(
            state,
            fields,
            mutation_identity=mutation_identity,
        )
