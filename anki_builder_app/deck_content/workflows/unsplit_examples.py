"""Explicit sentence choices for whole dictionary entries, independent of senses."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from anki_builder_app.languages import LanguageExample

from .add_card_candidates import allow_seed_definitions, candidate_definition_data
from .selective_add_models import SelectiveAddPreview, SelectiveExampleCandidate


@dataclass(frozen=True)
class UnsplitExampleTarget:
    bundle_index: int
    note_key: str
    pos_label: str
    definitions: tuple[str, ...]


def unsplit_example_targets(
    preview: SelectiveAddPreview,
) -> tuple[UnsplitExampleTarget, ...]:
    targets = []
    identities = preview.unsplit_target_identities
    definition = preview.definition_override or preview.definition_lookup
    if preview.needs_definition_lookup and (
        definition is None or not definition.has_definition
    ):
        return ()
    if definition is not None:
        identities = tuple(
            (0, entry.note_key, definition.part_of_speech or "unspecified")
            for entry in preview.card_state_snapshot.unsplit_cards
            if entry.is_target
        )
    for index, key, label in identities:
        definitions: tuple[str, ...]
        if preview.definition_override is not None:
            definitions = (preview.definition_override.definition,)
        elif preview.definition_lookup is not None:
            definitions = (preview.definition_lookup.definition_en,)
        elif index in preview.bundle_definition_override_map:
            definitions = (preview.bundle_definition_override_map[index].definition,)
        else:
            definitions = tuple(
                candidate_definition_data(
                    preview.bundles[index],
                    preview.seed_definitions,
                    allow_seed_definitions(
                        list(preview.entries), list(preview.bundles)
                    ),
                )[0]
            )
        targets.append(UnsplitExampleTarget(index, key, label, tuple(definitions)))
    return tuple(targets)


def language_example(candidate: SelectiveExampleCandidate) -> LanguageExample:
    if not candidate.text.strip():
        raise ValueError("Choose a nonempty example sentence before saving.")
    return LanguageExample(
        text=candidate.text,
        translation=candidate.translation,
        source=candidate.example_source,
        flag=candidate.example_flag,
    )


def validated_unsplit_examples(
    preview: SelectiveAddPreview,
    choices: Mapping[str, SelectiveExampleCandidate],
) -> dict[int, LanguageExample]:
    targets = unsplit_example_targets(preview)
    if not targets or set(choices) != {target.note_key for target in targets}:
        raise ValueError("Choose an example for every current card before saving.")
    return {
        target.bundle_index: language_example(choices[target.note_key])
        for target in targets
    }


@dataclass(frozen=True)
class UnsplitExampleSelection:
    targets: tuple[UnsplitExampleTarget, ...]
    groups: tuple[tuple[str, tuple[SelectiveExampleCandidate, ...]], ...]
    chosen: tuple[tuple[str, SelectiveExampleCandidate], ...] = ()
    index: int = 0

    def __post_init__(self) -> None:
        keys = {target.note_key for target in self.targets}
        if not keys or len(keys) != len(self.targets):
            raise ValueError("Sentence choices require distinct card identities.")
        if not 0 <= self.index < len(self.targets):
            raise ValueError("Unknown example card.")
        if {key for key, _ in self.groups} != keys or len(self.groups) != len(keys):
            raise ValueError("Example groups must match the current cards.")
        if not {key for key, _ in self.chosen} <= keys or len(dict(self.chosen)) != len(
            self.chosen
        ):
            raise ValueError("Confirmed examples reference unknown cards.")

    @property
    def current(self) -> UnsplitExampleTarget:
        return self.targets[self.index]

    @property
    def examples(self) -> tuple[SelectiveExampleCandidate, ...]:
        return dict(self.groups)[self.current.note_key]

    @property
    def complete(self) -> bool:
        return len(self.chosen) == len(self.targets)

    def choose(self, candidate_id: str) -> UnsplitExampleSelection:
        candidate = next(
            (c for c in self.examples if c.option_id == candidate_id), None
        )
        if candidate is None:
            raise ValueError("This example is no longer available.")
        language_example(candidate)
        choices = dict(self.chosen)
        choices[self.current.note_key] = candidate
        return replace(self, chosen=tuple(choices.items()))

    def with_ranked_defaults(self) -> UnsplitExampleSelection:
        """Fill missing choices from eligible, already-ranked corpus candidates."""
        choices = dict(self.chosen)
        groups = dict(self.groups)
        for target in self.targets:
            if target.note_key in choices:
                continue
            candidate = next(
                (item for item in groups[target.note_key] if item.text.strip()), None
            )
            if candidate is not None:
                choices[target.note_key] = candidate
        first_missing = next(
            (index for index, target in enumerate(self.targets)
             if target.note_key not in choices), self.index
        )
        return replace(self, chosen=tuple(choices.items()), index=first_missing)

    def with_candidates(
        self, candidates: tuple[SelectiveExampleCandidate, ...]
    ) -> UnsplitExampleSelection:
        groups = dict(self.groups)
        groups[self.current.note_key] = candidates
        choices = dict(self.chosen)
        choices.pop(self.current.note_key, None)
        return replace(
            self, groups=tuple(groups.items()), chosen=tuple(choices.items())
        )

    def matches(self, preview: SelectiveAddPreview) -> bool:
        return self.targets == unsplit_example_targets(preview)
