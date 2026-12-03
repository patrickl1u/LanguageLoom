"""Profile-scoped note lookup and edit-card projection."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.sense_split import (
    is_strict_sense_key,
    split_family_base_key,
    split_sense_index,
    strict_sibling_keys,
)
from anki_builder_app.deck_content.templates import CardTemplate, ParsedTemplateFields
from anki_builder_app.deck_content.workflows.note_lookup import (
    find_notes_by_lookup_term,
    note_states_from_info,
)
from anki_builder_app.deck_content.workflows.existing_note_lookup import (
    find_existing_note_families,
)
from anki_builder_app.deck_content.workflows.note_state import (
    NoteEditState,
    format_edit_card,
)
from anki_builder_app.languages import LanguagePack


@dataclass(frozen=True)
class EditNoteQueryService:
    """Query and render notes within one resolved study profile."""

    repository_sessions: AnkiNoteRepositorySessionFactory
    card_template: CardTemplate
    language_pack: LanguagePack

    def find_notes_by_lookup_term(self, word: str) -> list[NoteEditState]:
        with self.repository_sessions.open() as repository:
            return find_notes_by_lookup_term(
                word,
                repository=repository,
                card_template=self.card_template,
                language_pack=self.language_pack,
            )

    def card_template_for_state(self, state: NoteEditState) -> CardTemplate:
        if state.template_id and state.template_id != self.card_template.template_id:
            raise ValueError(
                f"edit state template {state.template_id!r} does not match active "
                f"template {self.card_template.template_id!r}"
            )
        return self.card_template

    def template_values(self, state: NoteEditState) -> ParsedTemplateFields:
        return state.template_values(self.card_template_for_state(state))

    def format_edit_card(self, state: NoteEditState) -> str:
        rendered = format_edit_card(state, self.card_template_for_state(state))
        sense_index = split_sense_index(state.note_key)
        if sense_index is None:
            return rendered
        return f"{rendered}\nSense: `{sense_index}`"

    def find_split_siblings(self, state: NoteEditState) -> list[NoteEditState]:
        """Return strict siblings for the same split family in profile lookup scope."""

        if not is_strict_sense_key(state.note_key):
            return []
        template = self.card_template_for_state(state)
        base_key = split_family_base_key(state.note_key)
        with self.repository_sessions.open() as repository:
            existing_index = find_existing_note_families(
                repository,
                (state.note_key,),
            )
            sibling_keys = strict_sibling_keys(existing_index.keys(), base_key)
            note_ids = [
                existing_index[key].note_id
                for key in sibling_keys
                if key in existing_index
            ]
            states = note_states_from_info(
                repository.notes_info(note_ids),
                template,
                profile_id=state.profile_id,
            )
        return sorted(
            states,
            key=lambda sibling: split_sense_index(sibling.note_key) or 0,
        )
