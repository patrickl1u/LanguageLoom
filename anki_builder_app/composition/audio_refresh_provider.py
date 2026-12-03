"""Explicit manual audio-refresh graph, separate from measured proposal assembly."""

from dishka import Provider, Scope, alias, provide

from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio_refresh.edit_mutation import ProvenanceEditNoteMutationService
from anki_builder_app.audio_refresh.ports import AudioRefreshReader, AudioRefreshRepository
from anki_builder_app.audio_refresh.processor import AudioRefreshProcessor
from anki_builder_app.audio_refresh.provenance import SqliteAudioProvenanceRecorder
from anki_builder_app.audio_refresh.provenance_port import AudioProvenanceRecorder
from anki_builder_app.audio_refresh.repository import SqliteAudioRefreshRepository
from anki_builder_app.audio_refresh.runtime import GatewayAudioRefreshRuntime
from anki_builder_app.audio_refresh.service import AudioRefreshService
from anki_builder_app.audio_refresh.worker import AudioRefreshWorker
from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.deck_content.mutation_results import PostWriteSyncCoordinator
from anki_builder_app.deck_content.templates import CardTemplateRegistry
from anki_builder_app.deck_content.workflows.editing.note_mutation import EditNoteMutationService
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.libs.tts.indextts import IndexTtsBackend
from anki_builder_app.observability.audit import AuditEventSink
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory, ProfileSettingsReader
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from anki_builder_app.users.database import RuntimeDatabase


class AudioRefreshProvider(Provider):
    audio_refresh_repository = alias(SqliteAudioRefreshRepository, provides=AudioRefreshRepository)
    audio_refresh_reader = alias(SqliteAudioRefreshRepository, provides=AudioRefreshReader)

    @provide(scope=Scope.APP)
    def sqlite_audio_refresh_repository(self, database: RuntimeDatabase) -> SqliteAudioRefreshRepository:
        return SqliteAudioRefreshRepository(database)

    @provide(scope=Scope.APP)
    def audio_refresh_service(
        self, work: CanonicalUnitOfWorkFactory, reader: ProfileSettingsReader,
        repository: AudioRefreshReader,
    ) -> AudioRefreshService:
        return AudioRefreshService(work, reader, repository)

    @provide(scope=Scope.APP)
    def audio_refresh_runtime(
        self, gateway: AnkiGatewayClientFactory, profiles: StudyProfileRepository,
        settings: ProfileSettingsService, templates: CardTemplateRegistry,
        work: CanonicalUnitOfWorkFactory, audit: AuditEventSink, config: AppConfig,
    ) -> GatewayAudioRefreshRuntime:
        return GatewayAudioRefreshRuntime(
            gateway, profiles, settings, templates, work, audit, config.bot.anki_sync_after_write,
        )

    @provide(scope=Scope.APP)
    def audio_refresh_processor(
        self, runtime: GatewayAudioRefreshRuntime, repository: AudioRefreshRepository,
        languages: LanguagePackRegistry, audio: AudioService, index: IndexTtsBackend,
        config: AppConfig,
    ) -> AudioRefreshProcessor:
        return AudioRefreshProcessor(
            runtime, repository, languages, audio, index,
            config.paths.runtime_root, config.paths.profile_media_dir,
            config.tts.indextts_worker_timeout_seconds,
        )

    @provide(scope=Scope.APP)
    def audio_refresh_worker(
        self, repository: AudioRefreshRepository, processor: AudioRefreshProcessor,
    ) -> AudioRefreshWorker:
        return AudioRefreshWorker(repository, processor)

    @provide(scope=Scope.APP)
    def audio_provenance_recorder(
        self, work: CanonicalUnitOfWorkFactory, templates: CardTemplateRegistry,
        languages: LanguagePackRegistry, index: IndexTtsBackend,
        settings: ProfileSettingsService, profiles: StudyProfileRepository,
    ) -> AudioProvenanceRecorder:
        return SqliteAudioProvenanceRecorder(work, templates, languages, index, settings, profiles)

    @provide(scope=Scope.REQUEST, override=True)
    def provenance_edit_note_mutation(
        self, repository: AnkiNoteRepository, coordinator: PostWriteSyncCoordinator,
        provenance: AudioProvenanceRecorder,
    ) -> EditNoteMutationService:
        return ProvenanceEditNoteMutationService(repository, coordinator, provenance)
