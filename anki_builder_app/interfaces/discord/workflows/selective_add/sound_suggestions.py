"""Asynchronous, read-only pronunciation suggestions on missing-definition previews."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter, display_for_request

import asyncio
from collections.abc import Callable
from dataclasses import replace
import logging
from secrets import token_urlsafe

import discord
from ..action_feedback import show_working

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.content.dictionaries.sound_search import (
    MandarinSoundSearch,
    SoundCandidate,
    SoundSearchResult,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordMessagePayload,
    DiscordSend,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    complete_write,
    owned_write_callback,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    truncate,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.pronunciation import (
    unsplit_preview_pronunciations,
)
from .requests import context_for_interaction, prepare_sound_word_for_request
from .session import check_session_owner
from .card_status import SelectivePreviewTasks
from .view_ports import SelectivePreviewView

LOGGER = logging.getLogger(__name__)



def needs_sound_suggestions(preview: SelectiveAddPreview) -> bool:
    """Failed explicit lookups still need help; existing/custom definitions do not."""
    return (
        preview.language_pack_id == "chinese"
        and not preview.disabled_reason
        and not any(d.strip() for d in preview.seed_definitions)
        and not any(o.definition.strip() for o in preview.options)
        and not any(d.strip() for b in preview.bundles for d in b.definitions)
        and not (preview.definition_lookup and preview.definition_lookup.has_definition)
        and not (
            preview.definition_override and preview.definition_override.has_definition
        )
        and not any(
            item.override.has_definition for item in preview.bundle_definition_overrides
        )
    )


def _safe(value: str, length: int, display: ChineseDisplayFormatter) -> str:
    return truncate(
        discord.utils.escape_mentions(discord.utils.escape_markdown(display.text(value))), length
    )


def _explanation(candidate: SoundCandidate) -> str:
    if candidate.exact:
        return "Same pronunciation"
    names = {"initial": "initial", "final": "vowel/ending", "tone": "tone"}
    return "; ".join(
        f"{names[d.component]} {d.heard} → {d.candidate}"
        + (f" (syllable {d.syllable})" if len(candidate.reading) > 1 else "")
        for d in candidate.differences
    )


class InlineSoundSuggestions:
    """Owned by one preview view; no request scope or Anki work while searching."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        view: SelectivePreviewView,
        preview_view_factory: Callable[[], SelectivePreviewView],
        publication_lock: asyncio.Lock,
    ) -> None:
        self.session_id = session_id
        self.sessions = sessions
        self.container = container
        source = sessions.get(session_id)
        self.context = replace(
            context,
            user_id=source.user_id,
            guild_id=source.guild_id,
            profile_id=source.profile_id,
        )
        self.source_revision = source.selection_revision
        self.review_revision = source.auto_split_review_revision
        self.view = view
        self.preview_view_factory = preview_view_factory
        self.publication_lock = publication_lock
        self.fields: tuple[DiscordEmbedFieldSpec, ...] = ()
        self.task: asyncio.Task[None] | None = None
        self.result = SoundSearchResult()
        self.menu: discord.ui.Select | None = None
        self.published: dict[str, SoundCandidate] = {}
        self.accept_updates = True

    def current(self) -> bool:
        try:
            source = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            return False
        return (
            not self.view.is_finished()
            and source.user_id == self.context.user_id
            and source.profile_id == self.context.profile_id
            and source.guild_id == self.context.guild_id
            and source.selection_revision == self.source_revision
            and source.auto_split_review_revision == self.review_revision
            and not source.saving
            and not source.refreshing
            and source.auto_split_review is None
            and needs_sound_suggestions(source.selection.preview)
        )

    def after_delivery(self, edit: DiscordSend, payload: DiscordMessagePayload) -> None:
        if self.task is None and self.current():
            self.task = self.container.get(SelectivePreviewTasks).start(self.load(edit, payload))

    def stop(self) -> None:
        self.accept_updates = False
        if (
            self.task is not None
            and not self.task.done()
            and self.task is not asyncio.current_task()
        ):
            self.task.cancel()

    async def quiesce(self) -> None:
        """Settle any published edit before an interaction replaces the preview."""
        self.stop()
        async with self.publication_lock:
            pass

    async def load(self, edit: DiscordSend, payload: DiscordMessagePayload) -> None:
        try:
            service = self.container.get(MandarinSoundSearch)
            selection = self.sessions.get(self.session_id).selection
            preview = selection.preview
            preferences = unsplit_preview_pronunciations(
                preview, selection.bundle_pronunciation_map
            )

            def local() -> SoundSearchResult:
                query = service.resolve_query(
                    preview.term,
                    entries=preview.entries,
                    preferred=next(iter(preferences), ""),
                )
                return service.local(preview.term, query=query)

            try:
                result = await self.container.get(LookupExecutor).run(self.context.user_id, local)
            except Exception as error:
                LOGGER.warning(
                    "Pronunciation suggestions unavailable failure_type=%s",
                    type(error).__name__,
                )
                result = SoundSearchResult(
                    message="Pronunciation suggestions are unavailable. You can still use Lookup Definition or Custom Definition."
                )
            await self.publish(edit, payload, result)
            initial = result
            try:
                for target in service.homophone_targets(preview.entries, result.query):
                    if not self.accept_updates or not self.current():
                        return
                    result = await self.container.get(LookupExecutor).run(
                        self.context.user_id,
                        service.enrich_target, result, term=preview.term, target=target
                    )
                if not self.accept_updates or not self.current():
                    return
                result = await self.container.get(LookupExecutor).run(self.context.user_id, service.rank, result)
            except Exception as error:
                LOGGER.warning(
                    "Pronunciation enrichment unavailable failure_type=%s",
                    type(error).__name__,
                )
            if result != initial:
                await self.publish(edit, payload, result)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            LOGGER.warning(
                "Pronunciation suggestion delivery failed failure_type=%s",
                type(error).__name__,
            )

    async def publish(
        self,
        edit: DiscordSend,
        payload: DiscordMessagePayload,
        result: SoundSearchResult,
    ) -> None:
        async with self.publication_lock:
            await self._publish(edit, result)

    def decorate_payload(self, payload: DiscordMessagePayload) -> DiscordMessagePayload:
        if not payload.embeds or not self.fields:
            return payload
        return replace(payload, embeds=(
            replace(payload.embeds[0], fields=payload.embeds[0].fields + self.fields),
            *payload.embeds[1:],
        ))

    async def _publish(self, edit: DiscordSend, result: SoundSearchResult) -> None:
        display = display_for_request(self.container, self.context)
        payload = self.view.current_payload()
        if not self.accept_updates or not self.current() or not payload.embeds:
            return
        self.result = result
        fields = [
            DiscordEmbedFieldSpec(
                "Did you mean?",
                (
                    "Compared with "
                    + _safe(result.query.pronunciation.value, 80, display=display)
                    + " · "
                    + _safe(result.query.source, 80, display=display)
                    + ".\n"
                    if result.query
                    else ""
                )
                + (
                    result.message
                    or "Select an alternative to open its preview. Nothing is saved until you press Add."
                ),
            )
        ]
        suggestions = result.suggestions
        for candidate in suggestions:
            fields.append(
                DiscordEmbedFieldSpec(
                    _safe(
                        f"{display.word(candidate.word.traditional, candidate.word.simplified, paired=False)} · {candidate.word.pinyin}",
                        200,
                        display=display,
                    ),
                    _safe("; ".join(candidate.word.definitions), 160, display=display)
                    + "\n"
                    + _safe(_explanation(candidate), 220, display=display)
                    + "\n"
                    + _safe(" · ".join(candidate.sources), 100, display=display),
                )
            )
        if suggestions:
            options = []
            for c in suggestions:
                # Never reuse an identity for different displayed evidence.
                identity = next(
                    (
                        k
                        for k, v in self.published.items()
                        if v.word == c.word and v.reading == c.reading
                    ),
                    None,
                )
                if identity is None:
                    identity = "sound:" + token_urlsafe(12)
                    self.published[identity] = c
                options.append(
                    discord.SelectOption(
                        label=truncate(f"{display.word(c.word.traditional, c.word.simplified, paired=False)} · {c.word.pinyin}", 100, display=display),
                        description=truncate("; ".join(c.word.definitions), 100, display=display),
                        value=identity,
                    )
                )
            if self.menu is None:
                self.menu = discord.ui.Select(
                    placeholder="Choose a word to preview — does not save",
                    row=1,
                    options=options,
                )
                self.menu.callback = self.choose
                self.view.add_item(self.menu)
            else:
                self.menu.options = options
        self.fields = tuple(fields)
        updated = self.decorate_payload(payload)
        # Cancellation must settle the in-flight Discord edit, not leave it
        # racing the replacement written by the user's next interaction.
        await complete_write(edit_discord_payload(edit, updated, display=display, view=self.view))

    async def restore(self, edit: DiscordSend) -> None:
        display = display_for_request(self.container, self.context)
        view = self.preview_view_factory()
        await edit_discord_payload(edit, view.current_payload(), display=display, view=view)

    @owned_write_callback
    async def choose(self, interaction: discord.Interaction) -> None:
        try:
            source = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session has expired.", ephemeral=True
            )
            return
        if not await check_session_owner(
            interaction, source.user_id, source.guild_id,
        ):
            return
        if not self.current() or self.menu is None:
            await interaction.response.send_message(
                "This preview changed or is busy. Use its current controls.",
                ephemeral=True,
            )
            return
        try:
            word = self.published[self.menu.values[0]].word
        except (KeyError, IndexError):
            await interaction.response.send_message(
                "Choose one of the displayed alternatives.", ephemeral=True
            )
            return
        await self.quiesce()
        await self.view.card_status.quiesce()
        if not self.current():
            await interaction.response.send_message(
                "This preview changed or is busy. Use its current controls.",
                ephemeral=True,
            )
            return
        original, claimed = self.sessions.begin_selection_refresh(
            self.session_id,
            expected_selection_revision=self.source_revision,
            expected_review_revision=self.review_revision,
        )
        try:
            await show_working(interaction, "Preparing word preview…")
            selection = await self.container.get(LookupExecutor).run(
                self.context.user_id,
                prepare_sound_word_for_request,
                self.container,
                context_for_interaction(self.context, interaction),
                original.preview,
                word,
            )
            self.sessions.finish_selection_refresh(
                self.session_id,
                claimed_revision=claimed,
                transition=lambda current: selection,
            )
        except (Exception, asyncio.CancelledError) as error:
            try:
                self.sessions.cancel_selection_refresh(
                    self.session_id, claimed_revision=claimed
                )
            except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
                if isinstance(error, asyncio.CancelledError):
                    raise
                await interaction.followup.send(
                    "This preview changed or expired. Use the current add-card session.",
                    ephemeral=True,
                )
                return
            if isinstance(error, asyncio.CancelledError):
                raise
            LOGGER.warning(
                "Sound word preview unavailable failure_type=%s", type(error).__name__
            )
            try:
                await self.restore(interaction.message.edit)
            finally:
                self.view.stop()
            await interaction.followup.send(
                "Could not prepare that word. Your original preview has been restored; no card was added.",
                ephemeral=True,
            )
            return
        # The preview commit precedes delivery. Never roll it back if Discord fails.
        try:
            await self.restore(interaction.message.edit)
            if not selection.bundle_pronunciations:
                await interaction.followup.send(
                    "Check the pronunciation in the new preview: no supported reading selector matched the candidate. Nothing has been saved.",
                    ephemeral=True,
                )
        finally:
            self.view.stop()
