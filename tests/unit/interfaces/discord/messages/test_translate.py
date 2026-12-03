"""Tests for translated-message Discord controls."""

from __future__ import annotations

from anki_builder_app.content.translation import TranslationReading
from tests.helpers.translation import language_info
from tests.helpers.translation import translation_languages, NoLanguageMatch
from anki_builder_app.content.translation import TranslationLanguageRegistry

from tests.helpers.discord_display import ChineseDisplayFormatter
from anki_builder_app.interfaces.discord.presentation.translation import translation_payloads

from tests.helpers.canonical_users import canonical_user_adapters

import asyncio
from dataclasses import replace
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.translation import (
    LanguageDirectionDetector, TranslationAudioService, TranslationResult, TranslationWorkflow,
)
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    pending_mutation,
)
from anki_builder_app.discord_routing import DiscordServerRouting
from anki_builder_app.interfaces.discord.messages.translate import (
    AddToAnkiView,
    TranslateMessageHandler,
    split_discord_text,
    translation_view,
    send_translation_result,
    unsupported_translation_message,
    _send_interaction_result,
)
from anki_builder_app.interfaces.discord.workflows.profiles import StudyProfileWorkflow
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.resolution import StudyProfileResolver
from tests.helpers.discord_callbacks import InlineWorkExecutor, CallbackTestContainer
from tests.helpers.japanese_translation import TranslationProviderPeer, japanese_translation_workflow


class TranslateMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_spelling_confirmation_is_private_and_keeps_original_actions(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        result = workflow.translate_message("小说家", "ja")
        write = AsyncMock()
        container = CallbackTestContainer({
            TranslationWorkflow: workflow, MutationExecutor: SimpleNamespace(run=write),
        })
        view = translation_view(result, DiscordRequestContext(user_id=20, profile_id="owner-ja"), container, dry_run=True)
        self.addCleanup(view.stop)
        self.assertEqual([item.label for item in view.children], ["Use 小説家", "Add original to Anki", "Pronounce original"])
        original_display = translation_payloads(result, ChineseDisplayFormatter("both", "ja"))[0].embeds[0].description
        self.assertNotIn("Reading unavailable", original_display)
        self.assertIn("小说家", original_display)
        self.assertIn("小（しょう）説（せつ）家（か）", original_display)
        self.assertIn("Suggested Japanese spelling: **小説家**", original_display)
        self.assertIn("Choose **Use 小説家** for a private corrected translation.", original_display)
        interaction = _interaction()
        await view.use_spelling.callback(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        reply = interaction.followup.send.await_args
        self.assertTrue(reply.kwargs["ephemeral"])
        self.assertIn("小（しょう）説（せつ）家（か）", reply.kwargs["embeds"][0].description)
        self.assertIn("Romaji: shousetsuka", reply.kwargs["embeds"][0].description)
        self.assertIn("Confirmed spelling", reply.kwargs["embeds"][0].footer.text)
        self.assertNotIn("Choose **Use", reply.kwargs["embeds"][0].description)
        write.assert_not_awaited()
        corrected_view = reply.kwargs["view"]
        self.addCleanup(corrected_view.stop)
        # Dry-run actions expose the actual preserved action value without writes.
        original_click, corrected_click = _interaction(), _interaction()
        await view.add_to_anki.callback(original_click)
        await corrected_view.add_to_anki.callback(corrected_click)
        self.assertIn("`小说家`", original_click.followup.send.await_args.args[0])
        self.assertIn("`小説家`", corrected_click.followup.send.await_args.args[0])
        self.assertEqual(provider.calls[-1], ("小説家", "en-US", "JA"))
        interaction.channel.send.assert_not_awaited()

    async def test_corrected_card_action_resolves_clickers_current_personal_target(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        captured = []
        class WriteQueue:
            async def run(self, user_id, function, container, context, source):
                captured.append((user_id, context.profile_id, source))
                return UpsertSummary(
                    parsed_terms=[source], total_candidates=0, added=0, updated=0, rejected=0,
                    candidates=[], messages=[], positioning_results=[],
                    mutation=pending_mutation(MutationIdentity("correction-test"), pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)),
                )
        class Container(FakeContainer):
            def get(self, dependency):
                if dependency is TranslationLanguageRegistry:
                    return translation_languages()
                if dependency is TranslationWorkflow:
                    return workflow
                if dependency is MutationExecutor:
                    return WriteQueue()
                return super().get(dependency)
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            author_profile = _japanese_profile(owner_user_id=20)
            repository.upsert_profile(author_profile)
            container = Container(repository=repository)
            original = workflow.translate_message("小说家", "ja")
            view = translation_view(original, DiscordRequestContext(user_id=20, profile_id=author_profile.profile_id), container)
            self.addCleanup(view.stop)
            click = _interaction()
            await view.use_spelling.callback(click)
            corrected_view = click.followup.send.await_args.kwargs["view"]
            self.addCleanup(corrected_view.stop)
            missing = _interaction()
            await corrected_view.add_to_anki.callback(missing)
            self.assertIn("/setup", missing.edit_original_response.await_args.kwargs["content"])
            self.assertEqual(captured, [])
            for profile_id in ("clicker-ja-first", "clicker-ja-second"):
                repository.upsert_profile(replace(author_profile, profile_id=profile_id, owner_user_id=1))
                repository.select_profile_for_user(1, profile_id)
            save = _interaction()
            await corrected_view.add_to_anki.callback(save)
            self.assertNotIn("Add failed", save.followup.send.await_args.args[0])
            self.assertEqual(captured, [(1, "clicker-ja-second", "小説家")])

    async def test_duplicate_correction_is_private_and_failure_allows_retry(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        result = workflow.translate_message("小说家", "ja")
        started, finish = asyncio.Event(), asyncio.Event()
        class ControlledExecutor:
            async def run(self, user_id, function, *args):
                started.set()
                await finish.wait()
                return function(*args)
        container = CallbackTestContainer({TranslationWorkflow: workflow, ProviderExecutor: ControlledExecutor()})
        view = translation_view(result, DiscordRequestContext(user_id=1), container)
        self.addCleanup(view.stop)
        provider.fail = True
        first, duplicate = _interaction(), _interaction()
        task = asyncio.create_task(view.use_spelling.callback(first))
        try:
            await asyncio.wait_for(started.wait(), 5)
            await view.use_spelling.callback(duplicate)
            self.assertIn("already in progress", duplicate.followup.send.await_args.args[0])
            self.assertTrue(duplicate.followup.send.await_args.kwargs["ephemeral"])
        finally:
            finish.set()
            await task
        self.assertIn("unavailable", first.followup.send.await_args.args[0])
        self.assertNotIn("private provider", first.followup.send.await_args.args[0])
        self.assertTrue(first.followup.send.await_args.kwargs["ephemeral"])
        provider.fail = False
        retry = _interaction()
        await view.use_spelling.callback(retry)
        self.addCleanup(retry.followup.send.await_args.kwargs["view"].stop)
        self.assertEqual(len(provider.calls), 3)  # original, failed correction, successful retry

    async def test_concurrent_han_messages_use_each_users_profile_and_follow_later_selection(self) -> None:
        barrier = threading.Barrier(2, timeout=5)

        class Provider(_TranslationProvider):
            synchronize = True

            def translate(self, text, target_lang, *, source_lang=None):
                if self.synchronize:
                    barrier.wait()
                return super().translate(text, target_lang, source_lang=source_lang)

        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            chinese = replace(default_study_profile(_bot_config()), profile_id="user-zh", owner_user_id=10, is_default=False)
            japanese = _japanese_profile(owner_user_id=20)
            own_japanese = replace(japanese, profile_id="own-ja", owner_user_id=10)
            for profile in (chinese, japanese, own_japanese):
                repository.upsert_profile(profile)
            repository.select_profile_for_user(10, chinese.profile_id)
            repository.select_profile_for_user(20, japanese.profile_id)
            profiles_before = repository.list_profiles()
            provider = Provider()
            handler = TranslateMessageHandler(
                _Routing(), _real_translation_workflow(provider), FakeContainer(repository=repository),
            )
            messages = [_message("猫", channel="translate", user_id=user, with_reply=True) for user in (10, 20)]
            self.assertEqual(await asyncio.gather(*(handler.handle(message) for message in messages)), [True, True])
            self.assertCountEqual(provider.requests, [("猫", "en-US", "ZH"), ("猫", "en-US", "JA")])
            for message, language in zip(messages, ("zh", "ja"), strict=True):
                message.reply.assert_awaited_once()
                view = message.reply.await_args.kwargs["view"]
                self.addCleanup(view.stop)
                self.assertIsInstance(view, AddToAnkiView)
                self.assertEqual(view._card_language_code, language)
                self.assertNotIn("Which language", message.reply.await_args.args[0])
            self.assertEqual(repository.list_profiles(), profiles_before)
            self.assertEqual(repository.selected_profile_for_user(10).profile_id, chinese.profile_id)
            self.assertEqual(repository.selected_profile_for_user(20).profile_id, japanese.profile_id)

            provider.synchronize = False
            repository.select_profile_for_user(10, own_japanese.profile_id)
            switched = _message("猫", channel="translate", user_id=10, with_reply=True)
            await handler.handle(switched)
            self.addCleanup(switched.reply.await_args.kwargs["view"].stop)
            self.assertEqual(provider.requests[-1], ("猫", "en-US", "JA"))

    async def test_shared_result_uses_clickers_matching_profile_and_missing_profile_is_actionable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(_japanese_profile(owner_user_id=10))
            repository.select_profile_for_user(10, "user-ja")
            chinese = replace(
                default_study_profile(_bot_config()),
                profile_id="owner-chinese", owner_user_id=20, is_default=False,
            )
            repository.upsert_profile(chinese)
            repository.select_profile_for_user(20, chinese.profile_id)
            view = AddToAnkiView(
                "春風秋雨", "zh",
                DiscordRequestContext(user_id=20, profile_id=chinese.profile_id),
                FakeContainer(repository=repository),
            )
            self.addCleanup(view.stop)
            other_user = _interaction()
            other_user.user.id = 10
            await view.add_to_anki.callback(other_user)
            feedback = other_user.edit_original_response.await_args.kwargs["content"]
            self.assertIn("No Chinese study profile", feedback)
            self.assertIn("/setup", feedback)
            self.assertNotIn(chinese.profile_id, feedback)
            self.assertEqual(repository.selected_profile_for_user(10).profile_id, "user-ja")

            owner = _interaction()
            owner.user.id = 20
            self.assertEqual(view._context_for_add_to_anki(owner).profile_id, "owner-chinese")
            repository.upsert_profile(replace(chinese, profile_id="clicker-chinese", owner_user_id=10))
            self.assertEqual(view._context_for_add_to_anki(other_user).profile_id, "clicker-chinese")
            self.assertEqual(view._context_for_add_to_anki(owner).profile_id, "owner-chinese")
            self.assertEqual(repository.selected_profile_for_user(10).profile_id, "user-ja")
    async def test_automatic_translation_does_not_need_a_matching_deck(self) -> None:
        provider = _TranslationProvider()
        handler = TranslateMessageHandler(
            _Routing(), _real_translation_workflow(provider), _LanguageOnlyContainer("zh"),
        )
        message = _message("猫が好きです", channel="translate", user_id=10, with_reply=True)
        self.assertTrue(await handler.handle(message))
        view = message.reply.await_args.kwargs["view"]
        self.addCleanup(view.stop)
        self.assertEqual(view._card_language_code, "zh")
        self.assertEqual(provider.requests, [(message.content, "en-US", "ZH")])

    async def test_automatic_unsupported_input_and_provider_failure_are_visible(self) -> None:
        for text, fail, expected in (("!!!", False, "No supported"), ("hello", True, "unavailable")):
            with self.subTest(text=text):
                provider = _TranslationProvider(fail=fail)
                handler = TranslateMessageHandler(
                    _Routing(), _real_translation_workflow(provider), _LanguageOnlyContainer("ja"),
                )
                message = _message(text, channel="translate", user_id=10, with_reply=True)
                self.assertTrue(await handler.handle(message))
                reply = message.reply.await_args.args[0]
                self.assertIn(expected, reply)
                self.assertNotIn("private provider", reply)

    async def test_automatic_translation_reports_a_full_queue(self) -> None:
        executor = SimpleNamespace(
            run=AsyncMock(side_effect=BlockingWorkBusyError("private capacity detail")),
        )
        container = CallbackTestContainer({ProviderExecutor: executor})
        handler = TranslateMessageHandler(_Routing(), FakeTranslationWorkflow(), container)
        message = _message("example", channel="translate", user_id=1, with_reply=True)

        self.assertTrue(await handler.handle(message))

        reply = message.reply.await_args.args[0]
        self.assertIn("translation queue is full", reply)
        self.assertIn("resend this message", reply)
        self.assertNotIn("private capacity detail", reply)

    def test_split_discord_text_chunks_by_limit(self) -> None:
        self.assertEqual(split_discord_text("abcdef", max_length=2), ["ab", "cd", "ef"])

    def test_translation_response_omits_duplicate_japanese_kana_reading(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u30d0\u30c3\u30c8",
            source_text_for_anki="\u30d0\u30c3\u30c8",
            reading=TranslationReading("\u30d0\u30c3\u30c8", "\u30d0\u30c3\u30c8"),
        )

        self.assertEqual(translation_payloads(result, ChineseDisplayFormatter("both", result.card_language_code))[0].embeds[0].description, "\u30d0\u30c3\u30c8")

    def test_translation_response_keeps_japanese_romaji_annotation(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u30d0\u30c3\u30c8",
            source_text_for_anki="\u30d0\u30c3\u30c8",
            reading=TranslationReading("\u30d0\u30c3\u30c8", "\u30d0\u30c3\u30c8 (batto)\t"),
        )

        self.assertEqual(translation_payloads(result, ChineseDisplayFormatter("both", result.card_language_code))[0].embeds[0].description, "\u30d0\u30c3\u30c8 (batto)\t\n\n\u30d0\u30c3\u30c8")

    def test_translation_response_keeps_distinct_japanese_reading(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u732b",
            source_text_for_anki="\u732b",
            reading=TranslationReading("\u732b", "\u306d\u3053"),
        )

        self.assertEqual(translation_payloads(result, ChineseDisplayFormatter("both", result.card_language_code))[0].embeds[0].description, "\u306d\u3053\n\n\u732b")

    def test_translation_response_keeps_chinese_pinyin_annotation(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('zh'),
            study_language=language_info("zh"),
            translated_text="\u70df\u5934",
            source_text_for_anki="\u70df\u5934",
            reading=TranslationReading("\u70df\u5934", "\u70df (y\u0101n)\t\u5934 (t\u00f3u)\t"),
        )

        self.assertEqual(
            translation_payloads(result, ChineseDisplayFormatter("both", result.card_language_code))[0].embeds[0].description,
            "\u70df (y\u0101n)\t\u5934 (t\u00f3u)\t\n\n\u70df\u5934",
        )

    async def test_can_handle_rejects_bots_commands_urls_and_wrong_channels(self) -> None:
        handler = TranslateMessageHandler(
            _Routing(), workflow=object(), container=FakeContainer(),
        )

        self.assertFalse(await handler.can_handle(_message("hello", channel="other")))
        self.assertFalse(await handler.can_handle(_message("https://example.test", channel="translate")))
        self.assertFalse(await handler.can_handle(_message("/addcards test", channel="translate")))
        self.assertFalse(await handler.can_handle(_message("hello", channel="translate", bot=True)))
        self.assertTrue(await handler.can_handle(_message("hello", channel="translate")))

    async def test_handle_uses_selected_japanese_profile_language(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(_japanese_profile(owner_user_id=10))
            repository.select_profile_for_user(10, "user-ja")
            workflow = FakeTranslationWorkflow()
            handler = TranslateMessageHandler(
                _Routing(),
                workflow=workflow,
                container=FakeContainer(repository=repository),
            )
            message = _message(
                "cat",
                channel="translate",
                user_id=10,
                with_reply=True,
            )

            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=AsyncMock(side_effect=_run_sync),
            ):
                handled = await handler.handle(message)

        self.assertTrue(handled)
        self.assertEqual(workflow.calls, [("cat", "ja")])
        message.reply.assert_awaited_once()
        self.assertEqual(message.reply.await_args.kwargs["embeds"][0].description, "\u306d\u3053\n\n\u732b")
        view = message.reply.await_args.kwargs["view"]
        self.addCleanup(view.stop)
        self.assertEqual(view._card_language_code, "ja")

    async def test_handle_uses_persisted_default_chinese_after_profile_switch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(_japanese_profile(owner_user_id=10))
            repository.select_profile_for_user(10, "user-ja")
            config = _bot_config()
            repository.upsert_profile(default_study_profile(config))
            context = DiscordRequestContext(user_id=10)
            resolver = StudyProfileResolver(
                repository,
                fallback_profile=default_study_profile(config),
            )
            StudyProfileWorkflow(
                repository=repository,
                context=context,
                config=config,
                active_profile=resolver.resolve(context.to_profile_context()),
                audit_logger=FakeAuditLogger(),
                identities=Mock(),
                accounts=Mock(),
            ).select_profile("default-chinese")
            translation_workflow = FakeTranslationWorkflow()
            handler = TranslateMessageHandler(
                _Routing(),
                workflow=translation_workflow,
                container=FakeContainer(repository=repository),
            )
            message = _message(
                "cat",
                channel="translate",
                user_id=10,
                with_reply=True,
            )

            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=AsyncMock(side_effect=_run_sync),
            ):
                handled = await handler.handle(message)

        self.assertTrue(handled)
        self.assertEqual(translation_workflow.calls, [("cat", "zh")])
        message.reply.assert_awaited_once()
        view = message.reply.await_args.kwargs["view"]
        self.addCleanup(view.stop)

    def test_add_to_anki_view_merges_interaction_and_message_context(self) -> None:
        view = AddToAnkiView(
            source_text="測試",
            card_language_code="zh",
            request_context=DiscordRequestContext(user_id=1, guild_id=2, channel_id=3, profile_id="profile-a"),
            container=_execution_container(),
        )
        self.addCleanup(view.stop)
        interaction = SimpleNamespace(
            user=SimpleNamespace(id="10"),
            guild_id=None,
            channel_id="30",
        )

        context = view._context_for_interaction(interaction)

        self.assertEqual(context.user_id, 10)
        self.assertEqual(context.guild_id, 2)
        self.assertEqual(context.channel_id, 30)
        self.assertIsNone(context.profile_id)

    def test_translation_view_preserves_japanese_card_language(self) -> None:
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u732b",
            source_text_for_anki="\u732b",
            reading=TranslationReading("\u732b", "\u306d\u3053"),
        )

        view = translation_view(
            result,
            DiscordRequestContext(user_id=1, guild_id=2, channel_id=3),
            container=_execution_container(),
            dry_run=True,
        )
        self.addCleanup(view.stop)

        self.assertEqual(view._source_text, "\u732b")
        self.assertEqual(view._card_language_code, "ja")
        self.assertTrue(view._dry_run)

    def test_add_to_anki_view_resolves_japanese_pronunciation_service(self) -> None:
        service = FakePronunciationService()
        view = AddToAnkiView(
            source_text="\u732b",
            card_language_code="ja",
            request_context=DiscordRequestContext(user_id=1),
            container=FakeContainer(pronunciation_service=service),
        )
        self.addCleanup(view.stop)

        result = view._synthesize_pronunciation("\u732b", DiscordRequestContext(user_id=2))

        self.assertEqual(result, ("ja-field", None))
        self.assertEqual(service.calls, [("\u732b", "ja")])

    async def test_add_confirmations_format_for_clicker_before_chunking_without_changing_input(
        self,
    ):
        for mode, expected in (
            ("both", "學習 / 学习"),
            ("simplified", "学习"),
            ("traditional", "學習"),
        ):
            for dry_run in (False, True):
                with self.subTest(mode=mode, dry_run=dry_run):
                    container = FakeContainer()
                    container.display_modes = {2: mode, 1: "both"}
                    view = AddToAnkiView(
                        "學習 / 学习",
                        "zh",
                        DiscordRequestContext(user_id=1, profile_id="owner"),
                        container,
                        dry_run=dry_run,
                    )
                    self.addCleanup(view.stop)
                    interaction = _interaction()
                    interaction.user.id = 2
                    with (
                        patch(
                            "anki_builder_app.interfaces.discord.messages.translate._profile_id_for_card_language",
                            return_value="clicker",
                        ),
                        patch(
                            "anki_builder_app.interfaces.discord.messages.translate.upsert_cards_for_request",
                            return_value=_sync_test_summary(),
                        ) as write,
                        patch(
                            "anki_builder_app.interfaces.discord.messages.translate.render_summary",
                            return_value="學習 / 学习 " * 500,
                        ),
                    ):
                        await view.add_to_anki.callback(interaction)
                    chunks = [
                        call.args[0]
                        for call in interaction.followup.send.await_args_list
                    ]
                    self.assertTrue(all(len(chunk) <= 2000 for chunk in chunks))
                    joined = "".join(chunks)
                    if dry_run:
                        self.assertEqual(joined, f"[DRY RUN] Would add to Anki: `{expected}`")
                    else:
                        self.assertTrue(joined.startswith(((expected + " ") * 500).rstrip()))
                        self.assertIn("AnkiWeb sync is pending", chunks[-1])
                    if dry_run:
                        write.assert_not_called()
                    else:
                        self.assertEqual(write.call_args.args[1].user_id, 2)
                        self.assertEqual(write.call_args.args[1].profile_id, "clicker")
                        self.assertEqual(write.call_args.args[2], "學習 / 学习")

    async def test_dry_run_add_to_anki_uses_followup_without_attachment(self) -> None:
        view = AddToAnkiView(
            source_text="\u732b",
            card_language_code="ja",
            request_context=DiscordRequestContext(user_id=1),
            container=FakeContainer(),
            dry_run=True,
        )
        self.addCleanup(view.stop)
        interaction = _interaction()

        await view.add_to_anki.callback(interaction)

        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        interaction.channel.send.assert_not_awaited()
        interaction.followup.send.assert_awaited_once_with(
            "[DRY RUN] Would add to Anki: `\u732b`",
            ephemeral=False,
        )

    async def test_committed_translation_add_reports_pending_sync_as_success(self) -> None:
        view = AddToAnkiView(
            source_text="term",
            card_language_code="zh",
            request_context=DiscordRequestContext(user_id=1, request_id="message-1"),
            container=_execution_container(),
        )
        self.addCleanup(view.stop)
        interaction = _interaction()
        summary = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[],
            mutation=pending_mutation(
                MutationIdentity("button-1"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.messages.translate."
                "_profile_id_for_card_language",
                return_value="profile",
            ),
            patch(
                "anki_builder_app.interfaces.discord.messages.translate."
                "upsert_cards_for_request",
                return_value=summary,
            ),
            patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=AsyncMock(side_effect=_run_sync),
            ),
        ):
            await view.add_to_anki.callback(interaction)

        content = interaction.followup.send.await_args.args[0]
        self.assertIn("Saved locally", content)
        self.assertNotIn("Add failed", content)

    async def test_consecutive_translation_adds_wait_for_the_same_users_active_write(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            executor = MutationExecutor(load_app_config().mutation_work)
        self.addAsyncCleanup(executor.aclose)
        container = CallbackTestContainer({MutationExecutor: executor})
        words = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh")
        views = [
            AddToAnkiView(word, "zh", DiscordRequestContext(user_id=1), container)
            for word in words
        ]
        for view in views:
            self.addCleanup(view.stop)
        clicks = [_interaction() for _ in views]
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        written: list[str] = []

        def write(_container, _context, word):
            written.append(word)
            if word == words[0]:
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(5):
                    raise TimeoutError("test did not release the active Add")
            return _sync_test_summary(1)

        with (
            patch(
                "anki_builder_app.interfaces.discord.messages.translate._profile_id_for_card_language",
                return_value="profile-test",
            ),
            patch(
                "anki_builder_app.interfaces.discord.messages.translate.upsert_cards_for_request",
                side_effect=write,
            ),
        ):
            tasks = [asyncio.create_task(views[0].add_to_anki.callback(clicks[0]))]
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for view, click in zip(views[1:-1], clicks[1:-1], strict=True):
                    acknowledged = asyncio.Event()
                    click.response.send_message.side_effect = (
                        lambda *_args, event=acknowledged, **_kwargs: event.set()
                    )
                    tasks.append(asyncio.create_task(view.add_to_anki.callback(click)))
                    await asyncio.wait_for(acknowledged.wait(), 5)

                await views[-1].add_to_anki.callback(clicks[-1])
                self.assertIn(
                    "Anki queue is full",
                    clicks[-1].edit_original_response.await_args.kwargs["content"],
                )
                self.assertEqual(written, [words[0]])
            finally:
                release.set()
                await asyncio.gather(*tasks)

            self.assertEqual(written, list(words[:-1]))
            await views[-1].add_to_anki.callback(_interaction())
            self.assertEqual(written, list(words))

    async def test_shared_translation_view_fences_each_user_target_independently(self) -> None:
        view = AddToAnkiView(
            source_text="term",
            card_language_code="zh",
            request_context=DiscordRequestContext(user_id=1),
            container=_execution_container(),
        )
        self.addCleanup(view.stop)
        first = _interaction()
        second = _interaction()
        second.user.id = 2
        second.id = 9002
        started = asyncio.Event()
        finish = asyncio.Event()
        contexts = []

        async def write(function, container, context, terms):
            contexts.append(context)
            self.assertEqual(terms, "term")
            if context.user_id == 1:
                started.set()
                await finish.wait()
            return _sync_test_summary(context.user_id)

        def render(result):
            if result.parsed_terms == ["1"]:
                raise RuntimeError("private postcommit presentation detail")
            return "Added."

        with (
            patch(
                "anki_builder_app.interfaces.discord.messages.translate._profile_id_for_card_language",
                side_effect=lambda **kwargs: f"profile-{kwargs['context'].user_id}",
            ),
            patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                write,
            ),
            patch(
                "anki_builder_app.interfaces.discord.messages.translate.render_summary",
                side_effect=render,
            ),
        ):
            pending = asyncio.create_task(view.add_to_anki.callback(first))
            await started.wait()
            for _ in range(2):
                duplicate = _interaction()
                await view.add_to_anki.callback(duplicate)
                self.assertIn(
                    "already being added", duplicate.response.send_message.await_args.args[0]
                )
            self.assertEqual(len(contexts), 1)
            await view.add_to_anki.callback(second)
            self.assertTrue(second.followup.send.await_args.args[0].startswith("Added."))
            self.assertFalse(view.add_to_anki.disabled)
            finish.set()
            await pending
            self.assertIn("Cards were saved", first.edit_original_response.await_args.kwargs["content"])
            self.assertIn("Do not retry", first.edit_original_response.await_args.kwargs["content"])
            duplicate = _interaction()
            await view.add_to_anki.callback(duplicate)
            self.assertIn("already in progress or complete", duplicate.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(
            [(context.user_id, context.profile_id) for context in contexts],
            [(1, "profile-1"), (2, "profile-2")],
        )
        self.assertTrue(all(context.admission_wait_enabled for context in contexts))

    async def test_pronunciation_feedback_rejects_duplicates_without_blocking_other_users(self):
        from tests.helpers.example_translations import HeldExecutor
        service = FakePronunciationService()
        container = FakeContainer(pronunciation_service=service)
        held = HeldExecutor()
        get = container.get
        container.get = lambda dependency: held if dependency is ProviderExecutor else get(dependency)
        view = AddToAnkiView("猫", "ja", DiscordRequestContext(user_id=1), container)
        self.addCleanup(view.stop)
        first, second = _interaction(), _interaction()
        second.user.id = 2
        one = asyncio.create_task(view.generate_pronunciation.callback(first))
        two = None
        try:
            await held.started.wait()
            first.response.send_message.assert_awaited_once_with("Generating pronunciation…", ephemeral=True)
            duplicate = _interaction()
            await view.generate_pronunciation.callback(duplicate)
            self.assertTrue(duplicate.response.send_message.await_args.kwargs["ephemeral"])
            duplicate.followup.send.assert_not_awaited()
            self.assertEqual(len(held.users), 1)
            two = asyncio.create_task(view.generate_pronunciation.callback(second))
        finally:
            held.release.set()
            await one
            if two is not None:
                await two
        self.assertEqual(held.users, [1, 2])
        self.assertEqual(len(service.calls), 2)
        self.assertFalse(view.generate_pronunciation.disabled)

    async def test_pronunciation_uses_deferred_interaction_followup_with_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "pronunciation.wav"
            audio_path.write_bytes(b"RIFF-test-audio")
            view = AddToAnkiView(
                source_text="\u732b",
                card_language_code="ja",
                request_context=DiscordRequestContext(user_id=1),
                container=_execution_container(),
            )
            self.addCleanup(view.stop)
            interaction = _interaction()

            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=AsyncMock(return_value=("[sound:test.wav]", audio_path)),
            ):
                await view.generate_pronunciation.callback(interaction)

            self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
            interaction.channel.send.assert_not_awaited()
            interaction.followup.send.assert_awaited_once()
            args, kwargs = interaction.followup.send.await_args
            self.assertEqual(args, ("Pronunciation for:\n> \u732b",))
            self.assertIsInstance(kwargs["file"], discord.File)
            self.assertFalse(kwargs["ephemeral"])
            kwargs["file"].close()

    async def test_pronunciation_reports_missing_audio_through_followup(self) -> None:
        view = AddToAnkiView(
            source_text="\u732b",
            card_language_code="ja",
            request_context=DiscordRequestContext(user_id=1),
            container=_execution_container(),
        )
        self.addCleanup(view.stop)
        interaction = _interaction()

        with patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            new=AsyncMock(return_value=("", None)),
        ):
            await view.generate_pronunciation.callback(interaction)

        interaction.channel.send.assert_not_awaited()
        interaction.followup.send.assert_not_awaited()
        interaction.edit_original_response.assert_awaited_once_with(
            content="Pronunciation produced no audio. Please try again."
        )

    async def test_interaction_result_rejects_empty_message_without_attachment(self) -> None:
        interaction = _interaction()

        with self.assertRaisesRegex(ValueError, "require content or a file"):
            await _send_interaction_result(interaction, "  ")

        interaction.followup.send.assert_not_awaited()

    def test_add_to_anki_view_resolves_selected_japanese_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            repository.upsert_profile(_japanese_profile(owner_user_id=10))
            repository.select_profile_for_user(10, "user-ja")
            view = AddToAnkiView(
                source_text="\u732b",
                card_language_code="ja",
                request_context=DiscordRequestContext(user_id=1, guild_id=2, channel_id=3),
                container=FakeContainer(repository=repository),
            )
            self.addCleanup(view.stop)
            interaction = SimpleNamespace(user=SimpleNamespace(id="10"), guild_id=None, channel_id=None)

            context = view._context_for_add_to_anki(interaction)

        self.assertEqual(context.user_id, 10)
        self.assertEqual(context.guild_id, 2)
        self.assertEqual(context.channel_id, 3)
        self.assertEqual(context.profile_id, "user-ja")


def _message(
    content: str,
    *,
    channel: str,
    bot: bool = False,
    user_id: int | None = None,
    with_reply: bool = False,
):
    channel_id = 3 if channel == "translate" else 4
    message = SimpleNamespace(
        content=content,
        author=SimpleNamespace(bot=bot, id=user_id),
        channel=_Channel(channel_id, channel),
        guild=SimpleNamespace(id=2),
    )
    if with_reply:
        message.reply = AsyncMock()
    return message


class _Channel:
    def __init__(self, channel_id: int, name: str) -> None:
        self.id = channel_id
        self.name = name

    def __str__(self) -> str:
        return self.name


class _Routing:
    def routing_for_guild(self, guild_id: int) -> DiscordServerRouting:
        return DiscordServerRouting(
            guild_id,
            frozenset(),
            frozenset({3}) if guild_id == 2 else frozenset(),
        )


def _interaction() -> SimpleNamespace:
    return SimpleNamespace(
        id=9001,
        user=SimpleNamespace(id=1),
        guild_id=2,
        channel_id=3,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        edit_original_response=AsyncMock(),
        followup=SimpleNamespace(send=AsyncMock()),
        channel=SimpleNamespace(send=AsyncMock()),
    )


def _run_sync(function, *args):
    return function(*args)


class FakePronunciationService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def synthesize_pronunciation(self, text: str, card_language_code: str = "zh"):
        self.calls.append((text, card_language_code))
        return "ja-field", None


class _LanguageOnlyContainer:
    """Allow profile-language reads but fail any attempt to acquire a deck writer."""

    def __init__(self, language):
        self.language = language

    def __call__(self, context):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, dependency):
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is ProviderExecutor:
            return InlineWorkExecutor()
        if dependency is StudyProfile:
            return SimpleNamespace(target_language=self.language, language_pack_id=self.language)
        raise AssertionError(f"Translation must not acquire {dependency}")


class _TranslationProvider:
    def __init__(self, *, fail=False):
        self.requests = []
        self.fail = fail

    def translate(self, text, target_lang, *, source_lang=None):
        self.requests.append((text, target_lang, source_lang))
        if self.fail:
            raise RuntimeError("private provider diagnostic")
        return "translated"


class _Reading:
    def format(self, text):
        return text

    def analyze(self, text, *, suggest_correction=False):
        return TranslationReading(text, text)


class _NoJapaneseEvidence:
    def has_exact_entry(self, text):
        raise AssertionError("Automatic translation must not require an exact dictionary match")


def _real_translation_workflow(provider):
    return TranslationWorkflow(
        LanguageDirectionDetector(translation_languages(evidence=_NoJapaneseEvidence()), NoLanguageMatch()), provider,
        translation_languages(chinese=_Reading(), japanese=_Reading()),
    )


class FakeTranslationWorkflow:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def translate_message(self, text: str, target_language: str) -> TranslationResult:
        self.calls.append((text, target_language))
        return TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="\u732b",
            source_text_for_anki="\u732b",
            reading=TranslationReading("\u732b", "\u306d\u3053"),
        )


def _execution_container():
    return FakeContainer()


class FakeContainer:
    def __init__(
        self,
        *,
        repository: StudyProfileRepository | None = None,
        pronunciation_service: FakePronunciationService | None = None,
    ) -> None:
        self.repository = repository
        self.pronunciation_service = pronunciation_service
        self.request_context: DiscordRequestContext | None = None
        self.display_modes = {}

    def __call__(self, dependencies: dict[type, object]) -> "FakeContainer":
        context = dependencies.get(DiscordRequestContext)
        if not isinstance(context, DiscordRequestContext):
            raise AssertionError("DiscordRequestContext is required")
        self.request_context = context
        return self

    def __enter__(self) -> "FakeContainer":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def get(self, dependency: type) -> object:
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter(self.display_modes.get(self.request_context.user_id, "both"), "zh")
        if dependency in {MutationExecutor, ProviderExecutor}:
            return InlineWorkExecutor()
        if dependency is TranslationAudioService and self.pronunciation_service is not None:
            return self.pronunciation_service
        if dependency is StudyProfileRepository and self.repository is not None:
            return self.repository
        if dependency is BotConfig:
            return _bot_config()
        if dependency is StudyProfile and self.repository is not None and self.request_context is not None:
            return StudyProfileResolver(
                self.repository,
                fallback_profile=default_study_profile(_bot_config()),
            ).resolve(self.request_context.to_profile_context())
        if dependency is StudyProfileWorkflow and self.repository is not None and self.request_context is not None:
            config = _bot_config()
            resolver = StudyProfileResolver(
                self.repository,
                fallback_profile=default_study_profile(config),
            )
            active_profile = resolver.resolve(self.request_context.to_profile_context())
            return StudyProfileWorkflow(
                repository=self.repository,
                context=self.request_context,
                config=config,
                active_profile=active_profile,
                audit_logger=FakeAuditLogger(),
                identities=Mock(),
                accounts=Mock(),
            )
        if dependency is StudyProfile:
            return default_study_profile(_bot_config())
        raise AssertionError(f"unexpected dependency: {dependency!r}")


class FakeAuditLogger:
    def record(self, *args, **kwargs) -> None:
        del args, kwargs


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


def _bot_config() -> BotConfig:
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





class TranslationExtensionViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_translation_only_language_omits_unavailable_controls(self):
        from tests.helpers.translation import spanish_translation_language
        languages = translation_languages(extra=(spanish_translation_language(),))
        class Container(FakeContainer):
            def get(self, dependency):
                if dependency is TranslationLanguageRegistry:
                    return languages
                return super().get(dependency)
        provider = _TranslationProvider()
        workflow = TranslationWorkflow(LanguageDirectionDetector(languages, NoLanguageMatch()), provider, languages)
        result = workflow.translate_message("hello", "es")
        container = Container()
        view = translation_view(result, DiscordRequestContext(user_id=123), container)
        self.addCleanup(view.stop)
        self.assertEqual(view.children, [])
        self.assertEqual(unsupported_translation_message(languages), "No supported translation direction was detected. Enter English, Chinese, Japanese, or Spanish text.")
        sent = []
        async def send(content="", **kwargs):
            sent.append({"content": content, **kwargs})
        await send_translation_result(send, result, DiscordRequestContext(user_id=123), container)
        self.assertEqual(len(sent), 1)
        self.assertIsNone(sent[0].get("view"))
        self.assertEqual(sent[0]["embeds"][0].footer.text, "Spanish · English → Spanish")


if __name__ == "__main__":
    unittest.main()


def _sync_test_summary(owner=1):
    return UpsertSummary(
        parsed_terms=[str(owner)], total_candidates=1, added=1, updated=0, rejected=0,
        candidates=[], messages=["added term"], positioning_results=[],
        mutation=pending_mutation(MutationIdentity("summary-test"),
            pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)),
    )
