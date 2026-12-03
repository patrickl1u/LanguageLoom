"""Profile-scoped add-card workflow."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
)
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    MutationSyncCoordinator,
)
from anki_builder_app.deck_content.positioning import (
    NewCardPositioningServiceFactory,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.languages import LanguagePack
from anki_builder_app.study_profiles.models import StudyProfile

from .add_card_candidates import build_candidates
from .add_card_examples import AddCardExampleProvider
from .add_card_preparation import prepare_candidate_results
from .add_card_upsert import upsert_candidate_results


@dataclass(frozen=True)
class AddCardsWorkflow:
    """Profile-scoped add-card workflow with injected runtime dependencies."""

    profile: StudyProfile
    repository_sessions: AnkiNoteRepositorySessionFactory
    card_template: CardTemplate
    positioning_services: NewCardPositioningServiceFactory
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    image_repository: ImageMapRepository
    max_terms_per_command: int
    example_provider: AddCardExampleProvider
    sense_fallback_provider: SenseFallbackEnrichmentProvider
    media_dir: Path
    mutation_identity: MutationIdentity
    sync_coordinator: MutationSyncCoordinator

    def upsert(
        self, raw_terms: str, user_id: int, guild_id: int | None
    ) -> UpsertSummary:
        """Add or update cards in the resolved profile's Anki deck/model."""

        return upsert_candidates(
            raw_terms,
            user_id=user_id,
            guild_id=guild_id,
            repository_sessions=self.repository_sessions,
            positioning_services=self.positioning_services,
            language_pack=self.language_pack,
            card_template=self.card_template,
            audio_facade=self.audio_facade,
            image_repository=self.image_repository,
            max_terms_per_command=self.max_terms_per_command,
            example_provider=self.example_provider,
            sense_fallback_provider=self.sense_fallback_provider,
            media_dir=self.media_dir,
            mutation_identity=self.mutation_identity,
            sync_coordinator=self.sync_coordinator,
        )


def upsert_candidates(
    raw_terms: str,
    user_id: int,
    guild_id: int | None,
    *,
    repository_sessions: AnkiNoteRepositorySessionFactory,
    positioning_services: NewCardPositioningServiceFactory,
    card_template: CardTemplate,
    language_pack: LanguagePack,
    audio_facade: AudioSynthesisFacade,
    image_repository: ImageMapRepository,
    max_terms_per_command: int,
    example_provider: AddCardExampleProvider,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    media_dir: Path,
    mutation_identity: MutationIdentity,
    sync_coordinator: MutationSyncCoordinator,
) -> UpsertSummary:
    """Prepare cards outside Anki, then persist through a bounded session."""

    parsed_terms, candidates = build_candidates(
        raw_terms,
        user_id=user_id,
        guild_id=guild_id,
        language_pack=language_pack,
        card_template=card_template,
        audio_facade=audio_facade,
        image_repository=image_repository,
        max_terms_per_command=max_terms_per_command,
        example_provider=example_provider,
        sense_fallback_provider=sense_fallback_provider,
        media_dir=media_dir,
    )
    prepared = prepare_candidate_results(
        candidates,
        user_id=user_id,
        guild_id=guild_id,
        repository_sessions=repository_sessions,
        language_pack=language_pack,
        card_template=card_template,
        audio_facade=audio_facade,
        image_repository=image_repository,
        example_provider=example_provider,
        sense_fallback_provider=sense_fallback_provider,
        media_dir=media_dir,
    )
    with repository_sessions.open() as repository:
        positioning_service = positioning_services.create(repository)
        return upsert_candidate_results(
            parsed_terms,
            prepared,
            repository=repository,
            card_template=card_template,
            positioning_service=positioning_service,
            language_pack=language_pack,
            mutation_identity=mutation_identity,
            sync_coordinator=sync_coordinator,
        )
