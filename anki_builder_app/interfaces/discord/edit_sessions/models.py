"""Immutable records and typed errors for Discord edit sessions."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import NewType

from .example_translations import ExampleTranslationCache
from .example_generation import ManualExampleGeneration
from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleSelection

from anki_builder_app.deck_content.workflows.edit_examples import EditExamplePicker
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    SentenceAudioPreview,
    WordAudioPreview,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.workflows.selective_add_models import (
    RebuildSelectionState,
    SelectiveSenseSelection,
)

EditSessionId = NewType("EditSessionId", str)


class EditSessionNotFound(LookupError):
    """Raised when an edit session is unknown or no longer retained."""


class EditSessionKindError(LookupError):
    """Raised when a session is used by the wrong Discord workflow."""


class SentencePreviewNotCurrentError(EditSessionKindError):
    """Raised when a sentence-preview revision has been cleared or superseded."""


class SentencePreviewSaveInProgressError(EditSessionKindError):
    """Raised when a sentence-preview mutation races with persistence."""


class SentencePreviewGenerationInProgressError(SentencePreviewSaveInProgressError):
    """A sentence preview is being generated for this session."""


class WordPreviewNotCurrentError(EditSessionKindError):
    """Raised when a word-audio preview revision has been superseded."""


class WordPreviewSaveInProgressError(EditSessionKindError):
    """Raised when a word-audio preview mutation races with persistence."""


class ExamplePickerNotCurrentError(EditSessionKindError):
    """Raised when an edit example-picker revision has been superseded."""


class RebuildPreviewNotCurrentError(EditSessionKindError):
    """Raised when a rebuild-preview revision has been cleared or superseded."""


class RebuildPreviewSaveInProgressError(EditSessionKindError):
    """Raised when rebuild-preview cleanup races with persistence."""


class RebuildPreviewGenerationInProgressError(RebuildPreviewSaveInProgressError):
    """A rebuild preview is being generated for this session."""


class AutoSplitReviewNotCurrentError(EditSessionKindError):
    """Raised when an Auto-Split recommendation is absent or superseded."""


class AutoSplitReviewSaveInProgressError(EditSessionKindError):
    """Raised when an Auto-Split confirmation is already writing."""


class SelectiveAddSelectionNotCurrentError(EditSessionKindError):
    """Raised when selective-add state changed during an external refresh."""


class SelectiveAddSaveInProgressError(EditSessionKindError):
    """Raised when a selective-add mutation races with a card write."""


class SelectiveAddRefreshInProgressError(EditSessionKindError):
    """Raised when a selective-add mutation races with external refresh work."""


class RebuildSelectionNotCurrentError(EditSessionKindError):
    """Raised when rebuild state changed during an external refresh."""


class RebuildSaveInProgressError(EditSessionKindError):
    """Raised when a rebuild mutation races with a card write."""


class RebuildRefreshInProgressError(EditSessionKindError):
    """Raised when a rebuild mutation races with external refresh work."""


@dataclass(frozen=True)
class DiscordEditExamplePicker:
    """Versioned immutable example picker attached to one edit session."""

    revision: int
    picker: EditExamplePicker


@dataclass(frozen=True)
class DiscordRebuildPreview:
    """Versioned rebuild draft attached to one edit session."""

    revision: int
    preview: RebuildPreview
    saving: bool = False


@dataclass(frozen=True)
class DiscordSentenceAudioPreview:
    """Versioned sentence-audio draft attached to one edit session."""

    revision: int
    preview: SentenceAudioPreview
    saving: bool = False


@dataclass(frozen=True)
class DiscordWordAudioPreview:
    """Versioned word-audio draft attached to one edit session."""

    revision: int
    preview: WordAudioPreview
    saving: bool = False


@dataclass(frozen=True)
class DiscordAutoSplitReview:
    """Versioned proposal state attached beside an editable selection."""

    revision: int
    provenance: AutoSplitReviewProvenance
    recommended_option_ids: tuple[str, ...]
    recommended_example_ids: tuple[tuple[str, str], ...]
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...]
    review_candidates: tuple[AutoSplitReviewCandidateOption, ...] = ()
    manually_overridden_option_ids: tuple[str, ...] = ()
    preserve_option_id: str = ""
    saving: bool = False

    def __post_init__(self) -> None:
        recommended_option_ids = tuple(self.recommended_option_ids)
        recommended_example_ids = tuple(self.recommended_example_ids)
        dispositions = tuple(self.dispositions)
        review_candidates = tuple(self.review_candidates)
        manually_overridden_option_ids = tuple(
            self.manually_overridden_option_ids
        )
        if len(recommended_option_ids) != len(set(recommended_option_ids)):
            raise ValueError("Auto-Split recommended option ids must be unique")
        recommended_example_map = dict(recommended_example_ids)
        if len(recommended_example_map) != len(recommended_example_ids):
            raise ValueError("Auto-Split recommended examples contain a duplicate sense")
        if set(recommended_example_map) != set(recommended_option_ids):
            raise ValueError(
                "Auto-Split recommended examples must match recommended senses"
            )
        if any(not value.strip() for value in recommended_example_map.values()):
            raise ValueError("Auto-Split recommended example ids cannot be empty")
        if len(manually_overridden_option_ids) != len(
            set(manually_overridden_option_ids)
        ):
            raise ValueError("Auto-Split manual example overrides must be unique")
        disposition_by_id = {entry.option_id: entry for entry in dispositions}
        if not set(manually_overridden_option_ids) <= set(disposition_by_id):
            raise ValueError("Auto-Split manual example override sense is unknown")
        if any(
            disposition_by_id[option_id].disposition
            is not AutoSplitSenseDisposition.ACTIVE
            for option_id in manually_overridden_option_ids
        ):
            raise ValueError("only active Auto-Split senses can override an example")
        object.__setattr__(self, "recommended_option_ids", recommended_option_ids)
        object.__setattr__(self, "recommended_example_ids", recommended_example_ids)
        object.__setattr__(self, "dispositions", dispositions)
        object.__setattr__(self, "review_candidates", review_candidates)
        object.__setattr__(
            self,
            "manually_overridden_option_ids",
            manually_overridden_option_ids,
        )

    @property
    def recommended_example_id_map(self) -> dict[str, str]:
        """Return immutable initial recommendation identities by sense."""

        return dict(self.recommended_example_ids)

    def with_example_selection(
        self,
        *,
        revision: int,
        option_id: str,
        example_id: str,
    ) -> DiscordAutoSplitReview:
        """Record whether an active sense still uses its initial recommendation."""

        manual_ids = set(self.manually_overridden_option_ids)
        if self.recommended_example_id_map.get(option_id) == example_id:
            manual_ids.discard(option_id)
        else:
            manual_ids.add(option_id)
        ordered_manual_ids = tuple(
            entry.option_id
            for entry in self.dispositions
            if entry.option_id in manual_ids
        )
        return replace(
            self,
            revision=revision,
            manually_overridden_option_ids=ordered_manual_ids,
        )


@dataclass(frozen=True)
class DiscordEditSession:
    """Owner and mutable note state associated with one opaque session id."""

    session_id: EditSessionId
    user_id: int
    guild_id: int | None
    state: NoteEditState
    created_at: float
    accessed_at: float
    example_translations: ExampleTranslationCache = field(default_factory=ExampleTranslationCache, compare=False)
    example_generation: ManualExampleGeneration = field(default_factory=ManualExampleGeneration, compare=False)
    rebuild: RebuildSelectionState | None = None
    rebuild_selection_revision: int = 0
    rebuild_saving: bool = False
    rebuild_refreshing: bool = False
    rebuild_preview: DiscordRebuildPreview | None = None
    rebuild_preview_revision: int = 0
    rebuild_generation: int | None = None
    rebuild_generation_revision: int = 0
    example_picker: DiscordEditExamplePicker | None = None
    example_picker_revision: int = 0
    sentence_preview: DiscordSentenceAudioPreview | None = None
    sentence_preview_revision: int = 0
    sentence_generation: int | None = None
    sentence_generation_revision: int = 0
    word_preview: DiscordWordAudioPreview | None = None
    word_preview_revision: int = 0
    auto_split_review: DiscordAutoSplitReview | None = None
    auto_split_review_revision: int = 0


@dataclass(frozen=True)
class DiscordSelectiveAddSession:
    """Owner and selection state for one selective add interaction."""

    session_id: EditSessionId
    user_id: int
    guild_id: int | None
    profile_id: str
    selection: SelectiveSenseSelection
    created_at: float
    accessed_at: float
    example_translations: ExampleTranslationCache = field(default_factory=ExampleTranslationCache, compare=False)
    example_generation: ManualExampleGeneration = field(default_factory=ManualExampleGeneration, compare=False)
    unsplit_examples: UnsplitExampleSelection | None = None
    selection_revision: int = 0
    auto_split_review: DiscordAutoSplitReview | None = None
    auto_split_review_revision: int = 0
    saving: bool = False
    refreshing: bool = False
    card_state_revision: int = 0
    card_state_loading: bool = False


SessionRecord = DiscordEditSession | DiscordSelectiveAddSession
