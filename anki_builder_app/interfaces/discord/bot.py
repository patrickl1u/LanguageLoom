"""Merged Discord bot entrypoint for Anki and translation workflows."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path

import logging
import signal

import discord
from discord.ext import commands

from anki_builder_app.observability.startup import StartupDiagnostics
from anki_builder_app.anki_runtime import AnkiOperationPriority
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE
from anki_builder_app.composition import ApplicationProviders, DiscordRequestContext, create_app_container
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
    load_release_revision,
    load_runtime_environment as load_config_runtime_environment,
)
from anki_builder_app.content.translation import TranslationWorkflow
from anki_builder_app.interfaces.discord.command_tree import ActivityCommandTree
from anki_builder_app.interfaces.discord.commands import register_commands
from anki_builder_app.interfaces.discord.config import DiscordRuntimeConfig
from anki_builder_app.interfaces.discord.content_prewarm import (
    prewarm_discord_content,
)
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.practice.application.idle_prefetch import PracticeIdlePrefetchLoop
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.interfaces.discord.messages import (
    AutoAddCardsMessageHandler,
    EditWordMessageHandler,
    TranslateMessageHandler,
)
from anki_builder_app.interfaces.discord.messages.base import DiscordMessageHandler
from anki_builder_app.interfaces.discord.runtime_status import (
    DiscordReadinessMarker,
    DiscordRuntimeStatus,
)
from anki_builder_app.discord_routing import DiscordServerRoutingRepository


BOT_SHUTDOWN_TIMEOUT_SECONDS = 30.0

logger = logging.getLogger(__name__)


def validate_discord_bot_identity(
    expected_user_id: int | None,
    actual_user_id: int | None,
) -> None:
    """Reject a Discord login that does not match the deployed bot identity."""
    if expected_user_id is None:
        return
    if actual_user_id is None:
        raise RuntimeError(
            "Discord authenticated without a bot user id while "
            "DISCORD_BOT_USER_ID is configured"
        )
    if actual_user_id != expected_user_id:
        raise RuntimeError(
            "Authenticated Discord bot user id "
            f"{actual_user_id} does not match configured "
            f"DISCORD_BOT_USER_ID {expected_user_id}"
        )


class MergedAnkiDiscordBot(commands.Bot):
    """Discord bot that owns slash commands and message-handler plugins."""

    def __init__(
        self,
        handlers: list[DiscordMessageHandler],
        service_container: DiscordAppContainer,
        config: BotConfig,
        runtime_config: DiscordRuntimeConfig,
        blocking_work_config: BlockingWorkConfig,
        environment_name: str,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents, tree_cls=ActivityCommandTree)
        self.message_handlers = handlers
        self.service_container = service_container
        self.config = config
        self.environment_name = environment_name
        self.runtime_status = DiscordRuntimeStatus(
            environment_name=environment_name,
            release_revision=runtime_config.release_revision,
        )
        self.readiness_marker = DiscordReadinessMarker(
            runtime_config.readiness_file
        )
        self.readiness_marker.clear()
        self.blocking_executor = BoundedThreadPoolExecutor(
            max_workers=blocking_work_config.max_workers,
            max_pending=blocking_work_config.max_pending,
            thread_name_prefix="anki-builder-discord",
        )
        self.practice_config = service_container.get(PracticeConfig)
        self.lookup_executor = service_container.get(LookupExecutor)
        self.provider_executor = service_container.get(ProviderExecutor)
        self.mutation_executor = service_container.get(MutationExecutor)
        self.preview_status_tasks = service_container.get(SelectivePreviewTasks)
        self.sync_feedback = service_container.get(DiscordSyncFeedback)
        self.example_translations = service_container.get(ExampleTranslations)
        self._practice_idle_prefetch: PracticeIdlePrefetchLoop | None = None
        self._application_close_task: asyncio.Task[None] | None = None
        self._signal_shutdown_task: asyncio.Task[None] | None = None

    def run_application(self, token: str) -> None:
        """Run Discord while retaining ownership of application shutdown."""
        discord.utils.setup_logging(root=False)
        try:
            asyncio.run(self._run_application(token))
        except KeyboardInterrupt:
            return

    async def _run_application(self, token: str) -> None:
        """Keep the runner alive until the application close task completes."""
        async with self:
            try:
                await self.start(token)
            finally:
                await self.close()

    async def close(self) -> None:
        """Close owned runtime resources once before shutting down Discord."""
        close_task = getattr(self, "_application_close_task", None)
        if close_task is None:
            close_task = asyncio.create_task(
                self._close_owned_runtime(),
                name="discord-application-close",
            )
            self._application_close_task = close_task
        await asyncio.shield(close_task)

    async def _close_owned_runtime(self) -> None:
        """Bound cooperative shutdown before releasing the process to Kubernetes."""
        self.readiness_marker.clear()
        try:
            async with asyncio.timeout(BOT_SHUTDOWN_TIMEOUT_SECONDS):
                await super().close()
                await self.preview_status_tasks.aclose()
                await self.sync_feedback.aclose()
                await self.example_translations.aclose()
                await self.lookup_executor.aclose()
                await self.provider_executor.aclose()
                await self.mutation_executor.aclose()
                for service_name, service in (
                    ("practice idle prefetch", getattr(self, "_practice_idle_prefetch", None)),
                ):
                    if service is None:
                        continue
                    try:
                        await service.stop()
                    except Exception:
                        logger.exception("Failed to stop %s during shutdown", service_name)
                try:
                    self.service_container.close()
                except Exception:
                    logger.exception("Failed to close the Discord service container")
        except TimeoutError:
            logger.error(
                "Discord bot shutdown exceeded %.1f seconds; forcing executor release",
                BOT_SHUTDOWN_TIMEOUT_SECONDS,
            )
        finally:
            self.blocking_executor.shutdown(wait=False, cancel_futures=True)

    def _install_shutdown_signal_handlers(self) -> None:
        """Make TERM and INT request the same bounded application shutdown."""
        loop = asyncio.get_running_loop()
        for shutdown_signal in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(
                    shutdown_signal,
                    self._request_signal_shutdown,
                )
            except NotImplementedError:
                logger.warning(
                    "Event-loop signal handlers are unavailable; relying on process shutdown"
                )

    def _request_signal_shutdown(self) -> None:
        """Withdraw readiness and schedule shutdown without blocking the signal callback."""
        self.readiness_marker.clear()
        shutdown_task = getattr(self, "_signal_shutdown_task", None)
        if shutdown_task is not None and not shutdown_task.done():
            return
        self._signal_shutdown_task = asyncio.create_task(
            self.close(),
            name="discord-signal-shutdown",
        )

    async def setup_hook(self) -> None:
        """Register slash commands globally or to one configured guild."""
        self._install_shutdown_signal_handlers()
        expected_user_id = self.config.discord_bot_user_id
        authenticated_user = self.user if expected_user_id is not None else None
        validate_discord_bot_identity(
            expected_user_id,
            getattr(authenticated_user, "id", None),
        )
        asyncio.get_running_loop().set_default_executor(self.blocking_executor)
        await self._preload_practice_tts()
        guild_id = self.config.discord_guild_id
        command_scope = self.config.discord_command_scope
        if command_scope == "auto":
            command_scope = "guild" if guild_id else "global"
        if command_scope == "guild":
            if not guild_id:
                raise RuntimeError(
                    "Guild-scoped Discord commands require DISCORD_GUILD_ID"
                )
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            print(f"Synced {len(synced)} guild commands to {guild.id}: {[c.name for c in synced]}")
            self._start_practice_background_tasks()
            return

        synced = await self.tree.sync()
        print(f"Synced {len(synced)} global commands: {[c.name for c in synced]}")
        if guild_id:
            legacy_guild = discord.Object(id=int(guild_id))
            self.tree.clear_commands(guild=legacy_guild)
            removed = await self.tree.sync(guild=legacy_guild)
            print(
                "Removed obsolete guild commands from "
                f"{legacy_guild.id}: {[c.name for c in removed]}"
            )
        self._start_practice_background_tasks()

    def _start_practice_background_tasks(self) -> None:
        """Start enabled practice background tasks."""
        if not hasattr(self, "practice_config"):
            return
        if not self.practice_config.access.enabled:
            return
        if not self.practice_config.idle_prefetch.enabled:
            return
        user_id = self.practice_config.idle_prefetch.user_id
        if user_id is None:
            return
        with self.service_container(
            {
                DiscordRequestContext: DiscordRequestContext(
                    user_id=user_id,
                    operation_name="practice_idle_prefetch",
                    operation_priority=AnkiOperationPriority.BACKGROUND,
                )
            }
        ) as request:
            idle_prefetch = request.get(PracticeIdlePrefetchLoop)
        self._practice_idle_prefetch = idle_prefetch
        if idle_prefetch.configured:
            idle_prefetch.start()
            print("Practice idle prefetch enabled.")

    async def _preload_practice_tts(self) -> None:
        """Optionally warm practice TTS before command sync and ready."""
        if not hasattr(self, "practice_config"):
            return
        if not self.practice_config.access.enabled:
            return
        if not self.practice_config.tts.preload_enabled:
            return
        print("Preloading practice IndexTTS...")
        try:
            tts_service = PracticeTTSService(
                output_dir=self.practice_config.paths.audio_dir,
                audio_facade=AudioSynthesisFacade(
                    service=self.service_container.get(AudioService),
                    language_id="zh", preset=CHINESE_INDEX_VOICE,
                ),
            )
            audio_path = await asyncio.to_thread(
                tts_service.synthesize_raw_audio,
                self.practice_config.tts.preload_text,
            )
        except Exception as exc:
            print(f"Practice IndexTTS preload failed: {exc}")
            if self.practice_config.tts.preload_required:
                raise
            return
        if audio_path is not None:
            print(f"Practice IndexTTS preloaded: {audio_path.name}")
        else:
            print("Practice IndexTTS preload completed without an audio file.")

    async def on_ready(self) -> None:
        """Publish readiness after command sync and Discord gateway startup."""
        print(f"Logged in as: {self.user} (id={self.user.id})")
        print(f"Environment: {self.environment_name}  dry_run={self.config.anki_dry_run}")
        for guild in self.guilds:
            print(f" - {guild.name} ({guild.id})")
        await asyncio.to_thread(self._migrate_legacy_message_routes)
        await self._publish_ready_status()

    def _migrate_legacy_message_routes(self) -> None:
        """Convert configured channel names for the original guild exactly once."""

        repository = self.service_container.get(DiscordServerRoutingRepository)
        for channel_id in repository.pending_legacy_channel_ids():
            channel = self.get_channel(channel_id)
            channel_guild = getattr(channel, "guild", None)
            if channel_guild is not None:
                repository.resolve_legacy_channel(
                    channel_id=channel_id, guild_id=int(channel_guild.id),
                )
        guild_id = self.config.discord_guild_id
        if not guild_id:
            return
        guild = self.get_guild(int(guild_id))
        if guild is None:
            logger.warning(
                "Legacy Discord routing guild is unavailable guild_id=%s",
                guild_id,
            )
            return
        channels = tuple(getattr(guild, "channels", ()))

        def matching_ids(names: set[str]) -> frozenset[int]:
            return frozenset(
                int(channel.id)
                for channel in channels
                if str(channel) in names and getattr(channel, "id", None) is not None
            )

        auto_add = matching_ids(self.config.auto_add_channels)
        auto_translate = matching_ids(self.config.auto_translate_channels)
        available_names = {str(channel) for channel in channels}
        missing = (
            self.config.auto_add_channels
            | self.config.auto_translate_channels
        ) - available_names
        if missing:
            logger.warning(
                "Legacy Discord channel names were not found guild_id=%s count=%d",
                guild_id,
                len(missing),
            )
        if repository.migrate_legacy_routes(
            guild_id=int(guild_id),
            auto_add_channel_ids=auto_add,
            auto_translate_channel_ids=auto_translate,
        ):
            logger.info(
                "Migrated legacy Discord routes guild_id=%s auto_add=%d auto_translate=%d",
                guild_id,
                len(auto_add),
                len(auto_translate),
            )

    async def on_resumed(self) -> None:
        """Restore readiness after Discord resumes a disconnected session."""

        await self._publish_ready_status()

    async def on_disconnect(self) -> None:
        """Withdraw readiness while Discord commands cannot be served."""

        self.readiness_marker.clear()

    async def _publish_ready_status(self) -> None:
        activity = discord.Activity(
            type=discord.ActivityType.watching,
            name=self.runtime_status.activity_name,
        )
        await self.change_presence(
            status=discord.Status.online,
            activity=activity,
        )
        self.readiness_marker.mark_ready(self.runtime_status)
        print(
            "Discord bot ready: "
            f"{self.runtime_status.environment_name} "
            f"revision={self.runtime_status.short_revision}"
        )

    async def on_message(self, message: discord.Message) -> None:
        """Route Discord messages through registered handlers."""
        for handler in self.message_handlers:
            if await handler.can_handle(message):
                handled = await handler.handle(message)
                if handled:
                    return
        await self.process_commands(message)


def build_message_handlers(container: DiscordAppContainer, config: BotConfig) -> list[DiscordMessageHandler]:
    """Return enabled message handlers for the configured environment."""
    handlers: list[DiscordMessageHandler] = [
        EditWordMessageHandler(
            container=container,
            edit_channel_id=config.edit_channel_id,
        ),
        AutoAddCardsMessageHandler(
            routing=container.get(DiscordServerRoutingRepository),
            container=container,
            max_terms_per_message=config.max_terms_per_command,
            dry_run=config.anki_dry_run,
        ),
    ]
    if config.deepl_api_key:
        handlers.append(
            TranslateMessageHandler(
                routing=container.get(DiscordServerRoutingRepository),
                workflow=container.get(TranslationWorkflow),
                container=container,
                dry_run=config.anki_dry_run,
            )
        )
    else:
        print("Translation handler disabled: DEEPL_API_KEY is not configured.")
    return handlers


def load_runtime_environment() -> str:
    """Load dotenv files for the selected runtime environment and return its name."""

    return load_config_runtime_environment().name


def create_bot(
    *,
    config: BotConfig,
    runtime_config: DiscordRuntimeConfig,
    service_container: DiscordAppContainer,
    environment_name: str,
) -> MergedAnkiDiscordBot:
    """Compose the Discord bot from explicit configuration and composition container."""

    bot = MergedAnkiDiscordBot(
        build_message_handlers(service_container, config),
        service_container=service_container,
        config=config,
        runtime_config=runtime_config,
        blocking_work_config=service_container.get(BlockingWorkConfig),
        environment_name=environment_name,
    )
    register_commands(bot)
    return bot


def prepare_bot(
    app_config: AppConfig, *, environment_name: str,
    diagnostics: StartupDiagnostics, providers: ApplicationProviders = (),
) -> MergedAnkiDiscordBot:
    """Run the production initialization sequence, stopping before login."""
    with diagnostics.phase("configuration"):
        if not app_config.bot.discord_bot_token:
            raise RuntimeError("DISCORD_BOT_TOKEN is missing")
        DiscordReadinessMarker(app_config.discord_runtime.readiness_file).clear()
    with diagnostics.phase("composition"):
        service_container = create_app_container(app_config, providers=providers)
    try:
        with diagnostics.phase("content_preparation"):
            prewarm_discord_content(service_container, app_config)
        if app_config.corpus.learning_corpus_bundle_dir is not None:
            with diagnostics.phase("learning_corpora"):
                service_container.get(LearningCorpusIndex)
        with diagnostics.phase("command_registration"):
            return create_bot(
                config=app_config.bot,
                runtime_config=app_config.discord_runtime,
                service_container=service_container,
                environment_name=environment_name,
            )
    except BaseException:
        with suppress(Exception):
            service_container.close()
        raise


def main() -> None:
    """Run initialization and then connect the prepared bot to Discord."""
    diagnostics = StartupDiagnostics("unknown", path=Path("/dev/termination-log"))
    with diagnostics.phase("configuration"):
        environment_name = load_runtime_environment()
        diagnostics.source_sha = load_release_revision()
        app_config = load_app_config()
        diagnostics.source_sha = app_config.discord_runtime.release_revision
    bot = prepare_bot(app_config, environment_name=environment_name, diagnostics=diagnostics)
    bot.run_application(app_config.bot.discord_bot_token)


if __name__ == "__main__":
    main()
