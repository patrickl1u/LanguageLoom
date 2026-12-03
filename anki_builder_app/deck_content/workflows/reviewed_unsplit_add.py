"""Persistence workflow for reviewed unsplit selective-add cards."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
)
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
    allow_seed_definitions,
    build_candidates_from_bundles,
)
from anki_builder_app.deck_content.workflows.add_card_upsert import (
    upsert_candidate_results,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    validated_bundle_pronunciations,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    LanguageExample,
    LanguagePack,
)
from anki_builder_app.study_profiles.models import StudyProfile

from .selective_add_models import (
    SelectiveExampleCandidate,
    selective_part_of_speech_key,
)
from .selective_add_preview import (
    definition_lookup_source_url,
    selected_preview_pronunciation,
)
from .unsplit_examples import unsplit_example_targets, validated_unsplit_examples


@dataclass(frozen=True)
class ConfirmedExampleProvider:
    """Supply exactly the reviewed sentence at the existing candidate-builder port."""

    example: LanguageExample

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample:
        return self.example


@dataclass(frozen=True)
class ReviewedUnsplitAddWorkflow:
    """Build whole-entry cards with explicit examples, then use the canonical write lane."""

    profile: StudyProfile
    repository_sessions: AnkiNoteRepositorySessionFactory
    card_template: CardTemplate
    positioning_services: NewCardPositioningServiceFactory
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    image_repository: ImageMapRepository
    media_dir: Path
    sense_fallback_provider: SenseFallbackEnrichmentProvider
    mutation_identity: MutationIdentity
    sync_coordinator: MutationSyncCoordinator

    def save(
        self,
        preview: SelectiveAddPreview,
        *,
        selected_examples: Mapping[str, SelectiveExampleCandidate],
        bundle_pronunciations: Mapping[int, str],
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ) -> UpsertSummary:
        if preview.disabled_reason:
            raise ValueError("Use the alternate-form review for this entry.")
        examples = validated_unsplit_examples(preview, selected_examples)
        targets = unsplit_example_targets(preview)
        image_map = self.image_repository.load()
        candidates: list[GeneratedNoteCandidate | AltFormPatch] = []
        is_definition_card = (
            preview.definition_override is not None
            or preview.definition_lookup is not None
        )
        readings = (
            {}
            if is_definition_card
            else validated_bundle_pronunciations(preview.bundles, bundle_pronunciations)
        )
        seed_definitions = (
            preview.seed_definitions
            if allow_seed_definitions(list(preview.entries), list(preview.bundles))
            else ()
        )
        for target in targets:
            index = target.bundle_index
            override = preview.bundle_definition_override_map.get(index)
            if is_definition_card:
                override = preview.definition_override
                result = preview.definition_lookup
                if override is None:
                    if result is None or not result.has_definition:
                        raise ValueError("Add a definition before saving.")
                    override = DefinitionOverride(
                        definition=result.definition_en,
                        source=result.definition_source,
                        part_of_speech=target.pos_label,
                        definition_flag=LLM_GENERATED_EXAMPLE_FLAG,
                    )
                pronunciation = selected_preview_pronunciation(
                    preview, self.language_pack, bundle_pronunciations
                )
                bundle = DictionaryBundle(
                    part_of_speech_key=selective_part_of_speech_key(target.pos_label),
                    part_of_speech_label=target.pos_label,
                    definitions=target.definitions,
                    pronunciation=pronunciation,
                    example_text="",
                    source_url=definition_lookup_source_url(result)
                    if result is not None
                    else "",
                )
            else:
                bundle = preview.bundles[index]
                pronunciation = readings[index]
            built = build_candidates_from_bundles(
                preview.term,
                preview.primary,
                preview.secondary,
                preview.matched_term,
                list(preview.entries),
                [bundle],
                seed_definitions,
                preview.seed_pronunciation,
                list(preview.alt_forms),
                image_map,
                user_id,
                guild_id,
                language_pack=self.language_pack,
                card_template=self.card_template,
                audio_facade=self.audio_facade,
                media_dir=self.media_dir,
                example_provider=ConfirmedExampleProvider(examples[index]),
                sense_fallback_provider=self.sense_fallback_provider,
                bundle_definition_overrides={0: override}
                if override is not None
                else {},
                bundle_pronunciations={0: pronunciation},
                usage_notes_override=preview.usage_notes,
            )
            if len(built) != 1 or built[0].note_key != target.note_key:
                raise ValueError("The card identity changed. Review a fresh preview.")
            candidates.extend(built)
        with self.repository_sessions.open() as repository:
            return upsert_candidate_results(
                [preview.term],
                candidates,
                repository=repository,
                card_template=self.card_template,
                positioning_service=self.positioning_services.create(repository),
                language_pack=self.language_pack,
                mutation_identity=self.mutation_identity,
                sync_coordinator=self.sync_coordinator,
                expected_card_state_snapshot=preview.card_state_snapshot,
                recreate_missing_cards=recreate_missing_cards,
            )
