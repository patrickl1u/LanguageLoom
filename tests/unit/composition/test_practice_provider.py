"""Tests for practice subsystem composition."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.composition.practice_provider import PracticeProvider
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.practice.application.idle_prefetch import (
    IdlePrefetchSettings,
    PracticeIdlePrefetchLoop,
)
from anki_builder_app.practice.application.ports import PracticeLLMProvider, ReadingContextProvider
from anki_builder_app.practice.application.prefetch import PracticePassagePrefetcher
from anki_builder_app.practice.application.reading import ReadingDrillProvider
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.application.writing import WritingDrillProvider
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.infrastructure.anki.unit_of_work import (
    GatewayPracticeAnkiUnitOfWork,
)
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.practice.infrastructure.corpus.reading_context import NullReadingContextProvider
from anki_builder_app.practice.infrastructure.llm.disabled import DisabledProvider
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.infrastructure.persistence.passage_cache import PracticePassageCache
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)


class PracticeProviderTests(unittest.TestCase):
    def test_container_resolves_one_consistent_practice_graph(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = load_app_config(
                values={
                    "ANKI_BUILDER_DATA_DIR": str(Path(temp_dir) / "data"),
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "MEDIA_DIR": str(Path(temp_dir) / "media"),
                }
            )
            canonical_user_adapters(
                config.paths.runtime_root / "profiles.sqlite3"
            )
            container = create_app_container(config)
            try:
                profiles = container.get(StudyProfileRepository)
                profiles.upsert_profile(
                    StudyProfile(
                        profile_id="practice-zh",
                        display_name="Practice Chinese",
                        anki_runtime_id="primary",
                        deck_name="Chinese",
                        model_name="Chinese JSON Vocab+++",
                        owner_user_id=123,
                    )
                )
                profiles.select_profile_for_user(123, "practice-zh")
                identities = container.get(UserIdentityRepository)
                accounts = container.get(AnkiAccountRepository)
                user = identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    "123",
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
                        registration_payload_json='{"syncKey":"practice-key"}',
                    )
                )
                practice_config = container.get(PracticeConfig)
                llm_provider = container.get(PracticeLLMProvider)
                activity_log = container.get(PracticeActivityLog)
                passage_cache = container.get(PracticePassageCache)
                context_provider = container.get(ReadingContextProvider)
                reading_provider = container.get(ReadingDrillProvider)
                writing_provider = container.get(WritingDrillProvider)
                idle_settings = container.get(IdlePrefetchSettings)
                with container(
                    {
                        DiscordRequestContext: DiscordRequestContext(
                            user_id=123
                        )
                    }
                ) as request:
                    tts_service = request.get(PracticeTTSService)
                    audio_service = request.get(PracticeAudioService)
                    anki = request.get(GatewayPracticeAnkiUnitOfWork)
                    service = request.get(PracticeService)
                    prefetcher = request.get(PracticePassagePrefetcher)
                    idle_loop = request.get(PracticeIdlePrefetchLoop)
            finally:
                container.close()

        self.assertIs(practice_config, config.practice)
        self.assertIsInstance(llm_provider, DisabledProvider)
        self.assertEqual(activity_log.path, practice_config.paths.database_path)
        self.assertEqual(anki.deck_name, practice_config.progress_deck_name)
        self.assertEqual(
            anki.sync_before_progress,
            practice_config.sync.sync_before_progress,
        )
        self.assertEqual(anki.profile_sync_state, {"syncKey": "practice-key"})
        self.assertIsInstance(context_provider, NullReadingContextProvider)
        self.assertIs(service.anki, anki)
        self.assertIs(service.llm_provider, llm_provider)
        self.assertIs(service.reading_provider, reading_provider)
        self.assertIs(service.writing_provider, writing_provider)
        self.assertIs(service.activity_log, activity_log)
        self.assertIs(audio_service.tts_service, tts_service)
        self.assertEqual(tts_service.output_dir, practice_config.paths.audio_dir)
        self.assertEqual(tts_service.audio_facade.language_id, "zh")
        self.assertIs(prefetcher.service, service)
        self.assertIs(prefetcher.cache, passage_cache)
        self.assertIs(prefetcher.context_provider, context_provider)
        self.assertIs(idle_loop.settings, idle_settings)
        self.assertIs(idle_loop.cache, passage_cache)
        self.assertIs(idle_loop.prefetcher, prefetcher)

    def test_llm_selection_uses_the_configured_backend_without_fallback_factories(self) -> None:
        config = load_app_config(values={}).practice
        provider = PracticeProvider()

        selected_types = {
            backend: type(
                provider.practice_llm_provider(
                    replace(config, llm=replace(config.llm, provider=backend))
                )
            ).__name__
            for backend in ("disabled", "ollama", "llama_cpp")
        }

        self.assertEqual(
            selected_types,
            {
                "disabled": "DisabledProvider",
                "ollama": "OllamaProvider",
                "llama_cpp": "LlamaCppProvider",
            },
        )

    def test_reading_context_uses_shared_client_only_when_enabled(self) -> None:
        config = load_app_config(values={}).practice
        enabled_config = replace(
            config,
            reading_context=replace(config.reading_context, enabled=True),
        )
        provider = PracticeProvider()
        corpus_client = object()

        self.assertIsInstance(
            provider.practice_reading_context_provider(config, corpus_client),
            NullReadingContextProvider,
        )
        self.assertIs(
            provider.practice_reading_context_provider(
                enabled_config,
                corpus_client,
            ),
            corpus_client,
        )


if __name__ == "__main__":
    unittest.main()
