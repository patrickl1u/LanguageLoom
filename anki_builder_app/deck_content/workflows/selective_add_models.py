"""Immutable state contracts for selective add and split rebuild workflows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from anki_builder_app.content.auto_split.identity import normalize_sentence
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
    normalize_definition_override,
    normalize_definition_overrides,
)
from anki_builder_app.deck_content.sense_split import (
    build_sense_note_key,
    canonical_note_key_identity,
    normalize_pos_key,
    split_family_base_key,
    split_sense_index,
)
from anki_builder_app.deck_content.schema import replace_note_key_reading
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionarySuggestion,
    PronunciationOption,
)
from anki_builder_app.deck_content.workflows.edit_definition import (
    authoritative_custom_definition_senses,
)
from anki_builder_app.study_profiles.models import ExampleDifficulty

MAX_EXAMPLES_PER_SENSE = 12
CUSTOM_EXAMPLE_SOURCE_FILTER = "custom"


class SplitEligibilityCode(StrEnum):
    """Closed preview eligibility understood by optional split reviewers."""

    ELIGIBLE = "eligible"
    ALTERNATE_FORM_PATCH = "alternate_form_patch"


class SelectiveCardState(StrEnum):
    """Existing Anki card state captured for one selective-add target."""

    UNKNOWN = "unknown"
    NEW = "new"
    EXISTING_UNSUSPENDED = "existing_unsuspended"
    EXISTING_SUSPENDED = "existing_suspended"
    EXISTING_MIXED = "existing_mixed"
    EXISTING_NO_CARDS = "existing_no_cards"

    @property
    def exists(self) -> bool:
        """Return whether the target resolves to an existing Anki note."""

        return self not in {SelectiveCardState.UNKNOWN, SelectiveCardState.NEW}


class SelectiveCardStatus(StrEnum):
    """Whether the preview has successfully read its local Anki targets."""

    PENDING = "pending"
    READY = "ready"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class SelectiveCardStateEntry:
    """One exact split or unsplit card-family state captured for a preview."""

    note_key: str
    label: str
    card_state: SelectiveCardState
    note_id: int | None = None
    option_id: str = ""
    is_target: bool = True
    blocks_direct_write: bool = False

    def __post_init__(self) -> None:
        if self.note_id is not None and self.note_id <= 0:
            raise ValueError("card state note_id must be positive")
        if not self.card_state.exists and self.note_id is not None:
            raise ValueError("new card state cannot carry an existing note_id")


@dataclass(frozen=True, slots=True)
class SelectiveCardStateSnapshot:
    """Immutable split and unsplit card-family inventory for one preview."""

    split_cards: tuple[SelectiveCardStateEntry, ...] = ()
    unsplit_cards: tuple[SelectiveCardStateEntry, ...] = ()
    family_bindings: tuple[tuple[str, str], ...] = ()
    family_conflicts: tuple[str, ...] = ()
    status: SelectiveCardStatus = SelectiveCardStatus.READY

    def persisted_note_key(self, note_key: str) -> str:
        """Apply only the explicit legacy bindings captured in this preview."""

        base = canonical_note_key_identity(split_family_base_key(note_key))
        for source, destination in self.family_bindings:
            if canonical_note_key_identity(source) == base:
                sense = split_sense_index(note_key)
                return build_sense_note_key(destination, sense) if sense else destination
        return note_key

    def __post_init__(self) -> None:
        object.__setattr__(self, "split_cards", tuple(self.split_cards))
        object.__setattr__(self, "unsplit_cards", tuple(self.unsplit_cards))
        object.__setattr__(self, "family_bindings", tuple(self.family_bindings))
        object.__setattr__(self, "family_conflicts", tuple(self.family_conflicts))
        all_identities: list[str] = []
        for group_name, entries in (
            ("split", self.split_cards),
            ("unsplit", self.unsplit_cards),
        ):
            keys = [entry.note_key for entry in entries]
            if any(not key.strip() for key in keys):
                raise ValueError(f"{group_name} card state requires a note key")
            if len(keys) != len(set(keys)):
                raise ValueError(f"{group_name} card state contains duplicate notes")
            all_identities.extend(canonical_note_key_identity(key) for key in keys)
        if len(all_identities) != len(set(all_identities)):
            raise ValueError("card state contains equivalent duplicate notes")
        for index in (0, 1):
            identities = [
                canonical_note_key_identity(pair[index])
                for pair in self.family_bindings
            ]
            if len(identities) != len(set(identities)):
                raise ValueError("card family bindings must be one-to-one")

    @property
    def existing_split_cards(self) -> tuple[SelectiveCardStateEntry, ...]:
        return tuple(entry for entry in self.split_cards if entry.card_state.exists)

    @property
    def existing_unsplit_cards(self) -> tuple[SelectiveCardStateEntry, ...]:
        return tuple(entry for entry in self.unsplit_cards if entry.card_state.exists)

    @property
    def has_existing_cards(self) -> bool:
        return bool(self.existing_split_cards or self.existing_unsplit_cards)


def selective_part_of_speech_key(pos_label: str) -> str:
    """Return the note-key POS identity used by reviewed custom definitions."""

    return normalize_pos_key(pos_label)


@dataclass(frozen=True)
class SelectiveSenseOption:
    """One selectable dictionary sense for split add-card creation."""

    option_id: str
    bundle_index: int
    sense_index: int
    pos_key: str
    pos_label: str
    definition: str
    definition_source: str
    pronunciation: str
    pronunciation_options: tuple[PronunciationOption, ...]
    base_note_key: str
    note_key: str
    card_state: SelectiveCardState = SelectiveCardState.NEW
    dictionary_base_note_key: str = ""


@dataclass(frozen=True)
class SelectiveBundleDefinitionOverride:
    """One validated custom definition targeted at an exact dictionary family."""

    bundle_index: int
    override: DefinitionOverride

    def __post_init__(self) -> None:
        if self.bundle_index < 0:
            raise ValueError("custom definition bundle index cannot be negative")
        normalized = normalize_definition_override(self.override)
        authoritative_custom_definition_senses(normalized)
        object.__setattr__(self, "override", normalized)

    @property
    def definitions(self) -> tuple[str, ...]:
        """Return the authoritative ordered custom senses for this family."""

        return authoritative_custom_definition_senses(self.override)


@dataclass(frozen=True)
class SelectiveExampleCandidate:
    """One user-selectable example candidate for a selected sense."""

    option_id: str
    text: str
    translation: str
    source_label: str
    source_filter: str
    example_source: str
    example_flag: str
    difficulty_note: str = ""


def custom_selective_example_candidate(
    option_id: str, text: str, source: str = ""
) -> SelectiveExampleCandidate:
    """Return a selected custom example candidate."""

    source_label = source.strip() or "custom"
    return SelectiveExampleCandidate(
        option_id=f"{option_id}:custom",
        text=text.strip(),
        translation="",
        source_label=source_label,
        source_filter=CUSTOM_EXAMPLE_SOURCE_FILTER,
        example_source=source_label,
        example_flag="",
    )


@dataclass(frozen=True)
class SelectiveAddPreview:
    """Preview state for one selective add-card session."""

    raw_term: str
    term: str
    primary: str
    secondary: str
    matched_term: str
    entries: tuple[dict, ...]
    seed_definitions: tuple[str, ...]
    seed_pronunciation: str
    bundles: tuple[DictionaryBundle, ...]
    alt_forms: tuple[str, ...]
    usage_notes: str
    options: tuple[SelectiveSenseOption, ...]
    profile_id: str = ""
    language_pack_id: str = ""
    card_template_id: str = ""
    split_eligibility_code: SplitEligibilityCode = SplitEligibilityCode.ELIGIBLE
    pronunciation_label: str = "Pinyin"
    disabled_reason: str = ""
    card_state_snapshot: SelectiveCardStateSnapshot = field(
        default_factory=SelectiveCardStateSnapshot
    )
    definition_lookup: DefinitionLookupResult | None = None
    definition_override: DefinitionOverride | None = None
    bundle_definition_overrides: tuple[SelectiveBundleDefinitionOverride, ...] = ()
    rebuild_source_card: SelectiveCardStateEntry | None = None
    alternate_patches: tuple[AltFormPatch, ...] = ()
    unsplit_target_identities: tuple[tuple[int, str, str], ...] = ()
    anki_account_binding: str = ""
    example_difficulty: ExampleDifficulty = "advanced"

    def __post_init__(self) -> None:
        overrides = tuple(self.bundle_definition_overrides)
        indices = [item.bundle_index for item in overrides]
        if len(indices) != len(set(indices)):
            raise ValueError("custom definitions contain a duplicate bundle")
        if any(index >= len(self.bundles) for index in indices):
            raise ValueError("custom definition references an unknown bundle")
        if self.definition_override is not None and overrides:
            raise ValueError(
                "global and bundle custom definitions cannot be combined"
            )
        for item in overrides:
            bundle_pos = self.bundles[item.bundle_index].part_of_speech_label
            if item.override.part_of_speech != bundle_pos:
                raise ValueError(
                    "custom definition part of speech must match its bundle"
                )
        object.__setattr__(self, "bundle_definition_overrides", overrides)

    def option_by_id(self, option_id: str) -> SelectiveSenseOption:
        for option in self.options:
            if option.option_id == option_id:
                return option
        raise KeyError(option_id)

    @property
    def bundle_definition_override_map(self) -> dict[int, DefinitionOverride]:
        """Return custom family definitions keyed by their exact bundle."""

        return {
            item.bundle_index: item.override
            for item in self.bundle_definition_overrides
        }

    @property
    def has_existing_unsplit_cards(self) -> bool:
        """Return whether Add Cards must defer splitting to the Edit workflow."""

        return bool(self.card_state_snapshot.existing_unsplit_cards)

    @property
    def has_existing_split_cards(self) -> bool:
        """Return whether the captured family has any strict split notes."""

        return bool(self.card_state_snapshot.existing_split_cards)

    @property
    def has_existing_cards(self) -> bool:
        """Return whether any previewed target or sibling already exists."""

        return self.card_state_snapshot.has_existing_cards

    @property
    def has_blocking_split_cards(self) -> bool:
        """Return whether an unrepresented split sibling blocks a direct write."""

        return any(
            entry.card_state.exists and entry.blocks_direct_write
            for entry in self.card_state_snapshot.split_cards
        )

    @property
    def needs_definition_lookup(self) -> bool:
        """Return whether this preview needs explicit definition evidence lookup."""

        return (
            not self.disabled_reason
            and self.definition_lookup is None
            and self.definition_override is None
            and not self.options
            and not self.seed_definitions
            and not any(bundle.definitions for bundle in self.bundles)
        )


@dataclass(frozen=True)
class DictionaryMatchConfirmation:
    """A single-term dictionary suggestion awaiting an explicit user choice."""

    raw_term: str
    requested_term: str
    suggestion: DictionarySuggestion


def validated_option_pronunciation(
    option: SelectiveSenseOption,
    requested: str | None,
) -> str:
    """Return a canonical selected reading for one sense option."""

    selected = str(requested or option.pronunciation).strip()
    allowed = {
        pronunciation.value.casefold(): pronunciation.value
        for pronunciation in option.pronunciation_options
        if pronunciation.value.strip()
    }
    if not allowed and option.pronunciation:
        allowed[option.pronunciation.casefold()] = option.pronunciation
    canonical = allowed.get(selected.casefold())
    if canonical is None:
        raise ValueError(f"invalid pronunciation for {option.option_id}: {selected!r}")
    return canonical


def validated_sense_pronunciations(
    preview: SelectiveAddPreview,
    selected_options: Mapping[str, object],
    requested: Mapping[str, str],
) -> dict[str, str]:
    """Validate reading selections for exactly the chosen senses."""

    selected_ids = set(selected_options)
    unknown = set(requested) - selected_ids
    if unknown:
        raise ValueError(
            f"pronunciation selection supplied for unselected senses: {sorted(unknown)}"
        )
    return {
        option_id: validated_option_pronunciation(
            preview.option_by_id(option_id),
            requested.get(option_id),
        )
        for option_id in selected_options
    }


def validated_bundle_pronunciations(
    bundles: tuple[DictionaryBundle, ...],
    requested: Mapping[int, str],
) -> dict[int, str]:
    """Validate one stored reading for every resolved unsplit bundle."""

    unknown = set(requested) - set(range(len(bundles)))
    if unknown:
        raise ValueError(
            f"pronunciation selection supplied for unknown bundles: {sorted(unknown)}"
        )
    return {
        bundle_index: validated_bundle_pronunciation(
            bundle,
            bundle_index,
            requested.get(bundle_index),
        )
        for bundle_index, bundle in enumerate(bundles)
    }


def validated_bundle_pronunciation(
    bundle: DictionaryBundle,
    bundle_index: int,
    requested: str | None,
) -> str:
    """Return a canonical selected reading for one unsplit bundle."""

    selected = str(requested or bundle.pronunciation).strip()
    allowed = {
        option.value.casefold(): option.value
        for option in bundle.pronunciation_options
        if option.value.strip()
    }
    if not allowed and bundle.pronunciation:
        allowed[bundle.pronunciation.casefold()] = bundle.pronunciation
    canonical = allowed.get(selected.casefold())
    if canonical is None:
        raise ValueError(
            f"invalid pronunciation for bundle {bundle_index}: {selected!r}"
        )
    return canonical


def selective_option_note_keys(
    option: SelectiveSenseOption,
    pronunciation: str,
) -> tuple[str, str]:
    """Return reviewed keys while preserving the template-native base identity."""

    base_note_key = replace_note_key_reading(option.base_note_key, pronunciation)
    note_key = (
        build_sense_note_key(base_note_key, option.sense_index)
        if option.note_key != option.base_note_key
        else base_note_key
    )
    return base_note_key, note_key


@dataclass(frozen=True)
class SelectiveSenseSelection:
    """Immutable selection progress shared by add and rebuild workflows."""

    preview: SelectiveAddPreview
    page: int = 0
    selected_option_ids: tuple[str, ...] = ()
    example_groups: tuple[tuple[str, tuple[SelectiveExampleCandidate, ...]], ...] = ()
    chosen_examples: tuple[tuple[str, SelectiveExampleCandidate], ...] = ()
    definition_overrides: tuple[tuple[str, DefinitionOverride], ...] = ()
    pronunciation_selections: tuple[tuple[str, str], ...] = ()
    bundle_pronunciations: tuple[tuple[int, str], ...] = ()
    index: int = 0
    preserve_option_id: str = ""

    def __post_init__(self) -> None:
        selected_ids = tuple(dict.fromkeys(self.selected_option_ids))
        selected_id_set = set(selected_ids)
        valid_ids = {option.option_id for option in self.preview.options}
        if any(option_id not in valid_ids for option_id in selected_ids):
            raise ValueError("selection contains an unknown sense")
        if self.preserve_option_id and self.preserve_option_id not in selected_ids:
            raise ValueError("preserved sense must be selected")

        example_groups = dict(self.example_groups)
        if len(example_groups) != len(self.example_groups):
            raise ValueError("example groups contain a duplicate sense")
        if not set(example_groups) <= selected_id_set:
            raise ValueError("example groups contain an unselected sense")
        example_groups = {
            option_id: tuple(example_groups[option_id])
            for option_id in selected_ids
            if option_id in example_groups
        }

        chosen_examples = dict(self.chosen_examples)
        if len(chosen_examples) != len(self.chosen_examples):
            raise ValueError("chosen examples contain a duplicate sense")
        if not set(chosen_examples) <= selected_id_set:
            raise ValueError("chosen examples contain an unselected sense")
        if any(
            candidate not in example_groups.get(option_id, ())
            for option_id, candidate in chosen_examples.items()
        ):
            raise ValueError("chosen example is not available for its sense")

        raw_overrides = dict(self.definition_overrides)
        if len(raw_overrides) != len(self.definition_overrides):
            raise ValueError("definition overrides contain a duplicate sense")
        if not set(raw_overrides) <= selected_id_set:
            raise ValueError("definition overrides contain an unselected sense")
        normalized_overrides = normalize_definition_overrides(raw_overrides)
        raw_pronunciations = dict(self.pronunciation_selections)
        if len(raw_pronunciations) != len(self.pronunciation_selections):
            raise ValueError("pronunciation selections contain a duplicate sense")
        if not set(raw_pronunciations) <= selected_id_set:
            raise ValueError("pronunciation selections contain an unselected sense")
        pronunciations = {
            option_id: validated_option_pronunciation(
                self.preview.option_by_id(option_id),
                value,
            )
            for option_id, value in raw_pronunciations.items()
        }
        raw_bundle_pronunciations = dict(self.bundle_pronunciations)
        if len(raw_bundle_pronunciations) != len(self.bundle_pronunciations):
            raise ValueError(
                "bundle pronunciation selections contain a duplicate bundle"
            )
        if any(
            index < 0 or index >= len(self.preview.bundles)
            for index in raw_bundle_pronunciations
        ):
            raise ValueError(
                "bundle pronunciation selection references an unknown bundle"
            )
        bundle_pronunciations = {
            index: validated_bundle_pronunciation(
                self.preview.bundles[index],
                index,
                value,
            )
            for index, value in raw_bundle_pronunciations.items()
        }
        index = max(0, min(self.index, max(0, len(selected_ids) - 1)))
        object.__setattr__(self, "selected_option_ids", selected_ids)
        object.__setattr__(self, "page", max(0, self.page))
        object.__setattr__(self, "example_groups", tuple(example_groups.items()))
        object.__setattr__(
            self,
            "chosen_examples",
            tuple(
                (option_id, chosen_examples[option_id])
                for option_id in selected_ids
                if option_id in chosen_examples
            ),
        )
        object.__setattr__(
            self,
            "definition_overrides",
            tuple(
                (option_id, normalized_overrides[option_id])
                for option_id in selected_ids
                if option_id in normalized_overrides
            ),
        )
        object.__setattr__(
            self,
            "pronunciation_selections",
            tuple(
                (option_id, pronunciations[option_id])
                for option_id in selected_ids
                if option_id in pronunciations
            ),
        )
        object.__setattr__(
            self,
            "bundle_pronunciations",
            tuple(sorted(bundle_pronunciations.items())),
        )
        object.__setattr__(self, "index", index)

    @property
    def examples_by_option(self) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        return dict(self.example_groups)

    @property
    def selected_examples(self) -> dict[str, SelectiveExampleCandidate]:
        return dict(self.chosen_examples)

    @property
    def definition_override_map(self) -> dict[str, DefinitionOverride]:
        return dict(self.definition_overrides)

    @property
    def pronunciation_selection_map(self) -> dict[str, str]:
        return dict(self.pronunciation_selections)

    @property
    def bundle_pronunciation_map(self) -> dict[int, str]:
        return dict(self.bundle_pronunciations)

    @property
    def current_option_id(self) -> str:
        if not self.selected_option_ids:
            raise ValueError("no senses are selected")
        return self.selected_option_ids[self.index]

    @property
    def complete(self) -> bool:
        return bool(self.selected_option_ids) and (
            set(self.selected_examples) == set(self.selected_option_ids)
        )

    def current_examples(self, *, limit: int) -> tuple[SelectiveExampleCandidate, ...]:
        return self.examples_by_option.get(self.current_option_id, ())[:limit]

    def with_preview(self, preview: SelectiveAddPreview) -> SelectiveSenseSelection:
        valid_ids = {option.option_id for option in preview.options}
        if any(option_id not in valid_ids for option_id in self.selected_option_ids):
            raise ValueError("updated preview removed a selected sense")
        return replace(self, preview=preview)

    def with_restructured_preview(
        self,
        preview: SelectiveAddPreview,
    ) -> SelectiveSenseSelection:
        """Replace sense structure while clearing progress tied to old options."""

        return replace(
            self,
            preview=preview,
            page=0,
            selected_option_ids=(),
            example_groups=(),
            chosen_examples=(),
            definition_overrides=(),
            pronunciation_selections=(),
            index=0,
            preserve_option_id="",
        )

    def with_page(self, page: int, *, page_size: int) -> SelectiveSenseSelection:
        if page_size <= 0:
            raise ValueError("page_size must be positive")
        last_page = max(0, (len(self.preview.options) - 1) // page_size)
        return replace(self, page=max(0, min(page, last_page)))

    def with_page_selection(
        self,
        page_option_ids: tuple[str, ...],
        selected_option_ids: tuple[str, ...],
    ) -> SelectiveSenseSelection:
        page_ids = set(page_option_ids)
        selected_ids = set(selected_option_ids)
        if not selected_ids <= page_ids:
            raise ValueError(
                "page selection contains an option outside the current page"
            )
        known_ids = {option.option_id for option in self.preview.options}
        if not page_ids <= known_ids:
            raise ValueError("page selection contains an unknown sense")
        combined = (set(self.selected_option_ids) - page_ids) | selected_ids
        ordered = tuple(
            option.option_id
            for option in self.preview.options
            if option.option_id in combined
        )
        pronunciations = self.pronunciation_selection_map
        return replace(
            self,
            selected_option_ids=ordered,
            pronunciation_selections=tuple(
                (option_id, pronunciations[option_id])
                for option_id in ordered
                if option_id in pronunciations
            ),
        )

    def begin_examples(
        self,
        examples_by_option: Mapping[str, tuple[SelectiveExampleCandidate, ...]],
        *,
        preserve_option_id: str = "",
    ) -> SelectiveSenseSelection:
        if not self.selected_option_ids:
            raise ValueError("select at least one sense before choosing examples")
        if preserve_option_id and preserve_option_id not in self.selected_option_ids:
            raise ValueError("preserved sense must be selected")
        groups = tuple(
            (option_id, tuple(examples_by_option.get(option_id, ())))
            for option_id in self.selected_option_ids
        )
        pronunciations = {
            option_id: validated_option_pronunciation(
                self.preview.option_by_id(option_id),
                self.pronunciation_selection_map.get(option_id),
            )
            for option_id in self.selected_option_ids
        }
        return replace(
            self,
            example_groups=groups,
            chosen_examples=(),
            definition_overrides=(),
            pronunciation_selections=tuple(pronunciations.items()),
            index=0,
            preserve_option_id=preserve_option_id,
        )

    def with_index(self, index: int) -> SelectiveSenseSelection:
        if not self.selected_option_ids:
            return replace(self, index=0)
        return replace(
            self, index=max(0, min(index, len(self.selected_option_ids) - 1))
        )

    def choose_example(self, example_id: str) -> SelectiveSenseSelection:
        option_id = self.current_option_id
        candidate = next(
            (
                example
                for example in self.examples_by_option.get(option_id, ())
                if example.option_id == example_id
            ),
            None,
        )
        if candidate is None:
            raise ValueError("example is not available for the current sense")
        chosen = self.selected_examples
        chosen[option_id] = candidate
        next_index = min(self.index + 1, len(self.selected_option_ids) - 1)
        return replace(self, chosen_examples=tuple(chosen.items()), index=next_index)

    def with_custom_example(
        self, sentence: str, source: str = ""
    ) -> SelectiveSenseSelection:
        if not sentence.strip():
            raise ValueError("custom example cannot be empty")
        option_id = self.current_option_id
        candidate = custom_selective_example_candidate(option_id, sentence, source)
        examples = self.examples_by_option
        examples[option_id] = (
            candidate,
            *(
                example
                for example in examples.get(option_id, ())
                if example.option_id != candidate.option_id
            ),
        )
        chosen = self.selected_examples
        chosen[option_id] = candidate
        next_index = min(self.index + 1, len(self.selected_option_ids) - 1)
        return replace(
            self,
            example_groups=tuple(examples.items()),
            chosen_examples=tuple(chosen.items()),
            index=next_index,
        )

    def with_definition_override(
        self, override: DefinitionOverride
    ) -> SelectiveSenseSelection:
        normalized = normalize_definition_override(override)
        if not normalized.has_definition:
            raise ValueError("definition override cannot be empty")
        overrides = self.definition_override_map
        overrides[self.current_option_id] = normalized
        return replace(self, definition_overrides=tuple(overrides.items()))

    def with_current_pronunciation(self, pronunciation: str) -> SelectiveSenseSelection:
        """Return selection state with a validated reading for the current sense."""

        option_id = self.current_option_id
        selections = self.pronunciation_selection_map
        selections[option_id] = validated_option_pronunciation(
            self.preview.option_by_id(option_id),
            pronunciation,
        )
        return replace(self, pronunciation_selections=tuple(selections.items()))

    def with_bundle_pronunciation(
        self,
        bundle_index: int,
        pronunciation: str,
    ) -> SelectiveSenseSelection:
        """Return selection state with a validated unsplit-bundle reading."""

        if bundle_index < 0 or bundle_index >= len(self.preview.bundles):
            raise ValueError(
                "bundle pronunciation selection references an unknown bundle"
            )
        selections = self.bundle_pronunciation_map
        selections[bundle_index] = validated_bundle_pronunciation(
            self.preview.bundles[bundle_index],
            bundle_index,
            pronunciation,
        )
        return replace(self, bundle_pronunciations=tuple(selections.items()))

    def with_generated_examples(
        self,
        examples: tuple[SelectiveExampleCandidate, ...],
    ) -> SelectiveSenseSelection:
        if not examples:
            raise ValueError("generated examples cannot be empty")
        groups = self.examples_by_option
        option_id = self.current_option_id
        groups[option_id] = tuple(examples)
        chosen = self.selected_examples
        if chosen.get(option_id) not in examples:
            chosen.pop(option_id, None)
        return replace(
            self,
            example_groups=tuple(groups.items()),
            chosen_examples=tuple(chosen.items()),
        )

    def without_current_option(self) -> SelectiveSenseSelection:
        option_id = self.current_option_id
        if option_id == self.preserve_option_id:
            raise ValueError("cannot skip the sense preserving the existing schedule")
        remaining_ids = tuple(
            candidate_id
            for candidate_id in self.selected_option_ids
            if candidate_id != option_id
        )
        examples = self.examples_by_option
        examples.pop(option_id, None)
        chosen = self.selected_examples
        chosen.pop(option_id, None)
        overrides = self.definition_override_map
        overrides.pop(option_id, None)
        pronunciations = self.pronunciation_selection_map
        pronunciations.pop(option_id, None)
        next_index = min(self.index, max(0, len(remaining_ids) - 1))
        return replace(
            self,
            selected_option_ids=remaining_ids,
            example_groups=tuple(examples.items()),
            chosen_examples=tuple(chosen.items()),
            definition_overrides=tuple(overrides.items()),
            pronunciation_selections=tuple(pronunciations.items()),
            index=next_index,
        )


def selection_with_auto_split_example_candidates(
    selection: SelectiveSenseSelection,
    *,
    option_id: str,
    candidates: tuple[SelectiveExampleCandidate, ...],
) -> SelectiveSenseSelection:
    """Publish replacement candidates for one active Auto-Split sense.

    The current choice remains first so an external lookup cannot silently change
    the pending card. Existing and fetched alternatives are de-duplicated with
    the same normalized-sentence identity used by Auto-Split. Keeping the old
    pool keeps the immutable original recommendation available for reversal.
    """

    current = _active_auto_split_example(selection, option_id)
    _require_unique_auto_split_sibling_examples(selection.selected_examples)
    sibling_sentence_keys = {
        normalize_sentence(candidate.text)
        for sibling_option_id, candidate in selection.selected_examples.items()
        if sibling_option_id != option_id
    }
    merged: list[SelectiveExampleCandidate] = []
    sentence_keys: set[str] = set()
    candidate_ids: dict[str, str] = {}
    existing = selection.examples_by_option.get(option_id, ())
    for candidate in (current, *existing, *tuple(candidates)):
        candidate_id = candidate.option_id.strip()
        sentence_key = normalize_sentence(candidate.text)
        if not candidate_id:
            raise ValueError("Auto-Split example candidate id cannot be empty")
        if not sentence_key:
            raise ValueError("Auto-Split example candidate cannot be empty")
        previous_sentence = candidate_ids.get(candidate_id)
        if previous_sentence is not None:
            # Ordinary example lookup ids are positional within a sense. Keep
            # the already-published identity if a later lookup reuses that id
            # for different content; the picker must never expose two values
            # with the same Discord identity.
            continue
        candidate_ids[candidate_id] = sentence_key
        if sentence_key in sibling_sentence_keys or sentence_key in sentence_keys:
            continue
        sentence_keys.add(sentence_key)
        merged.append(candidate)

    groups = selection.examples_by_option
    groups[option_id] = tuple(merged)
    return replace(selection, example_groups=tuple(groups.items()))


def selection_with_auto_split_example(
    selection: SelectiveSenseSelection,
    *,
    option_id: str,
    example_id: str,
) -> SelectiveSenseSelection:
    """Choose one published example by exact sense and candidate identities."""

    _active_auto_split_example(selection, option_id)
    selected = next(
        (
            candidate
            for candidate in selection.examples_by_option.get(option_id, ())
            if candidate.option_id == example_id
        ),
        None,
    )
    if selected is None:
        raise ValueError("Auto-Split example is not available for this sense")
    chosen = selection.selected_examples
    chosen[option_id] = selected
    _require_unique_auto_split_sibling_examples(chosen)
    return replace(selection, chosen_examples=tuple(chosen.items()))


def selection_with_custom_auto_split_example(
    selection: SelectiveSenseSelection,
    *,
    option_id: str,
    sentence: str,
    source: str = "",
) -> SelectiveSenseSelection:
    """Create and choose one custom example for an active Auto-Split sense."""

    _active_auto_split_example(selection, option_id)
    if not sentence.strip():
        raise ValueError("custom example cannot be empty")
    candidate = custom_selective_example_candidate(option_id, sentence, source)
    groups = selection.examples_by_option
    groups[option_id] = (
        candidate,
        *(
            existing
            for existing in groups.get(option_id, ())
            if existing.option_id != candidate.option_id
        ),
    )
    chosen = selection.selected_examples
    chosen[option_id] = candidate
    _require_unique_auto_split_sibling_examples(chosen)
    return replace(
        selection,
        example_groups=tuple(groups.items()),
        chosen_examples=tuple(chosen.items()),
    )


def _active_auto_split_example(
    selection: SelectiveSenseSelection,
    option_id: str,
) -> SelectiveExampleCandidate:
    if option_id not in selection.selected_option_ids:
        raise ValueError("Auto-Split example changes require an active sense")
    current = selection.selected_examples.get(option_id)
    if current is None:
        raise ValueError("active Auto-Split sense has no selected example")
    return current


def _require_unique_auto_split_sibling_examples(
    examples: Mapping[str, SelectiveExampleCandidate],
) -> None:
    sentence_keys = tuple(
        normalize_sentence(candidate.text) for candidate in examples.values()
    )
    if any(not sentence_key for sentence_key in sentence_keys):
        raise ValueError("active Auto-Split examples cannot be empty")
    if len(sentence_keys) != len(set(sentence_keys)):
        raise ValueError("Auto-Split active senses cannot reuse a sibling sentence")


@dataclass(frozen=True)
class CardScheduleSummary:
    """Scheduler state for the existing card that may be preserved during split migration."""

    note_id: int
    card_ids: tuple[int, ...]
    studied: bool
    total_reps: int = 0
    max_interval: int = 0
    due_count: int = 0

    @property
    def card_count(self) -> int:
        return len(self.card_ids)


@dataclass(frozen=True)
class RebuildSelectionState:
    """Selection progress and scheduler context for one split rebuild."""

    word: str
    schedule_summary: CardScheduleSummary
    selection: SelectiveSenseSelection
