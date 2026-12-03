"""Persistence workflow for reviewed unsplit selective-add cards."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.models import (
    AltFormPatch,
    GeneratedNoteCandidate,
    UpsertSummary,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    MutationSyncCoordinator,
)
from anki_builder_app.deck_content.positioning import (
    NewCardPositioningServiceFactory,
)
from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.add_card_candidates import (
    build_candidates_for_term,
    build_candidates_from_bundles,
)
from anki_builder_app.deck_content.workflows.add_card_examples import (
    AddCardExampleProvider,
)
from anki_builder_app.deck_content.workflows.add_card_upsert import (
    upsert_candidate_results,
)
from anki_builder_app.deck_content.workflows.add_card_preparation import (
    prepare_candidate_results,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    validated_bundle_pronunciations,
)
from anki_builder_app.languages import (
    DictionaryLookupResult,
    DictionaryMatch,
    LanguagePack,
)
from anki_builder_app.study_profiles.models import StudyProfile


@dataclass(frozen=True)
class SelectiveUnsplitAddWorkflow:
    """Persist the reviewed unsplit branch of a selective-add session."""

    profile: StudyProfile
    repository_sessions: AnkiNoteRepositorySessionFactory
    card_template: CardTemplate
    positioning_services: NewCardPositioningServiceFactory
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    image_repository: ImageMapRepository
    media_dir: Path
    example_provider: AddCardExampleProvider
    sense_fallback_provider: SenseFallbackEnrichmentProvider
    mutation_identity: MutationIdentity
    sync_coordinator: MutationSyncCoordinator

    def upsert_unsplit(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: Mapping[int, str] | None,
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ) -> UpsertSummary:
        """Write unsplit cards using the readings reviewed in the preview."""

        if preview.disabled_reason:
            lookup = DictionaryLookupResult(
                requested_term=preview.term,
                match=(
                    DictionaryMatch(
                        preview.matched_term,
                        preview.entries,
                        "exact",
                    )
                    if preview.entries
                    else None
                ),
            )
            disabled_candidates = build_candidates_for_term(
                preview.term,
                lookup,
                self.image_repository.load(),
                user_id=user_id,
                guild_id=guild_id,
                language_pack=self.language_pack,
                card_template=self.card_template,
                audio_facade=self.audio_facade,
                example_provider=self.example_provider,
                sense_fallback_provider=self.sense_fallback_provider,
                media_dir=self.media_dir,
            )
            return self._persist(
                preview,
                disabled_candidates,
                user_id=user_id,
                guild_id=guild_id,
                recreate_missing_cards=recreate_missing_cards,
            )

        selected_pronunciations = validated_bundle_pronunciations(
            preview.bundles,
            bundle_pronunciations or {},
        )
        candidates = build_candidates_from_bundles(
            preview.term,
            preview.primary,
            preview.secondary,
            preview.matched_term,
            list(preview.entries),
            list(preview.bundles),
            preview.seed_definitions,
            preview.seed_pronunciation,
            list(preview.alt_forms),
            self.image_repository.load(),
            user_id,
            guild_id,
            language_pack=self.language_pack,
            card_template=self.card_template,
            audio_facade=self.audio_facade,
            example_provider=self.example_provider,
            sense_fallback_provider=self.sense_fallback_provider,
            media_dir=self.media_dir,
            bundle_definition_overrides=preview.bundle_definition_override_map,
            bundle_pronunciations=selected_pronunciations,
            usage_notes_override=preview.usage_notes,
        )
        candidate_queue: list[GeneratedNoteCandidate | AltFormPatch] = list(candidates)
        return self._persist(
            preview,
            candidate_queue,
            user_id=user_id,
            guild_id=guild_id,
            recreate_missing_cards=recreate_missing_cards,
        )

    def _persist(
        self,
        preview: SelectiveAddPreview,
        candidates: list[GeneratedNoteCandidate | AltFormPatch],
        *,
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool,
    ) -> UpsertSummary:
        prepared = prepare_candidate_results(
            candidates,
            user_id=user_id,
            guild_id=guild_id,
            repository_sessions=self.repository_sessions,
            language_pack=self.language_pack,
            card_template=self.card_template,
            audio_facade=self.audio_facade,
            image_repository=self.image_repository,
            example_provider=self.example_provider,
            sense_fallback_provider=self.sense_fallback_provider,
            media_dir=self.media_dir,
        )
        with self.repository_sessions.open() as repository:
            return upsert_candidate_results(
                [preview.term],
                prepared,
                repository=repository,
                card_template=self.card_template,
                positioning_service=self.positioning_services.create(repository),
                language_pack=self.language_pack,
                mutation_identity=self.mutation_identity,
                sync_coordinator=self.sync_coordinator,
                expected_card_state_snapshot=preview.card_state_snapshot,
                recreate_missing_cards=recreate_missing_cards,
            )
