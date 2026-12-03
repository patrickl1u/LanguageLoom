"""Dishka providers for shared audio and translation services."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
import json
from pathlib import Path

from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations

from anki_builder_app.languages.ja.analysis.furigana import FuriganaAlignment, IndexedFuriganaAlignment

from dishka import Provider, Scope, provide

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.factory import (
    create_configured_audio_registry,
    create_edge_tts_engine,
    create_index_tts_backend,
)
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.previews import PREVIEW_ASSETS, VoicePreviews
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, ChineseVoiceSelection
from anki_builder_app.configuration.runtime import AppConfig, BotConfig
from anki_builder_app.content.translation import (
    DeepLTranslator, LanguageDirectionDetector, TranslationAudioService, TranslationWorkflow,
)
from anki_builder_app.languages.chinese.formatting import PinyinFormatter
from anki_builder_app.languages.chinese.script import cc_s2t
from anki_builder_app.languages.ja.analysis.morphology import tokenize
from anki_builder_app.languages.ja.analysis.reading_hints import (
    JapaneseReadingService, JapaneseVariantCandidates, romanize_kana,
)
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.languages.ja.translation import (
    JmDictJapaneseTextEvidence,
)
from anki_builder_app.languages.registry import LanguageRegistry
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.libs.tts.edge_tts import (
    EdgeTtsClient,
    EdgeTtsEngine,
    EdgeTtsLibraryClient,
)
from anki_builder_app.libs.tts.indextts import IndexTtsBackend
from anki_builder_app.study_profiles.language import effective_profile_language
from anki_builder_app.study_profiles.models import StudyProfile

from anki_builder_app.study_profiles.settings import ProfileSettings, ProfileSettingsService
from anki_builder_app.persistence.unit_of_work import ProfileSettingsReader, SqliteProfileSettingsReader
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory

from .context import DiscordRequestContext
from anki_builder_app.content.translation.languages import (TranslationLanguage, TranslationLanguageRegistry, PlainTranslationReadings, TranslationSourceRules)
from anki_builder_app.content.translation.models import TranslationLanguageInfo
from anki_builder_app.content.translation.detection import LinguaTextLanguageIdentifier
from anki_builder_app.languages.chinese.translation import ChineseTranslationReadings, chinese_translation_source_rules
from anki_builder_app.languages.ja.translation_readings import JapaneseTranslationReadings, japanese_translation_source_rules


from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter


@dataclass(frozen=True)
class ChineseProfileSettings:
    """One operation's preferences; absent for other language packs."""

    value: ProfileSettings | None


class AudioProvider(Provider):
    """Provide shared language audio and translation dependencies."""

    def __init__(self, extra_translation_languages: tuple[TranslationLanguage, ...] = ()) -> None:
        super().__init__()
        self._extra_translation_languages = extra_translation_languages

    @provide(scope=Scope.REQUEST)
    def audio_synthesis_facade(
        self,
        profile: StudyProfile,
        audio_service: AudioService,
        voice: ChineseVoiceSelection,
    ) -> AudioSynthesisFacade:
        """Return profile-scoped audio synthesis."""

        return AudioSynthesisFacade(
            service=audio_service,
            language_id=effective_profile_language(profile),
            preset=voice.preset if effective_profile_language(profile) == "zh" else None,
        )

    @provide(scope=Scope.APP)
    def edge_tts_client(self) -> EdgeTtsClient:
        """Return the concrete Edge TTS package adapter."""

        return EdgeTtsLibraryClient()

    @provide(scope=Scope.APP)
    def edge_tts_engine(
        self,
        config: AppConfig,
        client: EdgeTtsClient,
    ) -> EdgeTtsEngine:
        """Return one application-scoped configured Edge engine."""

        return create_edge_tts_engine(config.tts, client)

    @provide(scope=Scope.APP)
    def index_tts_backend(
        self,
        config: AppConfig,
        http_client: ExternalHttpClient,
    ) -> IndexTtsBackend:
        """Return the explicitly selected speech boundary without model ownership."""

        return create_index_tts_backend(config.tts, http_client)

    @provide(scope=Scope.APP)
    def audio_language_registry(
        self,
        config: AppConfig,
        edge_engine: EdgeTtsEngine,
        index_backend: IndexTtsBackend,
    ) -> LanguageRegistry:
        """Return the language registry used by the shared audio service."""

        return create_configured_audio_registry(
            config.tts,
            edge_engine,
            index_backend,
        )

    @provide(scope=Scope.APP)
    def audio_service(self, languages: LanguageRegistry) -> AudioService:
        """Return the shared language-aware audio service."""

        return AudioService(languages)

    @provide(scope=Scope.APP)
    def japanese_furigana_alignment(self) -> FuriganaAlignment:
        resources = files("anki_builder_app.languages.ja").joinpath("resources")
        manifest = json.loads(resources.joinpath("furigana.json").read_text(encoding="utf-8"))
        return IndexedFuriganaAlignment(Path(str(resources.joinpath("furigana.sqlite3"))), manifest["index_sha256"])

    @provide(scope=Scope.APP)
    def japanese_reading_service(self, dictionary: JmDictJapaneseTextEvidence, alignment: FuriganaAlignment) -> JapaneseReadingService:
        return JapaneseReadingService(dictionary, JapaneseVariantCandidates(cc_s2t), tokenize, romanize_kana, alignment)

    @provide(scope=Scope.APP)
    def translation_languages(
        self, japanese_text_evidence: JmDictJapaneseTextEvidence,
        japanese_readings: JapaneseReadingService,
    ) -> TranslationLanguageRegistry:
        return TranslationLanguageRegistry((
            TranslationLanguage(TranslationLanguageInfo("en", "English", "english", "EN", "en-US"), PlainTranslationReadings(), TranslationSourceRules()),
            TranslationLanguage(TranslationLanguageInfo("zh", "Chinese", "chinese", "ZH", "ZH", ("chinese", "cn"), "chinese", True, True), ChineseTranslationReadings(PinyinFormatter()), chinese_translation_source_rules()),
            TranslationLanguage(TranslationLanguageInfo("ja", "Japanese", "japanese", "JA", "JA", ("japanese", "jp"), "japanese", True, True), JapaneseTranslationReadings(japanese_readings), japanese_translation_source_rules(japanese_text_evidence)),
            *self._extra_translation_languages,
        ), pivot="en", default_study="zh")

    @provide(scope=Scope.APP)
    def translation_workflow(
        self,
        config: BotConfig,
        languages: TranslationLanguageRegistry,
    ) -> TranslationWorkflow:
        """Return the configured message translation workflow."""

        return TranslationWorkflow(
            LanguageDirectionDetector(languages, LinguaTextLanguageIdentifier(languages)),
            DeepLTranslator(config.deepl_api_key),
            languages,
        )

    @provide(scope=Scope.APP)
    def example_translations(
        self,
        config: BotConfig,
        executor: ProviderExecutor,
        languages: TranslationLanguageRegistry,
    ) -> ExampleTranslations:
        return ExampleTranslations(
            DeepLTranslator(config.deepl_api_key) if config.deepl_api_key else None,
            executor,
            source_language=languages.study("zh").info.provider_source,
            target_language=languages.pivot.info.provider_target,
        )

    @provide(scope=Scope.REQUEST)
    def translation_audio_service(
        self,
        audio_service: AudioService,
        language_pack_registry: LanguagePackRegistry,
        config: AppConfig,
        voice: ChineseVoiceSelection,
        languages: TranslationLanguageRegistry,
    ) -> TranslationAudioService:
        """Return language-explicit audio synthesis for translation controls."""

        return TranslationAudioService(
            audio_service=audio_service,
            language_packs=language_pack_registry,
            media_dir=config.paths.media_dir / "translations",
            chinese_voice=voice.preset,
            translation_languages=languages,
        )

    @provide(scope=Scope.APP)
    def voice_previews(self, index_backend: IndexTtsBackend) -> VoicePreviews:
        return VoicePreviews(PREVIEW_ASSETS, index_backend)

    @provide(scope=Scope.APP)
    def profile_settings_reader(self, database: RuntimeDatabase) -> ProfileSettingsReader:
        return SqliteProfileSettingsReader(database)

    @provide(scope=Scope.APP)
    def profile_settings(
        self, unit_of_work: CanonicalUnitOfWorkFactory, reader: ProfileSettingsReader,
    ) -> ProfileSettingsService:
        return ProfileSettingsService(unit_of_work, reader)

    @provide(scope=Scope.REQUEST)
    def chinese_profile_settings(
        self, profile: StudyProfile, settings: ProfileSettingsService,
    ) -> ChineseProfileSettings:
        return ChineseProfileSettings(
            settings.read(profile) if profile.language_pack_id == "chinese" else None
        )

    @provide(scope=Scope.REQUEST)
    def chinese_display(
        self, profile: StudyProfile, snapshot: ChineseProfileSettings,
    ) -> ChineseDisplayFormatter:
        language = effective_profile_language(profile)
        return ChineseDisplayFormatter(
            snapshot.value.chinese_display if snapshot.value is not None and language == "zh" else "both",
            language,
        )

    @provide(scope=Scope.REQUEST)
    def chinese_voice_selection(
        self, context: DiscordRequestContext, profile: StudyProfile,
        snapshot: ChineseProfileSettings,
    ) -> ChineseVoiceSelection:
        # No actor means a system operation, never a new user's default.
        return ChineseVoiceSelection(
            CHINESE_INDEX_VOICE if context.user_id is None and profile.owner_user_id is None
            else snapshot.value.voice if snapshot.value is not None
            else CHINESE_INDEX_VOICE
        )
