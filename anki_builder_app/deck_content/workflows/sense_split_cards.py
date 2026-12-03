"""Persistence workflow for reviewed sense-split cards."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
    normalize_definition_override,
    normalize_definition_overrides,
)
from anki_builder_app.content.images import ImageMapRepository, build_image_field
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
)
from anki_builder_app.deck_content.candidate_helpers import (
    TAG_BASE,
    TAG_DISCORD_GUILD_PREFIX,
    TAG_DISCORD_USER_PREFIX,
    TAG_HAS_ALT_FORMS,
    TAG_HAS_SENTENCE_AUDIO,
    TAG_POS_PREFIX,
    join_alt_forms,
    merge_unique_forms,
    prepare_media_assets,
    split_alt_forms,
)
from anki_builder_app.deck_content.auto_split_mutation_journal import (
    AutoSplitMutationEntrypoint,
    AutoSplitMutationJournal,
    AutoSplitMutationPhase,
    auto_split_operation_tag,
    terminal_auto_split_mutation_receipt,
)
from anki_builder_app.deck_content.models import (
    AltFormPatch,
    CardPositioningResult,
    CreatedNoteReceipt,
    GeneratedNoteCandidate,
    QueuePositioningBatch,
    UpsertSummary,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    MutationSyncCoordinator,
    MutationIdentity,
    MutationResult,
    MutationWriteGuard,
    armed_mutation,
    no_change_mutation,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    build_note_cards_postcondition,
)
from anki_builder_app.deck_content.positioning import (
    NewCardPositioningService,
    NewCardPositioningServiceFactory,
)
from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.schema import note_key_etymology
from anki_builder_app.deck_content.sense_split import (
    canonical_note_key_identity,
    equivalent_base_note_keys,
    equivalent_sense_note_keys,
    is_strict_sense_key,
    matching_note_keys,
    split_family_base_key,
    strict_sibling_keys,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.add_card_candidates import (
    build_candidate_tags,
    render_candidate_fields,
    synthesize_candidate_sentence_audio,
    synthesize_candidate_word_audio,
)
from anki_builder_app.deck_content.workflows.add_card_models import AddedCandidate
from anki_builder_app.deck_content.workflows.add_card_upsert import (
    add_new_candidates,
    candidate_position_target,
    ensure_candidate_note_key_parity,
    filter_addable_candidates,
    pinned_recreation_note_key,
    prepare_existing_candidate,
    resolve_existing_note_for_keys,
    store_candidate_media,
    update_existing_candidate,
)
from anki_builder_app.deck_content.workflows.add_card_undo import build_add_undo_receipt
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
    require_resolved_auto_split_dispositions,
    require_unique_auto_split_examples,
    validate_auto_split_dispositions,
)
from anki_builder_app.deck_content.workflows.edit_definition import (
    definition_override_definitions,
)
from anki_builder_app.deck_content.workflows.existing_note_lookup import (
    find_existing_note_families,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    selective_option_note_keys,
    selective_part_of_speech_key,
    validated_option_pronunciation,
    validated_sense_pronunciations,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    definition_lookup_example,
    definition_lookup_source_url,
    preview_part_of_speech,
    selected_preview_pronunciation,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    ensure_unique_note_key_identities,
    validate_card_state_snapshot,
)
from anki_builder_app.languages import LanguagePack
from anki_builder_app.libs.anki_connect import AnkiNoteRepository, ExistingNote
from anki_builder_app.study_profiles.models import StudyProfile


SENSE_SPLIT_TAG = "sense-split"
SENSE_SPLIT_SUSPENDED_TAG = "sense-split-suspended"
SENSE_SPLIT_UNRESOLVED_TAG = "sense-split-unresolved"
SENSE_SPLIT_NEEDS_CORPUS_TAG = "sense-split-needs-corpus"
SENSE_SPLIT_REVIEW_NEEDED_TAG = "sense-split-review-needed"
SENSE_SPLIT_REASON_TAG_PREFIX = "sense-auto-split-reason::"
_AUTO_SPLIT_OPERATION_TAG_PREFIX = "sense_split_operation::"
_MANAGED_SPLIT_TAGS = frozenset(
    (
        *TAG_BASE,
        TAG_HAS_ALT_FORMS,
        TAG_HAS_SENTENCE_AUDIO,
        SENSE_SPLIT_TAG,
    )
)
_MANAGED_SPLIT_TAG_PREFIXES = (
    TAG_POS_PREFIX,
    TAG_DISCORD_USER_PREFIX,
    TAG_DISCORD_GUILD_PREFIX,
    "date::",
    "sense-split-",
    SENSE_SPLIT_REASON_TAG_PREFIX,
    _AUTO_SPLIT_OPERATION_TAG_PREFIX,
)


def _is_managed_split_tag(tag: str) -> bool:
    return tag in _MANAGED_SPLIT_TAGS or tag.startswith(_MANAGED_SPLIT_TAG_PREFIXES)


class AutoSplitRecoveryRequiredError(MutationRecoveryRequiredError):
    """Raised when a family mutation could not prove exact compensation."""

    def __init__(self, mutation: MutationResult | object = None) -> None:
        super().__init__(
            mutation if isinstance(mutation, MutationResult) else None,
            message=(
                "Auto-Split requires recovery because changes were saved or may "
                "have committed before the operation failed. Do not retry this "
                "confirmation; ask an administrator to inspect the recorded "
                "mutation and pending synchronization."
            ),
        )


class AutoSplitCompensatedError(RuntimeError):
    """Safe retryable failure after exact family compensation completed."""

    retryable = True

    def __init__(self) -> None:
        super().__init__(
            "Auto-Split did not commit any cards; exact family compensation "
            "completed. Generated media may remain cached. Review the current "
            "preview and retry."
        )


@dataclass(frozen=True)
class SplitCandidateBuild:
    """Built split candidate plus its unsplit base key."""

    candidate: GeneratedNoteCandidate
    base_note_key: str
    option_id: str


@dataclass(frozen=True, slots=True)
class _AutoSplitNoteSnapshot:
    fields: dict[str, str]
    tags: tuple[str, ...]
    card_ids: tuple[int, ...]


def _created_note_receipts(
    created_candidates: list[AddedCandidate],
) -> tuple[CreatedNoteReceipt, ...]:
    return tuple(
        CreatedNoteReceipt(
            note_id=created.note_id,
            card_ids=created.card_ids,
            label=created.candidate.summary_label,
            revision=created.revision,
        )
        for created in created_candidates
    )


def _existing_note_for_keys(
    existing_index: dict[str, ExistingNote],
    keys: tuple[str, ...],
) -> ExistingNote | None:
    return resolve_existing_note_for_keys(
        existing_index,
        keys,
        requested_note_key=keys[0] if keys else "",
    )


def _ensure_unique_build_identities(
    builds: list[SplitCandidateBuild] | tuple[SplitCandidateBuild, ...],
    card_template: CardTemplate,
) -> None:
    ensure_candidate_note_key_parity(
        (build.candidate for build in builds),
        card_template,
    )
    ensure_unique_note_key_identities(
        (build.candidate.note_key for build in builds),
        context="sense-split candidates",
    )
    for build in builds:
        if canonical_note_key_identity(build.base_note_key) != (
            canonical_note_key_identity(
                split_family_base_key(build.candidate.note_key)
            )
        ):
            raise ValueError(
                "sense-split candidate identity does not match its family base; "
                "reload and try again"
            )


def _validate_rebuild_family_identities(
    existing_index: dict[str, ExistingNote],
    builds: tuple[SplitCandidateBuild, ...],
    *,
    preserve_base_note_key: str,
    preserved_note_id: int,
    source_note_key: str,
) -> None:
    """Keep rebuild families new, with explicit single legacy-sense resolution."""

    preserve_identity = canonical_note_key_identity(preserve_base_note_key)
    resolves_legacy_sense = (
        is_strict_sense_key(source_note_key)
        and not note_key_etymology(source_note_key)
        and bool(note_key_etymology(preserve_base_note_key))
        and len(builds) == 1
    )
    if resolves_legacy_sense:
        occupied = _existing_note_for_keys(
            existing_index, equivalent_sense_note_keys(builds[0].candidate.note_key),
        )
        if occupied is not None and occupied.note_id != preserved_note_id:
            raise AnkiConflictError(
                "The selected dictionary sense already has a card; choose a different sense."
            )
    bases_by_identity = {
        canonical_note_key_identity(build.base_note_key): build.base_note_key
        for build in builds
    }
    for identity, base_note_key in bases_by_identity.items():
        sibling_keys = strict_sibling_keys(existing_index, base_note_key)
        if sibling_keys and not resolves_legacy_sense:
            raise ValueError(
                "existing split siblings found; reload the current split family"
            )
        unsplit = _existing_note_for_keys(
            existing_index,
            equivalent_base_note_keys(base_note_key),
        )
        if identity == preserve_identity:
            if unsplit is None:
                unsplit = _existing_note_for_keys(existing_index, (source_note_key,))
            if unsplit is None or unsplit.note_id != preserved_note_id:
                raise ValueError(
                    "the existing unsplit card changed before confirmation"
                )
            continue
        if unsplit is not None:
            raise ValueError(
                "a different unsplit family already exists for a selected sense; "
                "reload and rebuild that card separately"
            )


def _pos_key(pos_label: str) -> str:
    return selective_part_of_speech_key(pos_label)


def _positive_id_list(payload: Mapping[str, object], field: str) -> tuple[int, ...]:
    raw = payload.get(field, [])
    if type(raw) is not list or any(
        type(value) is not int or value <= 0 for value in raw
    ):
        raise ValueError(f"Auto-Split recovery payload {field} is malformed")
    values = tuple(raw)
    if len(values) != len(set(values)):
        raise ValueError(f"Auto-Split recovery payload {field} contains duplicates")
    return values


@dataclass(frozen=True)
class SenseSplitCardWorkflow:
    """Build and persist reviewed sense-split cards."""

    profile: StudyProfile
    repository_sessions: AnkiNoteRepositorySessionFactory
    card_template: CardTemplate
    positioning_services: NewCardPositioningServiceFactory
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    image_repository: ImageMapRepository
    media_dir: Path
    mutation_identity: MutationIdentity
    app_user_id: int
    sync_coordinator: MutationSyncCoordinator
    mutation_journal: AutoSplitMutationJournal

    def _finish_summary(
        self,
        repository: AnkiNoteRepository,
        summary: UpsertSummary,
        *,
        mutation_guard: MutationWriteGuard,
        note_targets: Sequence[tuple[int, str, bool, Mapping[str, str]]] = (),
        expected_deck_names: Mapping[int, str | None] | None = None,
        expected_suspension_by_note_id: Mapping[int, bool] | None = None,
    ) -> UpsertSummary:
        postcondition = (
            mutation_guard.run(
                lambda: build_note_cards_postcondition(
                    self.profile,
                    note_key_field=self.card_template.note_key_field,
                    targets=note_targets,
                    expected_deck_names=expected_deck_names,
                    expected_suspension_by_note_id=(
                        expected_suspension_by_note_id
                    ),
                )
            )
            if note_targets
            else None
        )
        summary.mutation = self.sync_coordinator.complete(
            repository,
            summary.mutation,
            postcondition=postcondition,
        )
        return summary

    def upsert_definition_override(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: Mapping[int, str],
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ) -> UpsertSummary:
        """Write one card from an explicit user-provided definition."""

        if (
            preview.definition_override is None
            or not preview.definition_override.has_definition
        ):
            raise ValueError("enter a custom definition before adding this card")

        pronunciation = selected_preview_pronunciation(
            preview,
            self.language_pack,
            bundle_pronunciations,
        )
        candidate = self._build_definition_override_candidate(
            preview,
            preview.definition_override,
            pronunciation=pronunciation,
            user_id=user_id,
            guild_id=guild_id,
            evidence_result=preview.definition_lookup,
        )
        with self.repository_sessions.open() as repository:
            return self._upsert_single_definition_candidate(
                preview,
                candidate,
                repository=repository,
                positioning_service=self.positioning_services.create(repository),
                recreate_missing_cards=recreate_missing_cards,
            )

    def upsert_definition_lookup(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: Mapping[int, str],
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ) -> UpsertSummary:
        """Write one card from an accepted explicit definition lookup result."""

        if (
            preview.definition_lookup is None
            or not preview.definition_lookup.has_definition
        ):
            raise ValueError("lookup a definition before adding this card")

        pronunciation = selected_preview_pronunciation(
            preview,
            self.language_pack,
            bundle_pronunciations,
        )
        candidate = self._build_definition_lookup_candidate(
            preview,
            preview.definition_lookup,
            pronunciation=pronunciation,
            user_id=user_id,
            guild_id=guild_id,
        )
        with self.repository_sessions.open() as repository:
            return self._upsert_single_definition_candidate(
                preview,
                candidate,
                repository=repository,
                positioning_service=self.positioning_services.create(repository),
                recreate_missing_cards=recreate_missing_cards,
            )

    def _upsert_single_definition_candidate(
        self,
        preview: SelectiveAddPreview,
        candidate: GeneratedNoteCandidate,
        *,
        repository: AnkiNoteRepository,
        positioning_service: NewCardPositioningService,
        recreate_missing_cards: bool,
    ) -> UpsertSummary:
        """Write one manually reviewed single-card definition candidate."""

        ensure_candidate_note_key_parity((candidate,), self.card_template)
        pre_sync = self.sync_coordinator.preflight(repository)
        repository.ensure_ready()
        existing_index = find_existing_note_families(
            repository,
            (candidate.note_key,),
            snapshot=preview.card_state_snapshot,
        )
        validate_card_state_snapshot(
            repository,
            existing_index,
            preview.card_state_snapshot,
        )
        messages: list[str] = []
        positioning_results: list[CardPositioningResult] = []
        stored_media: set[str] = set()

        if not is_strict_sense_key(candidate.note_key):
            sibling_keys = strict_sibling_keys(
                existing_index.keys(), candidate.note_key
            )
            if sibling_keys:
                message = (
                    f"rejected {candidate.summary_label} ({candidate.summary_detail}): "
                    f"split siblings already exist: {', '.join(sibling_keys[:3])}"
                )
                return UpsertSummary(
                    parsed_terms=[preview.term],
                    total_candidates=1,
                    added=0,
                    updated=0,
                    rejected=1,
                    candidates=[candidate],
                    messages=[message],
                    positioning_results=[],
                    mutation=no_change_mutation(
                        self.mutation_identity,
                        pre_sync=pre_sync,
                    ),
                )

        existing = _existing_note_for_keys(
            existing_index,
            equivalent_sense_note_keys(candidate.note_key),
        )
        recreation_note_key = ""
        if existing is not None and not existing.card_ids:
            if not recreate_missing_cards:
                raise AnkiConflictError(
                    f"{candidate.summary_label} has an existing note but no cards; "
                    "use Recreate Card to generate cards in place"
                )
            recreation_note_key = pinned_recreation_note_key(
                preview.card_state_snapshot,
                requested_note_key=candidate.note_key,
                existing=existing,
            )

        started_mutation = armed_mutation(
            self.mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            repository,
            started_mutation,
        )
        if existing is not None:
            mutation_guard.run(
                lambda: prepare_existing_candidate(
                    repository,
                    existing,
                    candidate,
                    self.card_template,
                )
            )
        mutation_guard.run(
            lambda: store_candidate_media(repository, candidate, stored_media),
            may_write=bool(candidate.media),
        )

        if existing is not None:
            messages.append(
                mutation_guard.run(
                    lambda: update_existing_candidate(
                        repository, existing, candidate, self.card_template
                    ),
                    may_write=True,
                )
            )
            card_ids = tuple(existing.card_ids)
            if not card_ids:
                card_ids = tuple(
                    mutation_guard.run(
                        lambda: repository.ensure_note_cards(
                            existing.note_id,
                            recreation_note_key,
                        ),
                        may_write=True,
                    )
                )
                messages.append(
                    f"recreated card for {candidate.summary_label} "
                    f"({candidate.summary_detail})"
                )
            positioning_batch = mutation_guard.run(
                lambda: positioning_service.move_to_position(
                    candidate_position_target(candidate, card_ids),
                    position=0,
                    action="re-added",
                    reason="re-added unstudied card",
                ),
                may_write=True,
            )
            positioning_results.extend(positioning_batch.results)
            summary = UpsertSummary(
                parsed_terms=[preview.term],
                total_candidates=1,
                added=0,
                updated=1,
                rejected=0,
                candidates=[candidate],
                messages=messages,
                positioning_results=positioning_results,
                mutation=mutation_guard.mutation,
            )
            return self._finish_summary(
                repository,
                summary,
                mutation_guard=mutation_guard,
                note_targets=(
                    (existing.note_id, candidate.note_key, True, candidate.fields),
                ),
            )

        final_payloads, final_candidates, rejected = mutation_guard.run(
            lambda: filter_addable_candidates(
                repository,
                [candidate],
                messages,
            )
        )
        added = 0
        created_candidates: list[AddedCandidate] = []
        if final_payloads:
            added, add_rejected, created_candidates = mutation_guard.run(
                lambda: add_new_candidates(
                    repository,
                    final_payloads,
                    final_candidates,
                    messages,
                ),
                may_write=True,
            )
            rejected += add_rejected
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
        summary = UpsertSummary(
            parsed_terms=[preview.term],
            total_candidates=1,
            added=added,
            updated=0,
            rejected=rejected,
            candidates=[candidate],
            messages=messages,
            positioning_results=positioning_results,
            mutation=(
                mutation_guard.mutation
                if mutation_guard.write_started
                else no_change_mutation(
                    self.mutation_identity,
                    pre_sync=pre_sync,
                )
            ),
            undo_receipt=build_add_undo_receipt(
                profile_id=self.profile.profile_id,
                created_notes=_created_note_receipts(created_candidates),
                positioning_batch=positioning_batch,
                updated_count=0,
            ),
        )
        return self._finish_summary(
            repository,
            summary,
            mutation_guard=mutation_guard,
            note_targets=tuple(
                (
                    created.note_id,
                    created.candidate.note_key,
                    True,
                    created.candidate.fields,
                )
                for created in created_candidates
            ),
        )

    def upsert_split_selection(
        self,
        preview: SelectiveAddPreview,
        selected_examples: dict[str, SelectiveExampleCandidate],
        *,
        user_id: int,
        guild_id: int | None,
        definition_overrides: dict[str, DefinitionOverride] | None = None,
        sense_pronunciations: Mapping[str, str] | None = None,
        recreate_missing_cards: bool = False,
    ) -> UpsertSummary:
        """Write selected split cards after every selected sense has an example."""

        if not selected_examples:
            raise ValueError("select at least one sense before adding split cards")
        normalized_overrides = normalize_definition_overrides(
            definition_overrides or {}
        )
        pronunciations = validated_sense_pronunciations(
            preview,
            selected_examples,
            sense_pronunciations or {},
        )
        built = [
            self._build_split_candidate(
                preview,
                option_id,
                example,
                user_id=user_id,
                guild_id=guild_id,
                definition_override=normalized_overrides.get(option_id),
                pronunciation=pronunciations[option_id],
            )
            for option_id, example in selected_examples.items()
        ]

        with self.repository_sessions.open() as repository:
            return self._persist_split_selection(
                preview,
                built,
                repository=repository,
                positioning_service=self.positioning_services.create(repository),
                recreate_missing_cards=recreate_missing_cards,
            )

    def upsert_auto_split_selection(
        self,
        preview: SelectiveAddPreview,
        selected_examples: dict[str, SelectiveExampleCandidate],
        *,
        dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
        user_id: int,
        guild_id: int | None,
        definition_overrides: dict[str, DefinitionOverride] | None = None,
        sense_pronunciations: Mapping[str, str] | None = None,
    ) -> UpsertSummary:
        """Persist one explicitly confirmed active/suspended/omitted family."""

        dispositions = validate_auto_split_dispositions(
            dispositions,
            expected_option_ids=tuple(option.option_id for option in preview.options),
        )
        dispositions = require_resolved_auto_split_dispositions(dispositions)
        active_ids = {
            entry.option_id
            for entry in dispositions
            if entry.disposition is AutoSplitSenseDisposition.ACTIVE
        }
        if active_ids != set(selected_examples):
            raise ValueError(
                "active Auto-Split dispositions must exactly match selected examples"
            )
        require_unique_auto_split_examples(selected_examples)
        suspended = tuple(
            entry
            for entry in dispositions
            if entry.disposition is AutoSplitSenseDisposition.SUSPEND
        )
        if not active_ids and not suspended:
            raise ValueError("Auto-Split confirmation cannot omit every sense")
        if self.app_user_id <= 0:
            raise ValueError("Auto-Split writes require a canonical owner")
        self._ensure_auto_split_recovery_clear()

        normalized_overrides = normalize_definition_overrides(
            definition_overrides or {}
        )
        raw_pronunciations = sense_pronunciations or {}
        active_pronunciations = validated_sense_pronunciations(
            preview,
            selected_examples,
            raw_pronunciations,
        )
        entries_by_id = {entry.option_id: entry for entry in dispositions}
        builds: list[SplitCandidateBuild] = []
        suspended_option_ids: set[str] = set()
        for option in preview.options:
            entry = entries_by_id[option.option_id]
            if entry.disposition is AutoSplitSenseDisposition.OMIT:
                continue
            if entry.disposition is AutoSplitSenseDisposition.ACTIVE:
                build = self._build_split_candidate(
                    preview,
                    option.option_id,
                    selected_examples[option.option_id],
                    user_id=user_id,
                    guild_id=guild_id,
                    definition_override=normalized_overrides.get(option.option_id),
                    pronunciation=active_pronunciations[option.option_id],
                )
            else:
                suspended_option_ids.add(option.option_id)
                build = self._build_suspended_split_candidate(
                    preview,
                    option.option_id,
                    reason_code=entry.reason_code,
                    user_id=user_id,
                    guild_id=guild_id,
                    definition_override=normalized_overrides.get(option.option_id),
                    pronunciation=raw_pronunciations.get(option.option_id),
                )
            builds.append(build)

        operation_tag = auto_split_operation_tag(self.mutation_identity.operation_id)
        for build in builds:
            if operation_tag not in build.candidate.tags:
                build.candidate.tags.append(operation_tag)
        with self.repository_sessions.open() as repository:
            return self._persist_new_auto_split_family(
                preview,
                builds,
                suspended_option_ids=suspended_option_ids,
                operation_tag=operation_tag,
                app_user_id=self.app_user_id,
                repository=repository,
                positioning_service=self.positioning_services.create(repository),
            )

    def _persist_new_auto_split_family(
        self,
        preview: SelectiveAddPreview,
        builds: list[SplitCandidateBuild],
        *,
        suspended_option_ids: set[str],
        operation_tag: str,
        app_user_id: int,
        repository: AnkiNoteRepository,
        positioning_service: NewCardPositioningService,
    ) -> UpsertSummary:
        _ensure_unique_build_identities(builds, self.card_template)
        pre_sync = self.sync_coordinator.preflight(repository)
        repository.ensure_ready()
        existing_index = find_existing_note_families(
            repository,
            (
                key
                for build in builds
                for key in (build.base_note_key, build.candidate.note_key)
            ),
            snapshot=preview.card_state_snapshot,
        )
        validate_card_state_snapshot(
            repository,
            existing_index,
            preview.card_state_snapshot,
        )
        conflicts = sorted(
            {
                key
                for build in builds
                for key in (
                    *matching_note_keys(
                        existing_index,
                        equivalent_base_note_keys(build.base_note_key),
                    ),
                    *strict_sibling_keys(existing_index, build.base_note_key),
                )
            }
        )
        if conflicts:
            raise ValueError(
                "Auto-Split confirmation requires an entirely new family"
            )
        started_mutation = armed_mutation(
            self.mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            repository,
            started_mutation,
            error_factory=AutoSplitRecoveryRequiredError,
        )

        candidates = [build.candidate for build in builds]
        payloads = [
            repository.build_add_note_payload(candidate.fields, candidate.tags)
            for candidate in candidates
        ]
        can_add = repository.can_add_notes(payloads)
        if len(can_add) != len(payloads) or not all(can_add):
            raise ValueError("Anki rejected the all-or-nothing Auto-Split family preflight")
        base_snapshot: dict[str, object] = {
            "operation_tag": operation_tag,
            "candidate_note_keys": [candidate.note_key for candidate in candidates],
            "created_note_ids": [],
            "created_card_ids": [],
            "suspended_card_ids": [],
        }
        self.mutation_journal.prepare(
            operation_id=self.mutation_identity.operation_id,
            app_user_id=app_user_id,
            profile_id=self.profile.profile_id,
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload=base_snapshot,
        )
        phase = AutoSplitMutationPhase.PREPARED
        journal_payload = base_snapshot
        created: list[AddedCandidate] = []
        try:
            stored_media: set[str] = set()
            if any(candidate.media for candidate in candidates):
                mutation_guard.mark_write_started()
            for candidate in candidates:
                store_candidate_media(repository, candidate, stored_media)
            mutation_guard.mark_write_started()
            note_ids = repository.add_notes(
                payloads,
                baseline_note_index=existing_index,
            )
            if (
                len(note_ids) != len(candidates)
                or any(
                    note_id is None
                    or isinstance(note_id, bool)
                    or note_id <= 0
                    for note_id in note_ids
                )
                or len(set(note_ids)) != len(note_ids)
            ):
                raise ValueError("Anki did not create the complete Auto-Split family")
            for build, note_id in zip(builds, note_ids, strict=True):
                assert note_id is not None
                card_ids = tuple(repository.note_card_ids(note_id))
                if not card_ids:
                    raise ValueError("new Auto-Split note returned no card identity")
                created.append(
                    AddedCandidate(
                        candidate=build.candidate,
                        note_id=note_id,
                        card_ids=card_ids,
                        revision=repository.note_revision(note_id),
                    )
                )
            created_card_ids = [
                card_id for item in created for card_id in item.card_ids
            ]
            if len(created_card_ids) != len(set(created_card_ids)):
                raise ValueError("new Auto-Split cards do not have unique identities")
            snapshot = {
                **base_snapshot,
                "created_note_ids": [item.note_id for item in created],
                "created_card_ids": [
                    card_id for item in created for card_id in item.card_ids
                ],
            }
            journal_payload = snapshot
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.NOTES_CREATED,
                payload=snapshot,
            )
            phase = AutoSplitMutationPhase.NOTES_CREATED
            suspended_card_ids = tuple(
                card_id
                for build, item in zip(builds, created, strict=True)
                if build.option_id in suspended_option_ids
                for card_id in item.card_ids
            )
            repository.suspend_cards(
                list(suspended_card_ids),
                reason="sense_auto_split_content_abstention",
            )
            snapshot = {**snapshot, "suspended_card_ids": list(suspended_card_ids)}
            journal_payload = snapshot
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.SUSPENSION_VERIFIED,
                payload=snapshot,
            )
            phase = AutoSplitMutationPhase.SUSPENSION_VERIFIED
            created = self._remove_operation_tag_from_created_notes(
                repository,
                created,
                operation_tag=operation_tag,
            )
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.COMMITTED,
                payload=terminal_auto_split_mutation_receipt(
                    outcome="committed",
                    created_note_count=len(created),
                    created_card_count=sum(len(item.card_ids) for item in created),
                    suspended_card_count=len(suspended_card_ids),
                ),
            )
        except Exception as error:
            try:
                self._compensate_new_auto_split_family(
                    repository,
                    operation_tag=operation_tag,
                    phase=phase,
                    payload=journal_payload,
                    original_error=error,
                )
            except Exception as cleanup_error:
                if mutation_guard.write_started:
                    raise mutation_guard.recovery_error(
                        cleanup_error
                    ) from cleanup_error
                raise
            if mutation_guard.write_started:
                self.sync_coordinator.complete(
                    repository,
                    no_change_mutation(
                        self.mutation_identity,
                        pre_sync=pre_sync,
                    ),
                )
                raise AutoSplitCompensatedError() from error
            raise

        active_created = [
            item
            for build, item in zip(builds, created, strict=True)
            if build.option_id not in suspended_option_ids
        ]
        messages = [
            f"added {len(active_created)} active and "
            f"suspended {len(created) - len(active_created)} sense cards"
        ]
        try:
            positioning_batch = positioning_service.position_by_frequency(
                [
                    candidate_position_target(item.candidate, item.card_ids)
                    for item in active_created
                ],
                action="added",
            )
        except Exception:
            positioning_batch = QueuePositioningBatch()
            messages.append(
                "sense cards were saved, but active-card positioning was not applied"
            )
        summary = UpsertSummary(
            parsed_terms=[preview.term],
            total_candidates=len(candidates),
            added=len(created),
            updated=0,
            rejected=0,
            candidates=[*candidates],
            messages=messages,
            positioning_results=list(positioning_batch.results),
            mutation=mutation_guard.mutation,
            undo_receipt=build_add_undo_receipt(
                profile_id=self.profile.profile_id,
                created_notes=_created_note_receipts(created),
                positioning_batch=positioning_batch,
                updated_count=0,
                suspended_card_ids=tuple(
                    card_id
                    for build, item in zip(builds, created, strict=True)
                    if build.option_id in suspended_option_ids
                    for card_id in item.card_ids
                ),
            ),
            suspended=len(created) - len(active_created),
        )
        return self._finish_summary(
            repository,
            summary,
            mutation_guard=mutation_guard,
            note_targets=tuple(
                (
                    item.note_id,
                    item.candidate.note_key,
                    True,
                    item.candidate.fields,
                )
                for item in created
            ),
            expected_suspension_by_note_id={
                item.note_id: build.option_id in suspended_option_ids
                for build, item in zip(builds, created, strict=True)
            },
        )

    def _compensate_new_auto_split_family(
        self,
        repository: AnkiNoteRepository,
        *,
        operation_tag: str,
        phase: AutoSplitMutationPhase,
        payload: dict[str, object],
        original_error: Exception,
    ) -> None:
        try:
            note_ids = list(
                dict.fromkeys(
                    list(_positive_id_list(payload, "created_note_ids"))
                    + repository.find_note_ids_by_tag(operation_tag)
                )
            )
            if note_ids:
                repository.delete_notes(note_ids)
            if repository.notes_info(note_ids) or repository.find_note_ids_by_tag(
                operation_tag
            ):
                raise RuntimeError("tagged Auto-Split notes remain after compensation")
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.COMMITTED,
                payload=terminal_auto_split_mutation_receipt(
                    outcome="compensated",
                    created_note_count=len(note_ids),
                    created_card_count=len(
                        _positive_id_list(payload, "created_card_ids")
                    ),
                    suspended_card_count=len(
                        _positive_id_list(payload, "suspended_card_ids")
                    ),
                    failure_type=type(original_error).__name__,
                ),
            )
        except Exception as cleanup_error:
            try:
                self.mutation_journal.advance(
                    self.mutation_identity.operation_id,
                    expected_phase=phase,
                    next_phase=AutoSplitMutationPhase.RECOVERY_REQUIRED,
                    payload={
                        **payload,
                        "operation_tag": operation_tag,
                        "failure_type": type(original_error).__name__,
                        "cleanup_failure_type": type(cleanup_error).__name__,
                    },
                    error_code="family_cleanup_failed",
                )
            except Exception:
                pass
            raise AutoSplitRecoveryRequiredError(
                "Auto-Split family recovery is required; no success was reported"
            ) from cleanup_error

    @staticmethod
    def _remove_operation_tag_from_created_notes(
        repository: AnkiNoteRepository,
        created: list[AddedCandidate],
        *,
        operation_tag: str,
    ) -> list[AddedCandidate]:
        cleaned: list[AddedCandidate] = []
        for item in created:
            desired_tags = [
                tag for tag in item.candidate.tags if tag != operation_tag
            ]
            revision = repository.replace_tags_if_revision(
                item.note_id,
                desired_tags,
                expected_revision=item.revision,
            )
            item.candidate.tags[:] = desired_tags
            cleaned.append(replace(item, revision=revision))
        return cleaned

    def _ensure_auto_split_recovery_clear(self) -> None:
        if self.mutation_journal.incomplete_for_user(self.app_user_id):
            raise AutoSplitRecoveryRequiredError(
                "A previous Auto-Split family mutation requires recovery before retrying"
            )

    def _persist_split_selection(
        self,
        preview: SelectiveAddPreview,
        built: list[SplitCandidateBuild],
        *,
        repository: AnkiNoteRepository,
        positioning_service: NewCardPositioningService,
        recreate_missing_cards: bool,
    ) -> UpsertSummary:
        _ensure_unique_build_identities(built, self.card_template)
        pre_sync = self.sync_coordinator.preflight(repository)
        repository.ensure_ready()
        existing_index = find_existing_note_families(
            repository,
            (
                key
                for build in built
                for key in (build.base_note_key, build.candidate.note_key)
            ),
            snapshot=preview.card_state_snapshot,
        )
        validate_card_state_snapshot(
            repository,
            existing_index,
            preview.card_state_snapshot,
        )
        conflicts = sorted(
            {
                existing_key
                for build in built
                for existing_key in matching_note_keys(
                    existing_index,
                    equivalent_base_note_keys(build.base_note_key),
                )
                if canonical_note_key_identity(existing_key)
                != canonical_note_key_identity(build.candidate.note_key)
            }
        )
        if conflicts:
            raise ValueError(
                "existing unsplit card found; split migration is not available yet, "
                "so edit the existing card normally for now"
            )
        existing_candidates = {
            build.candidate.note_key: _existing_note_for_keys(
                existing_index,
                equivalent_sense_note_keys(build.candidate.note_key),
            )
            for build in built
        }
        recreation_note_keys: dict[str, str] = {}
        for candidate in (build.candidate for build in built):
            existing = existing_candidates[candidate.note_key]
            if existing is None or existing.card_ids:
                continue
            if not recreate_missing_cards:
                raise AnkiConflictError(
                    f"{candidate.summary_label} has an existing note but no cards; "
                    "use Recreate Cards to generate cards in place"
                )
            recreation_note_keys[candidate.note_key] = pinned_recreation_note_key(
                preview.card_state_snapshot,
                requested_note_key=candidate.note_key,
                existing=existing,
            )
        started_mutation = armed_mutation(
            self.mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            repository,
            started_mutation,
        )

        messages: list[str] = []
        positioning_results: list[CardPositioningResult] = []
        stored_media: set[str] = set()
        add_candidates: list[GeneratedNoteCandidate] = []
        updated = 0
        rejected = 0
        candidates = [build.candidate for build in built]
        for candidate in candidates:
            existing = existing_candidates[candidate.note_key]
            if existing is not None:
                mutation_guard.run(
                    partial(
                        prepare_existing_candidate,
                        repository,
                        existing,
                        candidate,
                        self.card_template,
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
                            repository,
                            existing,
                            candidate,
                            self.card_template,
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
                continue
            add_candidates.append(candidate)

        added = 0
        created_candidates: list[AddedCandidate] = []
        positioning_batch = QueuePositioningBatch()
        if add_candidates:
            final_payloads, final_candidates, rejected_count = (
                mutation_guard.run(
                    lambda: filter_addable_candidates(
                        repository,
                        add_candidates,
                        messages,
                    )
                )
            )
            rejected += rejected_count
            added, rejected_count, created_candidates = (
                mutation_guard.run(
                    lambda: add_new_candidates(
                        repository,
                        final_payloads,
                        final_candidates,
                        messages,
                    ),
                    may_write=True,
                )
                if final_payloads
                else (0, 0, [])
            )
            rejected += rejected_count
            positioning_batch = mutation_guard.run(
                lambda: positioning_service.position_by_frequency(
                    [
                        candidate_position_target(
                            created.candidate,
                            created.card_ids,
                        )
                        for created in created_candidates
                    ],
                    action="added",
                ),
                may_write=bool(created_candidates),
            )
            positioning_results.extend(positioning_batch.results)
        summary_candidates: list[GeneratedNoteCandidate | AltFormPatch] = [*candidates]
        summary = UpsertSummary(
            parsed_terms=[preview.term],
            total_candidates=len(candidates),
            added=added,
            updated=updated,
            rejected=rejected,
            candidates=summary_candidates,
            messages=messages,
            positioning_results=positioning_results,
            mutation=(
                mutation_guard.mutation
                if mutation_guard.write_started
                else no_change_mutation(
                    self.mutation_identity,
                    pre_sync=pre_sync,
                )
            ),
            undo_receipt=build_add_undo_receipt(
                profile_id=self.profile.profile_id,
                created_notes=_created_note_receipts(created_candidates),
                positioning_batch=positioning_batch,
                updated_count=updated,
            ),
        )
        return self._finish_summary(
            repository,
            summary,
            mutation_guard=mutation_guard,
            note_targets=tuple(
                (
                    existing.note_id,
                    candidate.note_key,
                    True,
                    candidate.fields,
                )
                for candidate in candidates
                if (existing := existing_candidates[candidate.note_key]) is not None
            )
            + tuple(
                (
                    created.note_id,
                    created.candidate.note_key,
                    True,
                    created.candidate.fields,
                )
                for created in created_candidates
            ),
        )

    def migrate_unsplit_rebuild_selection(
        self,
        state: NoteEditState,
        preview: SelectiveAddPreview,
        selected_examples: dict[str, SelectiveExampleCandidate],
        *,
        preserve_option_id: str,
        user_id: int,
        guild_id: int | None,
        definition_overrides: dict[str, DefinitionOverride] | None = None,
        sense_pronunciations: Mapping[str, str] | None = None,
    ) -> UpsertSummary:
        """Split an existing unsplit note, preserving schedule on the selected sense."""

        if not selected_examples:
            raise ValueError("select at least one sense before splitting this card")
        if preserve_option_id not in selected_examples:
            raise ValueError("choose one selected sense to keep the existing schedule")
        normalized_overrides = normalize_definition_overrides(
            definition_overrides or {}
        )
        pronunciations = validated_sense_pronunciations(
            preview,
            selected_examples,
            sense_pronunciations or {},
        )

        builds = [
            self._build_split_candidate_for_rebuild(
                preview,
                option_id,
                example,
                state=state,
                user_id=user_id,
                guild_id=guild_id,
                definition_override=normalized_overrides.get(option_id),
                pronunciation=pronunciations[option_id],
            )
            for option_id, example in selected_examples.items()
        ]
        build_by_option = dict(zip(selected_examples, builds, strict=True))
        preserve_build = build_by_option[preserve_option_id]

        with self.repository_sessions.open() as repository:
            return self._persist_unsplit_migration(
                state,
                preview,
                build_by_option,
                preserve_option_id=preserve_option_id,
                preserve_build=preserve_build,
                repository=repository,
                positioning_service=self.positioning_services.create(repository),
            )

    def migrate_unsplit_auto_split_selection(
        self,
        state: NoteEditState,
        preview: SelectiveAddPreview,
        selected_examples: dict[str, SelectiveExampleCandidate],
        *,
        dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
        preserve_option_id: str,
        user_id: int,
        guild_id: int | None,
        definition_overrides: dict[str, DefinitionOverride] | None = None,
        sense_pronunciations: Mapping[str, str] | None = None,
    ) -> UpsertSummary:
        """Persist one reviewed rebuild family with exact compensating recovery."""

        dispositions = validate_auto_split_dispositions(
            dispositions,
            expected_option_ids=tuple(option.option_id for option in preview.options),
        )
        dispositions = require_resolved_auto_split_dispositions(dispositions)
        by_option = {entry.option_id: entry for entry in dispositions}
        retained_ids = {
            entry.option_id
            for entry in dispositions
            if entry.disposition is not AutoSplitSenseDisposition.OMIT
        }
        active_ids = {
            entry.option_id
            for entry in dispositions
            if entry.disposition is AutoSplitSenseDisposition.ACTIVE
        }
        if not retained_ids:
            raise ValueError("Auto-Split confirmation cannot omit every sense")
        if set(selected_examples) != active_ids:
            raise ValueError(
                "active Auto-Split dispositions must exactly match selected examples"
            )
        require_unique_auto_split_examples(selected_examples)
        if preserve_option_id not in retained_ids:
            raise ValueError("choose one retained sense to preserve the existing schedule")
        if self.app_user_id <= 0:
            raise ValueError("Auto-Split writes require a canonical owner")
        self._ensure_auto_split_recovery_clear()

        normalized_overrides = normalize_definition_overrides(
            definition_overrides or {}
        )
        raw_pronunciations = sense_pronunciations or {}
        active_pronunciations = validated_sense_pronunciations(
            preview,
            selected_examples,
            raw_pronunciations,
        )
        builds: dict[str, SplitCandidateBuild] = {}
        for option in preview.options:
            entry = by_option[option.option_id]
            if entry.disposition is AutoSplitSenseDisposition.OMIT:
                continue
            if entry.disposition is AutoSplitSenseDisposition.ACTIVE:
                build = self._build_split_candidate_for_rebuild(
                    preview,
                    option.option_id,
                    selected_examples[option.option_id],
                    state=state,
                    user_id=user_id,
                    guild_id=guild_id,
                    definition_override=normalized_overrides.get(option.option_id),
                    pronunciation=active_pronunciations[option.option_id],
                )
            else:
                build = self._build_suspended_split_candidate_for_rebuild(
                    preview,
                    option.option_id,
                    state=state,
                    reason_code=entry.reason_code,
                    user_id=user_id,
                    guild_id=guild_id,
                    definition_override=normalized_overrides.get(option.option_id),
                    pronunciation=raw_pronunciations.get(option.option_id),
                )
            builds[option.option_id] = build

        operation_tag = auto_split_operation_tag(self.mutation_identity.operation_id)
        for option_id, build in builds.items():
            if option_id == preserve_option_id:
                continue
            if operation_tag not in build.candidate.tags:
                build.candidate.tags.append(operation_tag)
        with self.repository_sessions.open() as repository:
            return self._persist_auto_split_rebuild_family(
                state,
                preview,
                builds,
                dispositions=by_option,
                preserve_option_id=preserve_option_id,
                operation_tag=operation_tag,
                app_user_id=self.app_user_id,
                repository=repository,
                positioning_service=self.positioning_services.create(repository),
            )

    def _persist_auto_split_rebuild_family(
        self,
        state: NoteEditState,
        preview: SelectiveAddPreview,
        builds: dict[str, SplitCandidateBuild],
        *,
        dispositions: dict[str, AutoSplitSenseDispositionEntry],
        preserve_option_id: str,
        operation_tag: str,
        app_user_id: int,
        repository: AnkiNoteRepository,
        positioning_service: NewCardPositioningService,
    ) -> UpsertSummary:
        _ensure_unique_build_identities(
            list(builds.values()),
            self.card_template,
        )
        pre_sync = self.sync_coordinator.preflight(repository)
        repository.ensure_ready()
        preserve_build = builds[preserve_option_id]
        existing_index = find_existing_note_families(
            repository,
            (
                key
                for build in builds.values()
                for key in (build.base_note_key, build.candidate.note_key)
            ),
            snapshot=preview.card_state_snapshot,
        )
        validate_card_state_snapshot(
            repository,
            existing_index,
            preview.card_state_snapshot,
            rebuild_source_note_id=state.note_id,
        )
        _validate_rebuild_family_identities(
            existing_index,
            tuple(builds.values()),
            preserve_base_note_key=preserve_build.base_note_key,
            preserved_note_id=state.note_id,
            source_note_key=state.note_key,
        )
        repository.ensure_note_revision(state.note_id, state.revision)
        snapshot_row = self._required_note_snapshot(repository, state.note_id)
        original_fields = dict(snapshot_row.fields)
        original_tags = snapshot_row.tags
        preserve_build.candidate.tags[:] = sorted(
            {
                tag
                for tag in original_tags
                if not _is_managed_split_tag(tag)
            }
            | set(preserve_build.candidate.tags)
        )
        preserved_card_ids = snapshot_row.card_ids
        original_suspension = repository.card_suspension_states(
            list(preserved_card_ids)
        )
        if set(original_suspension) != set(preserved_card_ids):
            raise ValueError("the preserved card suspension snapshot is incomplete")
        due_values = self._card_due_snapshot(repository, preserved_card_ids)

        new_items = [
            (option_id, build)
            for option_id, build in builds.items()
            if option_id != preserve_option_id
        ]
        payloads = [
            repository.build_add_note_payload(build.candidate.fields, build.candidate.tags)
            for _option_id, build in new_items
        ]
        can_add = repository.can_add_notes(payloads)
        if len(can_add) != len(payloads) or not all(can_add):
            raise ValueError("Anki rejected the all-or-nothing rebuild preflight")
        started_mutation = armed_mutation(
            self.mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            repository,
            started_mutation,
            error_factory=AutoSplitRecoveryRequiredError,
        )

        journal_payload: dict[str, object] = {
            "operation_tag": operation_tag,
            "preserved_note_id": state.note_id,
            "preserved_revision": state.revision,
            "preserved_fields": original_fields,
            "preserved_tags": list(original_tags),
            "preserved_card_ids": list(preserved_card_ids),
            "preserved_suspension": {
                str(card_id): suspended
                for card_id, suspended in original_suspension.items()
            },
            "preserved_due_values": {
                str(card_id): due for card_id, due in due_values.items()
            },
            "candidate_note_keys": [
                build.candidate.note_key for build in builds.values()
            ],
            "created_note_ids": [],
            "created_card_ids": [],
            "suspended_card_ids": [],
        }
        self.mutation_journal.prepare(
            operation_id=self.mutation_identity.operation_id,
            app_user_id=app_user_id,
            profile_id=self.profile.profile_id,
            entrypoint=AutoSplitMutationEntrypoint.REBUILD,
            payload=journal_payload,
        )
        phase = AutoSplitMutationPhase.PREPARED
        created: list[tuple[str, AddedCandidate]] = []
        preserved_mutated = False
        current_preserved_revision = state.revision
        try:
            stored_media: set[str] = set()
            if any(build.candidate.media for build in builds.values()):
                mutation_guard.mark_write_started()
            for build in builds.values():
                store_candidate_media(repository, build.candidate, stored_media)
            if payloads:
                mutation_guard.mark_write_started()
            note_ids = repository.add_notes(
                payloads,
                baseline_note_index=existing_index,
            )
            if (
                len(note_ids) != len(new_items)
                or any(
                    note_id is None
                    or isinstance(note_id, bool)
                    or note_id <= 0
                    for note_id in note_ids
                )
                or len(set(note_ids)) != len(note_ids)
            ):
                raise ValueError("Anki did not create the complete rebuild sibling set")
            for (option_id, build), note_id in zip(new_items, note_ids, strict=True):
                assert note_id is not None
                card_ids = tuple(repository.note_card_ids(note_id))
                if not card_ids:
                    raise ValueError("new rebuild sibling returned no card identity")
                created.append(
                    (
                        option_id,
                        AddedCandidate(
                            candidate=build.candidate,
                            note_id=note_id,
                            card_ids=card_ids,
                            revision=repository.note_revision(note_id),
                        ),
                    )
                )
            created_card_ids = [
                card_id for _option_id, item in created for card_id in item.card_ids
            ]
            if (
                len(created_card_ids) != len(set(created_card_ids))
                or set(created_card_ids) & set(preserved_card_ids)
            ):
                raise ValueError("rebuild cards do not have unique family identities")
            journal_payload = {
                **journal_payload,
                "created_note_ids": [item.note_id for _option, item in created],
                "created_card_ids": [
                    card_id for _option, item in created for card_id in item.card_ids
                ],
            }
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.NOTES_CREATED,
                payload=journal_payload,
            )
            phase = AutoSplitMutationPhase.NOTES_CREATED
            suspended_new_card_ids = tuple(
                card_id
                for option_id, item in created
                if dispositions[option_id].disposition
                is AutoSplitSenseDisposition.SUSPEND
                for card_id in item.card_ids
            )
            repository.suspend_cards(
                list(suspended_new_card_ids),
                reason="sense_auto_split_content_abstention",
            )
            journal_payload = {
                **journal_payload,
                "suspended_card_ids": list(suspended_new_card_ids),
            }
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.SUSPENSION_VERIFIED,
                payload=journal_payload,
            )
            phase = AutoSplitMutationPhase.SUSPENSION_VERIFIED

            mutation_guard.mark_write_started()
            current_preserved_revision = repository.update_note_fields_after_revision_check(
                state.note_id,
                preserve_build.candidate.fields,
                expected_revision=current_preserved_revision,
            )
            preserved_mutated = True
            current_preserved_revision = repository.replace_tags_if_revision(
                state.note_id,
                preserve_build.candidate.tags,
                expected_revision=current_preserved_revision,
            )
            preserve_disposition = dispositions[preserve_option_id].disposition
            if preserve_disposition is AutoSplitSenseDisposition.SUSPEND:
                repository.suspend_cards(
                    list(preserved_card_ids),
                    reason="sense_auto_split_content_abstention",
                )
            elif any(original_suspension.values()):
                repository.unsuspend_cards(
                    list(preserved_card_ids),
                    reason="sense_auto_split_confirmed_active",
                )
            current_preserved_revision = repository.note_revision(state.note_id)
            journal_payload = {
                **journal_payload,
                "preserved_result_revision": current_preserved_revision,
                "suspended_card_ids": [
                    *suspended_new_card_ids,
                    *(
                        preserved_card_ids
                        if preserve_disposition is AutoSplitSenseDisposition.SUSPEND
                        else ()
                    ),
                ],
            }
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.PRESERVED_NOTE_UPDATED,
                payload=journal_payload,
            )
            phase = AutoSplitMutationPhase.PRESERVED_NOTE_UPDATED
            cleaned_created = self._remove_operation_tag_from_created_notes(
                repository,
                [item for _option_id, item in created],
                operation_tag=operation_tag,
            )
            created = [
                (option_id, item)
                for (option_id, _old), item in zip(
                    created,
                    cleaned_created,
                    strict=True,
                )
            ]
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.COMMITTED,
                payload=terminal_auto_split_mutation_receipt(
                    outcome="committed",
                    created_note_count=len(created),
                    created_card_count=sum(
                        len(item.card_ids) for _option_id, item in created
                    ),
                    suspended_card_count=len(
                        _positive_id_list(journal_payload, "suspended_card_ids")
                    ),
                    preserved_note_id=state.note_id,
                ),
            )
        except Exception as error:
            try:
                self._compensate_auto_split_rebuild_family(
                    repository,
                    state=state,
                    operation_tag=operation_tag,
                    phase=phase,
                    payload=journal_payload,
                    original_fields=original_fields,
                    original_tags=original_tags,
                    preserved_card_ids=preserved_card_ids,
                    original_suspension=original_suspension,
                    preserved_mutated=preserved_mutated,
                    current_preserved_revision=current_preserved_revision,
                    intended_fields=preserve_build.candidate.fields,
                    intended_tags=tuple(preserve_build.candidate.tags),
                    original_error=error,
                )
            except Exception as cleanup_error:
                if mutation_guard.write_started:
                    raise mutation_guard.recovery_error(
                        cleanup_error
                    ) from cleanup_error
                raise
            if mutation_guard.write_started:
                self.sync_coordinator.complete(
                    repository,
                    no_change_mutation(
                        self.mutation_identity,
                        pre_sync=pre_sync,
                    ),
                )
                raise AutoSplitCompensatedError() from error
            raise

        state.fields = dict(preserve_build.candidate.fields)
        state.note_key = preserve_build.candidate.note_key
        state.revision = current_preserved_revision
        active_created = [
            item
            for option_id, item in created
            if dispositions[option_id].disposition is AutoSplitSenseDisposition.ACTIVE
        ]
        suspended_count = sum(
            entry.disposition is AutoSplitSenseDisposition.SUSPEND
            for entry in dispositions.values()
        )
        messages = [
            f"rebuilt {len(builds) - suspended_count} active and "
            f"suspended {suspended_count} sense cards"
        ]
        try:
            positioning_batch = positioning_service.position_by_frequency(
                [
                    candidate_position_target(item.candidate, item.card_ids)
                    for item in active_created
                ],
                action="added",
            )
        except Exception:
            positioning_batch = QueuePositioningBatch()
            messages.append(
                "sense cards were saved, but active-card positioning was not applied"
            )
        summary = UpsertSummary(
            parsed_terms=[preview.term],
            total_candidates=len(builds),
            added=len(created),
            updated=1,
            rejected=0,
            candidates=[build.candidate for build in builds.values()],
            messages=messages,
            positioning_results=list(positioning_batch.results),
            mutation=mutation_guard.mutation,
            suspended=suspended_count,
        )
        return self._finish_summary(
            repository,
            summary,
            mutation_guard=mutation_guard,
            note_targets=(
                (
                    state.note_id,
                    preserve_build.candidate.note_key,
                    True,
                    preserve_build.candidate.fields,
                ),
                *(
                    (
                        item.note_id,
                        item.candidate.note_key,
                        True,
                        item.candidate.fields,
                    )
                    for _option_id, item in created
                ),
            ),
            expected_suspension_by_note_id={
                state.note_id: (
                    dispositions[preserve_option_id].disposition
                    is AutoSplitSenseDisposition.SUSPEND
                ),
                **{
                    item.note_id: (
                        dispositions[option_id].disposition
                        is AutoSplitSenseDisposition.SUSPEND
                    )
                    for option_id, item in created
                },
            },
        )

    @staticmethod
    def _required_note_snapshot(
        repository: AnkiNoteRepository,
        note_id: int,
    ) -> _AutoSplitNoteSnapshot:
        rows = repository.notes_info([note_id])
        if len(rows) != 1 or rows[0].get("noteId") != note_id:
            raise ValueError("the preserved Auto-Split note snapshot is unavailable")
        row = rows[0]
        raw_fields = row.get("fields")
        raw_tags = row.get("tags")
        raw_cards = row.get("cards")
        if not isinstance(raw_fields, Mapping):
            raise ValueError("the preserved note fields are malformed")
        if not isinstance(raw_tags, list) or not isinstance(raw_cards, list):
            raise ValueError("the preserved note identity is malformed")
        fields = {
            str(name): str(value.get("value") or "")
            for name, value in raw_fields.items()
            if isinstance(value, Mapping)
        }
        if len(fields) != len(raw_fields):
            raise ValueError("the preserved note field values are malformed")
        tags = tuple(sorted({str(tag).strip() for tag in raw_tags if str(tag).strip()}))
        card_ids = tuple(
            card_id
            for card_id in raw_cards
            if isinstance(card_id, int) and not isinstance(card_id, bool) and card_id > 0
        )
        if len(card_ids) != len(raw_cards) or len(card_ids) != len(set(card_ids)):
            raise ValueError("the preserved note card identities are malformed")
        return _AutoSplitNoteSnapshot(fields, tags, card_ids)

    @staticmethod
    def _card_due_snapshot(
        repository: AnkiNoteRepository,
        card_ids: tuple[int, ...],
    ) -> dict[int, int]:
        rows = repository.cards_info(list(card_ids))
        due_by_id: dict[int, int] = {}
        for row in rows:
            card_id = row.get("cardId")
            due = row.get("due")
            if (
                not isinstance(card_id, int)
                or isinstance(card_id, bool)
                or card_id not in card_ids
                or not isinstance(due, int)
                or isinstance(due, bool)
                or card_id in due_by_id
            ):
                raise ValueError("the preserved card schedule snapshot is malformed")
            due_by_id[card_id] = due
        if set(due_by_id) != set(card_ids):
            raise ValueError("the preserved card schedule snapshot is incomplete")
        return due_by_id

    def _compensate_auto_split_rebuild_family(
        self,
        repository: AnkiNoteRepository,
        *,
        state: NoteEditState,
        operation_tag: str,
        phase: AutoSplitMutationPhase,
        payload: dict[str, object],
        original_fields: dict[str, str],
        original_tags: tuple[str, ...],
        preserved_card_ids: tuple[int, ...],
        original_suspension: dict[int, bool],
        preserved_mutated: bool,
        current_preserved_revision: str,
        intended_fields: dict[str, str],
        intended_tags: tuple[str, ...],
        original_error: Exception,
    ) -> None:
        del preserved_mutated, current_preserved_revision
        try:
            created_note_ids = list(
                dict.fromkeys(
                    [
                        note_id
                        for note_id in _positive_id_list(
                            payload, "created_note_ids"
                        )
                        if note_id != state.note_id
                    ]
                    + [
                        note_id
                        for note_id in repository.find_note_ids_by_tag(operation_tag)
                        if note_id != state.note_id
                    ]
                )
            )
            if created_note_ids:
                repository.delete_notes(created_note_ids)
            if repository.notes_info(created_note_ids) or any(
                note_id != state.note_id
                for note_id in repository.find_note_ids_by_tag(operation_tag)
            ):
                raise RuntimeError("tagged rebuild siblings remain after compensation")

            current = self._required_note_snapshot(repository, state.note_id)
            current_fields = current.fields
            current_tags = current.tags
            if current_fields not in (original_fields, intended_fields):
                raise RuntimeError("the preserved note changed outside this operation")
            revision = repository.note_revision(state.note_id)
            if current_fields != original_fields:
                revision = repository.update_note_fields_if_revision(
                    state.note_id,
                    original_fields,
                    expected_revision=revision,
                )
            current = self._required_note_snapshot(repository, state.note_id)
            current_tags = current.tags
            if current_tags not in (original_tags, tuple(sorted(set(intended_tags)))):
                raise RuntimeError("the preserved note tags changed outside this operation")
            if current_tags != original_tags:
                repository.replace_tags_if_revision(
                    state.note_id,
                    original_tags,
                    expected_revision=repository.note_revision(state.note_id),
                )

            current_suspension = repository.card_suspension_states(
                list(preserved_card_ids)
            )
            to_suspend = [
                card_id
                for card_id, was_suspended in original_suspension.items()
                if was_suspended and not current_suspension.get(card_id, False)
            ]
            to_unsuspend = [
                card_id
                for card_id, was_suspended in original_suspension.items()
                if not was_suspended and current_suspension.get(card_id, False)
            ]
            repository.suspend_cards(to_suspend, reason="sense_auto_split_recovery")
            repository.unsuspend_cards(to_unsuspend, reason="sense_auto_split_recovery")
            restored = self._required_note_snapshot(repository, state.note_id)
            if (
                restored.fields != original_fields
                or restored.tags != original_tags
                or repository.card_suspension_states(list(preserved_card_ids))
                != original_suspension
            ):
                raise RuntimeError("the preserved note recovery check did not match")
            self.mutation_journal.advance(
                self.mutation_identity.operation_id,
                expected_phase=phase,
                next_phase=AutoSplitMutationPhase.COMMITTED,
                payload=terminal_auto_split_mutation_receipt(
                    outcome="compensated",
                    created_note_count=len(created_note_ids),
                    created_card_count=len(
                        _positive_id_list(payload, "created_card_ids")
                    ),
                    suspended_card_count=len(
                        _positive_id_list(payload, "suspended_card_ids")
                    ),
                    preserved_note_id=state.note_id,
                    failure_type=type(original_error).__name__,
                ),
            )
        except Exception as cleanup_error:
            try:
                self.mutation_journal.advance(
                    self.mutation_identity.operation_id,
                    expected_phase=phase,
                    next_phase=AutoSplitMutationPhase.RECOVERY_REQUIRED,
                    payload={
                        **payload,
                        "operation_tag": operation_tag,
                        "failure_type": type(original_error).__name__,
                        "cleanup_failure_type": type(cleanup_error).__name__,
                    },
                    error_code="rebuild_cleanup_failed",
                )
            except Exception:
                pass
            raise AutoSplitRecoveryRequiredError(
                "Auto-Split rebuild recovery is required; no success was reported"
            ) from cleanup_error

    def _persist_unsplit_migration(
        self,
        state: NoteEditState,
        preview: SelectiveAddPreview,
        build_by_option: dict[str, SplitCandidateBuild],
        *,
        preserve_option_id: str,
        preserve_build: SplitCandidateBuild,
        repository: AnkiNoteRepository,
        positioning_service: NewCardPositioningService,
    ) -> UpsertSummary:
        _ensure_unique_build_identities(
            list(build_by_option.values()),
            self.card_template,
        )
        pre_sync = self.sync_coordinator.preflight(repository)
        repository.ensure_ready()
        existing_index = find_existing_note_families(
            repository,
            (
                key
                for build in build_by_option.values()
                for key in (build.base_note_key, build.candidate.note_key)
            ),
            snapshot=preview.card_state_snapshot,
        )
        validate_card_state_snapshot(
            repository,
            existing_index,
            preview.card_state_snapshot,
            rebuild_source_note_id=state.note_id,
        )
        _validate_rebuild_family_identities(
            existing_index,
            tuple(build_by_option.values()),
            preserve_base_note_key=preserve_build.base_note_key,
            preserved_note_id=state.note_id,
            source_note_key=state.note_key,
        )
        repository.ensure_note_revision(state.note_id, state.revision)
        started_mutation = armed_mutation(
            self.mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            repository,
            started_mutation,
        )

        messages: list[str] = []
        positioning_results: list[CardPositioningResult] = []
        stored_media: set[str] = set()
        add_candidates: list[GeneratedNoteCandidate] = []
        updated = 0
        rejected = 0

        for option_id, build in build_by_option.items():
            candidate = build.candidate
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
            if option_id == preserve_option_id:
                state.revision = mutation_guard.run(
                    partial(
                        repository.update_note_fields_after_revision_check,
                        state.note_id,
                        candidate.fields,
                        expected_revision=state.revision,
                    ),
                    may_write=True,
                )
                state.fields.update(candidate.fields)
                state.revision = mutation_guard.run(
                    partial(
                        repository.add_tags_if_revision,
                        state.note_id,
                        candidate.tags,
                        expected_revision=state.revision,
                    ),
                    may_write=True,
                )
                updated += 1
                messages.append(
                    f"migrated {candidate.summary_label} ({candidate.summary_detail})"
                )
                continue
            add_candidates.append(candidate)

        added = 0
        created_candidates: list[AddedCandidate] = []
        positioning_batch = QueuePositioningBatch()
        if add_candidates:
            final_payloads, final_candidates, rejected_count = (
                mutation_guard.run(
                    lambda: filter_addable_candidates(
                        repository,
                        add_candidates,
                        messages,
                    )
                )
            )
            rejected += rejected_count
            added, rejected_count, created_candidates = mutation_guard.run(
                lambda: add_new_candidates(
                    repository,
                    final_payloads,
                    final_candidates,
                    messages,
                ),
                may_write=bool(final_payloads),
            )
            rejected += rejected_count
            positioning_batch = mutation_guard.run(
                lambda: positioning_service.position_by_frequency(
                    [
                        candidate_position_target(
                            created.candidate,
                            created.card_ids,
                        )
                        for created in created_candidates
                    ],
                    action="added",
                ),
                may_write=bool(created_candidates),
            )
            positioning_results.extend(positioning_batch.results)
        summary = UpsertSummary(
            parsed_terms=[preview.term],
            total_candidates=len(build_by_option),
            added=added,
            updated=updated,
            rejected=rejected,
            candidates=[build.candidate for build in build_by_option.values()],
            messages=messages,
            positioning_results=positioning_results,
            mutation=mutation_guard.mutation,
        )
        return self._finish_summary(
            repository,
            summary,
            mutation_guard=mutation_guard,
            note_targets=(
                (
                    state.note_id,
                    preserve_build.candidate.note_key,
                    True,
                    preserve_build.candidate.fields,
                ),
                *(
                    (
                        created.note_id,
                        created.candidate.note_key,
                        True,
                        created.candidate.fields,
                    )
                    for created in created_candidates
                ),
            ),
        )

    def _build_definition_lookup_candidate(
        self,
        preview: SelectiveAddPreview,
        result: DefinitionLookupResult,
        *,
        pronunciation: str,
        user_id: int,
        guild_id: int | None,
    ) -> GeneratedNoteCandidate:
        override = DefinitionOverride(
            definition=result.definition_en,
            source=result.definition_source,
            part_of_speech=result.part_of_speech
            or preview_part_of_speech(preview)
            or "Noun",
            definition_flag=LLM_GENERATED_EXAMPLE_FLAG,
        )
        return self._build_definition_override_candidate(
            preview,
            override,
            pronunciation=pronunciation,
            user_id=user_id,
            guild_id=guild_id,
            evidence_result=result,
        )

    def _build_definition_override_candidate(
        self,
        preview: SelectiveAddPreview,
        override: DefinitionOverride,
        *,
        pronunciation: str,
        user_id: int,
        guild_id: int | None,
        evidence_result: DefinitionLookupResult | None = None,
    ) -> GeneratedNoteCandidate:
        override = normalize_definition_override(override)
        pos_label = override.part_of_speech or "unspecified"
        pos_key = _pos_key(pos_label)
        example = (
            definition_lookup_example(evidence_result)
            if evidence_result is not None
            else None
        )
        final_example = (
            self.language_pack.format_example_html(
                example.zh, preview.primary, preview.secondary
            )
            if example is not None
            else ""
        )
        word_audio_field, word_audio_path = synthesize_candidate_word_audio(
            preview.primary,
            preview.term,
            pronunciation,
            language_pack=self.language_pack,
            audio_facade=self.audio_facade,
            media_dir=self.media_dir,
        )
        sentence_audio_field, sentence_audio_path = synthesize_candidate_sentence_audio(
            final_example,
            preview.primary,
            preview.term,
            pronunciation,
            language_pack=self.language_pack,
            audio_facade=self.audio_facade,
            media_dir=self.media_dir,
        )
        alt_forms = tuple(preview.alt_forms)
        alt_forms_field = join_alt_forms(list(alt_forms)) if alt_forms else ""
        image_result = build_image_field(
            preview.primary or preview.term,
            self.image_repository.load(),
            self.media_dir,
        )
        fields = render_candidate_fields(
            primary=preview.primary,
            secondary=preview.secondary,
            pos_label=pos_label,
            pronunciation=pronunciation,
            audio_field=word_audio_field,
            sentence_audio_field=sentence_audio_field,
            final_example=final_example,
            example_translation=example.translation if example is not None else "",
            example_source=example.example_source if example is not None else "",
            example_flag=example.example_flag if example is not None else "",
            defs=definition_override_definitions(override),
            definition_source=override.source,
            definition_flag=override.definition_flag,
            image_field=image_result.field,
            usage_notes=preview.usage_notes,
            alt_forms_field=alt_forms_field,
            source=definition_lookup_source_url(evidence_result)
            if evidence_result is not None
            else "",
            pos_key=pos_key,
            language_pack=self.language_pack,
            card_template=self.card_template,
        )
        note_key = self.card_template.candidate_note_key(fields)
        media = prepare_media_assets(
            str(word_audio_path) if word_audio_path else "",
            str(sentence_audio_path) if sentence_audio_path else "",
            str(image_result.path) if image_result.path else "",
        )
        tags = build_candidate_tags(
            pos_label, user_id, guild_id, list(alt_forms), sentence_audio_field
        )
        return GeneratedNoteCandidate(
            term=preview.term,
            note_key=note_key,
            fields=fields,
            tags=tags,
            media=media,
            display_label=preview.primary or preview.secondary or preview.term,
            detail_label=pos_label,
            pronunciation=pronunciation,
            pronunciation_label=self.card_template.pronunciation_label,
        )

    def _build_split_candidate(
        self,
        preview: SelectiveAddPreview,
        option_id: str,
        example: SelectiveExampleCandidate | None,
        *,
        user_id: int,
        guild_id: int | None,
        image_field_override: str | None = None,
        image_front_field_override: str = "",
        alt_forms_override: tuple[str, ...] | None = None,
        definition_override: DefinitionOverride | None = None,
        pronunciation: str | None = None,
        suspended_reason_code: str = "",
    ) -> SplitCandidateBuild:
        if (example is None) != bool(suspended_reason_code):
            raise ValueError(
                "suspended split candidates require exactly one abstention reason"
        )
        option = preview.option_by_id(option_id)
        bundle_definition_override = (
            preview.bundle_definition_override_map.get(option.bundle_index)
        )
        selected_pronunciation = validated_option_pronunciation(option, pronunciation)
        definition_override = (
            normalize_definition_override(definition_override)
            if definition_override
            else None
        )
        pos_label = option.pos_label
        pos_key = option.pos_key
        if definition_override and definition_override.part_of_speech:
            pos_label = definition_override.part_of_speech
            pos_key = _pos_key(definition_override.part_of_speech)
        image_result = None
        if image_field_override is None:
            image_result = build_image_field(
                preview.primary or preview.term,
                self.image_repository.load(),
                self.media_dir,
            )
            image_field = image_result.field
            image_path = image_result.path
        else:
            image_field = image_field_override
            image_path = None
        final_example = (
            ""
            if example is None
            else self.language_pack.format_example_html(
                example.text, preview.primary, preview.secondary
            )
        )
        word_audio_field, word_audio_path = synthesize_candidate_word_audio(
            preview.primary,
            preview.term,
            selected_pronunciation,
            language_pack=self.language_pack,
            audio_facade=self.audio_facade,
            media_dir=self.media_dir,
        )
        sentence_audio_field, sentence_audio_path = (
            ("", None)
            if example is None
            else synthesize_candidate_sentence_audio(
                final_example,
                preview.primary,
                preview.term,
                selected_pronunciation,
                language_pack=self.language_pack,
                audio_facade=self.audio_facade,
                media_dir=self.media_dir,
            )
        )
        source = preview.bundles[
            option.bundle_index
        ].source_url or self.language_pack.dictionary_source_url(
            preview.matched_term,
            bool(preview.entries),
        )
        alt_forms = (
            tuple(preview.alt_forms)
            if alt_forms_override is None
            else alt_forms_override
        )
        alt_forms_field = join_alt_forms(list(alt_forms)) if alt_forms else ""
        fields = render_candidate_fields(
            primary=preview.primary,
            secondary=preview.secondary,
            pos_label=pos_label,
            pronunciation=selected_pronunciation,
            audio_field=word_audio_field,
            sentence_audio_field=sentence_audio_field,
            final_example=final_example,
            example_translation=example.translation if example is not None else "",
            example_source=example.example_source if example is not None else "",
            example_flag=example.example_flag if example is not None else "",
            defs=(
                definition_override_definitions(definition_override)
                if definition_override
                else [option.definition]
            ),
            definition_source=definition_override.source
            if definition_override
            else option.definition_source,
            definition_flag=(
                definition_override.definition_flag
                if definition_override
                else (
                    bundle_definition_override.definition_flag
                    if bundle_definition_override
                    else None
                )
            ),
            image_field=image_field,
            usage_notes=preview.usage_notes,
            alt_forms_field=alt_forms_field,
            source=source,
            image_front_field=image_front_field_override,
            pos_key=pos_key,
            language_pack=self.language_pack,
            card_template=self.card_template,
        )
        base_note_key, note_key = selective_option_note_keys(
            option,
            selected_pronunciation,
        )
        fields[self.card_template.note_key_field] = note_key
        media = prepare_media_assets(
            str(word_audio_path) if word_audio_path else "",
            str(sentence_audio_path) if sentence_audio_path else "",
            str(image_path) if image_path else "",
        )
        tags = build_candidate_tags(
            pos_label,
            user_id,
            guild_id,
            list(preview.alt_forms),
            sentence_audio_field,
        )
        if SENSE_SPLIT_TAG not in tags:
            tags.append(SENSE_SPLIT_TAG)
        if sentence_audio_field and TAG_HAS_SENTENCE_AUDIO not in tags:
            tags.append(TAG_HAS_SENTENCE_AUDIO)
        if suspended_reason_code:
            for tag in (
                SENSE_SPLIT_SUSPENDED_TAG,
                SENSE_SPLIT_UNRESOLVED_TAG,
                SENSE_SPLIT_NEEDS_CORPUS_TAG,
                SENSE_SPLIT_REVIEW_NEEDED_TAG,
                f"{SENSE_SPLIT_REASON_TAG_PREFIX}{suspended_reason_code}",
            ):
                if tag not in tags:
                    tags.append(tag)
        candidate = GeneratedNoteCandidate(
            term=preview.term,
            note_key=note_key,
            fields=fields,
            tags=tags,
            media=media,
            display_label=preview.primary or preview.secondary or preview.term,
            detail_label=f"{pos_label or 'POS'} sense {option.sense_index}",
            pronunciation=selected_pronunciation,
            pronunciation_label=self.card_template.pronunciation_label,
        )
        return SplitCandidateBuild(
            candidate=candidate,
            base_note_key=base_note_key,
            option_id=option_id,
        )

    def _build_suspended_split_candidate(
        self,
        preview: SelectiveAddPreview,
        option_id: str,
        *,
        reason_code: AutoSplitReasonCode | None,
        user_id: int,
        guild_id: int | None,
        definition_override: DefinitionOverride | None = None,
        pronunciation: str | None = None,
    ) -> SplitCandidateBuild:
        if not isinstance(reason_code, AutoSplitReasonCode):
            raise ValueError("suspended Auto-Split sense requires a closed reason")
        reason_value = reason_code.value
        return self._build_split_candidate(
            preview,
            option_id,
            None,
            user_id=user_id,
            guild_id=guild_id,
            definition_override=definition_override,
            pronunciation=pronunciation,
            suspended_reason_code=reason_value,
        )

    def _build_suspended_split_candidate_for_rebuild(
        self,
        preview: SelectiveAddPreview,
        option_id: str,
        *,
        state: NoteEditState,
        reason_code: AutoSplitReasonCode | None,
        user_id: int,
        guild_id: int | None,
        definition_override: DefinitionOverride | None = None,
        pronunciation: str | None = None,
    ) -> SplitCandidateBuild:
        if not isinstance(reason_code, AutoSplitReasonCode):
            raise ValueError("suspended Auto-Split sense requires a closed reason")
        image_fields = {
            label: field_name for label, field_name in self.card_template.image_fields
        }
        existing_alt = self.card_template.field_value(
            state.fields, self.card_template.alt_forms_field
        )
        return self._build_split_candidate(
            preview,
            option_id,
            None,
            user_id=user_id,
            guild_id=guild_id,
            image_field_override=self.card_template.field_value(
                state.fields, image_fields.get("Back")
            ),
            image_front_field_override=self.card_template.field_value(
                state.fields, image_fields.get("Front")
            ),
            alt_forms_override=tuple(
                merge_unique_forms(split_alt_forms(existing_alt), list(preview.alt_forms))
            ),
            definition_override=definition_override,
            pronunciation=pronunciation,
            suspended_reason_code=reason_code.value,
        )

    def _build_split_candidate_for_rebuild(
        self,
        preview: SelectiveAddPreview,
        option_id: str,
        example: SelectiveExampleCandidate,
        *,
        state: NoteEditState,
        user_id: int,
        guild_id: int | None,
        definition_override: DefinitionOverride | None = None,
        pronunciation: str | None = None,
    ) -> SplitCandidateBuild:
        image_fields = {
            label: field_name for label, field_name in self.card_template.image_fields
        }
        preserved_image = self.card_template.field_value(
            state.fields, image_fields.get("Back")
        )
        preserved_image_front = self.card_template.field_value(
            state.fields, image_fields.get("Front")
        )
        existing_alt = self.card_template.field_value(
            state.fields, self.card_template.alt_forms_field
        )
        merged_alt_forms = tuple(
            merge_unique_forms(
                split_alt_forms(existing_alt),
                list(preview.alt_forms),
            )
        )
        return self._build_split_candidate(
            preview,
            option_id,
            example,
            user_id=user_id,
            guild_id=guild_id,
            image_field_override=preserved_image,
            image_front_field_override=preserved_image_front,
            alt_forms_override=merged_alt_forms,
            definition_override=definition_override,
            pronunciation=pronunciation,
        )
