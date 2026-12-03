"""Profile-scoped note browsing and target ownership checks."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.note_lookup import note_states_from_info
from anki_builder_app.deck_content.workflows.note_state import NoteEditState, strip_html

NOTES_INFO_BATCH_SIZE = 250
PAGE_SIZE_OPTIONS = (10, 25, 50, 100)
MAX_SEARCH_LENGTH = 200


class BrowseNoteSort(StrEnum):
    """Supported deterministic note browse orders."""

    NEWEST = "newest"
    OLDEST = "oldest"
    LABEL_ASC = "label-asc"
    LABEL_DESC = "label-desc"


@dataclass(frozen=True)
class BrowseNotesQuery:
    """Validated filter and pagination values for one deck browse."""

    search: str = ""
    sort: BrowseNoteSort = BrowseNoteSort.NEWEST
    page: int = 1
    page_size: int = 25

    def __post_init__(self) -> None:
        cleaned_search = self.search.strip()
        if not isinstance(self.sort, BrowseNoteSort):
            raise ValueError("sort must be a supported browse order")
        if len(cleaned_search) > MAX_SEARCH_LENGTH:
            raise ValueError(f"search must be at most {MAX_SEARCH_LENGTH} characters")
        if self.page < 1:
            raise ValueError("page must be at least 1")
        if self.page_size not in PAGE_SIZE_OPTIONS:
            choices = ", ".join(str(value) for value in PAGE_SIZE_OPTIONS)
            raise ValueError(f"page size must be one of: {choices}")
        object.__setattr__(self, "search", cleaned_search)


@dataclass(frozen=True)
class BrowseNote:
    """Interface-neutral note summary backed by editable note state."""

    state: NoteEditState
    label: str
    definition: str
    example: str

    @property
    def note_id(self) -> int:
        return self.state.note_id


@dataclass(frozen=True)
class BrowseNotesPage:
    """One bounded page of notes and its navigation metadata."""

    items: tuple[BrowseNote, ...]
    total_items: int
    page: int
    page_size: int
    total_pages: int
    first_item: int
    last_item: int
    has_previous: bool
    has_next: bool


class BrowseNoteRepository(Protocol):
    """Anki operations required by target-aware note browsing."""

    def find_note_ids_in_deck(self, deck_name: str) -> list[int]: ...

    def note_id_in_deck(self, note_id: int, deck_name: str) -> bool: ...

    def notes_info(self, note_ids: list[int]) -> list[dict]: ...


@dataclass(frozen=True)
class BrowseNotesWorkflow:
    """Browse and load notes within one profile's model and selected deck."""

    repository: BrowseNoteRepository
    card_template: CardTemplate
    profile_id: str

    def browse(self, deck_name: str, query: BrowseNotesQuery) -> BrowseNotesPage:
        """Return one filtered, ordered, and bounded note page."""

        cleaned_deck = deck_name.strip()
        if not cleaned_deck:
            raise ValueError("deck is required")
        note_ids = list(dict.fromkeys(self.repository.find_note_ids_in_deck(cleaned_deck)))
        if not query.search and query.sort in {
            BrowseNoteSort.NEWEST,
            BrowseNoteSort.OLDEST,
        }:
            reverse = query.sort is BrowseNoteSort.NEWEST
            ordered_ids = sorted(note_ids, reverse=reverse)
            page, start, stop, total_pages = _page_window(len(ordered_ids), query)
            items = list(self._notes_for_ids(ordered_ids[start:stop]))
            return _page_result(items, len(ordered_ids), page, query.page_size, total_pages)

        search = query.search.casefold()
        items = [
            item for item in self._notes_for_ids(note_ids)
            if not search or _matches_search(item, search)
        ]
        _sort_notes(items, query.sort)
        page, start, stop, total_pages = _page_window(len(items), query)
        return _page_result(
            items[start:stop],
            len(items),
            page,
            query.page_size,
            total_pages,
        )

    def note(self, note_id: int, deck_name: str) -> NoteEditState:
        """Return one note only when it belongs to this target deck and model."""

        cleaned_deck = deck_name.strip()
        if note_id <= 0 or not cleaned_deck:
            raise LookupError("note not found in selected deck")
        if not self.repository.note_id_in_deck(note_id, cleaned_deck):
            raise LookupError("note not found in selected deck")
        states = note_states_from_info(
            self.repository.notes_info([note_id]),
            self.card_template,
            profile_id=self.profile_id,
        )
        for state in states:
            if state.note_id == note_id:
                return state
        raise LookupError("note not found in selected deck")

    def _notes_for_ids(self, note_ids: list[int]) -> Iterator[BrowseNote]:
        for start in range(0, len(note_ids), NOTES_INFO_BATCH_SIZE):
            batch_ids = note_ids[start : start + NOTES_INFO_BATCH_SIZE]
            states = note_states_from_info(
                self.repository.notes_info(batch_ids),
                self.card_template,
                profile_id=self.profile_id,
            )
            by_id = {
                state.note_id: _browse_note(state, self.card_template)
                for state in states
            }
            for note_id in batch_ids:
                if note_id in by_id:
                    yield by_id[note_id]


def _browse_note(state: NoteEditState, card_template: CardTemplate) -> BrowseNote:
    return BrowseNote(
        state=state,
        label=strip_html(state.display_label),
        definition=strip_html(
            card_template.field_value(state.fields, card_template.definition_field)
        ),
        example=strip_html(
            card_template.field_value(state.fields, card_template.example_field)
        ),
    )


def _matches_search(note: BrowseNote, search: str) -> bool:
    values = (str(note.note_id), note.label, note.definition, note.example)
    return any(search in value.casefold() for value in values)


def _sort_notes(notes: list[BrowseNote], sort: BrowseNoteSort) -> None:
    notes.sort(key=lambda note: note.note_id, reverse=sort is not BrowseNoteSort.OLDEST)
    if sort in {BrowseNoteSort.LABEL_ASC, BrowseNoteSort.LABEL_DESC}:
        notes.sort(
            key=lambda note: note.label.casefold(),
            reverse=sort is BrowseNoteSort.LABEL_DESC,
        )


def _page_window(total_items: int, query: BrowseNotesQuery) -> tuple[int, int, int, int]:
    total_pages = (total_items + query.page_size - 1) // query.page_size
    page = min(query.page, max(1, total_pages))
    start = (page - 1) * query.page_size
    return page, start, start + query.page_size, total_pages


def _page_result(
    items: list[BrowseNote],
    total_items: int,
    page: int,
    page_size: int,
    total_pages: int,
) -> BrowseNotesPage:
    first_item = (page - 1) * page_size + 1 if items else 0
    return BrowseNotesPage(
        items=tuple(items),
        total_items=total_items,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        first_item=first_item,
        last_item=first_item + len(items) - 1 if items else 0,
        has_previous=page > 1 and total_pages > 0,
        has_next=page < total_pages,
    )
