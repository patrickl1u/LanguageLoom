"""Pronunciation selection for the current split-rebuild sense."""

from __future__ import annotations

import asyncio

import discord

from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.selective_sense import (
    SelectiveSenseCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionKindError,
    EditSessionNotFound,
    RebuildRefreshInProgressError,
    RebuildSaveInProgressError,
    RebuildSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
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
from anki_builder_app.deck_content.workflows.selective_add_models import (
    validated_option_pronunciation,
)

from .navigation_port import RebuildSplitNavigator
from .loading import RebuildSplitLoadingView
from .presentation import rebuild_example_selection_payload


class RebuildSensePronunciationMenu(discord.ui.Select):
    """Choose the pronunciation used for the current rebuild sense."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        rebuild_sessions: RebuildSessionService,
        callback_scope: DiscordEditCallbackScope,
        navigator: RebuildSplitNavigator,
    ) -> None:
        selection = rebuild_sessions.get_selection(session_id).selection
        option = selection.preview.option_by_id(
            selection.current_option_id
        )
        selected = validated_option_pronunciation(
            option,
            selection.pronunciation_selection_map.get(
                selection.current_option_id
            ),
        )
        self._session_id = session_id
        self._rebuild_sessions = rebuild_sessions
        self._callback_scope = callback_scope
        self._navigator = navigator
        (
            _rebuild,
            self._selection_revision,
            self._review_revision,
        ) = rebuild_sessions.get_selection_with_revisions(session_id)
        display = callback_scope.display()
        options = [
            discord.SelectOption(
                label=pronunciation.value,
                value=pronunciation.value,
                description=(
                    pronunciation_provenance_label(pronunciation, display=display)
                    or None
                ),
                default=pronunciation.value == selected,
            )
            for pronunciation in option.pronunciation_options[:25]
        ]
        super().__init__(
            placeholder=truncate(
                f"Choose "
                f"{selection.preview.pronunciation_label.casefold()} "
                "for this sense...",
                150,
                display=display,
            ),
            options=options,
            min_values=1,
            max_values=1,
            row=3,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            display = self._callback_scope.display()
        except Exception:
            await interaction.response.send_message(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            current, claimed_revision = (
                self._rebuild_sessions.begin_selection_refresh(
                    self._session_id,
                    expected_selection_revision=self._selection_revision,
                    expected_review_revision=self._review_revision,
                )
            )
        except RebuildSaveInProgressError:
            await interaction.response.send_message(
                "A split-rebuild write is already in progress.",
                ephemeral=True,
            )
            return
        except RebuildRefreshInProgressError:
            await interaction.response.send_message(
                "The rebuild card state is already being refreshed.",
                ephemeral=True,
            )
            return
        except (
            RebuildSelectionNotCurrentError,
            EditSessionKindError,
            EditSessionNotFound,
        ):
            await interaction.response.send_message(
                "This pronunciation menu is stale or no longer active.",
                ephemeral=True,
            )
            return
        selected = current.with_current_pronunciation(self.values[0])
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                DiscordMessagePayload(
                    content="Refreshing the rebuild card state..."
                ), display=display,
                view=RebuildSplitLoadingView(),
            )
        except Exception:
            self._release_refresh(claimed_revision)
            raise
        gateway = SelectiveSenseCallbackGateway(
            self._callback_scope.container,
            self._callback_scope.context,
        )
        try:
            refreshed = await asyncio.to_thread(
                gateway.refresh_card_states,
                selected.preview,
                bundle_pronunciations=selected.bundle_pronunciation_map,
                sense_pronunciations=selected.pronunciation_selection_map,
            )
        except Exception as exc:
            if self._release_refresh(claimed_revision) is not None:
                await self._restore_example_view(interaction)
            await interaction.followup.send(
                f"Could not refresh the target card state: {exc}",
                ephemeral=True,
            )
            return
        try:
            selection = self._rebuild_sessions.finish_selection_refresh(
                self._session_id,
                claimed_revision=claimed_revision,
                transition=lambda current: current.with_current_pronunciation(
                    self.values[0]
                ).with_preview(refreshed),
            )
        except (RebuildSelectionNotCurrentError, EditSessionKindError):
            await interaction.followup.send(
                "This rebuild preview changed while its card state was refreshing. "
                "Choose the pronunciation again.",
                ephemeral=True,
            )
            return
        except EditSessionNotFound:
            await interaction.followup.send(
                "This edit session is no longer active. The refreshed card "
                "state was discarded.",
                ephemeral=True,
            )
            return
        try:
            view = self._navigator.example_selection_view()
        except (EditSessionKindError, EditSessionNotFound):
            await interaction.followup.send(
                "This rebuild session is no longer active. The refreshed "
                "card state was not redrawn.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            rebuild_example_selection_payload(selection, display=display), display=display,
            view=view,
        )

    def _release_refresh(self, claimed_revision: int) -> int | None:
        try:
            return self._rebuild_sessions.cancel_selection_refresh(
                self._session_id,
                claimed_revision=claimed_revision,
            )
        except (
            RebuildSelectionNotCurrentError,
            EditSessionKindError,
            EditSessionNotFound,
        ):
            return None

    async def _restore_example_view(
        self,
        interaction: discord.Interaction,
    ) -> None:
        try:
            selection = self._rebuild_sessions.get_selection(
                self._session_id
            ).selection
            view = self._navigator.example_selection_view()
        except (EditSessionKindError, EditSessionNotFound):
            return
        display = self._callback_scope.display()
        await edit_discord_payload(
            interaction.message.edit,
            rebuild_example_selection_payload(selection, display=display), display=display,
            view=view,
        )
