"""Pronunciation selection controls for unsplit selective add."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

from anki_builder_app.concurrency.lookup import LookupExecutor
from collections.abc import Callable

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddRefreshInProgressError,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    truncate,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.pronunciation import (
    pronunciation_provenance_label,
)
from .requests import (
    context_for_interaction,
    prepare_card_state_targets_for_request,
)
from .view_ports import SelectivePreviewView
from .session import SelectiveAddLoadingView
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_write_callback


MAX_PRONUNCIATION_OPTIONS = 25


class BundlePronunciationMenu(discord.ui.Select):
    """Choose the pronunciation stored by the whole-entry card."""

    def __init__(
        self,
        session_id: EditSessionId,
        bundle_index: int,
        *,
        row: int,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        preview_view_factory: Callable[[], SelectivePreviewView],
    ) -> None:
        source_session = sessions.get(session_id)
        selection = source_session.selection
        bundle = selection.preview.bundles[bundle_index]
        selected = (
            selection.bundle_pronunciation_map.get(bundle_index)
            or bundle.pronunciation
        )
        self._session_id = session_id
        self._bundle_index = bundle_index
        self._sessions = sessions
        self._container = container
        self._context = context
        self._preview_view_factory = preview_view_factory
        self._selection_revision = source_session.selection_revision
        self._review_revision = source_session.auto_split_review_revision
        pos_label = bundle.family_label
        display = display_for_request(container, context)
        options = [
            discord.SelectOption(
                label=truncate(f"{pos_label} - {option.value}", 100, display=display),
                value=option.value,
                description=pronunciation_provenance_label(option, display=display) or None,
                default=option.value == selected,
            )
            for option in bundle.pronunciation_options[
                :MAX_PRONUNCIATION_OPTIONS
            ]
        ]
        super().__init__(
            placeholder=truncate(
                f"{pos_label} card - choose "
                f"{selection.preview.pronunciation_label.casefold()}",
                150,
                display=display,
            ),
            options=options,
            min_values=1,
            max_values=1,
            row=row,
        )

    @owned_write_callback
    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            display = display_for_request(self._container, self._context)
        except Exception:
            await interaction.response.send_message(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            current, claimed_revision = self._sessions.begin_selection_refresh(
                self._session_id,
                expected_selection_revision=self._selection_revision,
                expected_review_revision=self._review_revision,
            )
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "The target card state is already being refreshed.",
                ephemeral=True,
            )
            return
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.response.send_message(
                "This pronunciation menu is stale or no longer active.",
                ephemeral=True,
            )
            return
        selected = current.with_bundle_pronunciation(
            self._bundle_index,
            self.values[0],
        )
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                DiscordMessagePayload(
                    content="Refreshing the target card state..."
                ), display=display,
                view=SelectiveAddLoadingView(),
            )
        except Exception:
            self._release_refresh(claimed_revision)
            raise
        context = context_for_interaction(self._context, interaction)
        try:
            refreshed = await self._container.get(LookupExecutor).run(
                context.user_id,
                prepare_card_state_targets_for_request,
                self._container,
                context,
                selected.preview,
                bundle_pronunciations=selected.bundle_pronunciation_map,
                sense_pronunciations=selected.pronunciation_selection_map,
            )
        except Exception as exc:
            released_revision = self._release_refresh(claimed_revision)
            if released_revision is not None:
                await self._restore_preview(interaction)
            await interaction.followup.send(
                f"Could not refresh the target card state: {exc}",
                ephemeral=True,
            )
            return
        try:
            self._sessions.finish_selection_refresh(
                self._session_id,
                claimed_revision=claimed_revision,
                transition=lambda current: current.with_bundle_pronunciation(
                    self._bundle_index,
                    self.values[0],
                ).with_preview(refreshed),
            )
        except SelectiveAddSelectionNotCurrentError:
            await interaction.followup.send(
                "This preview changed while its card state was refreshing. "
                "Choose the pronunciation again.",
                ephemeral=True,
            )
            return
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The refreshed "
                "card state was discarded.",
                ephemeral=True,
            )
            return
        try:
            view = self._preview_view_factory()
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The refreshed "
                "card state was not redrawn.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(), display=display,
            view=view,
        )

    def _release_refresh(self, claimed_revision: int) -> int | None:
        try:
            return self._sessions.cancel_selection_refresh(
                self._session_id,
                claimed_revision=claimed_revision,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            return None

    async def _restore_preview(self, interaction: discord.Interaction) -> None:
        try:
            view = self._preview_view_factory()
        except EditSessionNotFound:
            return
        display = display_for_request(self._container, self._context)
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(), display=display,
            view=view,
        )
