"""Auto-translate messages and expose an Add-to-Anki button."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
import logging
from pathlib import Path
from collections.abc import Awaitable, Callable

import discord
from anki_builder_app.interfaces.discord.workflows.action_feedback import PrivateActionProgress

from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor

from anki_builder_app.discord_routing import (
    AUTO_TRANSLATE_ROUTE,
    DiscordServerRoutingRepository,
)
from anki_builder_app.deck_content.formatting import render_summary, render_mutation_sync as original_sync_text
from anki_builder_app.interfaces.sync_status import render_mutation_sync
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePayload
from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload
from anki_builder_app.deck_content.mutation_results import MutationRecoveryRequiredError
from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    admission_feedback,
    owned_write_callback,
)
from anki_builder_app.content.translation.models import SpellingSuggestion
from anki_builder_app.content.translation.workflow import TranslationInputError

from anki_builder_app.content.translation import (
    TranslationLanguageRegistry,
    TranslationAudioService,
    TranslationResult,
    TranslationWorkflow,
)
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    request_context_from_interaction,
    request_context_from_message,
)
from anki_builder_app.interfaces.discord.workflows.request_add_cards import (
    upsert_cards_for_request,
)
from anki_builder_app.interfaces.discord.workflows.profiles import MissingTranslationProfileError, StudyProfileWorkflow
from anki_builder_app.study_profiles.language import effective_profile_language
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter, display_for_request
from anki_builder_app.interfaces.discord.presentation.adapter import send_discord_payload
from anki_builder_app.interfaces.discord.presentation.translation import translation_payloads


DISCORD_MESSAGE_LIMIT = 2000
PRONUNCIATION_PREVIEW_LIMIT = 120
LOGGER = logging.getLogger(__name__)
TRANSLATION_FAILURE_MESSAGE = "Translation is unavailable right now. Please try again shortly."
def unsupported_translation_message(languages: TranslationLanguageRegistry) -> str:
    names = [language.info.name for language in languages.all()]
    listed = ", ".join(names[:-1]) + (", or " if len(names) > 2 else " or ") + names[-1]
    return f"No supported translation direction was detected. Enter {listed} text."


def split_discord_text(value: str, max_length: int = DISCORD_MESSAGE_LIMIT) -> list[str]:
    """Return chunks that fit Discord message limits."""
    return [value[index:index + max_length] for index in range(0, len(value), max_length)]


def translation_view(
    result: TranslationResult,
    request_context: DiscordRequestContext,
    container: DiscordAppContainer,
    *,
    dry_run: bool = False,
) -> "AddToAnkiView":
    """Return the standard Discord controls for one translation result."""

    return AddToAnkiView(
        source_text=result.source_text_for_anki,
        card_language_code=result.card_language_code,
        request_context=request_context,
        container=container,
        dry_run=dry_run,
        suggestion=result.reading.suggestion,
    )


class AddToAnkiView(discord.ui.View):
    """Buttons for translated text actions."""

    def __init__(
        self,
        source_text: str,
        card_language_code: str,
        request_context: DiscordRequestContext,
        container: DiscordAppContainer,
        dry_run: bool = False,
        suggestion: SpellingSuggestion | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self._source_text = source_text
        language = container.get(TranslationLanguageRegistry).study(card_language_code).info
        self._card_language_code = language.code
        self._request_context = request_context
        self._container = container
        self._dry_run = dry_run
        self._saving_targets: set[tuple[int | None, str | None]] = set()
        self._saved_targets: set[tuple[int | None, str | None]] = set()
        self._suggestion = suggestion
        self._pronouncing_users: set[int] = set()
        self._adding_users: set[int] = set()
        self._correcting_users: set[int | None] = set()
        if not language.supports_cards:
            self.remove_item(self.add_to_anki)
        if not language.supports_pronunciation:
            self.remove_item(self.generate_pronunciation)
        if suggestion is None:
            self.remove_item(self.use_spelling)
        else:
            self.use_spelling.label = f"Use {suggestion.corrected_form}"
            self.add_to_anki.label = "Add original to Anki"
            self.generate_pronunciation.label = "Pronounce original"

    @discord.ui.button(label="Use suggested spelling", style=discord.ButtonStyle.secondary)
    async def use_spelling(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await interaction.response.defer(ephemeral=True, thinking=True)
        suggestion = self._suggestion
        if suggestion is None:
            await interaction.followup.send("Translate the original text again for a new suggestion.", ephemeral=True)
            return
        context = request_context_from_interaction(interaction)
        if context.user_id in self._correcting_users:
            await interaction.followup.send("Your corrected translation is already in progress.", ephemeral=True)
            return
        self._correcting_users.add(context.user_id)
        try:
            result = await self._container.get(ProviderExecutor).run(
                context.user_id,
                self._container.get(TranslationWorkflow).correct_spelling,
                suggestion.original_text,
                suggestion.corrected_text,
                self._card_language_code,
            )
            await send_translation_result(
                partial(interaction.followup.send, ephemeral=True, wait=True),
                result, context, self._container, dry_run=self._dry_run,
                corrected=True,
            )
        except TranslationInputError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except Exception as exc:
            LOGGER.warning("Spelling correction failed (%s)", type(exc).__name__)
            await interaction.followup.send(TRANSLATION_FAILURE_MESSAGE, ephemeral=True)
        finally:
            self._correcting_users.discard(context.user_id)

    @discord.ui.button(label="Add to Anki", style=discord.ButtonStyle.primary)
    @owned_write_callback
    async def add_to_anki(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        user_id = interaction.user.id
        if user_id in self._adding_users:
            await interaction.response.send_message("Your card is already being added. Please wait.", ephemeral=True)
            return
        self._adding_users.add(user_id)
        progress = PrivateActionProgress(interaction)
        try:
            await interaction.response.send_message("Adding to Anki…", ephemeral=True)
            if self._dry_run:
                display = _translation_display(
                    self._container, self._context_for_interaction(interaction), self._card_language_code
                )
                await _send_interaction_result(
                    interaction,
                    display.text(f"[DRY RUN] Would add to Anki: `{self._source_text}`"),
                )
                await progress.finish(content="Preview complete. Nothing was saved.")
                return

            target: tuple[int | None, str | None] | None = None
            committed = False
            claimed = False
            try:
                request_context = replace(
                    self._context_for_add_to_anki(interaction),
                    admission_progress=admission_feedback(progress.update),
                    admission_wait_enabled=True,
                )
                target = (request_context.user_id, request_context.profile_id)
                if target in self._saving_targets or target in self._saved_targets:
                    await progress.finish(
                        content="This card write is already in progress or complete for your "
                        "study target. Do not submit it again.",
                    )
                    return
                self._saving_targets.add(target)
                claimed = True
                summary = await self._container.get(MutationExecutor).run(
                    request_context.user_id,
                    upsert_cards_for_request,
                    self._container,
                    request_context,
                    self._source_text,
                )
                committed = True
                self._saved_targets.add(target)
                display = _translation_display(self._container, request_context, self._card_language_code)
                original_status = original_sync_text(summary.mutation)
                body = render_summary(summary).removesuffix(original_status).rstrip()
                # Keep the whole status on the final chunk even when the legacy
                # summary has already shortened a long list of results.
                status = render_mutation_sync(summary.mutation)
                chunks = split_discord_text(display.text(body), max_length=1800)
                if chunks and len(chunks[-1]) + len(status) + 2 <= 1800:
                    chunks[-1] += "\n\n" + status
                else:
                    chunks.append(status)
                for chunk in chunks[:-1]:
                    await interaction.followup.send(chunk, ephemeral=False)
                if chunks:
                    await send_mutation_payload(
                        interaction.followup.send, DiscordMessagePayload(content=chunks[-1]),
                        container=self._container, context=request_context,
                        mutation=summary.mutation, ephemeral=False,
                    )
                await progress.finish(content="Finished adding to Anki. See the result in this channel.")
            except MissingTranslationProfileError as exc:
                await progress.finish(content=str(exc))
            except MutationRecoveryRequiredError as exc:
                if target is not None:
                    self._saved_targets.add(target)
                log_write_failure(
                    LOGGER, operation="translation_add", error=exc,
                    request_id=str(getattr(interaction, "id", "") or ""),
                )
                await progress.finish(
                    content="This card operation requires recovery. Do not retry; ask an operator to inspect it.",
                )
            except Exception as exc:
                log_write_failure(
                    LOGGER, operation="translation_add", error=exc,
                    request_id=str(getattr(interaction, "id", "") or ""),
                )
                await progress.finish(
                    content=(
                        "Cards were saved, but the result could not be displayed. Do not retry."
                        if committed
                        else f"Add failed: {write_failure_message(exc)}"
                    ),
                )
            finally:
                if claimed and target is not None:
                    self._saving_targets.discard(target)

        finally:
            self._adding_users.discard(user_id)

    def _context_for_interaction(self, interaction: discord.Interaction) -> DiscordRequestContext:
        context = request_context_from_interaction(interaction)
        return DiscordRequestContext(
            user_id=context.user_id or self._request_context.user_id,
            guild_id=context.guild_id or self._request_context.guild_id,
            channel_id=context.channel_id or self._request_context.channel_id,
            profile_id=(
                context.profile_id
                or (self._request_context.profile_id if context.user_id == self._request_context.user_id else None)
            ),
            request_id=self._request_context.request_id or context.request_id,
            operation_name="translate_interaction",
        )

    def _context_for_add_to_anki(self, interaction: discord.Interaction) -> DiscordRequestContext:
        context = self._context_for_interaction(interaction)
        profile_id = _profile_id_for_card_language(
            container=self._container,
            context=context,
            card_language_code=self._card_language_code,
        )
        return DiscordRequestContext(
            user_id=context.user_id,
            guild_id=context.guild_id,
            channel_id=context.channel_id,
            profile_id=profile_id,
            request_id=str(getattr(interaction, "id", "") or "") or context.request_id,
            operation_name="translate_add_to_anki",
        )

    @discord.ui.button(label="Pronunciation", style=discord.ButtonStyle.secondary)
    @owned_write_callback
    async def generate_pronunciation(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        user_id = interaction.user.id
        if user_id in self._pronouncing_users:
            await interaction.response.send_message("Your pronunciation is already being generated. Please wait.", ephemeral=True)
            return
        self._pronouncing_users.add(user_id)
        try:
            await interaction.response.send_message("Generating pronunciation…", ephemeral=True)
            text = self._source_text.strip()
            if not text:
                await interaction.edit_original_response(content="No text available for pronunciation.")
                return
            try:
                context = _translation_context(self._container, self._context_for_interaction(interaction), self._card_language_code)
                display = _translation_display(self._container, context, self._card_language_code)
                _audio_field, audio_path = await self._container.get(ProviderExecutor).run(
                    context.user_id, self._synthesize_pronunciation, text, context,
                )
                if not audio_path or not audio_path.exists():
                    await interaction.edit_original_response(content="Pronunciation produced no audio. Please try again.")
                    return
                await _send_interaction_result(
                    interaction,
                    f"Pronunciation for:\n> {display.option(text, PRONUNCIATION_PREVIEW_LIMIT)}",
                    file=discord.File(audio_path),
                )
                await interaction.edit_original_response(content="Pronunciation ready. Play the audio in this channel.")
            except Exception as error:
                LOGGER.warning("Pronunciation failed (%s)", type(error).__name__)
                await interaction.edit_original_response(content="Pronunciation could not be delivered. Please try again.")
        finally:
            self._pronouncing_users.discard(user_id)

    def _synthesize_pronunciation(
        self, text: str, context: DiscordRequestContext,
    ) -> tuple[str, Path | None]:
        with self._container({DiscordRequestContext: context}) as request_container:
            service = request_container.get(TranslationAudioService)
            return service.synthesize_pronunciation(text, self._card_language_code)


class TranslateMessageHandler:
    """Handle auto-translation messages in configured channels."""

    def __init__(
        self,
        routing: DiscordServerRoutingRepository,
        workflow: TranslationWorkflow,
        container: DiscordAppContainer,
        dry_run: bool = False,
    ) -> None:
        self._routing = routing
        self._workflow = workflow
        self._container = container
        self._dry_run = dry_run

    async def can_handle(self, message: discord.Message) -> bool:
        """Return whether a message should be translated."""
        content = (message.content or "").strip()
        context = request_context_from_message(message)
        try:
            allowed = bool(
                context.guild_id is not None
                and context.channel_id is not None
                and self._routing.routing_for_guild(context.guild_id).allows(
                    AUTO_TRANSLATE_ROUTE,
                    context.channel_id,
                )
            )
        except Exception as exc:
            LOGGER.warning(
                "Automatic-translation routing unavailable failure=%s",
                type(exc).__name__,
            )
            allowed = False
        return not (
            message.author.bot
            or str(message.channel) == "no_bot"
            or not allowed
            or not content
            or content.startswith(("http://", "https://", "!", "/", "~"))
        )

    async def handle(self, message: discord.Message) -> bool:
        """Translate a message and attach an Add-to-Anki button."""
        request_context = request_context_from_message(message)
        try:
            target_language = target_language_for_request(
                container=self._container,
                context=request_context,
            )
            result = await self._container.get(ProviderExecutor).run(
                request_context.user_id,
                self._workflow.translate_message,
                message.content,
                target_language,
            )
        except BlockingWorkBusyError:
            await message.reply(
                "The translation queue is full. Wait for an earlier translation to finish, "
                "then resend this message."
            )
            return True
        except Exception as exc:
            LOGGER.warning("Automatic translation failed (%s)", type(exc).__name__)
            await message.reply(TRANSLATION_FAILURE_MESSAGE)
            return True
        await send_translation_result(
            message.reply, result, request_context, self._container, dry_run=self._dry_run,
        )
        return True


async def send_translation_result(
    send: Callable[..., Awaitable[object]],
    result: TranslationResult | None,
    context: DiscordRequestContext,
    container: DiscordAppContainer,
    *,
    dry_run: bool = False,
    corrected: bool = False,
) -> None:
    """Present a bounded translation or visible unsupported-input response."""

    if result is None:
        await send(unsupported_translation_message(container.get(TranslationLanguageRegistry)))
        return
    view = translation_view(result, context, container, dry_run=dry_run)
    display = _translation_display(container, context, result.card_language_code)
    for index, payload in enumerate(translation_payloads(result, display, corrected=corrected)):
        await send_discord_payload(send, payload, view=view if index == 0 and view.children else None)


def target_language_for_request(
    *,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
) -> str:
    """Resolve this user's active profile language without acquiring Anki."""

    with container({DiscordRequestContext: context}) as request_container:
        profile = request_container.get(StudyProfile)
        return container.get(TranslationLanguageRegistry).study(effective_profile_language(profile)).info.code


def _profile_id_for_card_language(
    *,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    card_language_code: str,
) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(StudyProfileWorkflow)
        return workflow.profile_for_card_language(card_language_code, languages=container.get(TranslationLanguageRegistry)).profile_id


async def _send_interaction_result(
    interaction: discord.Interaction,
    content: str,
    *,
    file: discord.File | None = None,
) -> None:
    if not content.strip() and file is None:
        raise ValueError("Interaction results require content or a file.")
    if file is None:
        for chunk in split_discord_text(content):
            await interaction.followup.send(chunk, ephemeral=False)
        return
    await interaction.followup.send(content, file=file, ephemeral=False)


def _translation_context(container: DiscordAppContainer, context: DiscordRequestContext, language: str) -> DiscordRequestContext:
    if container.get(TranslationLanguageRegistry).study(language).info.code != "zh":
        return context
    with container({DiscordRequestContext: context}) as request:
        profile = request.get(StudyProfile)
        if effective_profile_language(profile) == container.get(TranslationLanguageRegistry).study(language).info.code:
            return context
    try:
        profile_id = _profile_id_for_card_language(container=container, context=context, card_language_code=language)
    except MissingTranslationProfileError:
        return context
    return replace(context, profile_id=profile_id)


def _translation_display(container: DiscordAppContainer, context: DiscordRequestContext, language: str) -> ChineseDisplayFormatter:
    if container.get(TranslationLanguageRegistry).study(language).info.code != "zh":
        return ChineseDisplayFormatter("both", language)
    return display_for_request(container, _translation_context(container, context, language))
