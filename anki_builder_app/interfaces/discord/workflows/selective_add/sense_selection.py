"""Sense-selection stage for selective add."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter, display_for_request

from collections.abc import Callable
from dataclasses import replace

import discord
from ..anki_write import owned_write_callback
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle
from anki_builder_app.concurrency.lookup import LookupExecutor

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewSaveInProgressError,
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddRefreshInProgressError,
    SelectiveAddSaveInProgressError,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload,
    edit_discord_payload,
)

from .examples import ExampleSelectionView
from .view_ports import SelectivePreviewView
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    selective_manual_split_options,
    sense_option_description,
    sense_option_label,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_example_lookup_loading_payload,
    selective_sense_selection_payload,
)
from .requests import (
    fetch_examples_for_request,
)
from .session import (
    SelectiveAddLoadingView,
    SelectiveSessionBound,
    check_session_owner,
)


MAX_SENSES_PER_PAGE = 25
SENSE_SELECTION_PROMPT = (
    "Select the meanings to put on separate cards, then Continue to choose examples."
)
def _with_manual_option_page(
    selection: SelectiveSenseSelection,
    page: int,
) -> SelectiveSenseSelection:
    option_count = len(selective_manual_split_options(selection.preview))
    last_page = max(0, (option_count - 1) // MAX_SENSES_PER_PAGE)
    return replace(selection, page=max(0, min(page, last_page)))


class SenseSelectionView(SelectiveSessionBound, discord.ui.View):
    """Paginated multi-select for choosing split senses."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        preview_view_factory: Callable[[], SelectivePreviewView],
        unsplit_view_factory: Callable[[], SelectivePreviewView] | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.preview_view_factory = preview_view_factory
        self.unsplit_view_factory = unsplit_view_factory
        self.add_item(
            SenseSelectionMenu(
                session_id,
                sessions=sessions,
                manual_view_factory=self._new_manual_view,
                display_provider=lambda: display_for_request(self.container, self.context),
            )
        )
        self.previous_page.disabled = self.selection.page <= 0
        self.next_page.disabled = (
            self.selection.page + 1
        ) * MAX_SENSES_PER_PAGE >= len(
            selective_manual_split_options(self.preview)
        )
        self.continue_to_examples.disabled = not self.selection.selected_option_ids
        if unsplit_view_factory is None:
            self.remove_item(self.review_unsplit)
        current_session = sessions.get(session_id)
        if current_session.saving or current_session.refreshing:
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
        if current.saving or current.refreshing:
            await interaction.response.send_message(
                "This add-card operation is already in progress.",
                ephemeral=True,
            )
            return False
        return True

    def _new_manual_view(self) -> SenseSelectionView:
        return SenseSelectionView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            preview_view_factory=self.preview_view_factory,
            unsplit_view_factory=self.unsplit_view_factory,
        )

    def current_payload(
        self,
        *,
        content: str = SENSE_SELECTION_PROMPT,
    ) -> DiscordMessagePayload:
        """Render this view with any visible Auto-Split explanation."""

        selection = self.selection
        return selective_sense_selection_payload(
            selection.preview,
            selected_option_ids=selection.selected_option_ids,
            content=content,
            display=display_for_request(self.container, self.context),
        )

    async def refresh(
        self,
        interaction: discord.Interaction,
        *,
        content: str = SENSE_SELECTION_PROMPT,
    ) -> None:
        view = self._new_manual_view()
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(content=content), display=display_for_request(self.container, self.context),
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
        self.update_selection(
            lambda selection: _with_manual_option_page(
                selection,
                selection.page - 1,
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
        self.update_selection(
            lambda selection: _with_manual_option_page(
                selection,
                selection.page + 1,
            )
        )
        await self.refresh(interaction)

    @discord.ui.button(
        label="Continue",
        style=CardButtonStyle.FORWARD,
        row=1,
    )
    @owned_write_callback
    async def continue_to_examples(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        if not await check_session_owner(interaction, self.user_id, self.context.guild_id):
            return
        current_session = self.sessions.get(self.session_id)
        try:
            current, claim = self.sessions.begin_selection_refresh(
                self.session_id,
                expected_selection_revision=current_session.selection_revision,
                expected_review_revision=current_session.auto_split_review_revision,
            )
        except (SelectiveAddRefreshInProgressError, SelectiveAddSaveInProgressError, AutoSplitReviewSaveInProgressError, SelectiveAddSelectionNotCurrentError):
            await interaction.response.send_message("This selection is busy or changed. Please wait and use the current controls.", ephemeral=True)
            return
        display = display_for_request(self.container, self.context)
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                selective_example_lookup_loading_payload(current.preview, current.selected_option_ids, display=display),
                display=display, view=SelectiveAddLoadingView(),
            )
            examples = await self.container.get(LookupExecutor).run(
                self.context.user_id, fetch_examples_for_request,
                self.container, self.context, current.preview, current.selected_option_ids,
            )
            self.sessions.finish_selection_refresh(
                self.session_id, claimed_revision=claim,
                transition=lambda selection: selection.begin_examples(examples),
            )
        except Exception:
            try:
                released = self.sessions.cancel_selection_refresh(self.session_id, claimed_revision=claim)
            except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
                await interaction.followup.send("This selection changed or expired. Use the current controls.", ephemeral=True)
                return
            await self._restore_manual_view_if_current(
                interaction, expected_selection_revision=released,
                expected_review_revision=current_session.auto_split_review_revision,
                content="Examples could not be loaded. Please try Continue again.",
            )
            return
        view = ExampleSelectionView(self.session_id, sessions=self.sessions, container=self.container, context=self.context)
        await edit_discord_payload(interaction.message.edit, view.current_payload(), display=display, view=view)
        self.stop()

    @discord.ui.button(
        label="Keep meanings together", style=CardButtonStyle.SECONDARY, row=1,
    )
    async def review_unsplit(
        self, interaction: discord.Interaction, button: discord.ui.Button,
    ) -> None:
        del button
        if self.unsplit_view_factory is None:
            return
        if self.sessions.get(self.session_id).auto_split_review is not None:
            await interaction.response.send_message(
                "This selection changed. Use the current review.", ephemeral=True,
            )
            return
        view = self.unsplit_view_factory()
        await edit_discord_payload(
            interaction.response.edit_message, view.current_payload(),
            display=display_for_request(self.container, self.context), view=view,
        )

    async def _restore_manual_view_if_current(
        self,
        interaction: discord.Interaction,
        *,
        expected_selection_revision: int,
        expected_review_revision: int,
        content: str = SENSE_SELECTION_PROMPT,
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
            view = self._new_manual_view()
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
            view.current_payload(content=content), display=display_for_request(self.container, self.context),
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
        if (
            after.auto_split_review is not None
            and after.auto_split_review.saving
        ):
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

    @discord.ui.button(
        label="Back to Add Cards",
        style=CardButtonStyle.SECONDARY,
        row=2,
    )
    async def back_to_add_cards(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        """Return to the current add preview without discarding edits."""

        del button
        view = self.preview_view_factory()
        display = display_for_request(self.container, self.context)
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display,
            view=view,
        )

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
            self.sessions.discard(self.session_id)
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split result is already being saved and can no "
                "longer be canceled.",
                ephemeral=True,
            )
            return
        except SelectiveAddSaveInProgressError:
            await interaction.response.send_message(
                "A card write is already in progress and can no longer be "
                "canceled.",
                ephemeral=True,
            )
            return
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "The target card state is still refreshing and cannot be "
                "canceled yet.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            content="Canceled.",
            embeds=[],
            view=None,
        )


class SenseSelectionMenu(discord.ui.Select):
    """Current-page multi-select for senses."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        manual_view_factory: Callable[[], discord.ui.View],
        display_provider: Callable[[], ChineseDisplayFormatter] | None = None,
    ) -> None:
        selection = sessions.get(session_id).selection
        start = selection.page * MAX_SENSES_PER_PAGE
        manual_options = selective_manual_split_options(selection.preview)
        page_options = manual_options[start : start + MAX_SENSES_PER_PAGE]
        self._session_id = session_id
        self._sessions = sessions
        self._manual_view_factory = manual_view_factory
        self._display_provider = display_provider
        display = display_provider() if display_provider is not None else None
        self._page_option_ids = tuple(option.option_id for option in page_options)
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
            placeholder="Select senses to add...",
            options=options,
            min_values=0,
            max_values=max(1, len(options)),
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selection = self._sessions.update(
            self._session_id,
            lambda selection: selection.with_page_selection(
                self._page_option_ids,
                tuple(self.values),
            ),
        )
        view = self._manual_view_factory()
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(
                content=(
                    f"Selected {len(selection.selected_option_ids)} "
                    "sense(s). Continue to choose examples."
                ),
            ),
            view=view,
            display=self._display_provider() if self._display_provider is not None else None,
        )
