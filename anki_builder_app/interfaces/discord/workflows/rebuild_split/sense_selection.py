"""Sense-selection stage for split rebuild."""

from __future__ import annotations

import asyncio
import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.interfaces.discord.workflows.selective_add.session import (
    check_session_owner,
)

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseOption,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewSaveInProgressError,
    EditSessionId,
    EditSessionKindError,
    EditSessionNotFound,
    RebuildRefreshInProgressError,
    RebuildSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    RebuildSessionBound,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    selected_senses_content,
    sense_option_description,
    sense_option_label,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.auto_split_progress import (
    AUTO_SPLIT_UI_TIMEOUT_SECONDS,
    thread_progress_callback,
)
from anki_builder_app.interfaces.discord.edit_callbacks.auto_split_review import (
    auto_split_review_failure_message,
)

from .navigation_port import RebuildSplitNavigator
from .loading import RebuildSplitLoadingView


SENSES_PER_PAGE = 25
class RebuildSplitSenseSelectionView(
    RebuildSessionBound,
    discord.ui.View,
):
    """Sense selector for split-rebuild migration."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_rebuild_session(
            session_id,
            sessions,
            rebuild_sessions,
        )
        self.navigator = navigator
        self.add_item(
            RebuildSenseSelectionMenu(
                session_id,
                rebuild_sessions=rebuild_sessions,
                navigator=navigator,
            )
        )
        self.previous_page.disabled = self.rebuild_selection.page <= 0
        self.next_page.disabled = (
            self.rebuild_selection.page + 1
        ) * SENSES_PER_PAGE >= len(self.preview.options)
        self.continue_to_examples.disabled = (
            not self.rebuild_selection.selected_option_ids
        )
        self.auto_split_exposure = self.navigator.auto_split_decision(self.preview)
        if not self.auto_split_exposure.visible:
            self.remove_item(self.auto_select_split)
        elif not self.auto_split_exposure.enabled:
            self.auto_select_split.disabled = True
        if sessions.get(session_id).rebuild_refreshing:
            for child in self.children:
                child.disabled = True

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        current = self.sessions.get(self.session_id)
        if not await check_session_owner(
            interaction, self.user_id, current.guild_id,
        ):
            return False
        if current.rebuild_refreshing:
            await interaction.response.send_message(
                "This rebuild operation is already in progress.",
                ephemeral=True,
            )
            return False
        return True

    def page_options(self) -> tuple[SelectiveSenseOption, ...]:
        start = self.rebuild_selection.page * SENSES_PER_PAGE
        return self.preview.options[start : start + SENSES_PER_PAGE]

    def current_content(
        self,
        content: str = "Select senses to create from this card.",
    ) -> str:
        """Render selection copy with any visible Auto-Split explanation."""

        if self.auto_split_exposure.visible and not self.auto_split_exposure.enabled:
            content = f"{content} {self.auto_split_exposure.explanation}"
        selection = self.rebuild_selection
        return selected_senses_content(
            content,
            selection.preview,
            selection.selected_option_ids,
            display=self.navigator.display(),
        )

    async def refresh(
        self,
        interaction: discord.Interaction,
        *,
        content: str = "Select senses to create from this card.",
    ) -> None:
        view = self.navigator.sense_selection_view()
        await interaction.response.edit_message(
            content=self.current_content(content),
            embeds=[],
            view=view,
        )

    @discord.ui.button(
        label="Previous",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def previous_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        self.update_rebuild_selection(
            lambda selection: selection.with_page(
                selection.page - 1,
                page_size=SENSES_PER_PAGE,
            )
        )
        await self.refresh(interaction)

    @discord.ui.button(
        label="Next",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        self.update_rebuild_selection(
            lambda selection: selection.with_page(
                selection.page + 1,
                page_size=SENSES_PER_PAGE,
            )
        )
        await self.refresh(interaction)

    @discord.ui.button(
        label="Continue",
        style=CardButtonStyle.FORWARD,
        row=1,
    )
    async def continue_to_examples(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        selected = self.rebuild_selection.selected_option_ids
        if self.schedule_summary.studied and len(selected) > 1:
            await interaction.response.edit_message(
                content=(
                    "Choose which selected sense keeps the existing Anki schedule."
                ),
                embeds=[],
                view=self.navigator.schedule_selection_view(),
            )
            return

        await self.navigator.load_examples(
            interaction,
            preserve_option_id=selected[0],
        )

    @discord.ui.button(
        label="Review Auto-Split",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def auto_select_split(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        current_session = self.sessions.get(self.session_id)
        rebuild = current_session.rebuild
        if rebuild is None:
            await interaction.response.send_message(
                "This rebuild session is no longer active.",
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
        preview = rebuild.selection.preview
        loop = asyncio.get_running_loop()
        deadline = loop.time() + AUTO_SPLIT_UI_TIMEOUT_SECONDS
        display = self.navigator.display()
        await edit_discord_payload(
            interaction.response.edit_message,
            DiscordMessagePayload(content="Reviewing split recommendations..."), display=display,
            view=RebuildSplitLoadingView(),
        )

        async def update_progress(content: str) -> None:
            await edit_discord_payload(
                interaction.message.edit,
                DiscordMessagePayload(content=content), display=self.navigator.display(),
                view=RebuildSplitLoadingView(),
            )

        progress = thread_progress_callback(loop, update_progress)
        try:
            result = await asyncio.wait_for(
                self.navigator.propose_auto_split(
                    preview,
                    progress=progress,
                ),
                timeout=max(0.0, deadline - loop.time()),
            )
        except Exception:
            await self._restore_manual_view_if_current(
                interaction,
                expected_selection_revision=(
                    current_session.rebuild_selection_revision
                ),
                expected_review_revision=(
                    current_session.auto_split_review_revision
                ),
            )
            await interaction.followup.send(
                "Automatic split review is temporarily unavailable.", ephemeral=True
            )
            return
        if not result.reviewable or result.selection is None:
            await self._restore_manual_view_if_current(
                interaction,
                expected_selection_revision=(
                    current_session.rebuild_selection_revision
                ),
                expected_review_revision=(
                    current_session.auto_split_review_revision
                ),
            )
            await interaction.followup.send(auto_split_review_failure_message(result), ephemeral=True)
            return
        try:
            self._rebuild_sessions.apply_auto_split_if_current(
                self.session_id,
                current_session.rebuild_selection_revision,
                current_session.auto_split_review_revision,
                result.selection,
                result.provenance,
                result.dispositions,
                result.review_candidates,
            )
        except RebuildSelectionNotCurrentError:
            await interaction.followup.send(
                "The rebuild selection changed while Auto-Split was reviewing "
                "it. The stale recommendation was discarded."
            )
            return
        except EditSessionNotFound:
            await interaction.followup.send(
                "This edit session is no longer active. The Auto-Split "
                "recommendation was discarded."
            )
            return
        try:
            view = self.navigator.auto_split_disposition_review_view()
        except (EditSessionKindError, EditSessionNotFound):
            await interaction.followup.send(
                "This rebuild session is no longer active. The Auto-Split "
                "review was not redrawn."
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(), display=display,
            view=view,
        )
        repair = getattr(view, "_repair_after_edit", None)
        if repair is not None:
            await repair(interaction, view.revision)

    async def _restore_manual_view_if_current(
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
            current.rebuild is None
            or current.rebuild_selection_revision
            != expected_selection_revision
            or current.auto_split_review_revision != expected_review_revision
            or current.auto_split_review is not None
        ):
            return False
        try:
            view = self.navigator.sense_selection_view()
            latest = self.sessions.get(self.session_id)
        except (EditSessionKindError, EditSessionNotFound):
            return False
        if (
            latest.rebuild is None
            or latest.rebuild_selection_revision
            != expected_selection_revision
            or latest.auto_split_review_revision != expected_review_revision
            or latest.auto_split_review is not None
        ):
            return False
        await interaction.message.edit(
            content=self.current_content(),
            embeds=[],
            view=view,
        )
        try:
            after = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.message.edit(
                content="This edit session is no longer active.",
                embeds=[],
                view=None,
            )
            return False
        if (
            after.rebuild is not None
            and after.rebuild_selection_revision
            == expected_selection_revision
            and after.auto_split_review_revision == expected_review_revision
            and after.auto_split_review is None
        ):
            return True
        if (
            after.auto_split_review is not None
            and after.auto_split_review.saving
        ):
            await interaction.message.edit(
                content="Saving Auto-Split rebuild...",
                embeds=[],
                view=RebuildSplitLoadingView(),
            )
        else:
            await interaction.message.edit(
                content=(
                    "The rebuild selection changed while this view was "
                    "updating. Use the newest interaction."
                ),
                embeds=[],
                view=None,
            )
        return False

    @discord.ui.button(
        label="Cancel",
        style=CardButtonStyle.DANGER,
        row=1,
    )
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self._rebuild_sessions.clear_selection(self.session_id)
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split rebuild is already being saved and can no "
                "longer be canceled.",
                ephemeral=True,
            )
            return
        except RebuildRefreshInProgressError:
            await interaction.response.send_message(
                "The rebuild card state is still refreshing and cannot be "
                "canceled yet.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            content="Canceled.",
            embeds=[],
            view=None,
        )


class RebuildSenseSelectionMenu(discord.ui.Select):
    """Current-page sense selector for split rebuild."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
    ) -> None:
        selection = rebuild_sessions.get_selection(session_id).selection
        start = selection.page * SENSES_PER_PAGE
        page_options = selection.preview.options[start : start + SENSES_PER_PAGE]
        self._session_id = session_id
        self._rebuild_sessions = rebuild_sessions
        self._navigator = navigator
        self._page_option_ids = tuple(option.option_id for option in page_options)
        display = navigator.display()
        options = [
            discord.SelectOption(
                label=sense_option_label(option, display=display),
                value=option.option_id,
                description=sense_option_description(option, display=display),
                default=(option.option_id in selection.selected_option_ids),
            )
            for option in page_options
        ]
        super().__init__(
            placeholder="Select senses to create...",
            options=options,
            min_values=0,
            max_values=max(1, len(options)),
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selection = self._rebuild_sessions.update_selection(
            self._session_id,
            lambda current: current.with_page_selection(
                self._page_option_ids,
                tuple(self.values),
            ),
        )
        view = self._navigator.sense_selection_view()
        decision = self._navigator.auto_split_decision(selection.preview)
        content = f"Selected {len(selection.selected_option_ids)} sense(s)."
        if decision.visible and not decision.enabled:
            content = f"{content} {decision.explanation}"
        content = selected_senses_content(
            content,
            selection.preview,
            selection.selected_option_ids,
            display=self._navigator.display(),
        )
        await interaction.response.edit_message(
            content=content,
            embeds=[],
            view=view,
        )
