"""Dishka providers for profile-scoped card workflow orchestration."""

from __future__ import annotations

from dishka import Provider, Scope, provide
from anki_builder_app.interfaces.discord.workflows.selective_add.card_status import SelectivePreviewTasks

from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
    ReadOnlyAnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.auto_split_mutation_journal import (
    SqliteAutoSplitMutationJournal,
)
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.configuration.runtime import AppConfig, BotConfig
from anki_builder_app.content.auto_split.policy_release import AutoSplitPolicyRelease
from anki_builder_app.content.auto_split.ports import (
    AutoSplitPolicyEvidenceSink,
    SenseAutoSplitProvider,
)
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupProvider,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.content.definition_lookup import DefinitionLookupProvider
from anki_builder_app.content.examples import ExampleProvider as ContentExampleProvider
from anki_builder_app.content.examples.beginner_tatoeba import BeginnerExampleCandidateProvider
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.deck_content.positioning import (
    NewCardPositioningService,
    NewCardPositioningServiceFactory,
    WordFrequencyLookupRepository,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PostWriteSyncCoordinator,
)
from anki_builder_app.user_sync.post_write import DurablePostWriteSyncCoordinator
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory
from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.anki_status import AnkiStatusWorkflow
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
    AutoSplitReviewWorkflow,
)
from anki_builder_app.deck_content.workflows.browse_notes import BrowseNotesWorkflow
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactoryService,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.deck_content.workflows.add_card_examples import (
    AddCardExampleProvider,
)
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.deck_content.workflows.add_card_undo import (
    AddCardUndoWorkflow,
)
from anki_builder_app.deck_content.workflows.edit_examples import EditExampleProvider
from anki_builder_app.deck_content.workflows.note_lookup import EditLookupWorkflow
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
)
from anki_builder_app.deck_content.workflows.editing.examples import (
    EditExampleService,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.interfaces.discord.workflows.profiles import StudyProfileWorkflow
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_unsplit import (
    SelectiveUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
)
from anki_builder_app.languages import LanguagePack
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository

from .context import AnkiRequestOperationIdentity, DiscordRequestContext


class CardWorkflowProvider(Provider):
    """Provide card policies, positioning, and request-scoped workflows."""

    @provide(scope=Scope.APP)
    def selective_preview_status_tasks(self) -> SelectivePreviewTasks:
        return SelectivePreviewTasks()

    @provide(scope=Scope.APP)
    def anki_access_policy(
        self, config: BotConfig, identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
    ) -> AnkiAccessPolicy:
        """Return the personal Anki collection authorization policy."""

        return AnkiAccessPolicy(identities, accounts, config.add_card_required_user_ids)

    @provide(scope=Scope.APP)
    def discord_message_presenter(self) -> DiscordMessagePresenter:
        """Return Discord message payload presenter."""

        return DiscordMessagePresenter()

    @provide(scope=Scope.REQUEST)
    def mutation_identity(
        self,
        operation_identity: AnkiRequestOperationIdentity,
    ) -> MutationIdentity:
        """Return the application mutation identity for this request."""

        return MutationIdentity(operation_identity.operation_id)

    @provide(scope=Scope.REQUEST)
    def post_write_sync_coordinator(
        self,
        unit_of_work: CanonicalUnitOfWorkFactory,
        operation: AnkiOperationContext,
    ) -> PostWriteSyncCoordinator:
        """Return durable recovery for the active account mutation."""

        if operation.app_user_id is None:
            raise PermissionError("Anki mutations require an owned account")
        return DurablePostWriteSyncCoordinator(
            unit_of_work=unit_of_work,
            app_user_id=operation.app_user_id,
            operation_name=operation.operation_name,
        )

    @provide(scope=Scope.APP)
    def edit_session_store(self) -> EditSessionStore:
        """Return process-owned Discord edit session storage."""

        return EditSessionStore()

    @provide(scope=Scope.APP)
    def edit_session_service(
        self,
        store: EditSessionStore,
    ) -> EditSessionService:
        return EditSessionService(store)

    @provide(scope=Scope.APP)
    def selective_add_session_service(
        self,
        store: EditSessionStore,
    ) -> SelectiveAddSessionService:
        return SelectiveAddSessionService(store)

    @provide(scope=Scope.APP)
    def rebuild_session_service(
        self,
        store: EditSessionStore,
    ) -> RebuildSessionService:
        return RebuildSessionService(store)

    @provide(scope=Scope.APP)
    def example_picker_session_service(
        self,
        store: EditSessionStore,
    ) -> ExamplePickerSessionService:
        return ExamplePickerSessionService(store)

    @provide(scope=Scope.APP)
    def word_audio_session_service(
        self,
        store: EditSessionStore,
    ) -> WordAudioSessionService:
        return WordAudioSessionService(store)

    @provide(scope=Scope.APP)
    def sentence_audio_session_service(
        self,
        store: EditSessionStore,
    ) -> SentenceAudioSessionService:
        return SentenceAudioSessionService(store)

    @provide(scope=Scope.APP)
    def edit_card_view_factory(self) -> EditCardViewFactoryService:
        """Return the explicit main-editor construction boundary."""

        return EditCardViewFactoryService(EditCardView)

    @provide(scope=Scope.REQUEST)
    def audit_context(
        self,
        profile: StudyProfile,
        context: DiscordRequestContext,
        operation_identity: AnkiRequestOperationIdentity,
    ) -> AuditContext:
        """Return request metadata for audit events."""

        return AuditContext(
            operation_id=operation_identity.operation_id,
            profile_id=profile.profile_id,
            actor_user_id=context.user_id,
            subject_user_id=context.user_id,
            guild_id=context.guild_id,
            channel_id=context.channel_id,
        )

    @provide(scope=Scope.REQUEST)
    def word_frequency_repository(
        self,
        corpus_client: CorpusServiceClient,
    ) -> WordFrequencyLookupRepository:
        """Bind queue positioning to the shared corpus service."""

        return corpus_client

    @provide(scope=Scope.REQUEST)
    def new_card_positioning_service(
        self,
        repository: AnkiNoteRepository,
        card_template: CardTemplate,
        frequency_repository: WordFrequencyLookupRepository,
    ) -> NewCardPositioningService:
        """Return profile-scoped new-card queue positioning."""

        return NewCardPositioningService(
            repository=repository,
            card_template=card_template,
            frequency_repository=frequency_repository,
        )

    @provide(scope=Scope.REQUEST)
    def new_card_positioning_service_factory(
        self,
        card_template: CardTemplate,
        frequency_repository: WordFrequencyLookupRepository,
    ) -> NewCardPositioningServiceFactory:
        """Return deferred positioning bound inside a short Anki session."""

        return NewCardPositioningServiceFactory(
            card_template=card_template,
            frequency_repository=frequency_repository,
        )

    @provide(scope=Scope.REQUEST)
    def add_cards_workflow(
        self,
        profile: StudyProfile,
        repository_sessions: AnkiNoteRepositorySessionFactory,
        card_template: CardTemplate,
        positioning_services: NewCardPositioningServiceFactory,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        image_repository: ImageMapRepository,
        example_provider: AddCardExampleProvider,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
        config: BotConfig,
        app_config: AppConfig,
        mutation_identity: MutationIdentity,
        sync_coordinator: PostWriteSyncCoordinator,
    ) -> AddCardsWorkflow:
        """Return the profile-scoped add-card workflow."""

        return AddCardsWorkflow(
            profile=profile,
            repository_sessions=repository_sessions,
            card_template=card_template,
            positioning_services=positioning_services,
            language_pack=language_pack,
            audio_facade=audio_facade,
            image_repository=image_repository,
            max_terms_per_command=config.max_terms_per_command,
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
            media_dir=app_config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
            mutation_identity=mutation_identity,
            sync_coordinator=sync_coordinator,
        )

    @provide(scope=Scope.REQUEST)
    def add_card_undo_workflow(
        self,
        repository: AnkiNoteRepository,
        mutation_identity: MutationIdentity,
        sync_coordinator: PostWriteSyncCoordinator,
    ) -> AddCardUndoWorkflow:
        """Return exact rollback for pure new-note add operations."""

        return AddCardUndoWorkflow(
            repository=repository,
            mutation_identity=mutation_identity,
            sync_coordinator=sync_coordinator,
        )

    @provide(scope=Scope.REQUEST)
    def selective_sense_preview_workflow(
        self,
        profile: StudyProfile,
        repository_sessions: ReadOnlyAnkiNoteRepositorySessionFactory,
        card_template: CardTemplate,
        language_pack: LanguagePack,
        definition_lookup_provider: DefinitionLookupProvider,
    ) -> SelectiveSensePreviewWorkflow:
        """Return dictionary preview and definition enrichment operations."""

        return SelectiveSensePreviewWorkflow(
            repository_sessions=repository_sessions,
            card_template=card_template,
            language_pack=language_pack,
            definition_lookup_provider=definition_lookup_provider,
            example_difficulty=profile.example_difficulty,
        )

    @provide(scope=Scope.REQUEST)
    def auto_split_review_workflow(
        self,
        profile: StudyProfile,
        exposure: AutoSplitExposurePolicy,
        provider: SenseAutoSplitProvider,
        release: AutoSplitPolicyRelease,
        evidence_sink: AutoSplitPolicyEvidenceSink,
    ) -> AutoSplitReviewWorkflow:
        """Return read-only proposal mapping for explicit Discord review."""

        return AutoSplitReviewWorkflow(
            profile=profile,
            exposure=exposure,
            provider=provider,
            release=release,
            evidence_sink=evidence_sink,
        )

    @provide(scope=Scope.REQUEST)
    def selective_sense_example_workflow(
        self,
        profile: StudyProfile,
        beginner_ranker: ChineseBeginnerExampleRanker,
        beginner_forms: BeginnerFormPolicy,
        language_pack: LanguagePack,
        corpus_provider: CorpusExampleLookupProvider,
        corpus_source_registry: CorpusExampleSourceRegistry,
        tatoeba_provider: ContentExampleProvider,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
        beginner_tatoeba_provider: BeginnerExampleCandidateProvider,
        config: AppConfig,
    ) -> SelectiveSenseExampleWorkflow:
        """Return selective-sense corpus and reviewed generation operations."""

        return SelectiveSenseExampleWorkflow(
            language_pack=language_pack,
            corpus_provider=corpus_provider,
            corpus_source_registry=corpus_source_registry,
            tatoeba_provider=tatoeba_provider,
            sense_fallback_provider=sense_fallback_provider,
            beginner_tatoeba_provider=beginner_tatoeba_provider,
            example_lookup_timeout_seconds=config.corpus.edit_lookup_timeout_seconds,
            difficulty=profile.example_difficulty if profile.language_pack_id == "chinese" else "advanced",
            beginner_ranker=beginner_ranker,
            beginner_forms=beginner_forms,
        )

    @provide(scope=Scope.REQUEST)
    def selective_unsplit_add_workflow(
        self,
        profile: StudyProfile,
        repository_sessions: AnkiNoteRepositorySessionFactory,
        card_template: CardTemplate,
        positioning_services: NewCardPositioningServiceFactory,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        image_repository: ImageMapRepository,
        example_provider: AddCardExampleProvider,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
        config: AppConfig,
        mutation_identity: MutationIdentity,
        sync_coordinator: PostWriteSyncCoordinator,
    ) -> SelectiveUnsplitAddWorkflow:
        """Return persistence for the reviewed unsplit add branch."""

        return SelectiveUnsplitAddWorkflow(
            profile=profile,
            repository_sessions=repository_sessions,
            card_template=card_template,
            positioning_services=positioning_services,
            language_pack=language_pack,
            audio_facade=audio_facade,
            image_repository=image_repository,
            media_dir=config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
            mutation_identity=mutation_identity,
            sync_coordinator=sync_coordinator,
        )

    @provide(scope=Scope.REQUEST)
    def sense_split_card_workflow(
        self,
        profile: StudyProfile,
        operation: AnkiOperationContext,
        repository_sessions: AnkiNoteRepositorySessionFactory,
        card_template: CardTemplate,
        positioning_services: NewCardPositioningServiceFactory,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        image_repository: ImageMapRepository,
        config: AppConfig,
        mutation_identity: MutationIdentity,
        sync_coordinator: PostWriteSyncCoordinator,
        database: RuntimeDatabase,
    ) -> SenseSplitCardWorkflow:
        """Return persistence for reviewed sense-split cards."""

        if operation.app_user_id is None:
            raise PermissionError("sense-split mutations require an owned account")

        return SenseSplitCardWorkflow(
            profile=profile,
            repository_sessions=repository_sessions,
            card_template=card_template,
            positioning_services=positioning_services,
            language_pack=language_pack,
            audio_facade=audio_facade,
            image_repository=image_repository,
            media_dir=config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
            mutation_identity=mutation_identity,
            app_user_id=operation.app_user_id,
            sync_coordinator=sync_coordinator,
            mutation_journal=SqliteAutoSplitMutationJournal(database),
        )

    @provide(scope=Scope.REQUEST)
    def edit_note_query_service(
        self,
        repository_sessions: AnkiNoteRepositorySessionFactory,
        card_template: CardTemplate,
        language_pack: LanguagePack,
    ) -> EditNoteQueryService:
        """Return profile-scoped note lookup and rendering."""

        return EditNoteQueryService(
            repository_sessions=repository_sessions,
            card_template=card_template,
            language_pack=language_pack,
        )

    @provide(scope=Scope.REQUEST)
    def edit_note_mutation_service(
        self,
        repository: AnkiNoteRepository,
        sync_coordinator: PostWriteSyncCoordinator,
    ) -> EditNoteMutationService:
        """Return optimistic note persistence for the active profile."""

        return EditNoteMutationService(
            repository=repository,
            sync_coordinator=sync_coordinator,
        )

    @provide(scope=Scope.REQUEST)
    def edit_word_audio_service(
        self,
        profile: StudyProfile,
        query: EditNoteQueryService,
        mutations: EditNoteMutationService,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        config: AppConfig,
    ) -> EditWordAudioService:
        """Return word-audio editing for the active profile."""

        return EditWordAudioService(
            query=query,
            mutations=mutations,
            language_pack=language_pack,
            audio_facade=audio_facade,
            media_dir=config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
        )

    @provide(scope=Scope.REQUEST)
    def edit_sentence_audio_service(
        self,
        profile: StudyProfile,
        query: EditNoteQueryService,
        mutations: EditNoteMutationService,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        config: AppConfig,
    ) -> EditSentenceAudioService:
        """Return sentence-audio editing for the active profile."""

        return EditSentenceAudioService(
            query=query,
            mutations=mutations,
            language_pack=language_pack,
            audio_facade=audio_facade,
            media_dir=config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
        )

    @provide(scope=Scope.REQUEST)
    def edit_rebuild_service(
        self,
        profile: StudyProfile,
        query: EditNoteQueryService,
        mutations: EditNoteMutationService,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        config: AppConfig,
    ) -> EditRebuildService:
        """Return rebuild previews and persistence for the active profile."""

        return EditRebuildService(
            query=query,
            mutations=mutations,
            language_pack=language_pack,
            audio_facade=audio_facade,
            media_dir=config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
        )

    @provide(scope=Scope.REQUEST)
    def edit_example_service(
        self,
        query: EditNoteQueryService,
        sentence_audio: EditSentenceAudioService,
        language_pack: LanguagePack,
        edit_example_provider: EditExampleProvider,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
    ) -> EditExampleService:
        """Return example selection for the active profile."""

        return EditExampleService(
            query=query,
            sentence_audio=sentence_audio,
            language_pack=language_pack,
            example_provider=edit_example_provider,
            sense_fallback_provider=sense_fallback_provider,
        )

    @provide(scope=Scope.REQUEST)
    def edit_definition_service(
        self,
        query: EditNoteQueryService,
        mutations: EditNoteMutationService,
        language_pack: LanguagePack,
        definition_lookup_provider: DefinitionLookupProvider,
    ) -> EditDefinitionService:
        """Return definition review for the active profile."""

        return EditDefinitionService(
            query=query,
            mutations=mutations,
            language_pack=language_pack,
            definition_lookup_provider=definition_lookup_provider,
        )

    @provide(scope=Scope.REQUEST)
    def edit_lookup_workflow(
        self,
        profile: StudyProfile,
        repository: AnkiNoteRepository,
        card_template: CardTemplate,
        language_pack: LanguagePack,
    ) -> EditLookupWorkflow:
        """Return the profile-scoped edit note lookup workflow."""

        return EditLookupWorkflow(
            profile=profile,
            repository=repository,
            card_template=card_template,
            language_pack=language_pack,
        )

    @provide(scope=Scope.REQUEST)
    def browse_notes_workflow(
        self,
        profile: StudyProfile,
        repository: AnkiNoteRepository,
        card_template: CardTemplate,
    ) -> BrowseNotesWorkflow:
        """Return target-aware note browsing for the selected profile."""

        return BrowseNotesWorkflow(
            repository=repository,
            card_template=card_template,
            profile_id=profile.profile_id,
        )

    @provide(scope=Scope.REQUEST)
    def study_profile_workflow(
        self,
        repository: StudyProfileRepository,
        context: DiscordRequestContext,
        config: BotConfig,
        profile: StudyProfile,
        audit_logger: AuditEventSink,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
    ) -> StudyProfileWorkflow:
        """Return the profile management workflow."""

        return StudyProfileWorkflow(
            repository=repository,
            context=context,
            config=config,
            active_profile=profile,
            audit_logger=audit_logger,
            identities=identities,
            accounts=accounts,
        )

    @provide(scope=Scope.REQUEST)
    def anki_status_workflow(
        self,
        profile: StudyProfile,
        repository: AnkiNoteRepository,
    ) -> AnkiStatusWorkflow:
        """Return the profile-scoped status workflow."""

        return AnkiStatusWorkflow(profile=profile, repository=repository)
