"""Tests for merged Discord bot composition and lifecycle helpers."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from anki_builder_app.concurrency.blocking import BoundedThreadPoolExecutor
from anki_builder_app.concurrency.config import BlockingWorkConfig
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.interfaces.discord.workflows.selective_add.card_status import SelectivePreviewTasks
from anki_builder_app.interfaces.discord.workflows.sync_feedback import DiscordSyncFeedback
from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations
from anki_builder_app.configuration.runtime import (
    AppConfig,
    BotConfig,
    load_app_config,
)
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex
from anki_builder_app.content.translation import TranslationWorkflow
from anki_builder_app.discord_routing import DiscordServerRoutingRepository
from anki_builder_app.interfaces.discord import bot as bot_module
from anki_builder_app.interfaces.discord.config import DiscordRuntimeConfig
from anki_builder_app.practice.application.idle_prefetch import PracticeIdlePrefetchLoop
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE
from anki_builder_app.study_profiles.ports import StudyProfileRepository


class MergedDiscordBotTests(unittest.TestCase):
    def test_load_runtime_environment_returns_selected_environment_name(self) -> None:
        runtime = SimpleNamespace(name="prod")

        with patch.object(bot_module, "load_config_runtime_environment", return_value=runtime) as load_environment:
            self.assertEqual(bot_module.load_runtime_environment(), "prod")

        load_environment.assert_called_once_with()

    def test_build_message_handlers_respects_translation_key(self) -> None:
        container = FakeContainer()
        config = _bot_config(deepl_api_key="", edit_channel_id=123)
        with (
            patch.object(bot_module, "EditWordMessageHandler", side_effect=lambda **kwargs: ("edit", kwargs)),
            patch.object(bot_module, "AutoAddCardsMessageHandler", side_effect=lambda **kwargs: ("auto", kwargs)),
            patch.object(bot_module, "TranslateMessageHandler", side_effect=lambda **kwargs: ("translate", kwargs)),
            patch("builtins.print") as mocked_print,
        ):
            handlers = bot_module.build_message_handlers(container, config)

        self.assertEqual([handler[0] for handler in handlers], ["edit", "auto"])
        self.assertEqual(handlers[0][1]["edit_channel_id"], 123)
        self.assertEqual(handlers[1][1]["max_terms_per_message"], 25)
        mocked_print.assert_called_once()

        config = _bot_config(deepl_api_key="key")
        with (
            patch.object(bot_module, "EditWordMessageHandler", side_effect=lambda **kwargs: ("edit", kwargs)),
            patch.object(bot_module, "AutoAddCardsMessageHandler", side_effect=lambda **kwargs: ("auto", kwargs)),
            patch.object(bot_module, "TranslateMessageHandler", side_effect=lambda **kwargs: ("translate", kwargs)),
        ):
            handlers = bot_module.build_message_handlers(container, config)

        self.assertEqual([handler[0] for handler in handlers], ["edit", "auto", "translate"])

    def test_create_bot_composes_handlers_and_registers_commands(self) -> None:
        config = _bot_config()
        container = FakeContainer()
        bot_instance = object()

        with (
            patch.object(bot_module, "build_message_handlers", return_value=["handler"]) as build_handlers,
            patch.object(bot_module, "MergedAnkiDiscordBot", return_value=bot_instance) as bot_cls,
            patch.object(bot_module, "register_commands") as register_commands,
        ):
            result = bot_module.create_bot(
                config=config,
                runtime_config=_runtime_config(),
                service_container=container,
                environment_name="test",
            )

        self.assertIs(result, bot_instance)
        build_handlers.assert_called_once_with(container, config)
        bot_cls.assert_called_once_with(
            ["handler"],
            service_container=container,
            config=config,
            runtime_config=_runtime_config(),
            blocking_work_config=container.services[BlockingWorkConfig],
            environment_name="test",
        )
        register_commands.assert_called_once_with(bot_instance)

    def test_close_stops_owned_services_and_closes_container(self) -> None:
        bot = object.__new__(bot_module.MergedAnkiDiscordBot)
        bot._practice_idle_prefetch = SimpleNamespace(stop=AsyncMock())
        bot.service_container = SimpleNamespace(close=Mock())
        bot.blocking_executor = Mock()
        bot.lookup_executor = SimpleNamespace(aclose=AsyncMock())
        bot.provider_executor = SimpleNamespace(aclose=AsyncMock())
        bot.mutation_executor = SimpleNamespace(aclose=AsyncMock())
        bot.preview_status_tasks = SimpleNamespace(aclose=AsyncMock())
        bot.sync_feedback = SimpleNamespace(aclose=AsyncMock())
        bot.example_translations = SimpleNamespace(aclose=AsyncMock())
        bot.readiness_marker = Mock()
        bot._application_close_task = None

        with patch("discord.ext.commands.Bot.close", new=AsyncMock()) as close:
            async def close_twice() -> None:
                await asyncio.gather(bot.close(), bot.close())

            asyncio.run(close_twice())

        bot.readiness_marker.clear.assert_called_once()
        bot._practice_idle_prefetch.stop.assert_awaited_once()
        bot.lookup_executor.aclose.assert_awaited_once()
        bot.provider_executor.aclose.assert_awaited_once()
        bot.mutation_executor.aclose.assert_awaited_once()
        bot.preview_status_tasks.aclose.assert_awaited_once()
        bot.example_translations.aclose.assert_awaited_once()
        bot.service_container.close.assert_called_once()
        close.assert_awaited_once()
        bot.blocking_executor.shutdown.assert_called_once_with(
            wait=False,
            cancel_futures=True,
        )

    def test_close_attempts_discord_close_before_a_hung_owned_service(self) -> None:
        bot = object.__new__(bot_module.MergedAnkiDiscordBot)
        never_stopped = asyncio.Event()
        bot._practice_idle_prefetch = SimpleNamespace(
            stop=AsyncMock(side_effect=never_stopped.wait),
        )
        bot.service_container = SimpleNamespace(close=Mock())
        bot.blocking_executor = Mock()
        bot.lookup_executor = SimpleNamespace(aclose=AsyncMock())
        bot.provider_executor = SimpleNamespace(aclose=AsyncMock())
        bot.mutation_executor = SimpleNamespace(aclose=AsyncMock())
        bot.preview_status_tasks = SimpleNamespace(aclose=AsyncMock())
        bot.sync_feedback = SimpleNamespace(aclose=AsyncMock())
        bot.example_translations = SimpleNamespace(aclose=AsyncMock())
        bot.readiness_marker = Mock()
        bot._application_close_task = None

        with (
            patch("discord.ext.commands.Bot.close", new=AsyncMock()) as close,
            patch.object(bot_module, "BOT_SHUTDOWN_TIMEOUT_SECONDS", 0.01),
            self.assertLogs(bot_module.__name__, level="ERROR"),
        ):
            asyncio.run(asyncio.wait_for(bot.close(), timeout=0.5))

        close.assert_awaited_once()
        bot._practice_idle_prefetch.stop.assert_awaited_once()
        bot.service_container.close.assert_not_called()
        bot.blocking_executor.shutdown.assert_called_once_with(
            wait=False,
            cancel_futures=True,
        )

    def test_term_and_int_schedule_one_shutdown_task(self) -> None:
        bot = object.__new__(bot_module.MergedAnkiDiscordBot)
        bot.readiness_marker = Mock()
        bot._signal_shutdown_task = None
        bot.close = AsyncMock()
        loop = SimpleNamespace(add_signal_handler=Mock())

        with patch.object(bot_module.asyncio, "get_running_loop", return_value=loop):
            bot_module.MergedAnkiDiscordBot._install_shutdown_signal_handlers(bot)

        self.assertEqual(
            loop.add_signal_handler.call_args_list,
            [
                call(
                    bot_module.signal.SIGTERM,
                    bot._request_signal_shutdown,
                ),
                call(
                    bot_module.signal.SIGINT,
                    bot._request_signal_shutdown,
                ),
            ],
        )

        async def request_twice() -> None:
            bot._request_signal_shutdown()
            shutdown_task = bot._signal_shutdown_task
            bot._request_signal_shutdown()
            self.assertIs(bot._signal_shutdown_task, shutdown_task)
            await shutdown_task

        asyncio.run(request_twice())

        self.assertEqual(bot.readiness_marker.clear.call_count, 2)
        bot.close.assert_awaited_once()

    def test_application_runner_awaits_cleanup_after_discord_transport_closes(
        self,
    ) -> None:
        config = _bot_config()
        container = FakeContainer()
        bot = bot_module.MergedAnkiDiscordBot(
            [],
            service_container=container,
            config=config,
            runtime_config=_runtime_config(),
            blocking_work_config=container.services[BlockingWorkConfig],
            environment_name="test",
        )
        bot.readiness_marker = Mock()
        bot.service_container = SimpleNamespace(close=Mock())
        bot._practice_idle_prefetch = None

        async def exercise_lifecycle() -> None:
            started = asyncio.Event()
            transport_closed = asyncio.Event()
            cleanup_started = asyncio.Event()
            release_cleanup = asyncio.Event()

            async def run_until_transport_closes(token: str) -> None:
                self.assertEqual(token, "token")
                started.set()
                await transport_closed.wait()

            async def close_transport() -> None:
                transport_closed.set()

            async def stop_owned_service() -> None:
                cleanup_started.set()
                await release_cleanup.wait()

            bot.start = AsyncMock(side_effect=run_until_transport_closes)
            bot._practice_idle_prefetch = SimpleNamespace(
                stop=AsyncMock(side_effect=stop_owned_service),
            )

            with patch(
                "discord.ext.commands.Bot.close",
                new=AsyncMock(side_effect=close_transport),
            ) as close:
                runner_task = asyncio.create_task(bot._run_application("token"))
                await started.wait()
                bot._request_signal_shutdown()
                await cleanup_started.wait()
                await asyncio.sleep(0)

                self.assertTrue(transport_closed.is_set())
                self.assertFalse(runner_task.done())

                release_cleanup.set()
                await asyncio.wait_for(runner_task, timeout=0.5)

            close.assert_awaited_once()
            bot.service_container.close.assert_called_once()

        asyncio.run(exercise_lifecycle())

    def test_setup_hook_syncs_guild_or_global_and_starts_background_tasks(self) -> None:
        guild_bot = _bare_bot(
            _bot_config(guild_id="123", command_scope="guild")
        )
        with patch("builtins.print"):
            asyncio.run(guild_bot.setup_hook())

        guild_bot._preload_practice_tts.assert_awaited_once()
        guild_bot.tree.copy_global_to.assert_called_once()
        guild_bot.tree.sync.assert_awaited_once()
        guild_bot._start_practice_background_tasks.assert_called_once()

        global_bot = _bare_bot(_bot_config(guild_id="", command_scope="global"))
        with patch("builtins.print"):
            asyncio.run(global_bot.setup_hook())

        global_bot.tree.copy_global_to.assert_not_called()
        global_bot.tree.sync.assert_awaited_once_with()
        global_bot._start_practice_background_tasks.assert_called_once()

        production_bot = _bare_bot(
            _bot_config(guild_id="123", command_scope="global")
        )
        with patch("builtins.print"):
            asyncio.run(production_bot.setup_hook())
        self.assertEqual(production_bot.tree.sync.await_count, 2)
        self.assertEqual(production_bot.tree.sync.await_args_list[0], call())
        cleanup_guild = production_bot.tree.clear_commands.call_args.kwargs[
            "guild"
        ]
        self.assertEqual(cleanup_guild.id, 123)
        self.assertEqual(
            production_bot.tree.sync.await_args_list[1].kwargs["guild"].id,
            123,
        )

    def test_legacy_channel_names_seed_only_the_configured_guild(self) -> None:
        bot = _bare_bot(
            _bot_config(guild_id="123", command_scope="global")
        )
        bot.config = replace(
            bot.config,
            auto_add_channels={"cards"},
            auto_translate_channels={"translate"},
        )
        guild = SimpleNamespace(
            channels=(
                _Channel(10, "cards"),
                _Channel(11, "translate"),
                _Channel(12, "cards"),
            )
        )
        bot.get_guild = Mock(return_value=guild)
        repository = bot.service_container.get(
            DiscordServerRoutingRepository
        )

        bot_module.MergedAnkiDiscordBot._migrate_legacy_message_routes(bot)

        repository.migrate_legacy_routes.assert_called_once_with(
            guild_id=123,
            auto_add_channel_ids=frozenset({10, 12}),
            auto_translate_channel_ids=frozenset({11}),
        )

    def test_profile_channels_resolve_across_guilds_but_unknown_channels_wait(self) -> None:
        bot = _bare_bot(_bot_config(guild_id="", command_scope="global"))
        repository = bot.service_container.get(DiscordServerRoutingRepository)
        repository.pending_legacy_channel_ids.return_value = frozenset({10, 20, 30})
        channels = {
            10: SimpleNamespace(guild=SimpleNamespace(id=100)),
            20: SimpleNamespace(guild=SimpleNamespace(id=200)),
        }
        bot.get_channel = channels.get
        bot_module.MergedAnkiDiscordBot._migrate_legacy_message_routes(bot)
        self.assertEqual(repository.resolve_legacy_channel.call_count, 2)
        repository.resolve_legacy_channel.assert_any_call(channel_id=10, guild_id=100)
        repository.resolve_legacy_channel.assert_any_call(channel_id=20, guild_id=200)
        repository.migrate_legacy_routes.assert_not_called()

    def test_production_identity_guard_rejects_the_previously_deployed_wrong_bot(
        self,
    ) -> None:
        bot = _bare_bot(
            _bot_config(discord_bot_user_id=120000000000000001),
            authenticated_user_id=120000000000000102,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "120000000000000102 does not match configured",
        ):
            asyncio.run(bot.setup_hook())

        bot.tree.sync.assert_not_awaited()
        bot._preload_practice_tts.assert_not_awaited()

    def test_production_identity_guard_accepts_the_intended_deployed_bot(
        self,
    ) -> None:
        bot = _bare_bot(
            _bot_config(discord_bot_user_id=120000000000000001),
            authenticated_user_id=120000000000000001,
        )

        with patch("builtins.print"):
            asyncio.run(bot.setup_hook())

        bot.tree.sync.assert_awaited_once_with()

    def test_production_identity_guard_rejects_a_missing_authenticated_user(
        self,
    ) -> None:
        bot = _bare_bot(
            _bot_config(discord_bot_user_id=120000000000000001),
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "authenticated without a bot user id",
        ):
            asyncio.run(bot.setup_hook())

        bot.tree.sync.assert_not_awaited()

    def test_practice_background_start_and_tts_preload(self) -> None:
        bot = _bare_bot(_bot_config())
        bot.practice_config = _practice_config(enabled=True, idle_enabled=True)
        bot.service_container = FakeContainer(bot.practice_config)
        idle_prefetch = bot.service_container.services[PracticeIdlePrefetchLoop]
        idle_prefetch.configured = True
        with patch("builtins.print"):
            bot_module.MergedAnkiDiscordBot._start_practice_background_tasks(bot)
        idle_prefetch.start.assert_called_once()

        bot.practice_config = _practice_config(enabled=True, tts_preload=True)
        bot.service_container = FakeContainer(bot.practice_config)
        with (
            patch.object(bot_module.asyncio, "to_thread", new=AsyncMock(return_value=Path("preload.mp3"))) as thread,
            patch("builtins.print"),
        ):
            asyncio.run(bot_module.MergedAnkiDiscordBot._preload_practice_tts(bot))
        self.assertIn(AudioService, bot.service_container.requested_types)
        self.assertEqual(
            thread.call_args.args[0].__self__.audio_facade.preset,
            CHINESE_INDEX_VOICE,
        )

    def test_on_message_routes_registered_handlers_then_commands(self) -> None:
        bot = _bare_bot(_bot_config())
        message = SimpleNamespace(content="hello")
        first = FakeMessageHandler(can_handle=True, handled=False)
        second = FakeMessageHandler(can_handle=True, handled=True)
        bot.message_handlers = [first, second]
        asyncio.run(bot.on_message(message))
        self.assertEqual(first.can_handle.await_count, 1)
        self.assertEqual(first.handle.await_count, 1)
        self.assertEqual(second.handle.await_count, 1)

        bot.message_handlers = [FakeMessageHandler(can_handle=False, handled=False)]
        asyncio.run(bot.on_message(message))
        bot.process_commands.assert_awaited_once_with(message)

    def test_main_requires_token_and_runs_composed_bot(self) -> None:
        with (
            patch.object(bot_module, "load_runtime_environment", return_value="test"),
            patch.object(bot_module, "load_app_config", return_value=_app_config(token="")),
        ):
            with self.assertRaisesRegex(RuntimeError, "DISCORD_BOT_TOKEN"):
                bot_module.main()

        fake_bot = SimpleNamespace(run_application=Mock())
        app_config = _app_config(token="token")
        container = SimpleNamespace(get=Mock())
        with (
            patch.object(bot_module, "load_runtime_environment", return_value="prod"),
            patch.object(bot_module, "load_app_config", return_value=app_config),
            patch.object(bot_module, "create_app_container", return_value=container) as create_container,
            patch.object(bot_module, "prewarm_discord_content") as prewarm,
            patch.object(bot_module, "create_bot", return_value=fake_bot) as create_bot,
        ):
            bot_module.main()

        create_container.assert_called_once_with(app_config, providers=())
        prewarm.assert_called_once_with(container, app_config)
        container.get.assert_not_called()
        create_bot.assert_called_once_with(
            config=app_config.bot,
            runtime_config=app_config.discord_runtime,
            service_container=container,
            environment_name="prod",
        )
        fake_bot.run_application.assert_called_once_with("token")

    def test_main_closes_container_when_content_prewarm_fails(self) -> None:
        app_config = _app_config(token="token")
        container = SimpleNamespace(close=Mock())
        with (
            patch.object(bot_module, "load_runtime_environment", return_value="staging"),
            patch.object(bot_module, "load_app_config", return_value=app_config),
            patch.object(bot_module, "create_app_container", return_value=container),
            patch.object(
                bot_module,
                "prewarm_discord_content",
                side_effect=RuntimeError("cold model"),
            ),
            patch.object(bot_module, "create_bot") as create_bot,
            self.assertRaisesRegex(RuntimeError, "cold model"),
        ):
            bot_module.main()

        container.close.assert_called_once_with()
        create_bot.assert_not_called()

    def test_manual_content_failure_prevents_discord_login_and_closes_resources(self) -> None:
        config = _app_config(token="token")
        config = replace(config, corpus=replace(config.corpus, learning_corpus_bundle_dir=Path("bundle")))
        container = SimpleNamespace(close=Mock(), get=Mock(side_effect=ValueError("invalid bundle")))
        with (
            patch.object(bot_module, "load_runtime_environment", return_value="test"),
            patch.object(bot_module, "load_app_config", return_value=config),
            patch.object(bot_module, "create_app_container", return_value=container),
            patch.object(bot_module, "prewarm_discord_content"),
            patch.object(bot_module, "create_bot") as create,
            self.assertRaisesRegex(ValueError, "invalid bundle"),
        ):
            bot_module.main()
        container.get.assert_called_once_with(LearningCorpusIndex)
        container.close.assert_called_once_with()
        create.assert_not_called()

    def test_ready_status_publishes_profile_activity_then_marker(self) -> None:
        bot = _bare_bot(_bot_config())
        calls: list[str] = []
        bot.change_presence = AsyncMock(
            side_effect=lambda **kwargs: calls.append("presence")
        )
        bot.readiness_marker = SimpleNamespace(
            mark_ready=lambda status: calls.append("marker"),
            clear=Mock(),
        )

        asyncio.run(bot._publish_ready_status())

        bot.change_presence.assert_awaited_once()
        activity = bot.change_presence.await_args.kwargs["activity"]
        self.assertEqual(activity.type, bot_module.discord.ActivityType.watching)
        self.assertEqual(
            activity.name,
            "test | abcdef123456 | ready",
        )
        self.assertEqual(
            bot.change_presence.await_args.kwargs["status"],
            bot_module.discord.Status.online,
        )
        self.assertEqual(calls, ["presence", "marker"])

    def test_disconnect_withdraws_readiness(self) -> None:
        bot = _bare_bot(_bot_config())

        asyncio.run(bot.on_disconnect())

        bot.readiness_marker.clear.assert_called_once_with()


class FakeMessageHandler:
    def __init__(self, *, can_handle: bool, handled: bool) -> None:
        self.can_handle = AsyncMock(return_value=can_handle)
        self.handle = AsyncMock(return_value=handled)


class _Channel:
    def __init__(self, channel_id: int, name: str) -> None:
        self.id = channel_id
        self.name = name

    def __str__(self) -> str:
        return self.name


class FakeTree:
    def __init__(self) -> None:
        self.copy_global_to = Mock()
        self.clear_commands = Mock()
        self.sync = AsyncMock(return_value=[SimpleNamespace(name="command")])


class FakeContainer:
    def __init__(self, practice_config: PracticeConfig | None = None) -> None:
        self.practice_config = practice_config or _practice_config()
        self.requested_types: list[type] = []
        self.services = {
            LookupExecutor: SimpleNamespace(aclose=AsyncMock()),
            ProviderExecutor: SimpleNamespace(aclose=AsyncMock()),
            MutationExecutor: SimpleNamespace(aclose=AsyncMock()),
            SelectivePreviewTasks: SimpleNamespace(aclose=AsyncMock()),
            DiscordSyncFeedback: SimpleNamespace(aclose=AsyncMock()),
            ExampleTranslations: SimpleNamespace(aclose=AsyncMock()),
            PracticeConfig: self.practice_config,
            PracticeIdlePrefetchLoop: SimpleNamespace(configured=False, start=Mock(), stop=AsyncMock()),
            AudioService: object(),
            StudyProfileRepository: object(),
            DiscordServerRoutingRepository: SimpleNamespace(
                pending_legacy_channel_ids=Mock(return_value=frozenset()),
                resolve_legacy_channel=Mock(),
                migrate_legacy_routes=Mock(return_value=False),
                routing_for_guild=Mock(),
            ),
            TranslationWorkflow: object(),
            BlockingWorkConfig: BlockingWorkConfig(
                max_workers=2,
                max_pending=4,
            ),
        }

    def get(self, dependency_type: type):
        self.requested_types.append(dependency_type)
        return self.services[dependency_type]

    def __call__(self, context):
        self.context = context
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None

    def close(self) -> None:
        return None


def _bare_bot(
    config: BotConfig,
    authenticated_user_id: int | None = None,
):
    bot = object.__new__(bot_module.MergedAnkiDiscordBot)
    bot._connection = SimpleNamespace(
        user=(
            SimpleNamespace(id=authenticated_user_id)
            if authenticated_user_id is not None
            else None
        )
    )
    bot._BotBase__tree = FakeTree()
    bot.config = config
    bot.environment_name = "test"
    bot.runtime_status = bot_module.DiscordRuntimeStatus(
        environment_name="test",
        release_revision="abcdef1234567890",
    )
    bot.readiness_marker = Mock()
    bot.practice_config = _practice_config()
    bot.service_container = FakeContainer(bot.practice_config)
    bot.lookup_executor = bot.service_container.get(LookupExecutor)
    bot.provider_executor = bot.service_container.get(ProviderExecutor)
    bot.mutation_executor = bot.service_container.get(MutationExecutor)
    bot.preview_status_tasks = bot.service_container.get(SelectivePreviewTasks)
    bot.sync_feedback = bot.service_container.get(DiscordSyncFeedback)
    bot.example_translations = bot.service_container.get(ExampleTranslations)
    bot._practice_idle_prefetch = None
    bot.message_handlers = []
    bot.process_commands = AsyncMock()
    bot._preload_practice_tts = AsyncMock()
    bot._start_practice_background_tasks = Mock()
    bot._migrate_legacy_message_routes = Mock()
    bot._install_shutdown_signal_handlers = Mock()
    bot._application_close_task = None
    bot._signal_shutdown_task = None
    bot.blocking_executor = BoundedThreadPoolExecutor(
        max_workers=2,
        max_pending=4,
        thread_name_prefix="bot-test",
    )
    return bot


def _runtime_config() -> DiscordRuntimeConfig:
    return DiscordRuntimeConfig(
        release_revision="abcdef1234567890",
        readiness_file=Path("/tmp/anki-builder/test-bot-ready"),
    )


def _practice_config(
    *,
    enabled: bool = False,
    tts_preload: bool = False,
    idle_enabled: bool = False,
) -> PracticeConfig:
    return SimpleNamespace(
        access=SimpleNamespace(enabled=enabled, default_timezone="UTC", default_drill_count=5),
        paths=SimpleNamespace(audio_dir=Path("/practice-audio")),
        tts=SimpleNamespace(
            preload_enabled=tts_preload,
            preload_required=False,
            preload_text="practice warm up",
        ),
        idle_prefetch=SimpleNamespace(
            enabled=idle_enabled,
            user_id=123 if idle_enabled else None,
        ),
    )


def _bot_config(
    token: str = "",
    guild_id: str = "",
    deepl_api_key: str = "",
    edit_channel_id: int | None = None,
    discord_bot_user_id: int | None = None,
    command_scope: str = "auto",
) -> BotConfig:
    return BotConfig(
        discord_bot_token=token,
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese::Discord Additions",
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id=guild_id,
        max_terms_per_command=25,
        image_map_path="runtime/image-map.json",
        auto_add_channels={1},
        auto_translate_channels={2},
        deepl_api_key=deepl_api_key,
        anki_dry_run=True,
        edit_channel_id=edit_channel_id,
        discord_bot_user_id=discord_bot_user_id,
        discord_command_scope=command_scope,
    )


def _app_config(token: str = "", guild_id: str = "", deepl_api_key: str = "") -> AppConfig:
    return load_app_config(values={}, bot_config=_bot_config(token=token, guild_id=guild_id, deepl_api_key=deepl_api_key))


if __name__ == "__main__":
    unittest.main()
