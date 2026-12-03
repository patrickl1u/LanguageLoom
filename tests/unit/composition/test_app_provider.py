"""Tests for core application dependency injection."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from dishka import make_container

from anki_builder_app.administration.settings import UserSettingsTransferService
from anki_builder_app.administration.users import UserAdministrationService
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.service import AudioService
from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.anki_runtime.models import AnkiOperationAccessMode
from anki_builder_app.anki_runtime.repository_session import (
    GatewayAnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    CardTemplateRegistry,
    ChineseVocabTemplate,
    EditStateFieldMap,
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.workflows.anki_status import AnkiStatusWorkflow
from anki_builder_app.configuration.runtime import AppConfig, BotConfig, load_app_config
from anki_builder_app.content.corpora.example_retrieval import (
    CompositeCorpusExampleLookupProvider,
    CorpusExampleLookupProvider,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.content.examples import (
    ExampleProvider as ContentExampleProvider,
    TatoebaExampleProvider,
)
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.unihan import UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import WiktionaryUsageNoteSource
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.content.llm.sense_fallback.service import (
    CachedSenseFallbackEnrichmentProvider,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    DEFAULT_SENSE_FALLBACK_MODEL,
)
from anki_builder_app.content.translation import (
    TranslationAudioService,
    TranslationWorkflow,
)
from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.interfaces.discord.edit_sessions.image_uploads import ImageUploadSessions
from anki_builder_app.composition.app_provider import AppProvider
from anki_builder_app.composition.audio_provider import AudioProvider
from anki_builder_app.composition.auto_split_provider import AutoSplitProvider
from anki_builder_app.composition.card_workflow_provider import CardWorkflowProvider
from anki_builder_app.composition.content_provider import ContentProvider
from anki_builder_app.composition.profile_provider import ProfileProvider
from anki_builder_app.composition.registry_provider import RegistryProvider
from anki_builder_app.deck_content.workflows.add_card_examples import (
    AddCardExampleProvider,
    AddCardExampleSourceRegistry,
    LanguagePackAddCardExampleProvider,
)
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactoryService,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.deck_content.workflows.editing.examples import (
    EditExampleService,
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
from anki_builder_app.deck_content.workflows.edit_examples import EditExampleProvider
from anki_builder_app.deck_content.workflows.note_lookup import EditLookupWorkflow
from anki_builder_app.interfaces.discord.workflows.profiles import StudyProfileWorkflow
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveCardStatus
from anki_builder_app.interfaces.discord.workflows.selective_add.requests import prepare_selective_add_preview_for_request
from anki_builder_app.deck_content.workflows.selective_add_unsplit import (
    SelectiveUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionarySeed,
    PreparedSentenceAudioInput,
    GeneratedWordAudioInput,
    LanguagePack,
    LanguagePackRegistry,
    WordAudioInput,
)
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.languages.ja.language_pack import JapaneseLanguagePack
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
)
from anki_builder_app.study_targets.lifecycle import StudyTargetLifecycleService
from anki_builder_app.study_targets.ports import StudyTargetRuntimeCleanup
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.user_onboarding.service import OnboardingService


FAKE_LANGUAGE_PACK_ID = "fake-non-chinese"
FAKE_CARD_TEMPLATE_ID = "fake-vocab"


def _runtime_env(temp_dir: str) -> dict[str, str]:
    return {
        "ANKI_BUILDER_DATA_DIR": str(Path(temp_dir) / "data"),
        "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
        "MEDIA_DIR": str(Path(temp_dir) / "media"),
    }


def _app_config(
    temp_dir: str,
    *,
    deepl_api_key: str = "",
    overrides: dict[str, str] | None = None,
) -> AppConfig:
    values = _runtime_env(temp_dir)
    values.update(overrides or {})
    config = load_app_config(
        values=values,
        bot_config=_config(deepl_api_key=deepl_api_key),
    )
    canonical_user_adapters(config.paths.runtime_root / "profiles.sqlite3")
    return config


def _mark_account_registered(
    container,
    profiles: StudyProfileRepository,
    discord_user_id: int,
) -> None:
    identities = container.get(UserIdentityRepository)
    accounts = container.get(AnkiAccountRepository)
    user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(discord_user_id),
    )
    if user is None:
        raise AssertionError("test profile owner was not persisted")
    account = accounts.account_for_user(user.id)
    if account is None:
        raise AssertionError("test profile account was not persisted")
    accounts.upsert_account(
        replace(
            account,
            registration_status="registered",
            registration_payload_json='{"syncKey":"test-key"}',
        )
    )


class LanguagePackCompositionTests(unittest.TestCase):
    """Verify active profiles resolve a request-scoped language pack."""

    def test_image_upload_admission_is_shared_across_discord_requests(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            container = create_app_container(_app_config(temp_dir))
            try:
                with container() as first:
                    uploads = first.get(ImageUploadSessions)
                    token = uploads.claim(1, 10)
                    self.assertIsNotNone(token)
                with container() as second:
                    other_panel = second.get(ImageUploadSessions)
                    self.assertIsNone(other_panel.claim(1, 10))
                    other_panel.release(1, 10, token)
                    self.assertIsNotNone(other_panel.claim(1, 10))
            finally:
                container.close()

    def test_target_policies_are_shared_through_the_app_scope(self) -> None:
        configured = LanguageProfileDefaults(
            language_pack_id="configured-japanese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="ja",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Japanese",
        )
        configured_catalog = StudyTargetDefaults(
            {"configured-japanese": configured}
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            config = replace(
                _app_config(temp_dir),
                study_target_defaults=configured_catalog,
            )
            container = create_app_container(config)
            try:
                defaults = container.get(StudyTargetDefaults)
                runtime_cleanup = container.get(StudyTargetRuntimeCleanup)
                lifecycle = container.get(StudyTargetLifecycleService)
                onboarding = container.get(OnboardingService)
                settings_transfer = container.get(UserSettingsTransferService)
                user_administration = container.get(UserAdministrationService)
            finally:
                container.close()

        self.assertIs(defaults, configured_catalog)
        self.assertIs(
            defaults.for_language(" CONFIGURED-JAPANESE "),
            configured,
        )
        self.assertIs(lifecycle.target_defaults, defaults)
        self.assertIs(onboarding.target_defaults, defaults)
        self.assertIs(settings_transfer.target_defaults, defaults)
        self.assertIs(lifecycle.runtime_cleanup, runtime_cleanup)
        self.assertIs(user_administration.runtime_cleanup, runtime_cleanup)

    def test_container_resolves_default_chinese_language_pack(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            container = create_app_container(_app_config(temp_dir))
            try:
                profile_repository = container.get(StudyProfileRepository)
                profile_repository.upsert_profile(
                    StudyProfile(
                        profile_id="default-chinese",
                        display_name="Personal Chinese",
                        anki_runtime_id="primary",
                        deck_name="Chinese::Default",
                        model_name="Chinese JSON Vocab+++",
                        owner_user_id=123,
                    )
                )
                profile_repository.select_profile_for_user(
                    123,
                    "default-chinese",
                )
                _mark_account_registered(container, profile_repository, 123)
                with container(
                    {DiscordRequestContext: DiscordRequestContext(user_id=123)}
                ) as request:
                    language_pack = request.get(LanguagePack)
                    card_template = request.get(CardTemplate)
                    request_edit_sessions = request.get(EditSessionService)
                template_registry = container.get(CardTemplateRegistry)
                language_pack_registry = container.get(LanguagePackRegistry)
                profile_repository = container.get(StudyProfileRepository)
                runtime_database = container.get(RuntimeDatabase)
                app_edit_sessions = container.get(EditSessionService)
                edit_session_store = container.get(EditSessionStore)
                edit_card_view_factory = container.get(EditCardViewFactoryService)
            finally:
                container.close()

        self.assertIsInstance(language_pack, ChineseLanguagePack)
        self.assertEqual(language_pack.pack_id, "chinese")
        self.assertIsInstance(card_template, ChineseVocabTemplate)
        self.assertIs(template_registry.get(card_template.template_id), card_template)
        self.assertIsInstance(
            template_registry.get("japanese-vocab-v1"), JapaneseVocabTemplate
        )
        self.assertIsInstance(
            language_pack_registry.get("japanese"), JapaneseLanguagePack
        )
        self.assertEqual(
            runtime_database.path,
            Path(temp_dir) / "profiles.sqlite3",
        )
        self.assertIs(request_edit_sessions, app_edit_sessions)
        self.assertIs(app_edit_sessions.store, edit_session_store)
        self.assertIs(edit_card_view_factory.factory, EditCardView)

    def test_container_resolves_translation_workflow_from_config(self) -> None:
        from anki_builder_app.languages.ja.analysis.reading_hints import JapaneseReadingService
        translator = Mock()
        translator.translate.return_value = "novelist"
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("anki_builder_app.composition.audio_provider.DeepLTranslator", return_value=translator) as factory:
                container = create_app_container(_app_config(temp_dir, deepl_api_key="test-key"))
                try:
                    workflow = container.get(TranslationWorkflow)
                    self.assertIsInstance(container.get(JapaneseReadingService), JapaneseReadingService)
                    result = workflow.translate_message("小说家", "ja")
                    self.assertEqual(result.reading.suggestion.corrected_form, "小説家")
                    self.assertEqual(
                        [(part.text, part.reading) for part in result.reading.suggestion.annotations],
                        [("小", "しょう"), ("説", "せつ"), ("家", "か")],
                    )
                finally:
                    container.close()
        factory.assert_called_once_with("test-key")
        translator.translate.assert_called_once_with("小说家", "en-US", source_lang="JA")

    def test_container_injects_audio_facade_into_workflows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            container = create_app_container(_app_config(temp_dir))
            try:
                profile_repository = container.get(StudyProfileRepository)
                profile_repository.upsert_profile(
                    StudyProfile(
                        profile_id="default-chinese",
                        display_name="Personal Chinese",
                        anki_runtime_id="primary",
                        deck_name="Chinese::Default",
                        model_name="Chinese JSON Vocab+++",
                        owner_user_id=123,
                    )
                )
                profile_repository.select_profile_for_user(
                    123,
                    "default-chinese",
                )
                _mark_account_registered(container, profile_repository, 123)
                with container(
                    {DiscordRequestContext: DiscordRequestContext(user_id=123)}
                ) as request:
                    audio_facade = request.get(AudioSynthesisFacade)
                    image_repository = request.get(ImageMapRepository)
                    corpus_service_client = request.get(CorpusServiceClient)
                    corpus_provider = request.get(CorpusExampleLookupProvider)
                    corpus_source_registry = request.get(CorpusExampleSourceRegistry)
                    content_example_provider = request.get(ContentExampleProvider)
                    http_client = request.get(ExternalHttpClient)
                    anki_gateway_factory = request.get(AnkiGatewayClientFactory)
                    anki_repository = request.get(AnkiNoteRepository)
                    tatoeba_source = request.get(TatoebaExampleSource)
                    example_provider = request.get(AddCardExampleProvider)
                    example_source_registry = request.get(AddCardExampleSourceRegistry)
                    edit_example_provider = request.get(EditExampleProvider)
                    sense_fallback_provider = request.get(
                        SenseFallbackEnrichmentProvider
                    )
                    cedict_source = request.get(CedictSource)
                    unihan_source = request.get(UnihanSource)
                    wiktionary_source = request.get(WiktionaryUsageNoteSource)
                    language_pack = request.get(LanguagePack)
                    translation_audio_service = request.get(TranslationAudioService)
                    audio_service = request.get(AudioService)
                    add_cards_workflow = request.get(AddCardsWorkflow)
                    edit_query = request.get(EditNoteQueryService)
                    edit_examples = request.get(EditExampleService)
                    edit_sentence_audio = request.get(EditSentenceAudioService)
                    edit_rebuild = request.get(EditRebuildService)
                    preview_workflow = request.get(SelectiveSensePreviewWorkflow)
                    example_workflow = request.get(SelectiveSenseExampleWorkflow)
                    unsplit_workflow = request.get(SelectiveUnsplitAddWorkflow)
                    sense_split_workflow = request.get(SenseSplitCardWorkflow)
                    profile_workflow = request.get(StudyProfileWorkflow)
                    status_workflow = request.get(AnkiStatusWorkflow)
                    presenter = request.get(DiscordMessagePresenter)
            finally:
                container.close()

        self.assertIsInstance(audio_facade, AudioSynthesisFacade)
        self.assertIs(anki_gateway_factory.http_client, http_client)
        self.assertEqual(anki_gateway_factory.timeout_seconds, 60.0)
        self.assertEqual(anki_repository.client.url, "fake://primary")
        self.assertEqual(audio_facade.language_id, "zh")
        self.assertIs(add_cards_workflow.audio_facade, audio_facade)
        self.assertIsNot(preview_workflow.repository_sessions, add_cards_workflow.repository_sessions)
        self.assertIs(preview_workflow.repository_sessions.operation.access_mode, AnkiOperationAccessMode.READ_ONLY)
        self.assertFalse(preview_workflow.repository_sessions.sync_after_write)
        self.assertIs(preview_workflow.repository_sessions.gateway, anki_gateway_factory)
        self.assertIs(example_workflow.language_pack, language_pack)
        self.assertIs(
            unsplit_workflow.repository_sessions,
            add_cards_workflow.repository_sessions,
        )
        self.assertIs(
            sense_split_workflow.repository_sessions,
            add_cards_workflow.repository_sessions,
        )
        self.assertIs(profile_workflow.active_profile, add_cards_workflow.profile)
        self.assertIs(status_workflow.profile, add_cards_workflow.profile)
        self.assertIs(status_workflow.repository, anki_repository)
        self.assertIsInstance(
            add_cards_workflow.repository_sessions,
            GatewayAnkiNoteRepositorySessionFactory,
        )
        self.assertIs(
            add_cards_workflow.repository_sessions.profile,
            add_cards_workflow.profile,
        )
        self.assertIsInstance(presenter, DiscordMessagePresenter)
        self.assertIs(add_cards_workflow.image_repository, image_repository)
        self.assertIs(add_cards_workflow.example_provider, example_provider)
        self.assertIs(example_provider, example_source_registry)
        self.assertIsInstance(
            example_source_registry.providers[0], LanguagePackAddCardExampleProvider
        )
        self.assertIs(example_source_registry.providers[1].provider, corpus_provider)
        self.assertIs(
            example_source_registry.providers[1].source_registry, corpus_source_registry
        )
        self.assertIs(
            example_source_registry.providers[2].provider, content_example_provider
        )
        self.assertIsInstance(corpus_service_client, CorpusServiceClient)
        self.assertEqual(corpus_service_client.base_url, "http://127.0.0.1:8792")
        self.assertEqual(corpus_service_client.timeout_seconds, 15.0)
        self.assertIsInstance(corpus_provider, CompositeCorpusExampleLookupProvider)
        self.assertIs(corpus_provider.providers[0], corpus_service_client)
        self.assertIsInstance(content_example_provider, TatoebaExampleProvider)
        self.assertIs(content_example_provider.source_adapter, tatoeba_source)
        self.assertIs(tatoeba_source._http_client, http_client)
        self.assertIs(unihan_source._http_client, http_client)
        self.assertIs(wiktionary_source._http_client, http_client)
        self.assertIs(language_pack.kaikki_source._http_client, http_client)
        self.assertIs(corpus_provider.providers[1].http_client, http_client)
        self.assertEqual(
            content_example_provider.log_context.profile_id, "default-chinese"
        )
        self.assertEqual(content_example_provider.log_context.provider_id, "tatoeba")
        self.assertEqual(content_example_provider.language_code, "cmn")
        self.assertEqual(
            content_example_provider.cache_scope,
            "profile:default-chinese||language:chinese||template:chinese-vocab-v1",
        )
        self.assertIs(language_pack.cedict_source, cedict_source)
        self.assertIs(language_pack.unihan_source, unihan_source)
        self.assertIs(language_pack.wiktionary_source, wiktionary_source)
        self.assertEqual(
            cedict_source.path,
            Path(temp_dir) / "data" / "dictionaries" / "cedict_ts.u8",
        )
        self.assertEqual(
            unihan_source.settings.zip_path,
            Path(temp_dir) / "data" / "dictionaries" / "Unihan.zip",
        )
        self.assertEqual(
            wiktionary_source.settings.cache_path,
            Path(temp_dir) / "cache" / "wiktionary_cache.json",
        )
        profile_root = (
            Path(temp_dir)
            / "profiles"
            / "default-chinese"
            / "chinese"
            / "chinese-vocab-v1"
        )
        self.assertIs(
            add_cards_workflow.sense_fallback_provider, sense_fallback_provider
        )
        self.assertIs(translation_audio_service.audio_service, audio_service)
        self.assertIs(
            translation_audio_service.language_packs.get("chinese"), language_pack
        )
        self.assertEqual(
            translation_audio_service.media_dir,
            Path(temp_dir) / "media" / "translations",
        )
        self.assertEqual(add_cards_workflow.media_dir, profile_root / "media")
        self.assertIs(edit_sentence_audio.audio_facade, audio_facade)
        self.assertIs(edit_examples.example_provider, edit_example_provider)
        self.assertIs(edit_examples.example_provider.corpus_provider, corpus_provider)
        self.assertIs(
            edit_examples.example_provider.corpus_source_registry, corpus_source_registry
        )
        self.assertIs(edit_examples.sense_fallback_provider, sense_fallback_provider)
        self.assertIsInstance(
            sense_fallback_provider, CachedSenseFallbackEnrichmentProvider
        )
        self.assertIs(sense_fallback_provider.provider.client.http_client, http_client)
        self.assertEqual(
            sense_fallback_provider.config.cache_path,
            profile_root / "cache" / "sense_fallback_cache.json",
        )
        self.assertEqual(edit_rebuild.media_dir, profile_root / "media")
        self.assertIs(
            edit_query.repository_sessions,
            add_cards_workflow.repository_sessions,
        )

    def test_audio_facade_uses_language_pack_when_profile_target_language_is_stale(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            container = create_app_container(_app_config(temp_dir))
            try:
                profile_repository = container.get(StudyProfileRepository)
                profile_repository.upsert_profile(
                    StudyProfile(
                        profile_id="stale-ja",
                        display_name="Stale Japanese",
                        anki_runtime_id="primary",
                        deck_name="Japanese::Deck",
                        model_name="Japanese JSON Vocab",
                        target_language="",
                        language_pack_id="japanese",
                        card_template_id="japanese-vocab-v1",
                        owner_user_id=123,
                    )
                )
                _mark_account_registered(container, profile_repository, 123)
                with container(
                    {
                        DiscordRequestContext: DiscordRequestContext(
                            user_id=123, profile_id="stale-ja"
                        )
                    }
                ) as request:
                    audio_facade = request.get(AudioSynthesisFacade)
                    tatoeba_provider = request.get(ContentExampleProvider)
            finally:
                container.close()

        self.assertEqual(audio_facade.language_id, "ja")
        self.assertIsInstance(tatoeba_provider, TatoebaExampleProvider)
        self.assertEqual(tatoeba_provider.language_code, "jpn")

    def test_request_scope_resolves_profile_selected_non_chinese_pack_and_template(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            container = make_container(
                AudioProvider(),
                AutoSplitProvider(),
                CardWorkflowProvider(),
                ContentProvider(),
                ProfileProvider(),
                RegistryProvider(
                    extra_card_templates=(_FakeNonChineseTemplate(),),
                    extra_language_packs=(_FakeNonChineseLanguagePack(),),
                ),
                AppProvider(),
                context={AppConfig: _app_config(temp_dir)},
            )
            try:
                profile_repository = container.get(StudyProfileRepository)
                profile_repository.upsert_profile(
                    StudyProfile(
                        profile_id="fake-profile",
                        display_name="Fake Language",
                        anki_runtime_id="primary",
                        deck_name="Fake::Deck",
                        model_name="Fake Model",
                        source_language="en",
                        target_language="xx",
                        language_pack_id=FAKE_LANGUAGE_PACK_ID,
                        card_template_id=FAKE_CARD_TEMPLATE_ID,
                        owner_user_id=123,
                    )
                )
                _mark_account_registered(container, profile_repository, 123)
                with patch.object(AnkiGatewayClientFactory, "open_session", side_effect=AssertionError("A dictionary preview must not open Anki")):
                    draft = prepare_selective_add_preview_for_request(
                        container, DiscordRequestContext(user_id=123, profile_id="fake-profile"), "public-word",
                    )
                self.assertIs(draft.card_state_snapshot.status, SelectiveCardStatus.PENDING)
                self.assertTrue(draft.anki_account_binding)
                self.assertEqual(draft.seed_definitions, ("definition:public-word",))
                with container(
                    {
                        DiscordRequestContext: DiscordRequestContext(
                            user_id=123, profile_id="fake-profile"
                        )
                    }
                ) as request:
                    profile = request.get(StudyProfile)
                    language_pack = request.get(LanguagePack)
                    card_template = request.get(CardTemplate)
                    add_cards_workflow = request.get(AddCardsWorkflow)
                    edit_query = request.get(EditNoteQueryService)
                    edit_rebuild = request.get(EditRebuildService)
                    translation_audio_service = request.get(TranslationAudioService)
                    edit_lookup_workflow = request.get(EditLookupWorkflow)
                    audio_facade = request.get(AudioSynthesisFacade)
                    audio_service = request.get(AudioService)
            finally:
                container.close()

        self.assertEqual(profile.profile_id, "fake-profile")
        self.assertIsInstance(language_pack, _FakeNonChineseLanguagePack)
        self.assertIsInstance(card_template, _FakeNonChineseTemplate)
        self.assertIs(add_cards_workflow.language_pack, language_pack)
        self.assertIs(add_cards_workflow.card_template, card_template)
        self.assertEqual(
            add_cards_workflow.media_dir,
            Path(temp_dir)
            / "profiles"
            / "fake-profile"
            / FAKE_LANGUAGE_PACK_ID
            / FAKE_CARD_TEMPLATE_ID
            / "media",
        )
        self.assertIs(edit_query.language_pack, language_pack)
        self.assertIs(edit_query.card_template, card_template)
        self.assertEqual(
            edit_rebuild.media_dir,
            Path(temp_dir)
            / "profiles"
            / "fake-profile"
            / FAKE_LANGUAGE_PACK_ID
            / FAKE_CARD_TEMPLATE_ID
            / "media",
        )
        self.assertEqual(
            translation_audio_service.media_dir,
            Path(temp_dir) / "media" / "translations",
        )
        self.assertIs(translation_audio_service.audio_service, audio_service)
        self.assertIs(
            translation_audio_service.language_packs.get(FAKE_LANGUAGE_PACK_ID),
            language_pack,
        )
        self.assertIs(edit_lookup_workflow.language_pack, language_pack)
        self.assertIs(edit_lookup_workflow.card_template, card_template)
        self.assertEqual(
            edit_query.repository_sessions.profile.profile_id,
            "fake-profile",
        )
        self.assertEqual(audio_facade.language_id, "xx")


class AddCardLLMGenerationCompositionTests(unittest.TestCase):
    """Verify add-card enrichment uses the injected local sense fallback provider."""

    def test_composition_sense_fallback_provider_uses_local_ollama(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env = _sense_fallback_env(temp_dir)
            container = create_app_container(_app_config(temp_dir, overrides=env))
            try:
                with container(
                    {DiscordRequestContext: DiscordRequestContext(user_id=123)}
                ) as request:
                    provider = request.get(SenseFallbackEnrichmentProvider)
            finally:
                container.close()

        self.assertIsInstance(provider, CachedSenseFallbackEnrichmentProvider)
        self.assertTrue(provider.config.enabled)
        self.assertEqual(provider.config.provider_id, "ollama")
        self.assertEqual(provider.config.model, DEFAULT_SENSE_FALLBACK_MODEL)
        self.assertEqual(provider.config.definition_model, DEFAULT_SENSE_FALLBACK_MODEL)
        self.assertEqual(
            provider.config.example_generation_model, DEFAULT_SENSE_FALLBACK_MODEL
        )
        self.assertEqual(
            provider.config.example_judge_model, DEFAULT_SENSE_FALLBACK_MODEL
        )
        self.assertEqual(
            provider.config.cache_path,
            Path(temp_dir)
            / "profiles"
            / "default-chinese"
            / "chinese"
            / "chinese-vocab-v1"
            / "cache"
            / "sense_fallback_cache.json",
        )

    def test_composition_sense_fallback_provider_uses_operation_specific_models(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env = _sense_fallback_env(
                temp_dir,
                SENSE_FALLBACK_OLLAMA_MODEL="qwen3:14b",
                SENSE_FALLBACK_DEFINITION_MODEL="qwen3:14b",
                SENSE_FALLBACK_EXAMPLE_GENERATION_MODEL="qwen3:32b",
                SENSE_FALLBACK_EXAMPLE_JUDGE_MODEL="qwen3:8b",
                SENSE_FALLBACK_THINKING="true",
                SENSE_FALLBACK_EXAMPLE_GENERATION_THINKING="false",
                SENSE_FALLBACK_EXAMPLE_JUDGE_THINKING="false",
            )
            container = create_app_container(_app_config(temp_dir, overrides=env))
            try:
                with container(
                    {DiscordRequestContext: DiscordRequestContext(user_id=123)}
                ) as request:
                    provider = request.get(SenseFallbackEnrichmentProvider)
            finally:
                container.close()

        self.assertIsInstance(provider, CachedSenseFallbackEnrichmentProvider)
        self.assertEqual(provider.config.model, "qwen3:14b")
        self.assertEqual(provider.config.definition_model, "qwen3:14b")
        self.assertEqual(provider.config.example_generation_model, "qwen3:32b")
        self.assertEqual(provider.config.example_judge_model, "qwen3:8b")
        self.assertTrue(provider.config.thinking)
        self.assertTrue(provider.config.definition_thinking)
        self.assertFalse(provider.config.example_generation_thinking)
        self.assertFalse(provider.config.example_judge_thinking)


class _FakeNonChineseTemplate(CardTemplate):
    """Small non-Chinese template used to prove profile-selected composition routing."""

    def __init__(self) -> None:
        super().__init__(
            template_id=FAKE_CARD_TEMPLATE_ID,
            required_fields=("Key", "Front", "Back", "Reading"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(
                primary="Front",
                secondary="Back",
                part_of_speech="PartOfSpeech",
                pronunciation="Reading",
            ),
            pronunciation_label="Reading",
        )

    def render_candidate_fields(self, data):
        return {
            "Key": f"{data.primary}|{data.part_of_speech_key}|{data.pronunciation}",
            "Front": data.primary,
            "Back": " / ".join(data.definitions),
            "PartOfSpeech": data.part_of_speech_label,
            "Reading": data.pronunciation,
        }


class _FakeNonChineseLanguagePack(LanguagePack):
    """Viable non-Chinese pack for request-scoped composition tests."""

    pack_id = FAKE_LANGUAGE_PACK_ID

    def missing_entry_redirect_candidates(self, term: str, primary: str, secondary: str, alternate_forms: list[str]) -> list[str]:
        return []

    def tatoeba_language_code(self) -> str:
        return "xx"

    def lookup_terms(self, word: str) -> list[str]:
        return [word]

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        return DictionaryLookupResult(requested_term=term)

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        return DictionaryForms(term, "")

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=(f"definition:{term}",),
            pronunciation=f"reading:{primary or term}",
            part_of_speech_label=part_of_speech_label,
        )

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        return [
            DictionaryBundle(
                part_of_speech_key=seed.part_of_speech_label.lower(),
                part_of_speech_label=seed.part_of_speech_label,
                definitions=seed.definitions,
                example_text="",
                pronunciation=seed.pronunciation,
                source_url="",
                entries=(),
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        return f"fake-source:{matched_term}" if has_entries else ""

    def usage_notes(
        self, bundles: list[DictionaryBundle], primary: str, term: str
    ) -> str:
        return ""

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        return []

    def canonical_lookup_term(self, term: str) -> str:
        return term

    def secondary_form(self, term: str) -> str:
        return ""

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        return pronunciation

    def character_breakdown(self, primary: str, secondary: str) -> str:
        return ""

    def example_lookup_terms(
        self, primary: str, secondary: str, term: str
    ) -> list[str]:
        return [term]

    def format_example_html(
        self, example_text: str, primary: str, secondary: str
    ) -> str:
        return example_text

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        return GeneratedWordAudioInput(
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def generated_sentence_audio_input(
        self,
        example_html: str,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> PreparedSentenceAudioInput:
        return PreparedSentenceAudioInput(
            sentence_text=example_html,
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def translation_pronunciation_audio_input(
        self, text: str
    ) -> PreparedSentenceAudioInput:
        return PreparedSentenceAudioInput(
            sentence_text=text,
            term_text="",
            pronunciation_hint="",
        )

    def prepare_word_audio_input(self, pronunciation_text: str) -> WordAudioInput:
        return WordAudioInput(
            display_pronunciation=pronunciation_text,
            tts_input=pronunciation_text,
            anki_field_updates={"Reading": pronunciation_text},
        )

    def prepare_sentence_audio_input(self, pronunciation_text: str) -> str:
        return pronunciation_text


def _sense_fallback_env(temp_dir: str, **overrides: str) -> dict[str, str]:
    env = {
        "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
        "SENSE_FALLBACK_OLLAMA_ENABLED": "1",
        "SENSE_FALLBACK_OLLAMA_MODEL": DEFAULT_SENSE_FALLBACK_MODEL,
        "SENSE_FALLBACK_DEFINITION_MODEL": "",
        "SENSE_FALLBACK_EXAMPLE_GENERATION_MODEL": "",
        "SENSE_FALLBACK_EXAMPLE_JUDGE_MODEL": "",
        "SENSE_FALLBACK_THINKING": "false",
        "SENSE_FALLBACK_DEFINITION_THINKING": "",
        "SENSE_FALLBACK_EXAMPLE_GENERATION_THINKING": "",
        "SENSE_FALLBACK_EXAMPLE_JUDGE_THINKING": "",
    }
    env.update(overrides)
    return env


def _config(*, deepl_api_key: str = "") -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese::Default",
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="data/images/image_map.json",
        auto_add_channels={"flashcard-adder"},
        auto_translate_channels={"translate"},
        deepl_api_key=deepl_api_key,
        anki_dry_run=True,
    )





class TranslationLanguageCompositionTests(unittest.TestCase):
    def test_optional_language_definition_reaches_live_workflow_without_enabling_it_by_default(self):
        from anki_builder_app.content.translation import TranslationLanguageRegistry
        from tests.helpers.translation import spanish_translation_language
        translator = Mock()
        translator.translate.return_value = "hola"
        with tempfile.TemporaryDirectory() as temp_dir:
            config = _app_config(temp_dir, deepl_api_key="test-key")
            with patch("anki_builder_app.composition.audio_provider.DeepLTranslator", return_value=translator):
                normal = create_app_container(config)
                extended = create_app_container(config, extra_translation_languages=(spanish_translation_language(),))
                try:
                    self.assertEqual([language.info.code for language in normal.get(TranslationLanguageRegistry).study_languages()], ["zh", "ja"])
                    result = extended.get(TranslationWorkflow).translate_message("%hello", "es")
                    self.assertEqual(result.direction, "english_to_spanish")
                    self.assertEqual(result.reading.display, "hola")
                    self.assertFalse(result.study_language.supports_cards)
                finally:
                    extended.close()
                    normal.close()
        translator.translate.assert_called_once_with("hello", "ES")


if __name__ == "__main__":
    unittest.main()
