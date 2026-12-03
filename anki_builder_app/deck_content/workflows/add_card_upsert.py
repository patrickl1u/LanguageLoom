"""Anki persistence and positioning for generated add-card candidates."""

from __future__ import annotations

import html
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.candidate_helpers import (
    TAG_HAS_ALT_FORMS,
    join_alt_forms,
    merge_unique_forms,
    split_alt_forms,
)
from anki_builder_app.deck_content.models import (
    AltFormPatch,
    CardPositioningResult,
    CreatedNoteReceipt,
    GeneratedNoteCandidate,
    UpsertSummary,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationSyncCoordinator,
    MutationIdentity,
    MutationWriteGuard,
    armed_mutation,
    no_change_mutation,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    build_note_cards_postcondition,
)
from anki_builder_app.deck_content.positioning import (
    CardPositionTarget,
    NewCardPositioningService,
)
from anki_builder_app.deck_content.schema import note_key_etymology, legacy_note_key
from anki_builder_app.deck_content.sense_split import (
    canonical_note_key_identity,
    equivalent_sense_note_keys,
    is_strict_sense_key,
    matching_note_keys,
    strict_sibling_keys,
    split_family_base_key,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.languages import LanguagePack
from anki_builder_app.libs.anki_connect import AnkiNoteRepository, ExistingNote

from .add_card_models import AddedCandidate, CandidateResult
from .dictionary_card_families import (
    DictionaryFamilyConflictError,
    FAMILY_CONFLICT_MESSAGE,
)
from .add_card_undo import build_add_undo_receipt
from .note_lookup import find_canonical_notes
from .note_state import NoteEditState
from .existing_note_lookup import find_existing_note_families
from .selective_add_models import SelectiveCardState, SelectiveCardStateSnapshot
from .selective_card_state import (
    ensure_unique_note_key_identities,
    validate_card_state_snapshot,
)


def resolve_existing_note_for_keys(
    existing_index: Mapping[str, ExistingNote],
    keys: Iterable[str],
    *,
    requested_note_key: str,
) -> ExistingNote | None:
    """Resolve one persisted note across equivalent keys or reject ambiguity."""

    matches: dict[int, ExistingNote] = {}
    requested_keys = tuple(dict.fromkeys((*keys, requested_note_key)))
    for key in matching_note_keys(existing_index, requested_keys):
        existing = existing_index.get(key)
        if existing is not None:
            matches.setdefault(existing.note_id, existing)
    if len(matches) > 1:
        raise AnkiConflictError(
            "multiple existing Anki notes match equivalent note keys for "
            f"{requested_note_key!r}; resolve the duplicate notes before retrying"
        )
    return next(iter(matches.values()), None)


def pinned_recreation_note_key(
    snapshot: SelectiveCardStateSnapshot | None,
    *,
    requested_note_key: str,
    existing: ExistingNote,
) -> str:
    """Authorize one requested key for the exact previewed no-card note."""

    if snapshot is None:
        raise AnkiConflictError("card recreation requires an exact preview snapshot")
    requested_identity = canonical_note_key_identity(requested_note_key)
    matches = tuple(
        entry
        for entry in (*snapshot.split_cards, *snapshot.unsplit_cards)
        if entry.is_target
        and entry.card_state is SelectiveCardState.EXISTING_NO_CARDS
        and entry.note_id == existing.note_id
        and canonical_note_key_identity(entry.note_key) == requested_identity
    )
    if len(matches) != 1:
        raise AnkiConflictError(
            "card recreation target does not match the pinned preview"
        )
    return requested_note_key


def ensure_candidate_note_key_parity(
    candidates: Iterable[GeneratedNoteCandidate],
    card_template: CardTemplate,
) -> None:
    """Require the lookup identity to equal the template field being persisted."""

    for candidate in candidates:
        rendered_note_key = card_template.candidate_note_key(candidate.fields)
        if rendered_note_key != candidate.note_key:
            raise AnkiConflictError(
                "generated candidate note identity does not match its rendered "
                f"{card_template.note_key_field} field; reload and try again"
            )


def _patch_alt_forms_on_notes(
    repository: AnkiNoteRepository,
    candidate: AltFormPatch,
    canonical_label: str | None,
    notes: list[NoteEditState],
    card_template: CardTemplate,
) -> tuple[int, list[str]]:
    alt_forms_field = card_template.alt_forms_field
    if not alt_forms_field:
        return 0, []
    updated = 0
    messages: list[str] = []
    variant_form = html.escape(candidate.term)
    for state in notes:
        current_forms = split_alt_forms(
            card_template.field_value(state.fields, alt_forms_field)
        )
        if variant_form in current_forms:
            continue
        current_forms.append(variant_form)
        fields = {alt_forms_field: join_alt_forms(current_forms)}
        state.revision = repository.update_note_fields_after_revision_check(
            state.note_id,
            fields,
            expected_revision=state.revision,
        )
        state.fields.update(fields)
        state.revision = repository.add_tags_if_revision(
            state.note_id,
            [TAG_HAS_ALT_FORMS],
            expected_revision=state.revision,
        )
        messages.append(
            f"patched {alt_forms_field} on {canonical_label} ← {candidate.term}"
        )
        updated += 1
    return updated, messages


def _resolve_alt_form_patch_notes(
    repository: AnkiNoteRepository,
    candidate: AltFormPatch,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
) -> tuple[str | None, list[NoteEditState]]:
    canonical_label, canonical_notes = find_canonical_notes(
        candidate.canonical_candidates,
        repository=repository,
        card_template=card_template,
        language_pack=language_pack,
    )
    if canonical_notes:
        return canonical_label, canonical_notes
    raise AnkiConflictError(
        f"canonical note for {candidate.term!r} changed while the card was "
        "prepared; retry the add"
    )


@dataclass(frozen=True, slots=True)
class _PersistedAltFormPatch:
    updated: int
    messages: tuple[str, ...]
    written_notes: tuple[NoteEditState, ...]


@dataclass(frozen=True, slots=True)
class _AltFormPatchPlan:
    expected_note_ids_by_candidate: dict[int, frozenset[int]]
    note_keys_by_id: dict[int, str]
    managed_fields_by_id: dict[int, dict[str, str]]
    recreation_note_keys: dict[int, str]


def _plan_alt_form_patches(
    repository: AnkiNoteRepository,
    candidates: Iterable[AltFormPatch],
    *,
    existing_index: Mapping[str, ExistingNote],
    expected_card_state_snapshot: SelectiveCardStateSnapshot | None,
    recreate_missing_cards: bool,
    language_pack: LanguagePack,
    card_template: CardTemplate,
) -> _AltFormPatchPlan:
    patches = tuple(candidates)
    if not patches:
        return _AltFormPatchPlan({}, {}, {}, {})
    alt_forms_field = card_template.alt_forms_field
    if not alt_forms_field:
        raise AnkiConflictError(
            "alternate-form updates require a managed AltForms field"
        )

    indexed_by_id: dict[int, tuple[str, ExistingNote]] = {}
    for note_key, existing in existing_index.items():
        previous = indexed_by_id.get(existing.note_id)
        if previous is not None and previous[0] != note_key:
            raise AnkiConflictError(
                "alternate-form target identity is ambiguous; reload and try again"
            )
        indexed_by_id[existing.note_id] = (note_key, existing)

    expected_by_candidate: dict[int, frozenset[int]] = {}
    note_keys_by_id: dict[int, str] = {}
    initial_alt_forms_by_id: dict[int, str] = {}
    planned_alt_forms_by_id: dict[int, str] = {}
    recreation_note_keys: dict[int, str] = {}
    for candidate in patches:
        _canonical_label, canonical_notes = _resolve_alt_form_patch_notes(
            repository,
            candidate,
            language_pack=language_pack,
            card_template=card_template,
        )
        canonical_index = find_existing_note_families(
            repository,
            (state.note_key for state in canonical_notes),
        )
        for note_key, existing in canonical_index.items():
            previous = indexed_by_id.get(existing.note_id)
            if previous is not None and previous[0] != note_key:
                raise AnkiConflictError(
                    "alternate-form target identity is ambiguous; reload and try again"
                )
            indexed_by_id[existing.note_id] = (note_key, existing)
        note_ids = tuple(state.note_id for state in canonical_notes)
        if len(note_ids) != len(set(note_ids)):
            raise AnkiConflictError(
                "alternate-form target identity is ambiguous; reload and try again"
            )
        expected_by_candidate[id(candidate)] = frozenset(note_ids)
        variant_form = html.escape(candidate.term)
        for state in canonical_notes:
            indexed = indexed_by_id.get(state.note_id)
            if (
                indexed is None
                or not state.note_key.strip()
                or canonical_note_key_identity(indexed[0])
                != canonical_note_key_identity(state.note_key)
            ):
                raise AnkiConflictError(
                    "alternate-form target changed after preview; reload and try again"
                )
            indexed_note_key, existing = indexed
            previous_note_key = note_keys_by_id.setdefault(
                state.note_id,
                indexed_note_key,
            )
            if canonical_note_key_identity(previous_note_key) != (
                canonical_note_key_identity(indexed_note_key)
            ):
                raise AnkiConflictError(
                    "alternate-form target identity is ambiguous; reload and try again"
                )

            current_alt_forms = card_template.field_value(
                state.fields,
                alt_forms_field,
            )
            previous_initial = initial_alt_forms_by_id.setdefault(
                state.note_id,
                current_alt_forms,
            )
            if previous_initial != current_alt_forms:
                raise AnkiConflictError(
                    "alternate-form target changed while the card was prepared; "
                    "reload and try again"
                )
            planned_forms = split_alt_forms(
                planned_alt_forms_by_id.get(state.note_id, current_alt_forms)
            )
            if variant_form not in planned_forms:
                planned_forms.append(variant_form)
            planned_alt_forms_by_id[state.note_id] = join_alt_forms(planned_forms)

            if existing.card_ids:
                continue
            if not recreate_missing_cards:
                raise AnkiConflictError(
                    f"canonical target for {candidate.term!r} has an existing note "
                    "but no cards; use Recreate Card to generate cards in place"
                )
            recreation_note_key = pinned_recreation_note_key(
                expected_card_state_snapshot,
                requested_note_key=indexed_note_key,
                existing=existing,
            )
            prior_recreation_key = recreation_note_keys.setdefault(
                state.note_id,
                recreation_note_key,
            )
            if canonical_note_key_identity(prior_recreation_key) != (
                canonical_note_key_identity(recreation_note_key)
            ):
                raise AnkiConflictError(
                    "alternate-form recreation target is ambiguous; reload and try again"
                )

    return _AltFormPatchPlan(
        expected_note_ids_by_candidate=expected_by_candidate,
        note_keys_by_id=note_keys_by_id,
        managed_fields_by_id={
            note_id: {alt_forms_field: alt_forms}
            for note_id, alt_forms in planned_alt_forms_by_id.items()
        },
        recreation_note_keys=recreation_note_keys,
    )


def _persist_alt_form_patch(
    repository: AnkiNoteRepository,
    candidate: AltFormPatch,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    mutation_guard: MutationWriteGuard | None = None,
    expected_note_ids: frozenset[int] | None = None,
) -> _PersistedAltFormPatch:
    resolve_notes = partial(
        _resolve_alt_form_patch_notes,
        repository,
        candidate,
        language_pack=language_pack,
        card_template=card_template,
    )

    if mutation_guard is None:
        canonical_label, canonical_notes = resolve_notes()
    else:
        canonical_label, canonical_notes = mutation_guard.run(resolve_notes)
    resolved_note_ids = tuple(state.note_id for state in canonical_notes)
    if (
        len(resolved_note_ids) != len(set(resolved_note_ids))
        or expected_note_ids is not None
        and frozenset(resolved_note_ids) != expected_note_ids
    ):
        raise AnkiConflictError(
            f"canonical note for {candidate.term!r} changed while the card was "
            "prepared; retry the add"
        )

    alt_forms_field = card_template.alt_forms_field
    variant_form = html.escape(candidate.term)
    notes_to_patch = [
        state
        for state in canonical_notes
        if alt_forms_field
        and variant_form
        not in split_alt_forms(
            card_template.field_value(state.fields, alt_forms_field)
        )
    ]

    def validate_revisions() -> None:
        for state in notes_to_patch:
            repository.ensure_note_revision(state.note_id, state.revision)

    if mutation_guard is None:
        validate_revisions()
        updated, messages = _patch_alt_forms_on_notes(
            repository,
            candidate,
            canonical_label,
            notes_to_patch,
            card_template,
        )
    else:
        mutation_guard.run(validate_revisions)
        updated, messages = mutation_guard.run(
            lambda: _patch_alt_forms_on_notes(
                repository,
                candidate,
                canonical_label,
                notes_to_patch,
                card_template,
            ),
            may_write=bool(notes_to_patch),
        )
    return _PersistedAltFormPatch(
        updated=updated,
        messages=tuple(messages),
        written_notes=tuple(notes_to_patch),
    )


def store_candidate_media(
    repository: AnkiNoteRepository,
    candidate: GeneratedNoteCandidate,
    stored_media: set[str],
) -> None:
    for asset in candidate.media:
        if asset.filename in stored_media:
            continue
        repository.store_media_file(asset)
        stored_media.add(asset.filename)


def _existing_alt_forms(
    repository: AnkiNoteRepository,
    note_id: int,
    card_template: CardTemplate,
) -> str:
    if not card_template.alt_forms_field:
        return ""
    return repository.note_field_value(note_id, card_template.alt_forms_field)


def _merge_candidate_alt_forms(
    candidate: GeneratedNoteCandidate,
    existing_alt: str,
    card_template: CardTemplate,
) -> None:
    alt_forms_field = card_template.alt_forms_field
    if not alt_forms_field:
        return
    existing_forms = split_alt_forms(existing_alt)
    new_forms = split_alt_forms(
        card_template.field_value(candidate.fields, alt_forms_field)
    )
    primary_field = card_template.edit_state_fields.primary
    card_primary = html.unescape(
        card_template.field_value(candidate.fields, primary_field)
    )
    card_primary = card_primary or candidate.term
    escaped_term = html.escape(candidate.term)
    if (
        candidate.term != card_primary
        and escaped_term not in existing_forms
        and escaped_term not in new_forms
    ):
        new_forms = [escaped_term] + new_forms
    candidate.fields[alt_forms_field] = join_alt_forms(
        merge_unique_forms(existing_forms, new_forms)
    )


def _safe_print(message: str) -> None:
    """Print diagnostic text without failing on narrow Windows console encodings."""

    try:
        print(message)
    except UnicodeEncodeError:
        print(message.encode("ascii", errors="backslashreplace").decode("ascii"))


def prepare_existing_candidate(
    repository: AnkiNoteRepository,
    existing: ExistingNote,
    candidate: GeneratedNoteCandidate,
    card_template: CardTemplate,
) -> None:
    """Resolve and merge existing note fields before the first write is armed."""

    _merge_candidate_alt_forms(
        candidate,
        _existing_alt_forms(repository, existing.note_id, card_template),
        card_template,
    )


def update_existing_candidate(
    repository: AnkiNoteRepository,
    existing: ExistingNote,
    candidate: GeneratedNoteCandidate,
    card_template: CardTemplate,
) -> str:
    """Persist one existing candidate after read-only preparation completed."""

    if card_template.alt_forms_field:
        alt_forms = card_template.field_value(
            candidate.fields, card_template.alt_forms_field
        )
        _safe_print(
            f"  [upsert] updating {candidate.summary_label} {card_template.alt_forms_field}={alt_forms!r}"
        )
    else:
        _safe_print(f"  [upsert] updating {candidate.summary_label}")
    repository.update_note_fields(existing.note_id, candidate.fields)
    repository.add_tags(existing.note_id, candidate.tags)
    repository.change_deck(existing.card_ids)
    return f"updated/moved {candidate.summary_label} ({candidate.summary_detail})"


def filter_addable_candidates(
    repository: AnkiNoteRepository,
    add_candidates: list[GeneratedNoteCandidate],
    messages: list[str],
) -> tuple[list[dict[str, Any]], list[GeneratedNoteCandidate], int]:
    payloads = [
        repository.build_add_note_payload(candidate.fields, candidate.tags)
        for candidate in add_candidates
    ]
    can_add = repository.can_add_notes(payloads)
    final_payloads: list[dict[str, Any]] = []
    final_candidates: list[GeneratedNoteCandidate] = []
    rejected = 0
    for candidate, payload, ok in zip(add_candidates, payloads, can_add, strict=True):
        if ok:
            final_payloads.append(payload)
            final_candidates.append(candidate)
            continue
        rejected += 1
        messages.append(
            f"rejected {candidate.summary_label} ({candidate.summary_detail})"
        )
    return final_payloads, final_candidates, rejected


def add_new_candidates(
    repository: AnkiNoteRepository,
    payloads: list[dict[str, Any]],
    candidates: list[GeneratedNoteCandidate],
    messages: list[str],
    *,
    baseline_note_index: dict[str, ExistingNote] | None = None,
) -> tuple[int, int, list[AddedCandidate]]:
    added = 0
    rejected = 0
    created: list[AddedCandidate] = []
    new_ids = repository.add_notes(
        payloads,
        baseline_note_index=baseline_note_index,
    )
    for candidate, note_id in zip(candidates, new_ids, strict=True):
        if note_id is None:
            rejected += 1
            messages.append(
                f"failed {candidate.summary_label} ({candidate.summary_detail})"
            )
            continue
        added += 1
        card_ids = tuple(repository.note_card_ids(note_id))
        created.append(
            AddedCandidate(
                candidate=candidate,
                note_id=note_id,
                card_ids=card_ids,
                revision=repository.note_revision(note_id),
            )
        )
        messages.append(f"added {candidate.summary_label} ({candidate.summary_detail})")
    return added, rejected, created


def candidate_position_target(
    candidate: GeneratedNoteCandidate, card_ids: tuple[int, ...] | list[int]
) -> CardPositionTarget:
    return CardPositionTarget(
        card_ids=tuple(card_ids),
        label=candidate.summary_label,
        fields=candidate.fields,
        fallback_terms=tuple(
            term for term in (candidate.term, candidate.display_label) if term
        ),
    )


def upsert_candidate_results(
    parsed_terms: list[str],
    candidates: list[CandidateResult],
    *,
    repository: AnkiNoteRepository,
    card_template: CardTemplate,
    positioning_service: NewCardPositioningService,
    language_pack: LanguagePack,
    mutation_identity: MutationIdentity,
    sync_coordinator: MutationSyncCoordinator,
    expected_card_state_snapshot: SelectiveCardStateSnapshot | None = None,
    recreate_missing_cards: bool = False,
) -> UpsertSummary:
    """Persist already-built candidate results through the shared add rules."""

    if expected_card_state_snapshot is not None:
        if expected_card_state_snapshot.family_conflicts:
            raise DictionaryFamilyConflictError(FAMILY_CONFLICT_MESSAGE)
        candidates = [
            replace(
                candidate,
                note_key=expected_card_state_snapshot.persisted_note_key(candidate.note_key),
                fields={
                    **candidate.fields,
                    card_template.note_key_field:
                    expected_card_state_snapshot.persisted_note_key(candidate.note_key),
                },
            )
            if isinstance(candidate, GeneratedNoteCandidate) else candidate
            for candidate in candidates
        ]
    generated_candidates = tuple(
        candidate
        for candidate in candidates
        if isinstance(candidate, GeneratedNoteCandidate)
    )
    ensure_candidate_note_key_parity(generated_candidates, card_template)
    ensure_unique_note_key_identities(
        (candidate.note_key for candidate in generated_candidates),
        context="generated candidates",
    )
    pre_sync = sync_coordinator.preflight(repository)
    repository.ensure_ready()
    existing_index = find_existing_note_families(
        repository,
        (candidate.note_key for candidate in generated_candidates),
        snapshot=expected_card_state_snapshot,
    )
    if expected_card_state_snapshot is not None:
        validate_card_state_snapshot(
            repository,
            existing_index,
            expected_card_state_snapshot,
        )
    else:
        stored_bases = {
            canonical_note_key_identity(split_family_base_key(key)) for key in existing_index
        }
        if any(
            note_key_etymology(candidate.note_key)
            and canonical_note_key_identity(split_family_base_key(candidate.note_key)) not in stored_bases
            and canonical_note_key_identity(legacy_note_key(split_family_base_key(candidate.note_key))) in stored_bases
            for candidate in generated_candidates
        ):
            raise DictionaryFamilyConflictError(FAMILY_CONFLICT_MESSAGE)
    split_conflicts = tuple(
        candidate
        for candidate in candidates
        if isinstance(candidate, GeneratedNoteCandidate)
        and not is_strict_sense_key(candidate.note_key)
        and strict_sibling_keys(existing_index, candidate.note_key)
    )
    if split_conflicts:
        labels = ", ".join(
            dict.fromkeys(candidate.summary_label for candidate in split_conflicts)
        )
        raise ValueError(
            f"cannot add {labels} as unsplit because sense-split cards already exist; "
            "open a single-term selective preview and use Choose Senses"
        )
    existing_candidates = {
        candidate.note_key: resolve_existing_note_for_keys(
            existing_index,
            equivalent_sense_note_keys(candidate.note_key),
            requested_note_key=candidate.note_key,
        )
        for candidate in candidates
        if isinstance(candidate, GeneratedNoteCandidate)
    }
    cardless_candidates = tuple(
        candidate
        for candidate in generated_candidates
        if (existing := existing_candidates.get(candidate.note_key)) is not None
        and not existing.card_ids
    )
    if cardless_candidates and not recreate_missing_cards:
        labels = ", ".join(
            dict.fromkeys(candidate.summary_label for candidate in cardless_candidates)
        )
        raise AnkiConflictError(
            f"{labels} has an existing note but no cards; use Recreate Card "
            "to generate cards in place"
        )
    recreation_note_keys: dict[str, str] = {}
    if cardless_candidates:
        for candidate in cardless_candidates:
            existing = existing_candidates[candidate.note_key]
            assert existing is not None
            recreation_note_keys[candidate.note_key] = pinned_recreation_note_key(
                expected_card_state_snapshot,
                requested_note_key=candidate.note_key,
                existing=existing,
            )
    alt_form_plan = _plan_alt_form_patches(
        repository,
        (
            candidate
            for candidate in candidates
            if isinstance(candidate, AltFormPatch)
        ),
        existing_index=existing_index,
        expected_card_state_snapshot=expected_card_state_snapshot,
        recreate_missing_cards=recreate_missing_cards,
        language_pack=language_pack,
        card_template=card_template,
    )
    started_mutation = armed_mutation(mutation_identity, pre_sync=pre_sync)
    mutation_guard = MutationWriteGuard(
        sync_coordinator,
        repository,
        started_mutation,
    )
    added = 0
    updated = 0
    rejected = 0
    messages: list[str] = []
    positioning_results: list[CardPositioningResult] = []
    stored_media: set[str] = set()
    add_candidates: list[GeneratedNoteCandidate] = []
    written_note_targets: dict[int, tuple[str, bool, dict[str, str]]] = {}
    expected_deck_names: dict[int, str | None] = {}
    written_patch_note_ids: set[int] = set()
    recreated_note_ids: set[int] = set()

    def record_written_note_target(
        note_id: int,
        note_key: str,
        cards_required: bool,
        managed_fields: Mapping[str, str],
        *,
        expected_deck_name: str | None,
    ) -> None:
        previous = written_note_targets.get(note_id)
        merged_fields = dict(previous[2]) if previous is not None else {}
        merged_fields.update(managed_fields)
        final_note_key = note_key
        if (
            previous is not None
            and card_template.note_key_field not in managed_fields
        ):
            # AltForm-only writes and card recreation do not change NoteKey.
            # Preserve a stronger identity recorded by a same-note generated
            # update instead of restoring the pre-write lookup alias.
            final_note_key = previous[0]
        written_note_targets[note_id] = (
            final_note_key,
            cards_required or (previous[1] if previous is not None else False),
            merged_fields,
        )
        previous_deck = expected_deck_names.get(note_id)
        # A field-only AltForm patch leaves its deck unconstrained. Any same-note
        # update or recreation actually moves cards, so that stronger proof wins.
        expected_deck_names[note_id] = previous_deck or expected_deck_name

    for result in candidates:
        if isinstance(result, AltFormPatch):
            persisted_patch = _persist_alt_form_patch(
                repository,
                result,
                language_pack=language_pack,
                card_template=card_template,
                mutation_guard=mutation_guard,
                expected_note_ids=(
                    alt_form_plan.expected_note_ids_by_candidate[id(result)]
                ),
            )
            updated += persisted_patch.updated
            messages.extend(persisted_patch.messages)
            alt_forms_field = card_template.alt_forms_field
            if not alt_forms_field:
                raise AnkiConflictError(
                    "alternate-form update lost its managed field configuration"
                )
            for state in persisted_patch.written_notes:
                written_patch_note_ids.add(state.note_id)
                record_written_note_target(
                    state.note_id,
                    alt_form_plan.note_keys_by_id[state.note_id],
                    True,
                    {
                        alt_forms_field: card_template.field_value(
                            state.fields,
                            alt_forms_field,
                        )
                    },
                    expected_deck_name=None,
                )
            continue
        candidate = result

        existing = existing_candidates[candidate.note_key]
        if existing is not None:
            mutation_guard.run(
                partial(
                    prepare_existing_candidate,
                    repository,
                    existing,
                    candidate,
                    card_template,
                )
            )
        mutation_guard.run(
            partial(
                store_candidate_media,
                repository,
                candidate,
                stored_media,
            ),
            may_write=any(
                asset.filename not in stored_media for asset in candidate.media
            ),
        )
        if existing is not None:
            updated += 1
            messages.append(
                mutation_guard.run(
                    partial(
                        update_existing_candidate,
                        repository, existing, candidate, card_template
                    ),
                    may_write=True,
                )
            )
            card_ids = tuple(existing.card_ids)
            if not card_ids:
                card_ids = tuple(
                    mutation_guard.run(
                        partial(
                            repository.ensure_note_cards,
                            existing.note_id,
                            recreation_note_keys[candidate.note_key],
                        ),
                        may_write=True,
                    )
                )
                messages.append(
                    f"recreated card for {candidate.summary_label} "
                    f"({candidate.summary_detail})"
                )
                recreated_note_ids.add(existing.note_id)
            positioning_batch = mutation_guard.run(
                partial(
                    positioning_service.move_to_position,
                    candidate_position_target(candidate, card_ids),
                    position=0,
                    action="re-added",
                    reason="re-added unstudied card",
                ),
                may_write=True,
            )
            positioning_results.extend(positioning_batch.results)
            record_written_note_target(
                existing.note_id,
                candidate.note_key,
                True,
                candidate.fields,
                expected_deck_name=repository.profile.deck_name,
            )
            continue

        add_candidates.append(candidate)

    for note_id, recreation_note_key in sorted(
        alt_form_plan.recreation_note_keys.items()
    ):
        if note_id not in recreated_note_ids:
            mutation_guard.run(
                partial(
                    repository.ensure_note_cards,
                    note_id,
                    recreation_note_key,
                ),
                may_write=True,
            )
            messages.append("recreated card for alternate-form canonical target")
            recreated_note_ids.add(note_id)
            if note_id not in written_patch_note_ids:
                updated += 1
        written_patch_note_ids.add(note_id)
        record_written_note_target(
            note_id,
            alt_form_plan.note_keys_by_id[note_id],
            True,
            (
                {}
                if note_id in written_note_targets
                else alt_form_plan.managed_fields_by_id[note_id]
            ),
            expected_deck_name=repository.profile.deck_name,
        )

    final_payloads, final_candidates, rejected_count = mutation_guard.run(
        lambda: filter_addable_candidates(
            repository,
            add_candidates,
            messages,
        )
    )
    rejected += rejected_count
    added_count, rejected_count, created_candidates = (
        mutation_guard.run(
            lambda: add_new_candidates(
                repository,
                final_payloads,
                final_candidates,
                messages,
                baseline_note_index=existing_index,
            ),
            may_write=True,
        )
        if final_payloads
        else (0, 0, [])
    )
    added += added_count
    rejected += rejected_count
    positioning_batch = mutation_guard.run(
        lambda: positioning_service.position_by_frequency(
            [
                candidate_position_target(created.candidate, created.card_ids)
                for created in created_candidates
            ],
            action="added",
        ),
        may_write=bool(created_candidates),
    )
    positioning_results.extend(positioning_batch.results)
    for created in created_candidates:
        record_written_note_target(
            created.note_id,
            created.candidate.note_key,
            True,
            created.candidate.fields,
            expected_deck_name=repository.profile.deck_name,
        )
    summary = UpsertSummary(
        parsed_terms=parsed_terms,
        total_candidates=len(candidates),
        added=added,
        updated=updated,
        rejected=rejected,
        candidates=candidates,
        messages=messages,
        positioning_results=positioning_results,
        mutation=(
            mutation_guard.mutation
            if mutation_guard.write_started
            else no_change_mutation(mutation_identity, pre_sync=pre_sync)
        ),
        undo_receipt=build_add_undo_receipt(
            profile_id=repository.profile.profile_id,
            created_notes=tuple(
                CreatedNoteReceipt(
                    note_id=created.note_id,
                    card_ids=created.card_ids,
                    label=created.candidate.summary_label,
                    revision=created.revision,
                )
                for created in created_candidates
            ),
            positioning_batch=positioning_batch,
            updated_count=updated,
        ),
    )
    postcondition = (
        mutation_guard.run(
            lambda: build_note_cards_postcondition(
                repository.profile,
                note_key_field=card_template.note_key_field,
                targets=(
                    (note_id, note_key, cards_required, managed_fields)
                    for note_id, (
                        note_key,
                        cards_required,
                        managed_fields,
                    ) in written_note_targets.items()
                ),
                expected_deck_names=expected_deck_names,
            )
        )
        if written_note_targets
        else None
    )
    summary.mutation = sync_coordinator.complete(
        repository,
        summary.mutation,
        postcondition=postcondition,
    )
    return summary
