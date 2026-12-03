"""Read-only Auto-Split entry from the initial add preview."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewEntryPoint,
)
from anki_builder_app.interfaces.discord.auto_split_progress import (
    AUTO_SPLIT_UI_TIMEOUT_SECONDS,
    thread_progress_callback,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_callbacks.auto_split_review import (
    AutoSplitReviewCallbackGateway,
    auto_split_review_failure_message,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request
from .auto_split_review import SelectiveAutoSplitDispositionReviewView
from .requests import context_for_interaction
from .view_ports import SelectivePreviewView
from .session import SelectiveAddLoadingView, SelectiveSessionBound, check_session_owner


class SelectiveAutoSplitStarter(SelectiveSessionBound):
    """Retain origin and manual navigation without coupling view constructors."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        selection_revision: int,
        review_revision: int,
        origin_view_factory: Callable[[], SelectivePreviewView],
        manual_view_factory: Callable[[], discord.ui.View],
    ) -> None:
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.selection_revision = selection_revision
        self.review_revision = review_revision
        self.origin_view_factory = origin_view_factory
        self.manual_view_factory = manual_view_factory

    async def start(
        self,
        interaction: discord.Interaction,
    ) -> None:
        try:
            current_session = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.", ephemeral=True
            )
            return
        if not await check_session_owner(
            interaction, current_session.user_id, current_session.guild_id
        ):
            return
        if (
            current_session.selection_revision != self.selection_revision
            or current_session.auto_split_review_revision != self.review_revision
            or current_session.saving
            or current_session.refreshing
        ):
            await interaction.response.send_message(
                "This preview changed or an operation is in progress. Use the current controls.",
                ephemeral=True,
            )
            return
        if current_session.auto_split_review is not None:
            await interaction.response.send_message(
                "This sense-selection view is stale. Use the current "
                "Auto-Split review.",
                ephemeral=True,
            )
            return
        preview = current_session.selection.preview
        loop = asyncio.get_running_loop()
        deadline = loop.time() + AUTO_SPLIT_UI_TIMEOUT_SECONDS
        display = display_for_request(self.container, self.context)
        await edit_discord_payload(
            interaction.response.edit_message,
            DiscordMessagePayload(content="Reviewing split recommendations..."),
            display=display,
            view=SelectiveAddLoadingView(),
        )
        context = context_for_interaction(self.context, interaction)
        context = replace(context, operation_name="auto_split_add_review")
        gateway = AutoSplitReviewCallbackGateway(self.container, context)

        progress_lock = asyncio.Lock()
        progress_active = True

        async def update_progress(content: str) -> None:
            async with progress_lock:
                if not progress_active:
                    return
                try:
                    current = self.sessions.get(self.session_id)
                except EditSessionNotFound:
                    return
                if (
                    current.selection_revision != self.selection_revision
                    or current.auto_split_review_revision != self.review_revision
                ):
                    return
                await edit_discord_payload(
                    interaction.message.edit,
                    DiscordMessagePayload(content=content),
                    display=display_for_request(self.container, self.context),
                    view=SelectiveAddLoadingView(),
                )

        progress = thread_progress_callback(loop, update_progress)
        try:
            try:
                result = await asyncio.wait_for(
                    self.container.get(ProviderExecutor).run(
                        self.context.user_id,
                        gateway.propose,
                        preview,
                        entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
                        progress=progress,
                    ),
                    timeout=max(0.0, deadline - loop.time()),
                )
            finally:
                progress_active = False
                async with progress_lock:
                    pass
        except Exception:
            await self._restore_origin_if_current(
                interaction,
                expected_selection_revision=(current_session.selection_revision),
                expected_review_revision=(current_session.auto_split_review_revision),
            )
            await interaction.followup.send(
                "Automatic split review is temporarily unavailable.",
                ephemeral=True,
            )
            return
        if not result.reviewable or result.selection is None:
            await self._restore_origin_if_current(
                interaction,
                expected_selection_revision=(current_session.selection_revision),
                expected_review_revision=(current_session.auto_split_review_revision),
            )
            await interaction.followup.send(
                auto_split_review_failure_message(result), ephemeral=True
            )
            return
        try:
            self.sessions.apply_auto_split_if_current(
                self.session_id,
                current_session.selection_revision,
                current_session.auto_split_review_revision,
                result.selection,
                result.provenance,
                result.dispositions,
                result.review_candidates,
            )
        except SelectiveAddSelectionNotCurrentError:
            await interaction.followup.send(
                "The sense selection changed while Auto-Split was reviewing it. "
                "The stale recommendation was discarded.",
                ephemeral=True,
            )
            return
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The Auto-Split "
                "recommendation was discarded.",
                ephemeral=True,
            )
            return
        try:
            view = SelectiveAutoSplitDispositionReviewView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
            )
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The Auto-Split "
                "review was not redrawn.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(),
            display=display,
            view=view,
        )
        await view._repair_after_edit(interaction, view.revision)

    async def _restore_origin_if_current(
        self,
        interaction: discord.Interaction,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            return False
        if (
            current.selection_revision != expected_selection_revision
            or current.auto_split_review_revision != expected_review_revision
            or current.auto_split_review is not None
        ):
            return False
        try:
            view = self.origin_view_factory()
            latest = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            return False
        if (
            latest.selection_revision != expected_selection_revision
            or latest.auto_split_review_revision != expected_review_revision
            or latest.auto_split_review is not None
        ):
            return False
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(),
            display=display_for_request(self.container, self.context),
            view=view,
        )
        try:
            after = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.message.edit(
                content="This add-card session is no longer active.",
                embeds=[],
                view=None,
            )
            return False
        if (
            after.selection_revision == expected_selection_revision
            and after.auto_split_review_revision == expected_review_revision
            and after.auto_split_review is None
        ):
            return True
        if after.auto_split_review is not None and after.auto_split_review.saving:
            await interaction.message.edit(
                content="Saving Auto-Split cards...",
                embeds=[],
                view=SelectiveAddLoadingView(),
            )
        else:
            await interaction.message.edit(
                content=(
                    "The sense selection changed while this view was updating. "
                    "Use the newest interaction."
                ),
                embeds=[],
                view=None,
            )
        return False
