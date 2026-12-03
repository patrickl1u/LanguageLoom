"""Discord-facing practice runtime resolved from the app container."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)
from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter, display_for_request
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.interfaces.discord.text import PracticeTextPack, practice_text_pack_for_locale


@dataclass(frozen=True)
class PracticeDiscordRuntime:
    """Practice services used by Discord command handlers."""

    config: PracticeConfig
    service: PracticeService
    activity_log: PracticeActivityLog
    audio: PracticeAudioService
    tts: PracticeTTSService

    @classmethod
    def from_container(
        cls,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
    ) -> "PracticeDiscordRuntime":
        """Return practice services from the bot-owned app container."""

        with container({DiscordRequestContext: context}) as request:
            return cls(
                config=request.get(PracticeConfig),
                service=request.get(PracticeService),
                activity_log=request.get(PracticeActivityLog),
                audio=request.get(PracticeAudioService),
                tts=request.get(PracticeTTSService),
            )

    def allows(self, *, user_id: int, channel_id: int | None) -> bool:
        """Return whether this user and channel may use practice commands."""

        allowed_users = self.config.access.allowed_user_ids
        if allowed_users and user_id not in allowed_users:
            return False
        allowed_channels = self.config.access.allowed_channel_ids
        return not allowed_channels or (channel_id is not None and channel_id in allowed_channels)

    def text_for_user(self, user_id: int | None) -> PracticeTextPack:
        """Return localized Discord UI text for one user."""
        locale = self.config.ui.default_locale
        if user_id is not None:
            locale = self.config.ui.locale_overrides.get(user_id, locale)
        return practice_text_pack_for_locale(locale)


def practice_config_from_bot(bot: Any) -> PracticeConfig:
    """Return practice configuration from a Discord bot or client."""

    return app_container_for_bot(bot).get(PracticeConfig)


def practice_runtime_from_interaction(interaction: Any) -> PracticeDiscordRuntime:
    """Return practice runtime services for a Discord interaction."""

    return PracticeDiscordRuntime.from_container(
        app_container_for_bot(interaction.client),
        request_context_from_interaction(interaction),
    )


def practice_text_from_interaction(interaction: Any) -> PracticeTextPack:
    """Return localized practice Discord UI text for an interaction user."""
    config = practice_config_from_bot(interaction.client)
    locale = config.ui.locale_overrides.get(
        interaction.user.id,
        config.ui.default_locale,
    )
    return practice_text_pack_for_locale(locale)


def practice_display_from_interaction(interaction: Any) -> ChineseDisplayFormatter:
    return display_for_request(app_container_for_bot(interaction.client), request_context_from_interaction(interaction))
