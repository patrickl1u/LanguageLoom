"""Registration for the /translate command."""

from __future__ import annotations

import logging
from functools import partial

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.concurrency.execution import ProviderExecutor

from anki_builder_app.content.translation import (
    TranslationAttempt,
    TranslationResult,
    TranslationWorkflow,
    TranslationLanguageRegistry,
)
from anki_builder_app.content.translation.workflow import TranslationInputError
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)
from anki_builder_app.interfaces.discord.messages.translate import (
    TRANSLATION_FAILURE_MESSAGE,
    unsupported_translation_message,
    send_translation_result,
    target_language_for_request,
)

LOGGER = logging.getLogger(__name__)




def register_translate_command(bot: commands.Bot) -> None:
    """Register /translate on the provided Discord bot."""

    languages = app_container_for_bot(bot).get(TranslationLanguageRegistry)
    choices = [app_commands.Choice(name=language.info.code, value=language.info.code) for language in languages.study_languages()]
    choices.append(app_commands.Choice(name="both", value="both"))
    names = "/".join(language.info.name for language in languages.study_languages())

    @bot.tree.command(name="translate", description=f"Translate English to or from {names}.")
    @app_commands.describe(
        target="Override your profile language, or choose both (English source only).",
        word="Word or phrase to translate.",
    )
    @app_commands.choices(target=choices)
    async def translate(
        interaction: discord.Interaction,
        word: str,
        target: app_commands.Choice[str] | None = None,
    ) -> None:
        await interaction.response.defer(thinking=True, ephemeral=False)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            dry_run = bool(getattr(getattr(bot, "config", None), "anki_dry_run", False))
            language = (
                target.value if target is not None else target_language_for_request(
                    container=app_container, context=request_context,
                )
            )
            if language == "both":
                attempts = await app_container.get(ProviderExecutor).run(
                    request_context.user_id,
                    _translate_results,
                    app_container,
                    word,
                )
                for attempt in attempts:
                    if attempt.result is not None:
                        result = attempt.result
                        await send_translation_result(
                            partial(interaction.followup.send, ephemeral=False, wait=True),
                            result, request_context, app_container, dry_run=dry_run,
                        )
                    else:
                        await interaction.followup.send(
                            f"{languages.study(attempt.target_language).info.name} translation failed: "
                            + TRANSLATION_FAILURE_MESSAGE,
                            ephemeral=False,
                        )
            else:
                single_result = await app_container.get(ProviderExecutor).run(
                    request_context.user_id,
                    _translate_result,
                    app_container,
                    language,
                    word,
                )
                if single_result is None:
                    await interaction.followup.send(
                        unsupported_translation_message(languages),
                        ephemeral=False,
                    )
                    return
                await send_translation_result(
                    partial(interaction.followup.send, ephemeral=False, wait=True),
                    single_result, request_context, app_container, dry_run=dry_run,
                )
        except TranslationInputError as exc:
            await interaction.followup.send(str(exc), ephemeral=False)
        except Exception as exc:
            LOGGER.warning("Slash translation failed (%s)", type(exc).__name__)
            await interaction.followup.send(TRANSLATION_FAILURE_MESSAGE, ephemeral=False)


def _translate_result(
    container: DiscordAppContainer,
    target_language: str,
    word: str,
) -> TranslationResult | None:
    """Translate text for a slash command without constructing Discord UI objects."""

    target = container.get(TranslationLanguageRegistry).study(target_language).info.code
    text = word.strip()
    if not text:
        raise ValueError("word cannot be empty")
    return container.get(TranslationWorkflow).translate_message(text, target)


def _translate_results(
    container: DiscordAppContainer,
    word: str,
) -> tuple[TranslationAttempt, ...]:
    """Translate English to Chinese and Japanese as independent attempts."""

    text = word.strip()
    if not text:
        raise ValueError("word cannot be empty")
    return container.get(TranslationWorkflow).translate_english_to_targets(
        text,
        tuple(language.info.code for language in container.get(TranslationLanguageRegistry).study_languages()),
    )
