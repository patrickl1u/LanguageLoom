"""Tests for shared audio dependency composition."""

from __future__ import annotations
from tests.helpers.translation import translation_languages

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, ChineseVoiceSelection
from anki_builder_app.audio.voices import CHINESE_VOICES
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.composition import create_app_container, DiscordRequestContext
from anki_builder_app.content.translation import TranslationAudioService
from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from anki_builder_app.study_profiles.models import StudyProfileContext
from anki_builder_app.study_profiles.ports import StudyProfileRepository

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
from anki_builder_app.composition.audio_provider import AudioProvider
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.study_profiles.models import StudyProfile


class AudioProviderTests(unittest.TestCase):
    """Verify shared audio services retain explicit language and path inputs."""

    def test_real_composition_snapshots_user_voice_across_audio_consumers(self):
        with TemporaryDirectory() as directory:
            config = load_app_config(values={
                "ANKI_BUILDER_RUNTIME_DIR": directory,
                "ANKI_BUILDER_DATA_DIR": str(Path(directory) / "data"),
                "MEDIA_DIR": str(Path(directory) / "media"),
            })
            RuntimeDatabase.initialize(Path(directory) / "profiles.sqlite3")
            container = create_app_container(config)
            translations = container.get(ExampleTranslations)
            self.assertEqual((translations.source_language, translations.target_language), ("ZH", "en-US"))
            self.assertIsNone(translations.translator)
            preferences = container.get(ProfileSettingsService)
            profiles = container.get(StudyProfileRepository)
            profiles.upsert_profile(StudyProfile(
                profile_id="personal", display_name="Chinese", anki_runtime_id="primary",
                deck_name="Chinese", model_name="Chinese JSON Vocab+++", owner_user_id=123,
            ))
            profile = profiles.profile_by_id("personal")
            def save(voice, display="both"):
                return preferences.save(StudyProfileContext(user_id=123, profile_id="personal"),
                    expected=preferences.read(profile), voice_id=voice.preset_id,
                    example_difficulty="advanced", chinese_display=display)
            save(CHINESE_VOICES[1])
            context = {DiscordRequestContext: DiscordRequestContext(user_id=123, profile_id="personal")}
            with container(context) as request:
                facade = request.get(AudioSynthesisFacade)
                self.assertEqual(facade.preset, CHINESE_VOICES[1])
                save(CHINESE_VOICES[2], "traditional")
                self.assertEqual(request.get(ChineseDisplayFormatter).mode, "both")
                self.assertEqual(request.get(TranslationAudioService).chinese_voice, facade.preset)
                self.assertEqual(request.get(PracticeTTSService).audio_facade.preset, facade.preset)
            with container(context) as request:
                self.assertEqual(request.get(AudioSynthesisFacade).preset, CHINESE_VOICES[2])
                self.assertEqual(request.get(ChineseDisplayFormatter).mode, "traditional")
            # Translation/practice resolve for another user without an Anki profile.
            with container({DiscordRequestContext: DiscordRequestContext(user_id=456)}) as request:
                self.assertEqual(request.get(TranslationAudioService).chinese_voice, CHINESE_DEFAULT_VOICE)
                self.assertEqual(request.get(PracticeTTSService).audio_facade.preset, CHINESE_DEFAULT_VOICE)
            container.close()

    def test_audio_facade_uses_effective_profile_language(self) -> None:
        config = load_app_config(values={})
        provider = AudioProvider()
        client = provider.edge_tts_client()
        edge_engine = provider.edge_tts_engine(config, client)
        index_backend = provider.index_tts_backend(config, object())
        languages = provider.audio_language_registry(
            config,
            edge_engine,
            index_backend,
        )
        service = provider.audio_service(languages)
        profile = StudyProfile(
            profile_id="japanese-profile",
            display_name="Japanese",
            anki_runtime_id="primary",
            deck_name="Japanese",
            model_name="Japanese",
            target_language="",
            language_pack_id="japanese",
            card_template_id="japanese-vocab-v1",
        )

        facade = provider.audio_synthesis_facade(
            profile, service, ChineseVoiceSelection(CHINESE_DEFAULT_VOICE),
        )

        self.assertIs(facade.service, service)
        self.assertEqual(facade.language_id, "ja")
        self.assertIsNone(facade.preset)
        self.assertEqual(languages.ids(), ("ja", "zh"))
        self.assertIs(languages.get("zh").pipeline.edge_engine, edge_engine)
        self.assertIs(languages.get("ja").edge_engine, edge_engine)

    def test_translation_audio_uses_configured_media_directory(self) -> None:
        config = load_app_config(
            values={"MEDIA_DIR": "/configured/media"}
        )
        provider = AudioProvider()
        client = provider.edge_tts_client()
        edge_engine = provider.edge_tts_engine(config, client)
        index_backend = provider.index_tts_backend(config, object())
        service = provider.audio_service(
            provider.audio_language_registry(config, edge_engine, index_backend)
        )
        packs = LanguagePackRegistry({})

        translation_audio = provider.translation_audio_service(
            service,
            packs,
            config,
            ChineseVoiceSelection(CHINESE_DEFAULT_VOICE),
            translation_languages(),
        )

        self.assertIs(translation_audio.audio_service, service)
        self.assertIs(translation_audio.language_packs, packs)
        self.assertEqual(
            translation_audio.media_dir,
            Path("/configured/media/translations"),
        )


if __name__ == "__main__":
    unittest.main()
