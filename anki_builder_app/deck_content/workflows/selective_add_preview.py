"""Dictionary preview and definition enrichment for selective card creation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from urllib.parse import quote

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.content.definition_lookup import (
    DefinitionEvidenceSentence,
    DefinitionLookupProvider,
    DefinitionLookupResult,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.candidate_helpers import (
    parse_term_batch,
    parse_terms,
)
from anki_builder_app.deck_content.repository_sessions import (
    ReadOnlyAnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.schema import (
    legacy_note_key, note_key_etymology, parse_note_key,
    replace_note_key_reading,
)
from anki_builder_app.deck_content.workflows.dictionary_card_families import resolve_legacy_families
from anki_builder_app.deck_content.sense_split import (
    build_sense_note_key,
    canonical_note_key_identity,
    equivalent_base_note_keys,
    equivalent_sense_note_keys,
    is_strict_sense_key,
    matching_note_keys,
    split_family_base_key,
    split_sense_index,
    split_definition_senses,
    strict_sibling_keys,
)
from anki_builder_app.deck_content.templates import CardTemplate, CardTemplateFieldData
from anki_builder_app.deck_content.workflows.add_card_candidates import (
    allow_seed_definitions,
    alternate_forms_for_term,
    candidate_definition_data,
    patches_when_no_real_bundles,
    redirect_patch,
    split_dictionary_bundles_and_patches,
)
from anki_builder_app.deck_content.workflows.add_card_preparation import (
    best_canonical_build_target,
)
from anki_builder_app.deck_content.workflows.add_card_examples import (
    example_lookup_terms,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.note_lookup import find_canonical_notes
from anki_builder_app.deck_content.workflows.existing_note_lookup import (
    find_existing_note_families,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    DictionaryMatchConfirmation,
    SelectiveAddPreview,
    SelectiveBundleDefinitionOverride,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveCardStatus,
    SelectiveSenseOption,
    SplitEligibilityCode,
    selective_option_note_keys,
    selective_part_of_speech_key,
    validated_bundle_pronunciations,
    validated_option_pronunciation,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    LanguagePack,
    PronunciationOption,
)
from anki_builder_app.libs.anki_connect import AnkiNoteRepository, ExistingNote
from anki_builder_app.study_profiles.models import ExampleDifficulty


@dataclass(frozen=True, slots=True)
class _ExistingNoteMatch:
    note_key: str
    note: ExistingNote


def _existing_note_for_keys(
    existing_index: dict[str, ExistingNote],
    keys: tuple[str, ...],
) -> _ExistingNoteMatch | None:
    matches = tuple(
        _ExistingNoteMatch(key, existing_index[key])
        for key in matching_note_keys(existing_index, keys)
    )
    note_ids = {match.note.note_id for match in matches}
    if len(note_ids) > 1:
        requested_note_key = keys[0] if keys else ""
        raise AnkiConflictError(
            "multiple existing Anki notes match equivalent note keys for "
            f"{requested_note_key!r}; resolve the duplicate notes before retrying"
        )
    return matches[0] if matches else None


@dataclass(frozen=True, slots=True)
class _SelectiveExistingMatch:
    target_note: _ExistingNoteMatch | None


@dataclass(frozen=True, slots=True)
class _SelectiveUnsplitTarget:
    bundle_index: int
    base_note_key: str
    pos_label: str
    existing_note: _ExistingNoteMatch | None
    is_target: bool = True


@dataclass(frozen=True, slots=True)
class _SelectiveStrictSibling:
    pos_label: str
    existing_note: _ExistingNoteMatch


def _selective_option_existing_match(
    existing_index: dict[str, ExistingNote],
    *,
    note_key: str,
) -> _SelectiveExistingMatch:
    target_match = _existing_note_for_keys(
        existing_index, equivalent_sense_note_keys(note_key)
    )
    return _SelectiveExistingMatch(target_match)


def _selective_card_state(
    existing: ExistingNote | _ExistingNoteMatch | None,
    suspension_states: dict[int, bool],
) -> SelectiveCardState:
    if existing is None:
        return SelectiveCardState.NEW
    if isinstance(existing, _ExistingNoteMatch):
        existing = existing.note
    card_ids = tuple(dict.fromkeys(existing.card_ids))
    if not card_ids:
        return SelectiveCardState.EXISTING_NO_CARDS
    if any(card_id not in suspension_states for card_id in card_ids):
        raise ValueError("existing card suspension state is incomplete")
    states = tuple(suspension_states[card_id] for card_id in card_ids)
    if all(states):
        return SelectiveCardState.EXISTING_SUSPENDED
    if any(states):
        return SelectiveCardState.EXISTING_MIXED
    return SelectiveCardState.EXISTING_UNSUSPENDED


def _card_ids_for_matches(
    matches: tuple[_ExistingNoteMatch | None, ...],
) -> tuple[int, ...]:
    return tuple(
        dict.fromkeys(
            card_id
            for match in matches
            if match is not None
            for card_id in match.note.card_ids
        )
    )


def _sense_state_label(pos_label: str, sense_index: int | None) -> str:
    if sense_index is None:
        return f"{pos_label or 'POS'} sense"
    return f"{pos_label or 'POS'} sense {sense_index}"


def _unsplit_state_label(pos_label: str, base_note_key: str) -> str:
    parts = parse_note_key(base_note_key)
    if parts:
        pos_key = parts.pos or "no POS key"
        reading = parts.reading or "no reading"
        discriminator = f"{reading} · {pos_key}"
        if parts.etymology:
            discriminator += f" · Etymology {parts.etymology}"
    else:
        discriminator = base_note_key.strip() or "unknown key"
    return f"{pos_label or 'POS'} family · {discriminator}"


def _normal_card_state_snapshot(
    options: tuple[SelectiveSenseOption, ...],
    matches: dict[str, _SelectiveExistingMatch],
    unsplit_targets: tuple[_SelectiveUnsplitTarget, ...],
    strict_siblings: tuple[_SelectiveStrictSibling, ...],
    suspension_states: dict[int, bool],
) -> SelectiveCardStateSnapshot:
    split_cards: list[SelectiveCardStateEntry] = []
    represented_split_keys: set[str] = set()
    represented_split_note_ids: set[int] = set()
    for option in options:
        if option.note_key == option.base_note_key:
            continue
        match = matches[option.option_id].target_note
        note_key = match.note_key if match is not None else option.note_key
        represented_split_keys.add(note_key)
        if match is not None:
            represented_split_note_ids.add(match.note.note_id)
        split_cards.append(
            SelectiveCardStateEntry(
                note_key=note_key,
                label=_sense_state_label(option.pos_label, option.sense_index),
                card_state=_selective_card_state(match, suspension_states),
                note_id=match.note.note_id if match is not None else None,
                option_id=option.option_id,
                blocks_direct_write=True,
            )
        )

    for sibling in strict_siblings:
        match = sibling.existing_note
        note_key = match.note_key
        if (
            note_key in represented_split_keys
            or match.note.note_id in represented_split_note_ids
        ):
            continue
        represented_split_keys.add(note_key)
        represented_split_note_ids.add(match.note.note_id)
        split_cards.append(
            SelectiveCardStateEntry(
                note_key=note_key,
                label=_sense_state_label(
                    sibling.pos_label,
                    split_sense_index(note_key),
                ),
                card_state=_selective_card_state(
                    match,
                    suspension_states,
                ),
                note_id=match.note.note_id,
                is_target=False,
                blocks_direct_write=True,
            )
        )

    unsplit_cards: list[SelectiveCardStateEntry] = []
    for target in unsplit_targets:
        match = target.existing_note
        unsplit_cards.append(
            SelectiveCardStateEntry(
                note_key=(
                    match.note_key if match is not None else target.base_note_key
                ),
                label=_unsplit_state_label(
                    target.pos_label,
                    target.base_note_key,
                ),
                card_state=_selective_card_state(match, suspension_states),
                note_id=match.note.note_id if match is not None else None,
                is_target=target.is_target,
            )
        )
    return SelectiveCardStateSnapshot(
        split_cards=tuple(split_cards),
        unsplit_cards=tuple(unsplit_cards),
    )


def _rebuild_card_state_snapshot(
    snapshot: SelectiveCardStateSnapshot,
    source: SelectiveCardStateEntry,
) -> SelectiveCardStateSnapshot:
    """Retain the reviewed source while an explicit rebuild changes its targets."""

    source_identity = canonical_note_key_identity(source.note_key)
    return SelectiveCardStateSnapshot(
        split_cards=tuple(
            entry for entry in snapshot.split_cards if entry.note_id != source.note_id
        ),
        unsplit_cards=(
            source,
            *(entry for entry in snapshot.unsplit_cards
              if canonical_note_key_identity(entry.note_key) != source_identity),
        ),
        family_bindings=snapshot.family_bindings,
    )


def _capture_normal_card_states(
    repository: AnkiNoteRepository,
    options: tuple[SelectiveSenseOption, ...],
    unsplit_identities: tuple[tuple[int, str, str], ...],
) -> tuple[tuple[SelectiveSenseOption, ...], SelectiveCardStateSnapshot]:
    dictionary_bases = tuple(dict.fromkeys((
        *(replace_note_key_reading(option.dictionary_base_note_key or option.base_note_key, choice.value)
          for option in options for choice in option.pronunciation_options),
        *(option.dictionary_base_note_key or option.base_note_key for option in options),
        *(key for _index, key, _label in unsplit_identities),
    )))
    existing_index = find_existing_note_families(
        repository,
        (
            *(option.note_key for option in options),
            *(option.base_note_key for option in options),
            *(base_note_key for _bundle_index, base_note_key, _pos_label in unsplit_identities),
            *dictionary_bases,
            *(legacy_note_key(key) for key in dictionary_bases if note_key_etymology(key)),
        ),
    )
    bindings, conflicts = resolve_legacy_families(existing_index, dictionary_bases)
    binding_snapshot = SelectiveCardStateSnapshot(family_bindings=bindings)
    options = tuple(replace(
        option,
        dictionary_base_note_key=option.dictionary_base_note_key or option.base_note_key,
        base_note_key=binding_snapshot.persisted_note_key(option.base_note_key),
        note_key=binding_snapshot.persisted_note_key(option.note_key),
    ) for option in options)
    unsplit_identities = tuple(
        (index, binding_snapshot.persisted_note_key(key), label)
        for index, key, label in unsplit_identities
    )
    matches = {
        option.option_id: _selective_option_existing_match(
            existing_index,
            note_key=option.note_key,
        )
        for option in options
    }
    unsplit_targets = [
        _SelectiveUnsplitTarget(
            bundle_index=bundle_index,
            base_note_key=base_note_key,
            pos_label=pos_label,
            existing_note=_existing_note_for_keys(
                existing_index,
                equivalent_base_note_keys(base_note_key),
            ),
        )
        for bundle_index, base_note_key, pos_label in unsplit_identities
    ]
    represented_base_keys = {
        key
        for target in unsplit_targets
        for key in equivalent_base_note_keys(target.base_note_key)
    }
    for option in options:
        option_base_keys = set(equivalent_base_note_keys(option.base_note_key))
        if represented_base_keys.intersection(option_base_keys):
            continue
        represented_base_keys.update(option_base_keys)
        unsplit_targets.append(
            _SelectiveUnsplitTarget(
                bundle_index=option.bundle_index,
                base_note_key=option.base_note_key,
                pos_label=option.pos_label,
                existing_note=_existing_note_for_keys(
                    existing_index,
                    equivalent_base_note_keys(option.base_note_key),
                ),
                is_target=False,
            )
        )
    strict_siblings: list[_SelectiveStrictSibling] = []
    strict_note_ids: set[int] = set()
    for base in sorted({legacy_note_key(key) for key in conflicts}):
        parsed = parse_note_key(base)
        label = f"Legacy {parsed.pos if parsed else 'card'}"
        existing = _existing_note_for_keys(existing_index, equivalent_base_note_keys(base))
        if existing is not None and not any(
            target.existing_note is not None
            and target.existing_note.note.note_id == existing.note.note_id
            for target in unsplit_targets
        ):
            unsplit_targets.append(_SelectiveUnsplitTarget(-1, base, label, existing, is_target=False))
        for key in strict_sibling_keys(existing_index, base):
            match = _existing_note_for_keys(existing_index, equivalent_sense_note_keys(key))
            if match is not None and match.note.note_id not in strict_note_ids:
                strict_note_ids.add(match.note.note_id)
                strict_siblings.append(_SelectiveStrictSibling(label, match))
    for option in options:
        for note_key in strict_sibling_keys(existing_index, option.base_note_key):
            match = _existing_note_for_keys(
                existing_index,
                equivalent_sense_note_keys(note_key),
            )
            if match is None or match.note.note_id in strict_note_ids:
                continue
            strict_note_ids.add(match.note.note_id)
            strict_siblings.append(
                _SelectiveStrictSibling(option.pos_label, match)
            )
    card_ids = _card_ids_for_matches(
        (
            *(match.target_note for match in matches.values()),
            *(target.existing_note for target in unsplit_targets),
            *(sibling.existing_note for sibling in strict_siblings),
        )
    )
    suspension_states = (
        repository.card_suspension_states(list(card_ids)) if card_ids else {}
    )
    options_with_state = tuple(
        replace(
            option,
            card_state=_selective_card_state(
                matches[option.option_id].target_note,
                suspension_states,
            ),
        )
        for option in options
    )
    snapshot = _normal_card_state_snapshot(
        options_with_state,
        matches,
        tuple(unsplit_targets),
        tuple(strict_siblings),
        suspension_states,
    )
    return options_with_state, replace(snapshot, family_bindings=bindings, family_conflicts=conflicts)


def _pending_card_states(
    options: tuple[SelectiveSenseOption, ...],
    unsplit_identities: tuple[tuple[int, str, str], ...],
) -> tuple[tuple[SelectiveSenseOption, ...], SelectiveCardStateSnapshot]:
    """Retain exact dictionary targets without assuming anything about Anki."""
    options = tuple(replace(option, card_state=SelectiveCardState.UNKNOWN) for option in options)
    split_cards = tuple(
        SelectiveCardStateEntry(
            option.note_key, _sense_state_label(option.pos_label, option.sense_index),
            SelectiveCardState.UNKNOWN, option_id=option.option_id,
        ) for option in options if is_strict_sense_key(option.note_key)
    )
    identities = {key: label for _, key, label in unsplit_identities}
    for option in options:
        identities.setdefault(option.base_note_key, option.pos_label)
    return options, SelectiveCardStateSnapshot(
        split_cards=split_cards,
        unsplit_cards=tuple(SelectiveCardStateEntry(
            key, _unsplit_state_label(label, key), SelectiveCardState.UNKNOWN,
            is_target=any(key == target for _, target, _ in unsplit_identities),
        ) for key, label in identities.items()),
        status=SelectiveCardStatus.PENDING,
    )


@dataclass(frozen=True, slots=True)
class _GeneratedUnsplitTarget:
    note_key: str
    pos_label: str


@dataclass(frozen=True)
class _AlternateFallback:
    patches: tuple[AltFormPatch, ...] = ()
    targets: tuple[_GeneratedUnsplitTarget, ...] = ()
    error: ValueError | None = None


@dataclass(frozen=True)
class PreparedSelectiveCardState:
    """Dictionary identities and redirect fallbacks prepared outside Anki."""

    preview: SelectiveAddPreview
    alternate_fallbacks: Mapping[tuple[str, tuple[str, ...]], _AlternateFallback]


def _prepare_alternate_fallbacks(
    patches: tuple[AltFormPatch, ...], *, language_pack: LanguagePack,
    card_template: CardTemplate,
) -> dict[tuple[str, tuple[str, ...]], _AlternateFallback]:
    pending = list(patches)
    results: dict[tuple[str, tuple[str, ...]], _AlternateFallback] = {}
    while pending:
        patch = pending.pop()
        identity = (patch.term, patch.canonical_candidates)
        if identity in results:
            continue
        if len(results) >= 32:
            raise ValueError("alternate-form redirect graph is too large to review")
        try:
            if not patch.canonical_candidates:
                raise ValueError("alternate-form target identity cannot be determined before save")
            target = best_canonical_build_target(patch, language_pack)
            children, targets = _missing_canonical_identity_results(
                target, language_pack=language_pack, card_template=card_template,
            )
            results[identity] = _AlternateFallback(children, targets)
            pending.extend(children)
        except ValueError as exc:
            # An existing canonical note does not require a dictionary fallback.
            # Defer its failure until the read proves that fallback is needed.
            results[identity] = _AlternateFallback(error=exc)
    return results


def _stable_candidate_note_key(
    *,
    primary: str,
    secondary: str,
    pos_key: str,
    pos_label: str,
    pronunciation: str,
    card_template: CardTemplate,
    etymology_number: int = 0,
) -> str:
    """Render the exact persistence identity or reject an unstable template."""

    identity = CardTemplateFieldData(
        primary=primary,
        secondary=secondary,
        part_of_speech_label=pos_label,
        part_of_speech_key=pos_key,
        pronunciation=pronunciation,
        etymology_number=etymology_number,
        word_audio_field="",
        sentence_audio_field="",
        example_html="",
        example_translation="",
        example_source="",
        example_flag="",
        definitions=(),
        definition_source="",
        definition_flag="",
        language_notes_html="",
        image_field="",
        image_front_field="",
        notes="",
        alt_forms="",
        source="",
    )
    note_key = card_template.candidate_note_key(
        card_template.render_candidate_fields(identity)
    )
    probe = replace(
        identity,
        word_audio_field="preview-identity-probe",
        sentence_audio_field="preview-identity-probe",
        example_html="preview-identity-probe",
        example_translation="preview-identity-probe",
        example_source="preview-identity-probe",
        example_flag="preview-identity-probe",
        definitions=("preview-identity-probe",),
        definition_source="preview-identity-probe",
        definition_flag="preview-identity-probe",
        language_notes_html="preview-identity-probe",
        image_field="preview-identity-probe",
        image_front_field="preview-identity-probe",
        notes="preview-identity-probe",
        alt_forms="preview-identity-probe",
        source="preview-identity-probe",
    )
    probe_note_key = card_template.candidate_note_key(
        card_template.render_candidate_fields(probe)
    )
    if not note_key.strip() or probe_note_key != note_key:
        raise ValueError(
            "alternate-form target identity cannot be determined before save"
        )
    return note_key


def _generated_targets_from_bundles(
    *,
    term: str,
    primary: str,
    secondary: str,
    bundles: list[DictionaryBundle] | tuple[DictionaryBundle, ...],
    seed_pronunciation: str,
    language_pack: LanguagePack,
    card_template: CardTemplate,
) -> tuple[_GeneratedUnsplitTarget, ...]:
    targets: dict[str, _GeneratedUnsplitTarget] = {}
    for bundle in bundles:
        pronunciation = language_pack.normalize_pronunciation(
            bundle.pronunciation or seed_pronunciation or "",
            primary or term,
        )
        note_key = _stable_candidate_note_key(
            primary=primary,
            secondary=secondary,
            pos_key=bundle.part_of_speech_key,
            pos_label=bundle.part_of_speech_label,
            pronunciation=pronunciation,
            card_template=card_template,
            etymology_number=bundle.etymology_number,
        )
        targets.setdefault(
            note_key,
            _GeneratedUnsplitTarget(
                note_key=note_key,
                pos_label=bundle.part_of_speech_label,
            ),
        )
    return tuple(targets.values())


def _missing_canonical_identity_results(
    term: str,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
) -> tuple[tuple[AltFormPatch, ...], tuple[_GeneratedUnsplitTarget, ...]]:
    """Mirror candidate preparation through its identity-stable boundary."""

    lookup = language_pack.dictionary_lookup(
        term,
        policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
    )
    match = lookup.match
    entries = list(match.entries) if match else []
    matched_term = match.matched_term if match else term
    forms = language_pack.script_forms(term, entries, matched_term)
    primary = forms.primary
    secondary = forms.secondary
    seed = language_pack.dictionary_seed(primary, secondary, term)
    alt_forms = alternate_forms_for_term(term, forms, language_pack)
    redirect_candidate = redirect_patch(
        term,
        primary,
        entries,
        alt_forms,
        language_pack.missing_entry_redirect_candidates(
            term,
            primary,
            secondary,
            alt_forms,
        ),
    )
    if redirect_candidate is not None:
        return (redirect_candidate,), ()

    bundles = language_pack.dictionary_bundles(
        entries,
        term,
        primary,
        secondary,
        matched_term,
        seed,
    )
    bundles, patches = split_dictionary_bundles_and_patches(term, primary, bundles)
    if not bundles:
        return (
            tuple(
                patches_when_no_real_bundles(
                    term,
                    primary,
                    alt_forms,
                    patches,
                )
            ),
            (),
        )
    return (
        tuple(patches),
        _generated_targets_from_bundles(
            term=term,
            primary=primary,
            secondary=secondary,
            bundles=bundles,
            seed_pronunciation=seed.pronunciation,
            language_pack=language_pack,
            card_template=card_template,
        ),
    )


def _resolve_alternate_patch_targets(
    repository: AnkiNoteRepository,
    patches: tuple[AltFormPatch, ...],
    *,
    initial_generated_targets: tuple[_GeneratedUnsplitTarget, ...],
    card_template: CardTemplate,
    language_pack: LanguagePack,
    alternate_fallbacks: Mapping[tuple[str, tuple[str, ...]], _AlternateFallback],
) -> tuple[
    tuple[tuple[str, NoteEditState], ...],
    tuple[_GeneratedUnsplitTarget, ...],
]:
    """Resolve every existing patch target and every target save would generate."""

    pending = list(patches)
    canonical_notes: list[tuple[str, NoteEditState]] = []
    generated_targets = list(initial_generated_targets)
    seen_note_ids: set[int] = set()
    attempted_missing: set[tuple[str, tuple[str, ...]]] = set()
    while pending:
        next_pending: list[AltFormPatch] = []
        for patch in pending:
            canonical_label, notes = find_canonical_notes(
                patch.canonical_candidates,
                repository=repository,
                card_template=card_template,
                language_pack=language_pack,
            )
            if notes:
                for state in notes:
                    if state.note_id in seen_note_ids:
                        continue
                    seen_note_ids.add(state.note_id)
                    canonical_notes.append(
                        (canonical_label or "Canonical", state)
                    )
                continue

            identity = (patch.term, patch.canonical_candidates)
            if identity in attempted_missing:
                raise ValueError(
                    "dictionary redirect cycle while resolving "
                    f"{patch.term!r}"
                )
            attempted_missing.add(identity)
            if not patch.canonical_candidates:
                raise ValueError(
                    "alternate-form target identity cannot be determined before save"
                )
            fallback = alternate_fallbacks[identity]
            if fallback.error is not None:
                raise fallback.error
            next_pending.extend(fallback.patches)
            generated_targets.extend(fallback.targets)
        pending = next_pending

    unique_generated = {
        target.note_key: target for target in generated_targets
    }
    return tuple(canonical_notes), tuple(unique_generated.values())


def _alternate_patch_card_state_snapshot(
    repository: AnkiNoteRepository,
    patches: tuple[AltFormPatch, ...],
    *,
    initial_generated_targets: tuple[_GeneratedUnsplitTarget, ...],
    card_template: CardTemplate,
    language_pack: LanguagePack,
    alternate_fallbacks: Mapping[tuple[str, tuple[str, ...]], _AlternateFallback],
) -> SelectiveCardStateSnapshot:
    canonical_notes, generated_targets = _resolve_alternate_patch_targets(
        repository,
        patches,
        initial_generated_targets=initial_generated_targets,
        card_template=card_template,
        language_pack=language_pack,
        alternate_fallbacks=alternate_fallbacks,
    )
    if not canonical_notes and not generated_targets:
        raise ValueError(
            "alternate-form target identity cannot be determined before save"
        )

    existing_index = find_existing_note_families(
        repository,
        (
            *(state.note_key for _label, state in canonical_notes),
            *(target.note_key for target in generated_targets),
        ),
    )
    existing_by_id = {
        note.note_id: (note_key, note)
        for note_key, note in existing_index.items()
    }
    canonical_existing: dict[int, ExistingNote] = {}
    for _canonical_label, state in canonical_notes:
        indexed = existing_by_id.get(state.note_id)
        canonical_existing[state.note_id] = (
            indexed[1]
            if indexed is not None
            else ExistingNote(
                note_id=state.note_id,
                card_ids=repository.note_card_ids(state.note_id),
            )
        )
    generated_existing = {
        target.note_key: _existing_note_for_keys(
            existing_index,
            equivalent_sense_note_keys(target.note_key),
        )
        for target in generated_targets
    }
    sibling_matches: dict[int, _SelectiveStrictSibling] = {}
    for target in generated_targets:
        for note_key in strict_sibling_keys(existing_index, target.note_key):
            match = _existing_note_for_keys(
                existing_index,
                equivalent_sense_note_keys(note_key),
            )
            if match is None:
                continue
            sibling_matches.setdefault(
                match.note.note_id,
                _SelectiveStrictSibling(target.pos_label, match),
            )
    card_ids = tuple(
        dict.fromkeys(
            card_id
            for note in (
                *canonical_existing.values(),
                *(
                    match.note
                    for match in generated_existing.values()
                    if match is not None
                ),
                *(
                    sibling.existing_note.note
                    for sibling in sibling_matches.values()
                ),
            )
            for card_id in note.card_ids
        )
    )
    suspension_states = (
        repository.card_suspension_states(list(card_ids)) if card_ids else {}
    )

    canonical_split: list[SelectiveCardStateEntry] = []
    canonical_unsplit: list[SelectiveCardStateEntry] = []
    represented_note_ids: set[int] = set()
    for canonical_label, state in canonical_notes:
        indexed = existing_by_id.get(state.note_id)
        note_key = (
            indexed[0]
            if indexed is not None
            else state.note_key or f"note-id:{state.note_id}"
        )
        values = state.template_values(card_template)
        pos_label = values.part_of_speech or canonical_label
        sense_index = split_sense_index(note_key)
        entry = SelectiveCardStateEntry(
            note_key=note_key,
            label=(
                _sense_state_label(pos_label, sense_index)
                if sense_index is not None
                else _unsplit_state_label(pos_label, note_key)
            ),
            card_state=_selective_card_state(
                canonical_existing[state.note_id],
                suspension_states,
            ),
            note_id=state.note_id,
        )
        if is_strict_sense_key(note_key):
            canonical_split.append(entry)
        else:
            canonical_unsplit.append(entry)
        represented_note_ids.add(state.note_id)

    generated_unsplit: list[SelectiveCardStateEntry] = []
    for target in generated_targets:
        match = generated_existing[target.note_key]
        if match is not None and match.note.note_id in represented_note_ids:
            continue
        generated_unsplit.append(
            SelectiveCardStateEntry(
                note_key=match.note_key if match is not None else target.note_key,
                label=_unsplit_state_label(
                    target.pos_label,
                    target.note_key,
                ),
                card_state=_selective_card_state(
                    match,
                    suspension_states,
                ),
                note_id=match.note.note_id if match is not None else None,
            )
        )
        if match is not None:
            represented_note_ids.add(match.note.note_id)
    generated_siblings: list[SelectiveCardStateEntry] = []
    for sibling in sibling_matches.values():
        match = sibling.existing_note
        if match.note.note_id in represented_note_ids:
            continue
        represented_note_ids.add(match.note.note_id)
        generated_siblings.append(
            SelectiveCardStateEntry(
                note_key=match.note_key,
                label=_sense_state_label(
                    sibling.pos_label,
                    split_sense_index(match.note_key),
                ),
                card_state=_selective_card_state(
                    match,
                    suspension_states,
                ),
                note_id=match.note.note_id,
                is_target=False,
                blocks_direct_write=True,
            )
        )
    return _merge_card_state_snapshots(
        SelectiveCardStateSnapshot(
            split_cards=tuple(canonical_split),
            unsplit_cards=tuple(canonical_unsplit),
        ),
        SelectiveCardStateSnapshot(
            split_cards=tuple(generated_siblings),
            unsplit_cards=tuple(generated_unsplit),
        ),
    )


def _pending_definition_target(
    preview: SelectiveAddPreview,
    *,
    part_of_speech: str,
    pronunciation: str,
    card_template: CardTemplate,
) -> SelectiveCardStateSnapshot:
    pos_label = part_of_speech or "unspecified"
    key = _stable_candidate_note_key(
        primary=preview.primary, secondary=preview.secondary,
        pos_key=selective_part_of_speech_key(pos_label), pos_label=pos_label,
        pronunciation=pronunciation, card_template=card_template,
    )
    return _pending_card_states((), ((0, key, pos_label),))[1]


def _bundle_unsplit_identities(
    *,
    primary: str,
    secondary: str,
    term: str,
    bundles: tuple[DictionaryBundle, ...] | list[DictionaryBundle],
    seed_pronunciation: str,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    bundle_pronunciations: dict[int, str] | None = None,
) -> tuple[tuple[int, str, str], ...]:
    selected = bundle_pronunciations or {}
    identities: list[tuple[int, str, str]] = []
    seen_base_keys: set[str] = set()
    for bundle_index, bundle in enumerate(bundles):
        pronunciation = language_pack.normalize_pronunciation(
            selected.get(bundle_index)
            or bundle.pronunciation
            or seed_pronunciation
            or "",
            primary or term,
        )
        base_note_key = _stable_candidate_note_key(
            primary=primary,
            secondary=secondary,
            pos_key=bundle.part_of_speech_key,
            pos_label=bundle.part_of_speech_label,
            pronunciation=pronunciation,
            card_template=card_template,
            etymology_number=bundle.etymology_number,
        )
        if base_note_key in seen_base_keys:
            continue
        seen_base_keys.add(base_note_key)
        identities.append(
            (bundle_index, base_note_key, bundle.part_of_speech_label)
        )
    return tuple(identities)


def _unsplit_identity_card_state_snapshot(
    repository: AnkiNoteRepository,
    unsplit_identities: tuple[tuple[int, str, str], ...],
) -> SelectiveCardStateSnapshot:
    existing_index = find_existing_note_families(
        repository,
        (
            base_note_key
            for _bundle_index, base_note_key, _pos_label in unsplit_identities
        ),
    )
    resolved_unsplit_targets = tuple(
        _SelectiveUnsplitTarget(
            bundle_index=bundle_index,
            base_note_key=base_note_key,
            pos_label=pos_label,
            existing_note=_existing_note_for_keys(
                existing_index,
                equivalent_base_note_keys(base_note_key),
            ),
        )
        for bundle_index, base_note_key, pos_label in unsplit_identities
    )
    unsplit_targets: list[_SelectiveUnsplitTarget] = []
    represented_note_ids: set[int] = set()
    for target in resolved_unsplit_targets:
        match = target.existing_note
        if match is not None and match.note.note_id in represented_note_ids:
            continue
        if match is not None:
            represented_note_ids.add(match.note.note_id)
        unsplit_targets.append(target)
    sibling_matches: dict[int, _SelectiveStrictSibling] = {}
    for _bundle_index, base_note_key, pos_label in unsplit_identities:
        for note_key in strict_sibling_keys(existing_index, base_note_key):
            match = _existing_note_for_keys(
                existing_index,
                equivalent_sense_note_keys(note_key),
            )
            if match is None or match.note.note_id in represented_note_ids:
                continue
            sibling_matches.setdefault(
                match.note.note_id,
                _SelectiveStrictSibling(pos_label, match),
            )
    card_ids = _card_ids_for_matches(
        (
            *(target.existing_note for target in unsplit_targets),
            *(sibling.existing_note for sibling in sibling_matches.values()),
        )
    )
    suspension_states = (
        repository.card_suspension_states(list(card_ids)) if card_ids else {}
    )
    split_cards = tuple(
        SelectiveCardStateEntry(
            note_key=sibling.existing_note.note_key,
            label=_sense_state_label(
                sibling.pos_label,
                split_sense_index(sibling.existing_note.note_key),
            ),
            card_state=_selective_card_state(
                sibling.existing_note,
                suspension_states,
            ),
            note_id=sibling.existing_note.note.note_id,
            is_target=False,
            blocks_direct_write=True,
        )
        for sibling in sibling_matches.values()
    )
    unsplit_cards = tuple(
        SelectiveCardStateEntry(
            note_key=(
                target.existing_note.note_key
                if target.existing_note is not None
                else target.base_note_key
            ),
            label=_unsplit_state_label(
                target.pos_label,
                target.base_note_key,
            ),
            card_state=_selective_card_state(
                target.existing_note,
                suspension_states,
            ),
            note_id=(
                target.existing_note.note.note_id
                if target.existing_note is not None
                else None
            ),
        )
        for target in unsplit_targets
    )
    return SelectiveCardStateSnapshot(
        split_cards=split_cards,
        unsplit_cards=unsplit_cards,
    )


def _merge_card_state_snapshots(
    *snapshots: SelectiveCardStateSnapshot,
) -> SelectiveCardStateSnapshot:
    def merge_entries(
        groups: tuple[tuple[SelectiveCardStateEntry, ...], ...],
    ) -> tuple[SelectiveCardStateEntry, ...]:
        merged: dict[str, SelectiveCardStateEntry] = {}
        for entries in groups:
            for entry in entries:
                identity = canonical_note_key_identity(entry.note_key)
                previous = merged.get(identity)
                if previous is not None and previous.card_state is not entry.card_state:
                    raise ValueError("one card has inconsistent preview states")
                if (
                    previous is not None
                    and previous.note_id is not None
                    and entry.note_id is not None
                    and previous.note_id != entry.note_id
                ):
                    raise AnkiConflictError(
                        "multiple existing Anki notes match equivalent note keys; "
                        "resolve the duplicate notes before retrying"
                    )
                if previous is None:
                    merged[identity] = entry
                    continue
                preferred = (
                    entry
                    if entry.is_target and not previous.is_target
                    else previous
                )
                merged[identity] = replace(
                    preferred,
                    note_id=previous.note_id or entry.note_id,
                    is_target=previous.is_target or entry.is_target,
                    blocks_direct_write=(
                        previous.blocks_direct_write
                        or entry.blocks_direct_write
                    ),
                )
        return tuple(merged.values())

    return SelectiveCardStateSnapshot(
        split_cards=merge_entries(
            tuple(snapshot.split_cards for snapshot in snapshots)
        ),
        unsplit_cards=merge_entries(
            tuple(snapshot.unsplit_cards for snapshot in snapshots)
        ),
    )


def existing_split_note_keys(
    existing_index: dict[str, ExistingNote],
    options: tuple[SelectiveSenseOption, ...] | list[SelectiveSenseOption],
) -> tuple[str, ...]:
    """Return strict sibling keys belonging to the preview's note families."""

    keys = (
        key
        for option in options
        for key in strict_sibling_keys(existing_index, option.base_note_key)
    )
    return tuple(dict.fromkeys(keys))


def definition_lookup_example(
    result: DefinitionLookupResult,
) -> DefinitionEvidenceSentence | None:
    preferred = result.useful_example_indices or result.evidence_sentence_indices
    for index in preferred:
        for item in result.evidence:
            if item.index == index:
                return item
    return result.evidence[0] if result.evidence else None


def definition_lookup_source_url(result: DefinitionLookupResult) -> str:
    cue = next((value for value in result.search_cues if value), "")
    if not cue:
        return ""
    return f"https://zh.wikipedia.org/wiki/{quote(cue, safe='')}"


def preview_part_of_speech(preview: SelectiveAddPreview) -> str:
    for bundle in preview.bundles:
        if bundle.part_of_speech_label:
            return bundle.part_of_speech_label
    return ""


def custom_definition_bundle_indices(
    preview: SelectiveAddPreview,
) -> tuple[int, ...]:
    """Return dictionary families that can receive a scoped custom definition."""

    return tuple(dict.fromkeys(option.bundle_index for option in preview.options))


def custom_definition_bundle_block_reason(
    preview: SelectiveAddPreview,
    bundle_index: int,
) -> str:
    """Return why an exact family must be customized through ``/edit``."""

    if bundle_index not in custom_definition_bundle_indices(preview):
        raise ValueError("custom definition references an unknown bundle")
    family_identities = {
        canonical_note_key_identity(option.base_note_key)
        for option in preview.options
        if option.bundle_index == bundle_index
    }
    existing_entries = (
        *preview.card_state_snapshot.unsplit_cards,
        *preview.card_state_snapshot.split_cards,
    )
    if any(
        entry.card_state.exists
        and canonical_note_key_identity(split_family_base_key(entry.note_key))
        in family_identities
        for entry in existing_entries
    ):
        return (
            "This exact card family already exists. Use /edit to change its "
            "definition or sense structure."
        )
    return ""


def _sense_pronunciation_options(
    bundle: DictionaryBundle,
    definition: str,
    fallback: str,
) -> tuple[PronunciationOption, ...]:
    for sense in bundle.senses:
        if sense.definition.casefold() == definition.casefold():
            if sense.pronunciation_options:
                return sense.pronunciation_options
            break
    if bundle.senses:
        return (PronunciationOption(fallback),) if fallback else ()
    if bundle.pronunciation_options:
        return bundle.pronunciation_options
    return (PronunciationOption(fallback),) if fallback else ()


def preview_pronunciation(
    preview: SelectiveAddPreview, language_pack: LanguagePack
) -> str:
    for bundle in preview.bundles:
        if bundle.pronunciation:
            return language_pack.normalize_pronunciation(
                bundle.pronunciation, preview.primary or preview.term
            )
    return language_pack.normalize_pronunciation(
        preview.seed_pronunciation or "", preview.primary or preview.term
    )


def selected_preview_pronunciation(
    preview: SelectiveAddPreview,
    language_pack: LanguagePack,
    bundle_pronunciations: Mapping[int, str],
) -> str:
    """Return the reviewed reading used by a single-card preview write."""

    selected = validated_bundle_pronunciations(
        preview.bundles,
        bundle_pronunciations,
    )
    for bundle_index in range(len(preview.bundles)):
        pronunciation = selected[bundle_index]
        if pronunciation:
            return language_pack.normalize_pronunciation(
                pronunciation,
                preview.primary or preview.term,
            )
    return language_pack.normalize_pronunciation(
        preview.seed_pronunciation or "",
        preview.primary or preview.term,
    )


def _int_card_field(row: dict, field_name: str) -> int:
    value = row.get(field_name, 0)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class SelectiveSensePreviewWorkflow:
    """Build reviewed selective-sense previews without writing cards."""

    repository_sessions: ReadOnlyAnkiNoteRepositorySessionFactory
    card_template: CardTemplate
    language_pack: LanguagePack
    definition_lookup_provider: DefinitionLookupProvider
    example_difficulty: ExampleDifficulty

    def prepare_add_preview(
        self,
        raw_terms: str,
    ) -> SelectiveAddPreview | DictionaryMatchConfirmation:
        """Return an add preview or a non-exact match confirmation prompt."""

        terms = parse_terms(raw_terms)
        if len(terms) != 1:
            raise ValueError("selective sense add supports exactly one term")
        term = terms[0]
        lookup = self.language_pack.dictionary_lookup(
            term,
            policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
        )
        if lookup.suggestion is not None:
            return DictionaryMatchConfirmation(raw_terms, term, lookup.suggestion)
        return self.build_preview(raw_terms, dictionary_lookup=lookup)

    def confirm_dictionary_match(
        self,
        confirmation: DictionaryMatchConfirmation,
        *,
        use_suggested: bool,
    ) -> SelectiveAddPreview:
        """Build a preview from the user's explicit dictionary identity choice."""

        if use_suggested:
            term = confirmation.suggestion.matched_term
            lookup = DictionaryLookupResult(
                requested_term=term,
                match=DictionaryMatch(
                    term,
                    confirmation.suggestion.entries,
                    "exact",
                ),
            )
        else:
            term = confirmation.requested_term
            lookup = DictionaryLookupResult(requested_term=term)
        return self.build_preview(term, dictionary_lookup=lookup)

    def build_preview(
        self,
        raw_terms: str,
        *,
        part_of_speech_label: str = "",
        dictionary_lookup: DictionaryLookupResult | None = None,
        etymology_number: int | None = None,
    ) -> SelectiveAddPreview:
        """Return selectable sense preview data for one term."""

        terms = parse_terms(raw_terms)
        if len(terms) != 1:
            raise ValueError("selective sense add supports exactly one term")
        term = terms[0]
        lookup = dictionary_lookup or self.language_pack.dictionary_lookup(
            term,
            policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
        )
        match = lookup.match
        entries = list(match.entries) if match else []
        matched_term = match.matched_term if match else term
        forms = self.language_pack.script_forms(term, entries, matched_term)
        primary = forms.primary
        secondary = forms.secondary
        seed = self.language_pack.dictionary_seed(primary, secondary, term)
        alt_forms = tuple(alternate_forms_for_term(term, forms, self.language_pack))
        redirect_candidate = redirect_patch(
            term,
            primary,
            entries,
            list(alt_forms),
            self.language_pack.missing_entry_redirect_candidates(
                term,
                primary,
                secondary,
                list(alt_forms),
            ),
        )
        if redirect_candidate is not None:
            bundles: list[DictionaryBundle] = []
            patches = [redirect_candidate]
        else:
            bundles = self.language_pack.dictionary_bundles(
                entries, term, primary, secondary, matched_term, seed
            )
            bundles, patches = split_dictionary_bundles_and_patches(
                term, primary, bundles
            )
        if etymology_number is not None:
            bundles = [bundle for bundle in bundles if bundle.etymology_number == etymology_number]
            if not bundles:
                raise AnkiConflictError("The saved dictionary group is no longer available; review the existing card.")
        if patches or not bundles:
            if not bundles:
                patches = patches_when_no_real_bundles(
                    term,
                    primary,
                    list(alt_forms),
                    patches,
                )
            initial_generated_targets = _generated_targets_from_bundles(
                term=term,
                primary=primary,
                secondary=secondary,
                bundles=bundles,
                seed_pronunciation=seed.pronunciation,
                language_pack=self.language_pack,
                card_template=self.card_template,
            )
            _, card_state_snapshot = _pending_card_states((), tuple(
                (index, target.note_key, target.pos_label)
                for index, target in enumerate(initial_generated_targets)
            ))
            return SelectiveAddPreview(
                raw_term=raw_terms,
                term=term,
                primary=primary,
                secondary=secondary,
                matched_term=matched_term,
                entries=tuple(entries),
                seed_definitions=seed.definitions,
                seed_pronunciation=seed.pronunciation,
                bundles=tuple(bundles),
                alt_forms=alt_forms,
                usage_notes="",
                options=(),
                language_pack_id=self.language_pack.pack_id,
                card_template_id=self.card_template.template_id,
                example_difficulty=self.example_difficulty,
                split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
                pronunciation_label=self.card_template.pronunciation_label,
                disabled_reason=(
                    (
                        "This term includes alternate-form redirects. Saving "
                        "will patch the canonical cards and save the additional "
                        "target families shown below."
                    )
                    if bundles
                    else (
                        "This term resolves as an alternate form. Saving will "
                        "patch the canonical card family shown below."
                    )
                ),
                card_state_snapshot=card_state_snapshot,
                alternate_patches=tuple(patches),
                unsplit_target_identities=tuple(
                    (index, target.note_key, target.pos_label)
                    for index, target in enumerate(initial_generated_targets)
                ),
            )

        allow_seed = allow_seed_definitions(entries, bundles)
        options: list[SelectiveSenseOption] = []
        for bundle_index, bundle in enumerate(bundles):
            if (
                part_of_speech_label
                and bundle.part_of_speech_label != part_of_speech_label
            ):
                continue
            definitions, definition_source = candidate_definition_data(
                bundle, seed.definitions, allow_seed
            )
            senses = split_definition_senses(definitions)
            bundle_pronunciation = self.language_pack.normalize_pronunciation(
                bundle.pronunciation or seed.pronunciation or "",
                primary or term,
            )
            multi_sense = len(senses) > 1
            for sense in senses:
                pronunciation_options = _sense_pronunciation_options(
                    bundle,
                    sense.definition,
                    bundle_pronunciation,
                )
                pronunciation = next(
                    (choice.value for choice in pronunciation_options
                     if choice.value.casefold() == bundle_pronunciation.casefold()),
                    pronunciation_options[0].value if pronunciation_options else bundle_pronunciation,
                )
                base_note_key = _stable_candidate_note_key(
                    primary=primary,
                    secondary=secondary,
                    pos_key=bundle.part_of_speech_key,
                    pos_label=bundle.part_of_speech_label,
                    pronunciation=pronunciation,
                    card_template=self.card_template,
                    etymology_number=bundle.etymology_number,
                )
                option_id = f"b{bundle_index}:s{sense.sense_index}"
                note_key = (
                    build_sense_note_key(base_note_key, sense.sense_index)
                    if multi_sense
                    else base_note_key
                )
                options.append(
                    SelectiveSenseOption(
                        option_id=option_id,
                        bundle_index=bundle_index,
                        sense_index=sense.sense_index,
                        pos_key=bundle.part_of_speech_key,
                        pos_label=bundle.part_of_speech_label,
                        definition=sense.definition,
                        definition_source=definition_source,
                        pronunciation=pronunciation,
                        pronunciation_options=pronunciation_options,
                        base_note_key=base_note_key,
                        note_key=note_key,
                    )
                )

        usage_notes = self.language_pack.usage_notes(bundles, primary, term)
        unsplit_identities = (
            ()
            if (
                not options
                and not seed.definitions
                and not any(bundle.definitions for bundle in bundles)
            )
            else _bundle_unsplit_identities(
                primary=primary,
                secondary=secondary,
                term=term,
                bundles=bundles,
                seed_pronunciation=seed.pronunciation,
                language_pack=self.language_pack,
                card_template=self.card_template,
            )
        )
        options_with_state, card_state_snapshot = _pending_card_states(
            tuple(options), unsplit_identities,
        )
        return SelectiveAddPreview(
            raw_term=raw_terms,
            term=term,
            primary=primary,
            secondary=secondary,
            matched_term=matched_term,
            entries=tuple(entries),
            seed_definitions=seed.definitions,
            seed_pronunciation=seed.pronunciation,
            bundles=tuple(bundles),
            alt_forms=alt_forms,
            usage_notes=usage_notes,
            options=options_with_state,
            language_pack_id=self.language_pack.pack_id,
            card_template_id=self.card_template.template_id,
            example_difficulty=self.example_difficulty,
            pronunciation_label=self.card_template.pronunciation_label,
            card_state_snapshot=card_state_snapshot,
            unsplit_target_identities=unsplit_identities,
        )

    def build_rebuild_preview(self, state: NoteEditState) -> SelectiveAddPreview:
        """Return split preview data scoped to the POS of an existing card."""

        values = state.template_values(self.card_template)
        term = values.primary or values.secondary or state.display_label
        if not term:
            raise ValueError("current card has no rebuild term")
        preview = self.build_preview(
            term,
            part_of_speech_label=values.part_of_speech,
            etymology_number=note_key_etymology(state.note_key) or None,
        )
        preview = self.refresh_card_states(preview)
        with self.repository_sessions.open() as repository:
            existing_index = find_existing_note_families(
                repository,
                (state.note_key,),
            )
            existing = existing_index.get(state.note_key)
            if existing is None or existing.note_id != state.note_id:
                existing = ExistingNote(
                    note_id=state.note_id,
                    card_ids=repository.note_card_ids(state.note_id),
                )
            card_ids = tuple(dict.fromkeys(existing.card_ids))
            suspension_states = (
                repository.card_suspension_states(list(card_ids))
                if card_ids
                else {}
            )
        source_entry = SelectiveCardStateEntry(
            note_key=state.note_key or f"note-id:{state.note_id}",
            label=_unsplit_state_label(
                values.part_of_speech,
                state.note_key or f"note-id:{state.note_id}",
            ),
            card_state=_selective_card_state(existing, suspension_states),
            note_id=state.note_id,
        )
        return replace(
            preview,
            card_state_snapshot=_rebuild_card_state_snapshot(
                preview.card_state_snapshot, source_entry,
            ),
            rebuild_source_card=source_entry,
        )

    def refresh_card_states(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: dict[int, str] | None = None,
        sense_pronunciations: dict[str, str] | None = None,
    ) -> SelectiveAddPreview:
        """Prepare identities outside the lane and read local state once."""

        prepared = self.prepare_card_state_capture(
            preview, bundle_pronunciations=bundle_pronunciations,
            sense_pronunciations=sense_pronunciations,
        )
        with self.repository_sessions.open() as repository:
            return self.capture_card_states(repository, prepared)

    def prepare_card_state_capture(
        self, preview: SelectiveAddPreview, *,
        bundle_pronunciations: dict[int, str] | None = None,
        sense_pronunciations: dict[str, str] | None = None,
    ) -> PreparedSelectiveCardState:
        draft = self.prepare_card_state_targets(
            preview, bundle_pronunciations=bundle_pronunciations,
            sense_pronunciations=sense_pronunciations,
        )
        return PreparedSelectiveCardState(draft, _prepare_alternate_fallbacks(
            draft.alternate_patches, language_pack=self.language_pack,
            card_template=self.card_template,
        ))

    def prepare_card_state_targets(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: dict[int, str] | None = None,
        sense_pronunciations: dict[str, str] | None = None,
    ) -> SelectiveAddPreview:
        """Apply reviewed readings and retain unknown targets without Anki work."""

        if preview.split_eligibility_code is not SplitEligibilityCode.ELIGIBLE:
            return preview
        definition = preview.definition_override or preview.definition_lookup
        if definition is not None and definition.has_definition:
            pronunciation = selected_preview_pronunciation(
                preview, self.language_pack, bundle_pronunciations or {},
            )
            return replace(preview, card_state_snapshot=_pending_definition_target(
                preview, part_of_speech=definition.part_of_speech or "unspecified",
                pronunciation=pronunciation, card_template=self.card_template,
            ))
        selected_bundles = validated_bundle_pronunciations(
            preview.bundles,
            bundle_pronunciations or {},
        )
        selected_senses = sense_pronunciations or {}
        unknown = set(selected_senses) - {
            option.option_id for option in preview.options
        }
        if unknown:
            raise ValueError(
                f"pronunciation selection supplied for unknown senses: {sorted(unknown)}"
            )
        custom_bundle_indices = set(preview.bundle_definition_override_map)
        refreshed_options: list[SelectiveSenseOption] = []
        for option in preview.options:
            if option.dictionary_base_note_key:
                option = replace(
                    option, base_note_key=option.dictionary_base_note_key,
                    note_key=(build_sense_note_key(option.dictionary_base_note_key, option.sense_index)
                              if option.note_key != option.base_note_key else option.dictionary_base_note_key),
                )
            custom_bundle_pronunciation = selected_bundles.get(
                option.bundle_index
            )
            pronunciation_options: tuple[PronunciationOption, ...]
            if (
                option.bundle_index in custom_bundle_indices
                and custom_bundle_pronunciation is not None
            ):
                pronunciation = custom_bundle_pronunciation
                pronunciation_options = (
                    (PronunciationOption(pronunciation),)
                    if pronunciation
                    else ()
                )
            else:
                pronunciation = validated_option_pronunciation(
                    option,
                    selected_senses.get(option.option_id),
                )
                pronunciation_options = option.pronunciation_options
            base_note_key, note_key = selective_option_note_keys(
                option,
                pronunciation,
            )
            refreshed_options.append(
                replace(
                    option,
                    pronunciation=pronunciation,
                    pronunciation_options=pronunciation_options,
                    base_note_key=base_note_key,
                    note_key=note_key,
                )
            )
        unsplit_identities = _bundle_unsplit_identities(
            primary=preview.primary,
            secondary=preview.secondary,
            term=preview.term,
            bundles=preview.bundles,
            seed_pronunciation=preview.seed_pronunciation,
            language_pack=self.language_pack,
            card_template=self.card_template,
            bundle_pronunciations=selected_bundles,
        )
        options, snapshot = _pending_card_states(tuple(refreshed_options), unsplit_identities)
        return replace(
            preview,
            options=options,
            card_state_snapshot=snapshot,
            unsplit_target_identities=unsplit_identities,
        )

    def capture_card_states(
        self, repository: AnkiNoteRepository, capture: PreparedSelectiveCardState,
    ) -> SelectiveAddPreview:
        """Capture prepared targets through one caller-owned repository session."""
        prepared = capture.preview
        if prepared.split_eligibility_code is SplitEligibilityCode.ALTERNATE_FORM_PATCH:
            snapshot = _alternate_patch_card_state_snapshot(
                repository, prepared.alternate_patches,
                initial_generated_targets=tuple(_GeneratedUnsplitTarget(key, label)
                    for _, key, label in prepared.unsplit_target_identities),
                card_template=self.card_template, language_pack=self.language_pack,
                alternate_fallbacks=capture.alternate_fallbacks,
            )
            return replace(prepared, card_state_snapshot=snapshot)
        identities = prepared.unsplit_target_identities
        if prepared.definition_override or prepared.definition_lookup:
            identities = tuple((index, entry.note_key, "Definition")
                for index, entry in enumerate(prepared.card_state_snapshot.unsplit_cards)
                if entry.is_target)
        if prepared.definition_override or prepared.definition_lookup:
            options = prepared.options
            snapshot = _unsplit_identity_card_state_snapshot(repository, identities)
        else:
            options, snapshot = _capture_normal_card_states(repository, prepared.options, identities)
        if prepared.rebuild_source_card is not None:
            snapshot = _rebuild_card_state_snapshot(snapshot, prepared.rebuild_source_card)
        captured = replace(prepared, options=options, card_state_snapshot=snapshot)
        custom_conflicts = tuple(
            reason for item in captured.bundle_definition_overrides
            if (reason := custom_definition_bundle_block_reason(captured, item.bundle_index))
        )
        if custom_conflicts:
            captured = replace(captured, card_state_snapshot=replace(
                snapshot, family_conflicts=tuple(dict.fromkeys((*snapshot.family_conflicts, *custom_conflicts))),
            ))
        return captured

    def schedule_summary_for_state(self, state: NoteEditState) -> CardScheduleSummary:
        """Return whether the existing note has scheduling history worth preserving."""

        with self.repository_sessions.open() as repository:
            existing = find_existing_note_families(
                repository,
                (state.note_key,),
            ).get(state.note_key)
            card_ids = (
                existing.card_ids
                if existing and existing.note_id == state.note_id
                else []
            )
            if not card_ids:
                card_ids = repository.note_card_ids(state.note_id)
            rows = repository.cards_info(card_ids)
        total_reps = sum(_int_card_field(row, "reps") for row in rows)
        max_interval = max(
            (_int_card_field(row, "interval") for row in rows), default=0
        )
        due_count = sum(1 for row in rows if _int_card_field(row, "queue") in {1, 2, 3})
        studied = any(
            _int_card_field(row, "reps") > 0
            or _int_card_field(row, "type") != 0
            or _int_card_field(row, "interval") > 0
            for row in rows
        )
        return CardScheduleSummary(
            note_id=state.note_id,
            card_ids=tuple(card_ids),
            studied=studied,
            total_reps=total_reps,
            max_interval=max_interval,
            due_count=due_count,
        )

    def lookup_definition(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: Mapping[int, str],
    ) -> SelectiveAddPreview:
        """Return a preview enriched with evidence-backed definition lookup."""

        pronunciation = selected_preview_pronunciation(
            preview,
            self.language_pack,
            bundle_pronunciations,
        )
        result = self.definition_lookup_provider.lookup(
            term=preview.term,
            primary=preview.primary,
            secondary=preview.secondary,
            part_of_speech=preview_part_of_speech(preview),
            lookup_terms=tuple(
                example_lookup_terms(
                    preview.primary,
                    preview.secondary,
                    preview.term,
                    self.language_pack,
                )
            ),
        )
        if result.has_definition and not result.part_of_speech:
            result = replace(result, part_of_speech="Noun")
        seed_pronunciation = preview.seed_pronunciation
        if result.has_definition and not seed_pronunciation and pronunciation:
            seed_pronunciation = pronunciation
        enriched = replace(
            preview,
            seed_pronunciation=seed_pronunciation,
            definition_lookup=result,
        )
        if not result.has_definition:
            return replace(
                enriched,
                card_state_snapshot=SelectiveCardStateSnapshot(status=SelectiveCardStatus.PENDING),
            )
        part_of_speech = (
            result.part_of_speech
            or preview_part_of_speech(enriched)
            or "Noun"
        )
        snapshot = _pending_definition_target(
            enriched, part_of_speech=part_of_speech, pronunciation=pronunciation,
            card_template=self.card_template,
        )
        return replace(enriched, card_state_snapshot=snapshot)

    def apply_custom_definition(
        self,
        preview: SelectiveAddPreview,
        override: DefinitionOverride,
        *,
        bundle_index: int | None,
        bundle_pronunciations: Mapping[int, str],
    ) -> SelectiveAddPreview:
        """Return a preview enriched with a user-provided definition."""

        normalized = normalize_definition_override(override)
        if not normalized.has_definition:
            raise ValueError("custom definition cannot be empty")
        available_bundle_indices = custom_definition_bundle_indices(preview)
        if not available_bundle_indices:
            if bundle_index is not None:
                raise ValueError("custom definition references an unknown bundle")
            enriched = replace(
                preview,
                definition_override=normalized,
                bundle_definition_overrides=(),
            )
            pronunciation = selected_preview_pronunciation(
                enriched,
                self.language_pack,
                bundle_pronunciations,
            )
            snapshot = _pending_definition_target(
                enriched, part_of_speech=normalized.part_of_speech or "unspecified",
                pronunciation=pronunciation, card_template=self.card_template,
            )
            return replace(enriched, card_state_snapshot=snapshot)
        if bundle_index is None:
            raise ValueError("select a card family for the custom definition")
        if bundle_index not in available_bundle_indices:
            raise ValueError("custom definition references an unknown bundle")

        selected_bundles = validated_bundle_pronunciations(
            preview.bundles,
            bundle_pronunciations,
        )
        bundle = preview.bundles[bundle_index]
        locked_override = replace(
            normalized,
            part_of_speech=bundle.part_of_speech_label,
        )
        targeted = SelectiveBundleDefinitionOverride(
            bundle_index=bundle_index,
            override=locked_override,
        )
        overrides = {
            item.bundle_index: item
            for item in preview.bundle_definition_overrides
        }
        overrides[bundle_index] = targeted

        pronunciation = self.language_pack.normalize_pronunciation(
            selected_bundles[bundle_index],
            preview.primary or preview.term,
        )
        pronunciation_options = (
            (PronunciationOption(pronunciation),) if pronunciation else ()
        )
        base_note_key = _stable_candidate_note_key(
            primary=preview.primary,
            secondary=preview.secondary,
            pos_key=bundle.part_of_speech_key,
            pos_label=bundle.part_of_speech_label,
            pronunciation=pronunciation,
            card_template=self.card_template,
            etymology_number=bundle.etymology_number,
        )
        multi_sense = len(targeted.definitions) > 1
        custom_options = tuple(
            SelectiveSenseOption(
                option_id=f"b{bundle_index}:custom:s{sense_index}",
                bundle_index=bundle_index,
                sense_index=sense_index,
                pos_key=bundle.part_of_speech_key,
                pos_label=bundle.part_of_speech_label,
                definition=definition,
                definition_source=locked_override.source,
                pronunciation=pronunciation,
                pronunciation_options=pronunciation_options,
                base_note_key=base_note_key,
                note_key=(
                    build_sense_note_key(base_note_key, sense_index)
                    if multi_sense
                    else base_note_key
                ),
            )
            for sense_index, definition in enumerate(targeted.definitions, 1)
        )
        options = tuple(
            option
            for current_bundle_index in range(len(preview.bundles))
            for option in (
                custom_options
                if current_bundle_index == bundle_index
                else tuple(
                    existing
                    for existing in preview.options
                    if existing.bundle_index == current_bundle_index
                )
            )
        )
        unsplit_identities = _bundle_unsplit_identities(
            primary=preview.primary,
            secondary=preview.secondary,
            term=preview.term,
            bundles=preview.bundles,
            seed_pronunciation=preview.seed_pronunciation,
            language_pack=self.language_pack,
            card_template=self.card_template,
            bundle_pronunciations=selected_bundles,
        )
        options, snapshot = _pending_card_states(options, unsplit_identities)
        enriched = replace(
            preview,
            options=options,
            definition_override=None,
            bundle_definition_overrides=tuple(
                overrides[index] for index in sorted(overrides)
            ),
            card_state_snapshot=snapshot,
            unsplit_target_identities=unsplit_identities,
        )
        if reason := custom_definition_bundle_block_reason(
            replace(enriched, card_state_snapshot=preview.card_state_snapshot),
            bundle_index,
        ):
            raise ValueError(reason)
        return enriched

    def prepare_add_previews(
        self,
        raw_terms: str,
        max_terms_per_command: int,
    ) -> tuple[SelectiveAddPreview | DictionaryMatchConfirmation, ...]:
        """Validate and prepare one independently reviewable preview per input line."""

        terms = parse_term_batch(raw_terms, max_terms_per_command)
        return tuple(self.prepare_add_preview(term) for term in terms)
