"""Profile-scoped note lookup operations."""

from __future__ import annotations

import html as _html
from dataclasses import dataclass

from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.languages import LanguagePack
from anki_builder_app.libs.anki_connect import AnkiNoteRepository
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info
from anki_builder_app.study_profiles.models import StudyProfile


def find_notes_by_lookup_term(
    word: str,
    *,
    repository: AnkiNoteRepository,
    card_template: CardTemplate,
    language_pack: LanguagePack,
) -> list[NoteEditState]:
    """Return editable note states matching template lookup fields."""
    lookup_terms = language_pack.lookup_terms(word)
    note_ids: list[int] = []
    for lookup_term in lookup_terms:
        for field_name in card_template.lookup_fields:
            note_ids.extend(repository.find_note_ids_by_model_field(field_name, lookup_term))
    note_ids = list(dict.fromkeys(note_ids))
    if not note_ids:
        return []
    return _matching_note_states(
        repository.notes_info(note_ids),
        lookup_terms,
        card_template,
        profile_id=repository.profile.profile_id,
    )


def find_canonical_notes(
    canonical_candidates: tuple[str, ...],
    *,
    repository: AnkiNoteRepository,
    card_template: CardTemplate,
    language_pack: LanguagePack,
) -> tuple[str | None, list[NoteEditState]]:
    """Return the first canonical lookup term with matching notes."""

    for canonical in canonical_candidates:
        notes = find_notes_by_lookup_term(
            canonical,
            repository=repository,
            card_template=card_template,
            language_pack=language_pack,
        )
        if notes:
            return canonical, notes
        resolved = language_pack.canonical_lookup_term(canonical)
        if resolved == canonical:
            continue
        notes = find_notes_by_lookup_term(
            resolved,
            repository=repository,
            card_template=card_template,
            language_pack=language_pack,
        )
        if notes:
            return resolved, notes
    return None, []


def find_notes_by_ids(
    note_ids: list[int] | tuple[int, ...],
    *,
    repository: AnkiNoteRepository,
    card_template: CardTemplate,
) -> list[NoteEditState]:
    """Return exact editable notes, deduplicated in requested order."""

    requested_ids = list(dict.fromkeys(note_id for note_id in note_ids if note_id > 0))
    if not requested_ids:
        return []
    states = note_states_from_info(
        repository.notes_info(requested_ids),
        card_template,
        profile_id=repository.profile.profile_id,
    )
    states_by_id = {state.note_id: state for state in states}
    return [
        states_by_id[note_id]
        for note_id in requested_ids
        if note_id in states_by_id
    ]


@dataclass(frozen=True)
class EditLookupWorkflow:
    """Profile-scoped note lookup for edit and rebuild entry points."""

    profile: StudyProfile
    repository: AnkiNoteRepository
    card_template: CardTemplate
    language_pack: LanguagePack

    def find_notes_by_lookup_term(self, word: str) -> list[NoteEditState]:
        return find_notes_by_lookup_term(
            word,
            repository=self.repository,
            card_template=self.card_template,
            language_pack=self.language_pack,
        )

    def find_notes_by_ids(
        self,
        note_ids: list[int] | tuple[int, ...],
    ) -> list[NoteEditState]:
        """Return exact editable notes in receipt order."""

        return find_notes_by_ids(
            note_ids,
            repository=self.repository,
            card_template=self.card_template,
        )


def _matching_note_states(
    info: list[dict],
    lookup_terms: list[str],
    card_template: CardTemplate,
    profile_id: str = "",
) -> list[NoteEditState]:
    lookup_set = set(lookup_terms)
    states = note_states_from_info(info, card_template, profile_id=profile_id)
    return [
        state
        for state in states
        if _state_matches_lookup_terms(state, lookup_set, card_template)
    ]


def _state_matches_lookup_terms(
    state: NoteEditState,
    lookup_terms: set[str],
    card_template: CardTemplate,
) -> bool:
    multi_value_fields = set(card_template.multi_value_lookup_fields)
    for field_name in card_template.lookup_fields:
        value = state.fields.get(field_name, "")
        if field_name in multi_value_fields:
            if _multi_value_field_match(
                value,
                lookup_terms,
                card_template.multi_value_separator,
            ):
                return True
            continue
        if _html.unescape(value).strip() in lookup_terms:
            return True
    return False


def _multi_value_field_match(
    value: str,
    lookup_terms: set[str],
    separator: str,
) -> bool:
    forms = {_html.unescape(form).strip() for form in value.split(separator) if form}
    return bool(forms & lookup_terms)


def note_states_from_info(
    info: list[dict],
    card_template: CardTemplate,
    profile_id: str = "",
) -> list[NoteEditState]:
    states: list[NoteEditState] = []
    for row in info:
        raw = row.get("fields") or {}
        fields = {
            key: (value.get("value", "") if isinstance(value, dict) else str(value))
            for key, value in raw.items()
        }
        note_id = row.get("noteId")
        if not isinstance(note_id, int):
            continue
        states.append(
            NoteEditState.from_template(
                note_id=note_id,
                fields=fields,
                revision=note_revision_from_info(row),
                card_template=card_template,
                profile_id=profile_id,
            )
        )
    return states
