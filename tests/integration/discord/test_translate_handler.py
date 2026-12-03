"""Tests for translation message handler UI helpers."""

from __future__ import annotations

from anki_builder_app.content.translation import TranslationReading
from tests.helpers.translation import language_info
from tests.helpers.translation import translation_languages
from anki_builder_app.content.translation import TranslationLanguageRegistry

from tests.helpers.discord_display import ChineseDisplayFormatter

from tests.helpers.canonical_users import canonical_user_adapters

import tempfile
from dataclasses import replace
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    no_change_mutation,
)
from anki_builder_app.audio.models import AudioResult
from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.content.translation import TranslationAudioService, TranslationResult
from anki_builder_app.discord_routing import DiscordServerRouting
from anki_builder_app.interfaces.discord.messages.translate import (
    AddToAnkiView,
    TranslateMessageHandler,
)
from anki_builder_app.interfaces.discord.workflows.profiles import StudyProfileWorkflow
from anki_builder_app.languages import LanguagePackRegistry, PreparedSentenceAudioInput
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import (
    StudyProfile,
)
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.resolution import StudyProfileResolver
from tests.helpers.discord_callbacks import InlineWorkExecutor


class FakeInteraction:
    def __init__(self) -> None:
        self.user = type("User", (), {"id": "321"})()
        self.guild_id = "654"
        self.channel_id = "987"


class TranslateHandlerTests(unittest.TestCase):
    """Verify translation response controls."""

    def test_translation_view_exposes_anki_and_pronunciation_buttons(self) -> None:
        view = AddToAnkiView(
            source_text="\u52d9\u5be6",
            card_language_code="zh",
            request_context=DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
            container=FakeContainer(FakeTranslationAudioService()),
            dry_run=True,
        )
        self.addCleanup(view.stop)

        labels = {getattr(child, "label", "") for child in view.children}

        self.assertIn("Add to Anki", labels)
        self.assertIn("Pronunciation", labels)

    def test_translation_audio_service_uses_explicit_language(self) -> None:
        audio_service = FakeAudioService()
        chinese_pack = FakeTranslationLanguagePack("zh")
        japanese_pack = FakeTranslationLanguagePack("ja")
        service = TranslationAudioService(
            audio_service=audio_service,
            language_packs=LanguagePackRegistry({"chinese": chinese_pack, "japanese": japanese_pack}),
            media_dir=Path("/translation-media"),
            chinese_voice=CHINESE_DEFAULT_VOICE,
            translation_languages=translation_languages(),
        )

        result = service.synthesize_pronunciation("\u52d9\u5be6", "zh")

        self.assertEqual(result, ("sentence-field", None))
        self.assertEqual(chinese_pack.calls, ["\u52d9\u5be6"])
        self.assertEqual(japanese_pack.calls, [])
        self.assertEqual(audio_service.requests[0].language_id, "zh")
        self.assertEqual(str(audio_service.requests[0].output_dir), "/translation-media/zh/pronunciations")

    def test_translation_view_resolves_audio_service_for_pronunciation(self) -> None:
        service = FakeTranslationAudioService()
        container = FakeContainer(service)
        view = AddToAnkiView(
            source_text="\u52d9\u5be6",
            card_language_code="zh",
            request_context=DiscordRequestContext(user_id=123),
            container=container,
            dry_run=True,
        )
        self.addCleanup(view.stop)

        result = view._synthesize_pronunciation("\u52d9\u5be6", DiscordRequestContext(user_id=321))

        self.assertEqual(result, ("resolved-field", None))
        self.assertEqual(service.calls, [("\u52d9\u5be6", "zh")])
        self.assertEqual(container.context.user_id, 321)

    def test_translation_view_prefers_click_interaction_context(self) -> None:
        view = AddToAnkiView(
            source_text="\u52d9\u5be6",
            card_language_code="zh",
            request_context=DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
            container=FakeContainer(FakeTranslationAudioService()),
            dry_run=True,
        )
        self.addCleanup(view.stop)

        context = view._context_for_interaction(FakeInteraction())

        self.assertEqual(context.user_id, 321)
        self.assertEqual(context.guild_id, 654)
        self.assertEqual(context.channel_id, 987)

    def test_translation_view_add_to_anki_does_not_implicitly_use_shared_chinese_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(_japanese_profile(owner_user_id=321))
            repository.select_profile_for_user(321, "user-ja")
            view = AddToAnkiView(
                source_text="\u52d9\u5be6",
                card_language_code="zh",
                request_context=DiscordRequestContext(user_id=123),
                container=FakeContainer(FakeTranslationAudioService(), repository=repository),
                dry_run=True,
            )
            self.addCleanup(view.stop)

            with self.assertRaisesRegex(LookupError, "No Chinese study profile.* /setup"):
                view._context_for_add_to_anki(FakeInteraction())

    def test_translation_view_add_to_anki_requires_matching_japanese_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            view = AddToAnkiView(
                source_text="\u732b",
                card_language_code="ja",
                request_context=DiscordRequestContext(user_id=123),
                container=FakeContainer(FakeTranslationAudioService(), repository=repository),
                dry_run=True,
            )
            self.addCleanup(view.stop)

            with self.assertRaisesRegex(LookupError, "No Japanese study profile"):
                view._context_for_add_to_anki(FakeInteraction())


class TranslateMessageHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_translate_channel_uses_selected_profile_language(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(_japanese_profile(owner_user_id=123))
            repository.select_profile_for_user(123, "user-ja")
            workflow = FakeTranslationWorkflow(
                TranslationResult(
                    source_language=language_info('en'),
                    target_language=language_info('ja'),
                    study_language=language_info("ja"),
                    translated_text="\u30d1\u30f3\u30af",
                    source_text_for_anki="\u30d1\u30f3\u30af",
                    reading=TranslationReading("\u30d1\u30f3\u30af", "\u30d1\u30f3\u30af"),
                )
            )
            message = FakeMessage("punk")
            handler = TranslateMessageHandler(
                _Routing(),
                workflow,
                FakeContainer(
                    FakeTranslationAudioService(),
                    repository=repository,
                ),
                dry_run=True,
            )

            handled = await handler.handle(message)

        self.assertTrue(handled)
        self.assertEqual(workflow.calls, [("punk", "ja")])
        self.assertEqual(message.replies[0][0], "")
        embed = message.replies[0][1]["embeds"][0]
        self.assertEqual(embed.description, "\u30d1\u30f3\u30af")
        self.assertEqual(embed.footer.text, "Japanese · English → Japanese")
        self.assertEqual(message.replies[0][1]["view"]._card_language_code, "ja")
        message.replies[0][1]["view"].stop()


class TranslateButtonCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_pronunciation_button_acknowledges_component_and_posts_followup_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "pronunciation.mp3"
            audio_path.write_bytes(b"mp3")
            service = FakeTranslationAudioService(audio_path)
            view = AddToAnkiView(
                source_text="\u52d9\u5be6",
                card_language_code="zh",
                request_context=DiscordRequestContext(user_id=123),
                container=FakeContainer(service),
                dry_run=False,
            )
            self.addCleanup(view.stop)
            interaction = FakeComponentInteraction()

            await _button(view, "Pronunciation").callback(interaction)

        self.assertEqual(len(interaction.response.messages), 1)
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(interaction.channel.messages, [])
        self.assertEqual(len(interaction.followup.messages), 1)
        content, kwargs = interaction.followup.messages[0]
        self.assertIn("Pronunciation for:", content)
        self.assertIsNotNone(kwargs.get("file"))
        self.assertFalse(kwargs["ephemeral"])
        kwargs["file"].close()
        self.assertEqual(service.calls, [("\u52d9\u5be6", "zh")])

    async def test_add_button_acknowledges_component_and_posts_followup_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(replace(
                default_study_profile(_config()),
                profile_id="personal-chinese", owner_user_id=321, is_default=False,
            ))
            view = AddToAnkiView(
                source_text="\u52d9\u5be6",
                card_language_code="zh",
                request_context=DiscordRequestContext(user_id=123),
                container=FakeContainer(FakeTranslationAudioService(), repository=repository),
                dry_run=False,
            )
            self.addCleanup(view.stop)
            interaction = FakeComponentInteraction()
            summary = UpsertSummary(
                parsed_terms=["\u52d9\u5be6"],
                total_candidates=1,
                added=1,
                updated=0,
                rejected=0,
                candidates=[],
                messages=["Added \u52d9\u5be6"],
                positioning_results=[],
                mutation=no_change_mutation(MutationIdentity("translate-test")),
            )

            with patch(
                "anki_builder_app.interfaces.discord.messages.translate.upsert_cards_for_request",
                return_value=summary,
            ) as upsert_cards:
                await _button(view, "Add to Anki").callback(interaction)

        self.assertEqual(len(interaction.response.messages), 1)
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(interaction.channel.messages, [])
        self.assertEqual(len(interaction.followup.messages), 1)
        self.assertIn("Added \u52d9\u5be6", interaction.followup.messages[0][0])
        self.assertFalse(interaction.followup.messages[0][1]["ephemeral"])
        upsert_cards.assert_called_once()
        self.assertEqual(upsert_cards.call_args.args[2], "\u52d9\u5be6")


class FakeAudioService:
    def __init__(self) -> None:
        self.requests = []

    def synthesize(self, request) -> AudioResult:
        self.requests.append(request)
        return AudioResult(sound_field="sentence-field", path=None)


class FakeTranslationLanguagePack:
    def __init__(self, label: str = "") -> None:
        self.label = label
        self.calls: list[str] = []

    def translation_pronunciation_audio_input(self, text: str) -> PreparedSentenceAudioInput:
        self.calls.append(text)
        return PreparedSentenceAudioInput(
            sentence_text=text,
            term_text="",
            pronunciation_hint="",
        )


class FakeTranslationAudioService:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.calls: list[tuple[str, str]] = []

    def synthesize_pronunciation(self, text: str, card_language_code: str = "zh") -> tuple[str, Path | None]:
        self.calls.append((text, card_language_code))
        return "resolved-field", self.path


class FakeContainer:
    def __init__(
        self,
        service: FakeTranslationAudioService,
        *,
        repository: StudyProfileRepository | None = None,
        config: BotConfig | None = None,
    ) -> None:
        self.service = service
        self.repository = repository
        self.config = config or _config()
        self.context: DiscordRequestContext | None = None

    def __call__(self, context: dict[type, object]) -> "FakeContainer":
        request_context = context.get(DiscordRequestContext)
        if not isinstance(request_context, DiscordRequestContext):
            raise AssertionError("DiscordRequestContext is required")
        self.context = request_context
        return self

    def __enter__(self) -> "FakeContainer":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, dependency: type) -> object:
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency in {MutationExecutor, ProviderExecutor}:
            return InlineWorkExecutor()
        if dependency is TranslationAudioService:
            return self.service
        if dependency is StudyProfileRepository and self.repository is not None:
            return self.repository
        if dependency is BotConfig:
            return self.config
        if dependency is StudyProfile and self.context is not None:
            if self.repository is None:
                return default_study_profile(self.config)
            resolver = StudyProfileResolver(
                self.repository,
                fallback_profile=default_study_profile(self.config),
            )
            return resolver.resolve(self.context.to_profile_context())
        if dependency is StudyProfileWorkflow and self.repository is not None and self.context is not None:
            resolver = StudyProfileResolver(
                self.repository,
                fallback_profile=default_study_profile(self.config),
            )
            return StudyProfileWorkflow(
                repository=self.repository,
                context=self.context,
                config=self.config,
                active_profile=resolver.resolve(self.context.to_profile_context()),
                audit_logger=FakeAuditLogger(),
                identities=Mock(),
                accounts=Mock(),
            )
        raise AssertionError(f"unexpected dependency: {dependency!r}")


class FakeAuditLogger:
    def record(self, *args, **kwargs) -> None:
        del args, kwargs


class FakeChannel:
    id = 987

    def __str__(self) -> str:
        return "translate"


class FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content
        self.author = type("Author", (), {"id": 123, "bot": False})()
        self.guild = type("Guild", (), {"id": 456})()
        self.channel = FakeChannel()
        self.replies: list[tuple[str, dict]] = []

    async def reply(self, content: str, **kwargs) -> None:
        self.replies.append((content, kwargs))


class FakeInteractionResponse:
    def __init__(self) -> None:
        self.defers: list[dict[str, object]] = []
        self.messages: list[tuple[str, dict]] = []

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs) -> None:
        self.defers.append(kwargs)


class FakeInteractionFollowup:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict]] = []

    async def send(self, content: str, **kwargs) -> None:
        self.messages.append((content, kwargs))


class FakeInteractionChannel:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict]] = []

    async def send(self, content: str, **kwargs) -> None:
        self.messages.append((content, kwargs))
        file = kwargs.get("file")
        if file is not None and hasattr(file, "close"):
            file.close()


class FakeComponentInteraction(FakeInteraction):
    def __init__(self) -> None:
        super().__init__()
        self.response = FakeInteractionResponse()
        self.followup = FakeInteractionFollowup()
        self.channel = FakeInteractionChannel()
        self.original_edits: list[dict] = []

    async def edit_original_response(self, **kwargs) -> None:
        self.original_edits.append(kwargs)


class FakeTranslationWorkflow:
    def __init__(self, result: TranslationResult | None) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    def translate_message(self, text: str, target_language: str = "zh") -> TranslationResult | None:
        self.calls.append((text, target_language))
        return self.result


class _Routing:
    def routing_for_guild(self, guild_id: int) -> DiscordServerRouting:
        return DiscordServerRouting(
            guild_id,
            frozenset(),
            frozenset({987}) if guild_id == 456 else frozenset(),
        )


def _japanese_profile(*, owner_user_id: int | None = None) -> StudyProfile:
    return StudyProfile(
        profile_id="user-ja",
        display_name="Japanese",
        anki_runtime_id="primary",
        deck_name="Japanese",
        model_name="Japanese JSON Vocab",
        source_language="en",
        target_language="ja",
        language_pack_id="japanese",
        card_template_id="japanese-vocab-v1",
        owner_user_id=owner_user_id,
    )


def _config() -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese",
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="data/images/image_map.json",
        auto_add_channels={"flashcard-adder"},
        auto_translate_channels={"translate"},
        deepl_api_key="",
        anki_dry_run=True,
    )


def _button(view: AddToAnkiView, label: str):
    return next(child for child in view.children if getattr(child, "label", "") == label)


if __name__ == "__main__":
    unittest.main()
