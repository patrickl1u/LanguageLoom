"""Discord creation and deletion commands for user-owned study targets."""

from __future__ import annotations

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
from anki_builder_app.study_targets.lifecycle import StudyTargetLifecycleService

PROFILE_LANGUAGE_CHOICES = [
    app_commands.Choice(name="Chinese", value="chinese"),
    app_commands.Choice(name="Japanese", value="japanese"),
]


def register_study_target_commands(
    group: app_commands.Group,
    bot: commands.Bot,
) -> None:
    """Register target lifecycle operations under the profile group."""

    @group.command(name="create", description="Create and select a study target.")
    @app_commands.describe(
        language="Card language for this target.",
        name="Display name for this target.",
        deck_name="Anki deck to create and use; blank uses the language default.",
        lookup_deck_name="Existing-note lookup deck; blank uses the write deck.",
        model_name="Anki note type; blank uses the language default.",
        target_id="Stable target id; blank creates one from the target name.",
    )
    @app_commands.choices(language=PROFILE_LANGUAGE_CHOICES)
    async def create(
        interaction: discord.Interaction,
        language: app_commands.Choice[str],
        name: str,
        deck_name: str = "",
        lookup_deck_name: str = "",
        model_name: str = "",
        target_id: str = "",
    ) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(
                _create_profile,
                app_container,
                request_context,
                language.value,
                name,
                deck_name,
                lookup_deck_name,
                model_name,
                target_id,
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(
                f"Profile creation failed: {exc}",
                ephemeral=True,
            )

    @group.command(
        name="delete",
        description="Delete a study target without deleting its Anki deck.",
    )
    @app_commands.describe(
        target_id="User-owned study target to delete.",
        confirm_target_id="Type the same target id to confirm.",
    )
    async def delete(
        interaction: discord.Interaction,
        target_id: str,
        confirm_target_id: str,
    ) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(
                _delete_profile,
                app_container,
                request_context,
                target_id,
                confirm_target_id,
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(
                f"Profile deletion failed: {exc}",
                ephemeral=True,
            )

    @delete.autocomplete("target_id")
    async def delete_profile_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            return await asyncio.to_thread(
                _owned_profile_choices,
                app_container,
                request_context,
                current,
            )
        except Exception:
            return []


def _create_profile(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    language_pack_id: str,
    display_name: str,
    deck_name: str,
    lookup_deck_name: str,
    model_name: str,
    target_id: str,
) -> str:
    if context.user_id is None:
        raise ValueError("Profile creation requires a Discord user id.")
    lifecycle = container.get(StudyTargetLifecycleService)
    profile = lifecycle.create_owned_target(
        discord_user_id=context.user_id,
        display_name=display_name,
        language_pack_id=language_pack_id,
        deck_name=deck_name,
        lookup_deck_name=lookup_deck_name,
        model_name=model_name,
        target_id=target_id,
        guild_id=context.guild_id,
        channel_id=context.channel_id,
    )
    return (
        "Study target created and selected.\n"
        f"ID: `{profile.profile_id}`\n"
        f"Language: {profile.language_pack_id}\n"
        f"Write deck: {profile.deck_name}\n"
        f"Lookup deck: {profile.resolved_lookup_deck_name}\n"
        f"Note type: {profile.model_name}\n"
        "The Anki deck and note type are ready."
    )


def _delete_profile(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    target_id: str,
    confirm_target_id: str,
) -> str:
    if context.user_id is None:
        raise ValueError("Profile deletion requires a Discord user id.")
    cleaned_target_id = target_id.strip()
    if confirm_target_id.strip() != cleaned_target_id:
        raise ValueError("confirmation must exactly match the target id.")
    lifecycle = container.get(StudyTargetLifecycleService)
    result = lifecycle.delete_owned_target(
        discord_user_id=context.user_id,
        target_id=cleaned_target_id,
        guild_id=context.guild_id,
        channel_id=context.channel_id,
    )
    selected = (
        f"`{result.selected_profile.profile_id}`"
        if result.selected_profile is not None
        else "none"
    )
    return (
        "Study target deleted.\n"
        f"ID: `{result.profile.profile_id}`\n"
        f"Anki deck retained: {result.profile.deck_name}\n"
        "No Anki cards were deleted.\n"
        f"Active target: {selected}"
    )


def _owned_profile_choices(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    current: str,
) -> list[app_commands.Choice[str]]:
    if context.user_id is None:
        return []
    query = current.casefold().strip()
    lifecycle = container.get(StudyTargetLifecycleService)
    choices: list[app_commands.Choice[str]] = []
    for profile in lifecycle.owned_targets(context.user_id):
        search_text = " ".join(
            (profile.profile_id, profile.display_name, profile.deck_name)
        ).casefold()
        if query and query not in search_text:
            continue
        label = (
            f"{profile.display_name} - {profile.deck_name} "
            f"({profile.profile_id})"
        )
        choices.append(
            app_commands.Choice(
                name=label[:100],
                value=profile.profile_id,
            )
        )
        if len(choices) == 25:
            break
    return choices
