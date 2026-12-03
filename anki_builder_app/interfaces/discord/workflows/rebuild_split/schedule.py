"""Schedule-preservation stage for split rebuild."""

from __future__ import annotations

import discord

from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    truncate_discord_option,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    RebuildSessionBound,
)
from anki_builder_app.interfaces.discord.workflows.auto_split_dispositions import (
    retained_auto_split_option_ids,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.session import (
    check_session_owner,
)

from .navigation_port import RebuildSplitNavigator


class RebuildScheduleSelectionView(
    RebuildSessionBound,
    discord.ui.View,
):
    """Select which split sense keeps the existing schedule."""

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
        source = sessions.get(session_id)
        self.expected_selection_revision = source.rebuild_selection_revision
        self.expected_review_revision = source.auto_split_review_revision
        self.add_item(
            RebuildScheduleSelectMenu(
                session_id,
                sessions=sessions,
                rebuild_sessions=rebuild_sessions,
                navigator=navigator,
                expected_selection_revision=self.expected_selection_revision,
                expected_review_revision=self.expected_review_revision,
            )
        )

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.edit_message(
                content="This rebuild session is no longer active.",
                embeds=[],
                view=None,
            )
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        return True


class RebuildScheduleSelectMenu(discord.ui.Select):
    """Choose the sense retaining the existing Anki schedule."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> None:
        selection = rebuild_sessions.get_selection(session_id).selection
        review = sessions.get(session_id).auto_split_review
        option_ids = (
            retained_auto_split_option_ids(review)
            if review is not None
            else selection.selected_option_ids
        )
        self._navigator = navigator
        self._expected_selection_revision = expected_selection_revision
        self._expected_review_revision = expected_review_revision
        options = []
        for option_id in option_ids:
            option = selection.preview.option_by_id(option_id)
            options.append(
                discord.SelectOption(
                    label=(f"Sense {option.sense_index} - {option.pos_label or 'POS'}"),
                    value=option.option_id,
                    description=truncate_discord_option(option.definition, display=navigator.display()),
                )
            )
        super().__init__(
            placeholder="Which sense keeps the existing schedule?",
            options=options,
            min_values=1,
            max_values=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._navigator.select_schedule_owner(
            interaction,
            preserve_option_id=self.values[0],
            expected_selection_revision=self._expected_selection_revision,
            expected_review_revision=self._expected_review_revision,
        )
