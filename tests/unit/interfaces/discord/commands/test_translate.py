"""Tests for the /translate command helper."""

from __future__ import annotations
from tests.helpers.translation import translation_languages
from anki_builder_app.content.translation import TranslationLanguageRegistry

from anki_builder_app.content.translation import TranslationReading
from tests.helpers.translation import language_info

from tests.helpers.discord_display import ChineseDisplayFormatter

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from discord import app_commands
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.study_profiles.models import StudyProfile

from anki_builder_app.content.translation import (
    TranslationAttempt,
    TranslationResult,
    TranslationWorkflow,
)
from anki_builder_app.interfaces.discord.commands.translate import (
    _translate_result,
    _translate_results,
    register_translate_command,
)
from tests.helpers.discord_callbacks import InlineWorkExecutor


class TranslateCommandTests(unittest.TestCase):
    """Verify slash-command translation behavior."""

    def test_translate_result_uses_requested_target_language(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u732b",
            source_text_for_anki="\u732b",
            reading=TranslationReading("\u732b", "\u306d\u3053"),
        )
        workflow = FakeTranslationWorkflow(result)

        resolved = _translate_result(FakeContainer(workflow), "ja", "cat")

        self.assertIs(resolved, result)
        self.assertEqual(workflow.calls, [("cat", "ja")])

    def test_translate_result_returns_none_when_no_direction_matches(self) -> None:
        workflow = FakeTranslationWorkflow(None)

        result = _translate_result(FakeContainer(workflow), "zh", "   ...   ")

        self.assertIsNone(result)
        self.assertEqual(workflow.calls, [("...", "zh")])

    def test_translate_rejects_empty_word(self) -> None:
        with self.assertRaisesRegex(ValueError, "word cannot be empty"):
            _translate_result(FakeContainer(FakeTranslationWorkflow(None)), "zh", "   ")

    def test_translate_results_requests_chinese_then_japanese(self) -> None:
        attempts = (
            TranslationAttempt(target_language="zh", error="zh failed"),
            TranslationAttempt(target_language="ja", error="ja failed"),
        )
        workflow = FakeTranslationWorkflow(None, attempts=attempts)

        result = _translate_results(FakeContainer(workflow), " pragmatic ")

        self.assertIs(result, attempts)
        self.assertEqual(workflow.multi_calls, [("pragmatic", ("zh", "ja"))])


class TranslateCommandCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_omitted_target_uses_request_profile_and_registered_option_is_optional(self) -> None:
        for language in ("zh", "ja"):
            with self.subTest(language=language):
                result = TranslationResult(
                    source_language=language_info(language),
                    target_language=language_info('en'),
                    study_language=language_info(language),
                    translated_text="cat",
                    source_text_for_anki="猫",
                    reading=TranslationReading("猫", "reading"),
                )
                workflow = FakeTranslationWorkflow(result)
                bot = FakeBot(workflow, profile_language=language)
                register_translate_command(bot)
                command = bot.tree.get_commands()[0]
                self.assertEqual([(option.name, option.required) for option in command.parameters], [("word", True), ("target", False)])
                self.assertEqual([choice.value for choice in command.parameters[1].choices], ["zh", "ja", "both"])
                interaction = FakeInteraction()
                await command.callback(interaction, word="猫")
                self.addCleanup(interaction.followup.messages[0][1]["view"].stop)
                self.assertEqual(workflow.calls, [("猫", language)])
                self.assertTrue(bot.service_container.contexts)
                self.assertTrue(all(context.user_id == interaction.user.id for context in bot.service_container.contexts))

    async def test_explicit_target_overrides_profile_without_resolving_or_changing_it(self) -> None:
        workflow = FakeTranslationWorkflow(None)
        bot = FakeBot(workflow, profile_language="zh")
        register_translate_command(bot)
        await bot.tree.get_commands()[0].callback(
            FakeInteraction(), word="猫", target=app_commands.Choice(name="ja", value="ja"),
        )
        self.assertEqual(workflow.calls, [("猫", "ja")])
        self.assertEqual(bot.service_container.contexts, [])
        self.assertEqual(bot.service_container.profile_language, "zh")

    async def test_long_slash_translation_is_chunked_with_one_save_view(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('zh'),
            study_language=language_info("zh"),
            translated_text="translated " * 600,
            source_text_for_anki="example",
            reading=TranslationReading("example", ""),
        )
        bot = FakeBot(FakeTranslationWorkflow(result))
        register_translate_command(bot)
        command = next(command for command in bot.tree.get_commands() if command.name == "translate")
        interaction = FakeInteraction()
        await command.callback(interaction, word="example", target=app_commands.Choice(name="zh", value="zh"))
        messages = interaction.followup.messages
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(len(kwargs["embeds"][0].description) <= 4096 for _, kwargs in messages))
        self.assertEqual("".join(kwargs["embeds"][0].description for _, kwargs in messages), result.translated_text)
        self.assertEqual(sum(kwargs.get("view") is not None for _, kwargs in messages), 1)
        self.addCleanup(messages[0][1]["view"].stop)

    async def test_registered_translate_command_sends_both_results_independently(self) -> None:
        chinese = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('zh'),
            study_language=language_info("zh"),
            translated_text="\u52d9\u5be6",
            source_text_for_anki="\u52d9\u5be6",
            reading=TranslationReading("\u52d9\u5be6", "wu4 shi2"),
        )
        japanese = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u5b9f\u7528\u7684",
            source_text_for_anki="\u5b9f\u7528\u7684",
            reading=TranslationReading("\u5b9f\u7528\u7684", "\u3058\u3064\u3088\u3046\u3066\u304d"),
        )
        attempts = (
            TranslationAttempt(target_language="zh", result=chinese),
            TranslationAttempt(target_language="ja", result=japanese),
        )
        workflow = FakeTranslationWorkflow(None, attempts=attempts)
        bot = FakeBot(workflow)
        register_translate_command(bot)
        command = next(command for command in bot.tree.get_commands() if command.name == "translate")
        interaction = FakeInteraction()
        chinese_view = SimpleNamespace(children=[object()], _card_language_code="zh")
        japanese_view = SimpleNamespace(children=[object()], _card_language_code="ja")

        with patch(
            "anki_builder_app.interfaces.discord.messages.translate.translation_view",
            side_effect=(chinese_view, japanese_view),
        ), patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            new=_run_in_loop,
        ):
            await command.callback(interaction, word="pragmatic", target=app_commands.Choice(name="both", value="both"))

        self.assertEqual(len(interaction.followup.messages), 2)
        self.assertEqual(
            interaction.followup.messages[0][1]["embeds"][0].description,
            "wu4 shi2\n\n\u52d9\u5be6",
        )
        self.assertIs(interaction.followup.messages[0][1]["view"], chinese_view)
        self.assertEqual(
            interaction.followup.messages[1][1]["embeds"][0].description,
            "\u3058\u3064\u3088\u3046\u3066\u304d\n\n\u5b9f\u7528\u7684",
        )
        self.assertIs(interaction.followup.messages[1][1]["view"], japanese_view)

    async def test_registered_translate_command_reports_one_target_failure(self) -> None:
        chinese = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('zh'),
            study_language=language_info("zh"),
            translated_text="\u52d9\u5be6",
            source_text_for_anki="\u52d9\u5be6",
            reading=TranslationReading("\u52d9\u5be6", "wu4 shi2"),
        )
        workflow = FakeTranslationWorkflow(
            None,
            attempts=(
                TranslationAttempt(target_language="zh", result=chinese),
                TranslationAttempt(target_language="ja", error="service unavailable"),
            ),
        )
        bot = FakeBot(workflow)
        register_translate_command(bot)
        command = next(command for command in bot.tree.get_commands() if command.name == "translate")
        interaction = FakeInteraction()

        with patch(
            "anki_builder_app.interfaces.discord.messages.translate.translation_view",
            return_value=SimpleNamespace(children=[object()], _card_language_code="zh"),
        ), patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            new=_run_in_loop,
        ):
            await command.callback(interaction, word="pragmatic", target=app_commands.Choice(name="both", value="both"))

        self.assertEqual(
            interaction.followup.messages[1],
            (
                "Japanese translation failed: Translation is unavailable right now. Please try again shortly.",
                {"ephemeral": False},
            ),
        )
    async def test_registered_translate_command_sends_waited_followup_with_view(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('zh'),
            study_language=language_info("zh"),
            translated_text="\u52d9\u5be6",
            source_text_for_anki="\u52d9\u5be6",
            reading=TranslationReading("\u52d9\u5be6", "wu4 shi2"),
        )
        workflow = FakeTranslationWorkflow(result)
        bot = FakeBot(workflow)
        register_translate_command(bot)
        command = next(command for command in bot.tree.get_commands() if command.name == "translate")
        interaction = FakeInteraction()

        fake_view = SimpleNamespace(children=[object()], _card_language_code="zh")
        with patch(
            "anki_builder_app.interfaces.discord.messages.translate.translation_view",
            return_value=fake_view,
        ) as build_view, patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            new=_run_in_loop,
        ):
            await command.callback(interaction, word="pragmatic", target=app_commands.Choice(name="zh", value="zh"))

        self.assertEqual(interaction.response.defers, [{"thinking": True, "ephemeral": False}])
        self.assertEqual(len(interaction.followup.messages), 1)
        message, kwargs = interaction.followup.messages[0]
        self.assertEqual(message, "")
        self.assertEqual(kwargs["embeds"][0].description, "wu4 shi2\n\n\u52d9\u5be6")
        self.assertEqual(kwargs["embeds"][0].footer.text, "Chinese · English → Chinese")
        self.assertTrue(kwargs["wait"])
        self.assertFalse(kwargs["ephemeral"])
        self.assertIs(kwargs["view"], fake_view)
        build_view.assert_called_once()
        self.assertIs(build_view.call_args.args[0], result)
        self.assertIs(build_view.call_args.args[2], bot.service_container)
        self.assertEqual(build_view.call_args.kwargs, {"dry_run": True})
        self.assertEqual(workflow.calls, [("pragmatic", "zh")])

    async def test_registered_translate_command_sends_japanese_view(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u732b",
            source_text_for_anki="\u732b",
            reading=TranslationReading("\u732b", "\u306d\u3053"),
        )
        workflow = FakeTranslationWorkflow(result)
        bot = FakeBot(workflow)
        register_translate_command(bot)
        command = next(command for command in bot.tree.get_commands() if command.name == "translate")
        interaction = FakeInteraction()

        fake_view = SimpleNamespace(children=[object()], _source_text="\u732b", _card_language_code="ja")
        with patch(
            "anki_builder_app.interfaces.discord.messages.translate.translation_view",
            return_value=fake_view,
        ) as build_view, patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            new=_run_in_loop,
        ):
            await command.callback(interaction, word="cat", target=app_commands.Choice(name="ja", value="ja"))

        self.assertEqual(interaction.response.defers, [{"thinking": True, "ephemeral": False}])
        self.assertEqual(len(interaction.followup.messages), 1)
        message, kwargs = interaction.followup.messages[0]
        self.assertEqual(message, "")
        self.assertEqual(kwargs["embeds"][0].description, "\u306d\u3053\n\n\u732b")
        self.assertEqual(kwargs["embeds"][0].footer.text, "Japanese · English → Japanese")
        self.assertTrue(kwargs["wait"])
        self.assertFalse(kwargs["ephemeral"])
        self.assertIs(kwargs["view"], fake_view)
        build_view.assert_called_once()
        self.assertIs(build_view.call_args.args[0], result)
        self.assertEqual(build_view.call_args.args[1].user_id, 123)
        self.assertIs(build_view.call_args.args[2], bot.service_container)
        self.assertEqual(build_view.call_args.kwargs, {"dry_run": True})
        self.assertEqual(workflow.calls, [("cat", "ja")])

    async def test_registered_translate_command_reports_no_supported_direction(self) -> None:
        workflow = FakeTranslationWorkflow(None)
        bot = FakeBot(workflow)
        register_translate_command(bot)
        command = next(command for command in bot.tree.get_commands() if command.name == "translate")
        interaction = FakeInteraction()

        with patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            new=_run_in_loop,
        ):
            await command.callback(interaction, word="...", target=app_commands.Choice(name="zh", value="zh"))

        self.assertEqual(interaction.response.defers, [{"thinking": True, "ephemeral": False}])
        self.assertEqual(interaction.followup.messages, [("No supported translation direction was detected. Enter English, Chinese, or Japanese text.", {"ephemeral": False})])
        self.assertEqual(workflow.calls, [("...", "zh")])


class FakeTranslationWorkflow:
    def __init__(
        self,
        result: TranslationResult | None,
        *,
        attempts: tuple[TranslationAttempt, ...] = (),
    ) -> None:
        self.result = result
        self.attempts = attempts
        self.calls: list[tuple[str, str]] = []
        self.multi_calls: list[tuple[str, tuple[str, ...]]] = []

    def translate_message(self, text: str, target_language: str = "zh") -> TranslationResult | None:
        self.calls.append((text, target_language))
        return self.result

    def translate_english_to_targets(
        self,
        text: str,
        target_languages: tuple[str, ...],
    ) -> tuple[TranslationAttempt, ...]:
        self.multi_calls.append((text, target_languages))
        return self.attempts


async def _run_in_loop(func, *args, **kwargs):
    return func(*args, **kwargs)


class FakeContainer:
    def __init__(self, workflow: FakeTranslationWorkflow, profile_language: str | None = None) -> None:
        self.workflow = workflow
        self.profile_language = profile_language
        self.contexts = []

    @contextmanager
    def __call__(self, dependencies):
        self.contexts.append(dependencies[DiscordRequestContext])
        yield self

    def get(self, dependency: type):
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is ProviderExecutor:
            return InlineWorkExecutor()
        if dependency is TranslationWorkflow:
            return self.workflow
        if dependency is StudyProfile:
            return SimpleNamespace(target_language=self.profile_language or "zh", language_pack_id=self.profile_language or "zh")
        raise AssertionError(f"unexpected dependency: {dependency!r}")


class FakeTree:
    def __init__(self) -> None:
        self.commands: list[object] = []

    def command(self, *, name: str, description: str):
        def decorate(callback):
            command = app_commands.command(name=name, description=description)(callback)
            self.commands.append(command)
            return command

        return decorate

    def get_commands(self) -> list[object]:
        return self.commands


class FakeBot:
    def __init__(self, workflow: FakeTranslationWorkflow, profile_language: str | None = None) -> None:
        self.tree = FakeTree()
        self.service_container = FakeContainer(workflow, profile_language)
        self.config = type("Config", (), {"anki_dry_run": True})()


class FakeInteractionResponse:
    def __init__(self) -> None:
        self.defers: list[dict[str, object]] = []

    async def defer(self, **kwargs) -> None:
        self.defers.append(kwargs)


class FakeInteractionFollowup:
    def __init__(self) -> None:
        self.messages: list[tuple[str | None, dict[str, object]]] = []

    async def send(self, content: str | None = None, **kwargs) -> None:
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self) -> None:
        self.user = type("User", (), {"id": 123})()
        self.guild_id = 456
        self.channel_id = 789
        self.response = FakeInteractionResponse()
        self.followup = FakeInteractionFollowup()





class TranslationExtensionCommandTests(unittest.TestCase):
    def test_choices_and_multiple_targets_follow_injected_registry(self):
        from tests.helpers.translation import spanish_translation_language
        languages = translation_languages(extra=(spanish_translation_language(),))
        class Container(FakeContainer):
            def get(self, dependency):
                if dependency is TranslationLanguageRegistry:
                    return languages
                return super().get(dependency)
        workflow = FakeTranslationWorkflow(None)
        bot = FakeBot(workflow)
        bot.service_container = Container(workflow)
        register_translate_command(bot)
        command = bot.tree.get_commands()[0]
        target = next(parameter for parameter in command.parameters if parameter.name == "target")
        self.assertEqual([choice.value for choice in target.choices], ["zh", "ja", "es", "both"])
        self.assertIn("Spanish", command.description)
        _translate_results(bot.service_container, "hello")
        self.assertEqual(workflow.multi_calls, [("hello", ("zh", "ja", "es"))])


if __name__ == "__main__":
    unittest.main()
