"""Data contracts shared by add-card construction and persistence."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.deck_content.models import (
    AltFormPatch,
    GeneratedNoteCandidate,
)
from anki_builder_app.languages import DictionarySuggestion

CandidateResult = GeneratedNoteCandidate | AltFormPatch


@dataclass(frozen=True, slots=True)
class AddedCandidate:
    """Candidate and Anki card ids created by one add-note operation."""

    candidate: GeneratedNoteCandidate
    note_id: int
    card_ids: tuple[int, ...]
    revision: str


class DictionaryConfirmationRequired(ValueError):
    """Raised when a batch contains dictionary suggestions requiring confirmation."""

    def __init__(
        self, suggestions: tuple[tuple[str, DictionarySuggestion], ...]
    ) -> None:
        self.suggestions = suggestions
        rendered = "; ".join(
            f"{requested} -> {suggestion.matched_term}"
            for requested, suggestion in suggestions[:5]
        )
        if len(suggestions) > 5:
            rendered = f"{rendered}; and {len(suggestions) - 5} more"
        super().__init__(
            "dictionary confirmation is required before adding this batch: "
            f"{rendered}. Add each suggested term separately to confirm it, "
            "or enter the exact form you want."
        )
