"""Registration for the /profile command group."""

from __future__ import annotations

from anki_builder_app.content.translation import TranslationLanguageRegistry

from dataclasses import replace
import logging

from anki_builder_app.audio.previews import VoicePreviews
from anki_builder_app.audio_refresh.service import AudioRefreshService
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from .profile_settings import (
    CHINESE_DISPLAY_HELP,
    DISPLAY_LABELS,
    ProfileSettingsPanel,
    ProfileSettingsPanelDependencies,
)

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)
from anki_builder_app.interfaces.discord.workflows.profiles import StudyProfileWorkflow

from .study_targets import register_study_target_commands


PROFILE_DIAGNOSE_TARGET_CHOICES = [
    app_commands.Choice(name="active", value="active"),
    app_commands.Choice(name="zh", value="zh"),
    app_commands.Choice(name="ja", value="ja"),
]
def register_profile_command(bot: commands.Bot) -> None:
    """Register study profile management commands."""

    group = app_commands.Group(name="profile", description="Manage study profiles.")

    @group.command(name="show", description="Show your active study profile.")
    async def show(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(_show_profile, app_container, request_context)
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Profile lookup failed: {exc}", ephemeral=True)

    @group.command(name="list", description="List available study profiles.")
    async def list_profiles(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(_list_profiles, app_container, request_context)
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Profile list failed: {exc}", ephemeral=True)

    @group.command(name="select", description="Select your active study profile.")
    @app_commands.describe(profile_id="Study profile id to make active for you.")
    async def select(interaction: discord.Interaction, profile_id: str) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(
                _select_profile,
                app_container,
                request_context,
                profile_id,
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Profile selection failed: {exc}", ephemeral=True)

    @select.autocomplete("profile_id")
    async def select_profile_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            return await asyncio.to_thread(_profile_choices, app_container, request_context, current)
        except Exception:
            return []

    register_study_target_commands(group, bot)

    @group.command(name="settings", description="Voice, example difficulty, and Chinese display for this profile.")
    async def settings(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            context = request_context_from_interaction(interaction)
            container = app_container_for_bot(bot)
            kwargs = await asyncio.to_thread(_settings_panel, container, context)
            panel = ProfileSettingsPanel(**kwargs)
            message = await interaction.followup.send(panel.content(), view=panel, ephemeral=True, wait=True)
            panel.bind_message(message)
        except (ValueError, LookupError, PermissionError) as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except Exception:
            logging.getLogger(__name__).exception("Unable to open profile settings")
            await interaction.followup.send("Profile settings are temporarily unavailable.", ephemeral=True)

    @group.command(name="diagnose", description="Show profile routing used by Discord workflows.")
    @app_commands.describe(target="Profile route to inspect.")
    @app_commands.choices(target=PROFILE_DIAGNOSE_TARGET_CHOICES)
    async def diagnose(
        interaction: discord.Interaction,
        target: app_commands.Choice[str],
    ) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(
                _diagnose_profile,
                app_container,
                request_context,
                target.value,
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Profile diagnosis failed: {exc}", ephemeral=True)

    bot.tree.add_command(group)


def _show_profile(container: DiscordAppContainer, context: DiscordRequestContext) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(StudyProfileWorkflow)
        profile = request_container.get(StudyProfile)
        message = workflow.show_active()
        if profile.language_pack_id == "chinese":
            settings = request_container.get(ProfileSettingsService).read(profile)
            message += f"\nVoice: {settings.voice.label}\nChinese display: {DISPLAY_LABELS[settings.chinese_display]}\n{CHINESE_DISPLAY_HELP}\nChange preferences with /profile settings."
        return message


def _list_profiles(container: DiscordAppContainer, context: DiscordRequestContext) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(StudyProfileWorkflow)
        return workflow.list_profiles()


def _select_profile(container: DiscordAppContainer, context: DiscordRequestContext, profile_id: str) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(StudyProfileWorkflow)
        return workflow.select_profile(profile_id)


def _diagnose_profile(container: DiscordAppContainer, context: DiscordRequestContext, target: str) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(StudyProfileWorkflow)
        return workflow.diagnose(target, languages=container.get(TranslationLanguageRegistry))


def _profile_choices(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    current: str,
) -> list[app_commands.Choice[str]]:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(StudyProfileWorkflow)
        return [
            app_commands.Choice(name=suggestion.label, value=suggestion.profile_id)
            for suggestion in workflow.autocomplete_profiles(current)
        ]


def _settings_panel(container: DiscordAppContainer, context: DiscordRequestContext) -> ProfileSettingsPanelDependencies:

    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        service = request_container.get(ProfileSettingsService)
        bound = context.to_profile_context()
        bound = replace(bound, profile_id=profile.profile_id)
        profile, saved = service.for_owner(bound)
        assert context.user_id is not None
        return ProfileSettingsPanelDependencies(
            owner_id=context.user_id, profile=profile, context=bound, saved=saved,
            preferences=service, previews=request_container.get(VoicePreviews),
            audio_refresh=request_container.get(AudioRefreshService),
        )
