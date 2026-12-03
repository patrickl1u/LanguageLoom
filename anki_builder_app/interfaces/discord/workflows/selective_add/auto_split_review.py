"""Explicit disposition review and confirmation for selective Auto-Split."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

import asyncio
from collections.abc import Callable
from dataclasses import replace
import logging

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle
from anki_builder_app.concurrency.lookup import LookupExecutor

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    admission_feedback,
    owned_write_callback,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    PreWriteSyncBlockedError,
    PreWriteSyncRetryableError,
    RemoteMutationStateConflictError,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewEntryPoint,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateReviewRequiredError,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_callbacks.auto_split_review import (
    AutoSplitReviewCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewNotCurrentError,
    AutoSplitReviewSaveInProgressError,
    DiscordAutoSplitReview,
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordSend,
    DiscordMessagePayload,
    DiscordMessagePresenter,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.add_card_undo import (
    send_add_cards_summary_with_actions,
)
from anki_builder_app.interfaces.discord.workflows.auto_split_dispositions import (
    AutoSplitCandidateMenu,
    AutoSplitExampleReplacementMenu,
    available_auto_split_review_candidates,
    auto_split_confirmation_payload,
    auto_split_disposition_counts,
    auto_split_disposition_review_payload,
    auto_split_example_replacement_payload,
    auto_split_review_candidates,
    auto_split_review_cta_label,
    first_unresolved_auto_split_index,
    next_unresolved_auto_split_index,
    replacement_auto_split_example_candidates,
)

from .requests import (
    context_for_interaction,
    fetch_examples_for_request,
    refresh_card_states_for_request,
    upsert_auto_split_for_request,
)
from .session import (
    SelectiveAddLoadingView,
    SelectiveSessionBound,
    check_session_owner,
    deliver_terminal_status,
)


LOGGER = logging.getLogger(__name__)


async def _repair_selective_auto_split_render(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    sessions: SelectiveAddSessionService,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    manual_view_factory: Callable[[], discord.ui.View],
    rendered_revision: int | None,
    index: int,
    prefer_confirmation: bool,
) -> None:
    """Replace a stale post-transition render with the latest safe controls."""

    try:
        current = sessions.get(session_id)
    except EditSessionNotFound:
        await interaction.message.edit(
            content="This add-card session is no longer active.",
            embeds=[],
            view=None,
        )
        return
    review = current.auto_split_review
    if review is None:
        await interaction.message.edit(
            content="Auto-Split review cleared. Select senses manually.",
            embeds=[],
            view=manual_view_factory(),
        )
        return
    if review.saving:
        await interaction.message.edit(
            content="Saving Auto-Split cards...",
            embeds=[],
            view=SelectiveAddLoadingView(),
        )
        return
    if rendered_revision is not None and review.revision == rendered_revision:
        return
    latest_index = min(max(index, 0), len(review.dispositions) - 1)
    if prefer_confirmation and not any(
        entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        for entry in review.dispositions
    ):
        latest: discord.ui.View = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=container,
            context=context,
            manual_view_factory=manual_view_factory,
            revision=review.revision,
            index=latest_index,
        )
    else:
        latest = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=container,
            context=context,
            manual_view_factory=manual_view_factory,
            index=latest_index,
        )
    await edit_discord_payload(
        interaction.message.edit,
        latest.current_payload(), display=display_for_request(container, context),
        view=latest,
    )


class _SelectiveAutoSplitExampleLoader:
    """Load a one-sense replacement without clearing Auto-Split state."""

    session_id: EditSessionId
    sessions: SelectiveAddSessionService
    container: DiscordAppContainer
    context: DiscordRequestContext
    manual_view_factory: Callable[[], discord.ui.View]
    revision: int
    index: int

    async def _open_example_replacement(
        self,
        interaction: discord.Interaction,
        *,
        return_to_confirmation: bool,
    ) -> None:
        source_session = self.sessions.get(self.session_id)
        review = source_session.auto_split_review
        if review is None or review.revision != self.revision:
            await interaction.response.send_message(
                "This Auto-Split review changed. Use the latest interaction.",
                ephemeral=True,
            )
            return
        entry = review.dispositions[self.index]
        if entry.disposition is not AutoSplitSenseDisposition.ACTIVE:
            await interaction.response.send_message(
                "Only an active Auto-Split sense has an example to change.",
                ephemeral=True,
            )
            return
        preview = source_session.selection.preview
        option = preview.option_by_id(entry.option_id)
        display = display_for_request(self.container, self.context)
        await edit_discord_payload(
            interaction.response.edit_message,
            DiscordMessagePayload(
                content=(
                    f"Finding alternative examples for Sense {option.sense_index}..."
                )
            ), display=display,
            view=SelectiveAddLoadingView(),
        )
        context = context_for_interaction(self.context, interaction)
        try:
            examples_by_option = await self.container.get(LookupExecutor).run(
                context.user_id,
                fetch_examples_for_request,
                self.container,
                context,
                preview,
                (entry.option_id,),
            )
        except Exception:
            LOGGER.exception("Auto-Split replacement example lookup failed")
            await self._restore_after_replacement_lookup(
                interaction,
                return_to_confirmation=return_to_confirmation,
            )
            await interaction.followup.send(
                "Example lookup is temporarily unavailable. Nothing changed; "
                "try again.",
                ephemeral=True,
            )
            return
        try:
            candidates = examples_by_option.get(entry.option_id, ())
            if candidates:
                updated = self.sessions.publish_auto_split_example_candidates(
                    self.session_id,
                    expected_selection_revision=(source_session.selection_revision),
                    expected_review_revision=review.revision,
                    option_id=entry.option_id,
                    candidates=candidates,
                )
                revision = updated.revision
            else:
                current = self.sessions.get(self.session_id)
                current_review = current.auto_split_review
                if (
                    current.selection_revision != source_session.selection_revision
                    or current_review is None
                    or current_review.revision != review.revision
                ):
                    raise SelectiveAddSelectionNotCurrentError(
                        "Auto-Split review changed while examples were loading"
                    )
                revision = current_review.revision
        except (
            AutoSplitReviewNotCurrentError,
            AutoSplitReviewSaveInProgressError,
            EditSessionNotFound,
            SelectiveAddSelectionNotCurrentError,
        ):
            await self._restore_after_replacement_lookup(
                interaction,
                return_to_confirmation=return_to_confirmation,
            )
            await interaction.followup.send(
                "The Auto-Split review changed while examples were loading. "
                "The stale candidates were discarded.",
                ephemeral=True,
            )
            return
        except ValueError:
            await self._restore_after_replacement_lookup(
                interaction,
                return_to_confirmation=return_to_confirmation,
            )
            await interaction.followup.send(
                "Those example candidates could not be shown safely. Nothing "
                "changed; try again or enter a custom example.",
                ephemeral=True,
            )
            return
        try:
            replacement = SelectiveAutoSplitExampleReplacementView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
                revision=revision,
                option_id=entry.option_id,
                index=self.index,
                return_to_confirmation=return_to_confirmation,
            )
            payload = replacement.current_payload()
        except (
            AutoSplitReviewNotCurrentError,
            EditSessionNotFound,
            SelectiveAddSelectionNotCurrentError,
        ):
            await self._restore_after_replacement_lookup(
                interaction,
                return_to_confirmation=return_to_confirmation,
            )
            await interaction.followup.send(
                "The Auto-Split review changed before the example picker opened. "
                "The latest review has been restored.",
                ephemeral=True,
            )
            return
        except ValueError:
            await self._restore_after_replacement_lookup(
                interaction,
                return_to_confirmation=return_to_confirmation,
            )
            await interaction.followup.send(
                "Those example candidates could not be shown safely. Nothing "
                "changed; try again or enter a custom example.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            payload, display=display,
            view=replacement,
        )
        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=revision,
            index=self.index,
            prefer_confirmation=return_to_confirmation,
        )

    async def _restore_after_replacement_lookup(
        self,
        interaction: discord.Interaction,
        *,
        return_to_confirmation: bool,
    ) -> None:
        """Replace a temporary lookup screen with the newest safe review state."""
        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=None,
            index=self.index,
            prefer_confirmation=return_to_confirmation,
        )


class SelectiveAutoSplitDispositionReviewView(
    _SelectiveAutoSplitExampleLoader,
    SelectiveSessionBound,
    discord.ui.View,
):
    """Review every matched or unmatched sense before confirmation."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        manual_view_factory: Callable[[], discord.ui.View],
        index: int | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.manual_view_factory = manual_view_factory
        review = self._current_review()
        self.revision = review.revision
        if index is None:
            index = first_unresolved_auto_split_index(review.dispositions)
        self.index = index
        if index < 0 or index >= len(review.dispositions):
            raise ValueError("Auto-Split disposition review index is out of range")
        self.previous_sense.disabled = index == 0
        self.next_sense.disabled = index + 1 >= len(review.dispositions)
        current = review.dispositions[index]
        review_candidates = auto_split_review_candidates(review, current.option_id)
        available_candidates = available_auto_split_review_candidates(
            review,
            current.option_id,
            self.selection.selected_examples,
        )
        if available_candidates:
            self.add_item(
                AutoSplitCandidateMenu(
                    available_candidates,
                    selected_example=self.selection.selected_examples.get(
                        current.option_id
                    ),
                    on_select=self.select_candidate,
                    candidate_numbers={
                        candidate.example.option_id: candidate_index
                        for candidate_index, candidate in enumerate(
                            review_candidates,
                            1,
                        )
                    },
                    display=display_for_request(container, context),
                )
            )
        if (
            current.disposition is AutoSplitSenseDisposition.ACTIVE
            and current.option_id in review.recommended_option_ids
            and current.option_id not in review.manually_overridden_option_ids
        ):
            self.remove_item(self.suspend_sense)
            self.remove_item(self.omit_sense)
        else:
            self.suspend_sense.disabled = (
                current.disposition is AutoSplitSenseDisposition.SUSPEND
            )
            self.omit_sense.disabled = (
                current.disposition is AutoSplitSenseDisposition.OMIT
            )
        if current.disposition is not AutoSplitSenseDisposition.ACTIVE:
            self.remove_item(self.change_example)
        counts = auto_split_disposition_counts(review.dispositions)
        self.continue_to_confirmation.disabled = (
            counts.retained == 0 or counts.needs_review > 0
        )
        self.continue_to_confirmation.label = auto_split_review_cta_label(counts)
        if review.saving:
            for child in self.children:
                child.disabled = True

    @property
    def review(self) -> DiscordAutoSplitReview:
        current = self._current_review()
        if current.revision != self.revision:
            raise AutoSplitReviewNotCurrentError(
                f"{self.session_id} Auto-Split recommendation changed"
            )
        return current

    def _current_review(self) -> DiscordAutoSplitReview:
        current = self.sessions.get(self.session_id).auto_split_review
        if current is None:
            raise AutoSplitReviewNotCurrentError(
                f"{self.session_id} Auto-Split recommendation is stale"
            )
        return current

    def current_payload(self) -> DiscordMessagePayload:
        return auto_split_disposition_review_payload(
            self.preview,
            self.review,
            index=self.index,
            selected_examples=self.selection.selected_examples,
            display=display_for_request(self.container, self.context),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.",
                ephemeral=True,
            )
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        try:
            review = self.review
        except AutoSplitReviewNotCurrentError:
            await interaction.response.send_message(
                "This Auto-Split review is stale. Use the latest review.",
                ephemeral=True,
            )
            return False
        if review.saving:
            await interaction.response.send_message(
                "This Auto-Split result is already being saved.",
                ephemeral=True,
            )
            return False
        return True

    async def redraw(self, interaction: discord.Interaction) -> None:
        if self._current_review().saving:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        view = SelectiveAutoSplitDispositionReviewView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            index=self.index,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
        await self._repair_after_edit(interaction, view.revision)

    async def _show_save_in_progress(self, edit: DiscordSend) -> None:
        await edit(
            content="Saving Auto-Split cards...",
            embeds=[],
            view=SelectiveAddLoadingView(),
        )

    async def _repair_after_edit(
        self,
        interaction: discord.Interaction,
        rendered_revision: int,
    ) -> None:
        """Repair a render that lost a race with a newer session transition."""

        try:
            current_session = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.message.edit(
                content="This add-card session is no longer active.",
                embeds=[],
                view=None,
            )
            return
        current = current_session.auto_split_review
        if current is None:
            await interaction.message.edit(
                content="Auto-Split review cleared. Select senses manually.",
                embeds=[],
                view=self.manual_view_factory(),
            )
            return
        if current.saving:
            await self._show_save_in_progress(interaction.message.edit)
            return
        if current.revision == rendered_revision:
            return
        latest = SelectiveAutoSplitDispositionReviewView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            index=min(self.index, len(current.dispositions) - 1),
        )
        await edit_discord_payload(
            interaction.message.edit,
            latest.current_payload(), display=display_for_request(self.container, self.context),
            view=latest,
        )

    @discord.ui.button(label="Previous", style=CardButtonStyle.SECONDARY, row=1)
    async def previous_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        self.index -= 1
        await self.redraw(interaction)

    @discord.ui.button(label="Next", style=CardButtonStyle.SECONDARY, row=1)
    async def next_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        self.index += 1
        await self.redraw(interaction)

    @discord.ui.button(
        label="Change Example",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def change_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._open_example_replacement(
            interaction,
            return_to_confirmation=False,
        )

    async def select_candidate(
        self,
        interaction: discord.Interaction,
        example_id: str,
    ) -> None:
        current = self.review
        entry = current.dispositions[self.index]
        try:
            updated = self.sessions.select_auto_split_review_candidate(
                self.session_id,
                revision=current.revision,
                option_id=entry.option_id,
                example_id=example_id,
            )
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        self.index = next_unresolved_auto_split_index(
            updated.dispositions,
            current_index=self.index,
        )
        await self.redraw(interaction)

    @discord.ui.button(
        label="Keep Suspended",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def suspend_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        current = self.review
        entry = current.dispositions[self.index]
        try:
            updated = self.sessions.set_auto_split_abstention_disposition(
                self.session_id,
                revision=current.revision,
                option_id=entry.option_id,
                disposition=AutoSplitSenseDisposition.SUSPEND,
            )
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        self.index = next_unresolved_auto_split_index(
            updated.dispositions,
            current_index=self.index,
        )
        await self.redraw(interaction)

    @discord.ui.button(
        label="Omit meaning",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def omit_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        current = self.review
        entry = current.dispositions[self.index]
        try:
            updated = self.sessions.set_auto_split_abstention_disposition(
                self.session_id,
                revision=current.revision,
                option_id=entry.option_id,
                disposition=AutoSplitSenseDisposition.OMIT,
            )
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        self.index = next_unresolved_auto_split_index(
            updated.dispositions,
            current_index=self.index,
        )
        await self.redraw(interaction)

    @discord.ui.button(
        label="Review cards",
        style=CardButtonStyle.FORWARD,
        row=2,
    )
    async def continue_to_confirmation(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            review = self.review
        except AutoSplitReviewNotCurrentError:
            await interaction.response.send_message(
                "This Auto-Split review changed. Use the latest review message.",
                ephemeral=False,
            )
            return
        if review.saving:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        counts = auto_split_disposition_counts(review.dispositions)
        if counts.needs_review:
            await interaction.response.send_message(
                "Choose a candidate, Keep Suspended, or Omit meaning for "
                "every unresolved sense.",
                ephemeral=False,
            )
            return
        if counts.retained == 0:
            await interaction.response.send_message(
                "Keep at least one sense suspended, or continue manually.",
                ephemeral=False,
            )
            return
        view = SelectiveAutoSplitConfirmationView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            revision=review.revision,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
        await self._repair_after_edit(interaction, review.revision)

    @discord.ui.button(
        label="Discard & Choose Manually",
        style=CardButtonStyle.SECONDARY,
        row=2,
    )
    async def continue_manually(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self.sessions.clear_auto_split_review(
                self.session_id,
                self.review.revision,
            )
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        view = self.manual_view_factory()
        await interaction.response.edit_message(
            content="Auto-Split review discarded. Select senses manually.",
            embeds=[],
            view=view,
        )


class SelectiveAutoSplitExampleReplacementView(
    SelectiveSessionBound,
    discord.ui.View,
):
    """Replace exactly one active example while retaining the family review."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        manual_view_factory: Callable[[], discord.ui.View],
        revision: int,
        option_id: str,
        index: int,
        return_to_confirmation: bool,
    ) -> None:
        super().__init__(timeout=600)
        source = sessions.get(session_id)
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.manual_view_factory = manual_view_factory
        self.revision = revision
        self.option_id = option_id
        self.index = index
        self.return_to_confirmation = return_to_confirmation
        self.source_selection_revision = source.selection_revision
        review = self.review
        entry = next(
            (
                candidate
                for candidate in review.dispositions
                if candidate.option_id == option_id
            ),
            None,
        )
        if entry is None or entry.disposition is not AutoSplitSenseDisposition.ACTIVE:
            raise ValueError("Auto-Split replacement requires one active sense")
        selected = self.selection.selected_examples[option_id]
        candidates = replacement_auto_split_example_candidates(
            self.selection.examples_by_option.get(option_id, ()),
            selected,
        )
        self.add_item(
            AutoSplitExampleReplacementMenu(
                candidates,
                selected_example=selected,
                recommended_example_id=(
                    review.recommended_example_id_map.get(option_id)
                ),
                on_select=self.select_example,
                display=display_for_request(container, context),
            )
        )
        if review.saving:
            for child in self.children:
                child.disabled = True

    @property
    def review(self) -> DiscordAutoSplitReview:
        current = self.sessions.get(self.session_id).auto_split_review
        if current is None or current.revision != self.revision:
            raise AutoSplitReviewNotCurrentError(
                f"{self.session_id} Auto-Split replacement is stale"
            )
        return current

    def current_payload(self) -> DiscordMessagePayload:
        selected = self.selection.selected_examples[self.option_id]
        return auto_split_example_replacement_payload(
            self.preview,
            self.review,
            option_id=self.option_id,
            current_example=selected,
            candidates=replacement_auto_split_example_candidates(
                self.selection.examples_by_option.get(self.option_id, ()),
                selected,
            ),
            display=display_for_request(self.container, self.context),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        review = current.auto_split_review
        if (
            current.selection_revision != self.source_selection_revision
            or review is None
            or review.revision != self.revision
        ):
            await interaction.response.send_message(
                "This example picker is stale. Use the latest Auto-Split review.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return False
        if review.saving:
            await interaction.response.send_message(
                "This Auto-Split result is already being saved.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return False
        return True

    async def _repaint_latest_review(
        self,
        interaction: discord.Interaction,
    ) -> None:
        """Replace stale picker controls with the latest safe family view."""

        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=None,
            index=self.index,
            prefer_confirmation=self.return_to_confirmation,
        )

    def _return_view(self, revision: int) -> discord.ui.View:
        if self.return_to_confirmation:
            return SelectiveAutoSplitConfirmationView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
                revision=revision,
                index=self.index,
            )
        return SelectiveAutoSplitDispositionReviewView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            index=self.index,
        )

    async def _show_return_view(
        self,
        interaction: discord.Interaction,
        revision: int,
    ) -> None:
        view = self._return_view(revision)
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=revision,
            index=self.index,
            prefer_confirmation=self.return_to_confirmation,
        )

    async def select_example(
        self,
        interaction: discord.Interaction,
        example_id: str,
    ) -> None:
        try:
            updated = self.sessions.select_auto_split_example(
                self.session_id,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.revision,
                option_id=self.option_id,
                example_id=example_id,
            )
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split result is already being saved.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return
        except (AutoSplitReviewNotCurrentError, SelectiveAddSelectionNotCurrentError):
            await interaction.response.send_message(
                "This example picker is stale. Use the latest Auto-Split review.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return
        except ValueError:
            await interaction.response.send_message(
                "That example cannot be used for this sense. Choose a different "
                "sentence that is not already used by another card.",
                ephemeral=True,
            )
            return
        await self._show_return_view(interaction, updated.revision)

    @discord.ui.button(
        label="Custom Example",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def custom_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await interaction.response.send_modal(
            SelectiveAutoSplitCustomExampleModal(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.revision,
                option_id=self.option_id,
                index=self.index,
                return_to_confirmation=self.return_to_confirmation,
            )
        )

    @discord.ui.button(
        label="Back — Keep Current",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def keep_current(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._show_return_view(interaction, self.revision)


class SelectiveAutoSplitCustomExampleModal(discord.ui.Modal):
    """Apply one revision-bound custom example to an active Auto-Split sense."""

    sentence_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example sentence",
        style=discord.TextStyle.paragraph,
        placeholder="Enter an example sentence containing the target term...",
        required=True,
        max_length=300,
    )

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        manual_view_factory: Callable[[], discord.ui.View],
        expected_selection_revision: int,
        expected_review_revision: int,
        option_id: str,
        index: int,
        return_to_confirmation: bool,
    ) -> None:
        option = sessions.get(session_id).selection.preview.option_by_id(option_id)
        super().__init__(title=f"Custom Example — Sense {option.sense_index}")
        self.session_id = session_id
        self.sessions = sessions
        self.container = container
        self.context = context
        self.manual_view_factory = manual_view_factory
        self.expected_selection_revision = expected_selection_revision
        self.expected_review_revision = expected_review_revision
        self.option_id = option_id
        self.index = index
        self.return_to_confirmation = return_to_confirmation

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return
        sentence = str(self.sentence_input.value or "").strip()
        if not sentence:
            await interaction.response.send_message(
                "Example sentence is required.",
                ephemeral=True,
            )
            return
        try:
            updated = self.sessions.set_custom_auto_split_example(
                self.session_id,
                expected_selection_revision=self.expected_selection_revision,
                expected_review_revision=self.expected_review_revision,
                option_id=self.option_id,
                sentence=sentence,
                source="",
            )
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split result is already being saved.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return
        except (AutoSplitReviewNotCurrentError, SelectiveAddSelectionNotCurrentError):
            await interaction.response.send_message(
                "This custom-example form is stale. Use the latest Auto-Split review.",
                ephemeral=True,
            )
            await self._repaint_latest_review(interaction)
            return
        except ValueError:
            await interaction.response.send_message(
                "That example cannot be used for this sense. Enter a different "
                "sentence that is not already used by another card.",
                ephemeral=True,
            )
            return
        if self.return_to_confirmation:
            view: discord.ui.View = SelectiveAutoSplitConfirmationView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
                revision=updated.revision,
                index=self.index,
            )
        else:
            view = SelectiveAutoSplitDispositionReviewView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
                index=self.index,
            )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=updated.revision,
            index=self.index,
            prefer_confirmation=self.return_to_confirmation,
        )

    async def _repaint_latest_review(
        self,
        interaction: discord.Interaction,
    ) -> None:
        """Replace a stale modal's source picker with the latest safe view."""

        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=None,
            index=self.index,
            prefer_confirmation=self.return_to_confirmation,
        )


class SelectiveAutoSplitConfirmationView(
    _SelectiveAutoSplitExampleLoader,
    SelectiveSessionBound,
    discord.ui.View,
):
    """Require a second, revision-bound confirmation before Anki writes."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        manual_view_factory: Callable[[], discord.ui.View],
        revision: int,
        index: int = 0,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.manual_view_factory = manual_view_factory
        self.revision = revision
        self.index = index
        review = self.review
        if index < 0 or index >= len(review.dispositions):
            raise ValueError("Auto-Split confirmation preview index is out of range")
        self.previous_card.disabled = index == 0
        self.next_card.disabled = index + 1 >= len(review.dispositions)
        self.confirm.disabled = index + 1 < len(review.dispositions)
        if (
            review.dispositions[index].disposition
            is not AutoSplitSenseDisposition.ACTIVE
        ):
            self.remove_item(self.change_example)
        if review.saving:
            for child in self.children:
                child.disabled = True

    @property
    def review(self) -> DiscordAutoSplitReview:
        current = self.sessions.get(self.session_id).auto_split_review
        if current is None or current.revision != self.revision:
            raise AutoSplitReviewNotCurrentError(
                f"{self.session_id} Auto-Split recommendation is stale"
            )
        return current

    def current_payload(self) -> DiscordMessagePayload:
        return auto_split_confirmation_payload(
            self.preview,
            self.review,
            index=self.index,
            rebuild=False,
            selected_examples=self.selection.selected_examples,
            selected_pronunciations=self.selection.pronunciation_selection_map,
            display=display_for_request(self.container, self.context),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This add-card session is no longer active.",
                ephemeral=True,
            )
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        try:
            review = self.review
        except AutoSplitReviewNotCurrentError:
            await interaction.response.send_message(
                "This Auto-Split confirmation is stale. Use the latest review.",
                ephemeral=True,
            )
            return False
        if review.saving:
            await interaction.response.send_message(
                "This Auto-Split confirmation is already being saved.",
                ephemeral=True,
            )
            return False
        return True

    def _page_view(self, index: int) -> SelectiveAutoSplitConfirmationView:
        return SelectiveAutoSplitConfirmationView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            revision=self.revision,
            index=index,
        )

    async def _show_page(
        self,
        interaction: discord.Interaction,
        index: int,
    ) -> None:
        if self.review.saving:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        view = self._page_view(index)
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
        await self._repair_after_edit(
            interaction,
            view.revision,
            index=view.index,
        )

    async def _show_save_in_progress(self, edit: DiscordSend) -> None:
        await edit(
            content="Saving Auto-Split cards...",
            embeds=[],
            view=SelectiveAddLoadingView(),
        )

    async def _repair_after_edit(
        self,
        interaction: discord.Interaction,
        rendered_revision: int,
        *,
        index: int,
    ) -> None:
        await _repair_selective_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            rendered_revision=rendered_revision,
            index=index,
            prefer_confirmation=True,
        )

    @discord.ui.button(label="Previous", style=CardButtonStyle.SECONDARY)
    async def previous_card(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._show_page(interaction, self.index - 1)

    @discord.ui.button(label="Next", style=CardButtonStyle.SECONDARY)
    async def next_card(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._show_page(interaction, self.index + 1)

    @discord.ui.button(
        label="Change Example",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def change_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._open_example_replacement(
            interaction,
            return_to_confirmation=True,
        )

    @discord.ui.button(
        label="Confirm & Save Auto-Split",
        style=CardButtonStyle.SAVE,
    )
    @owned_write_callback
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            await interaction.response.defer()
        except Exception:
            LOGGER.exception("Could not acknowledge Auto-Split confirmation")
            await self._restore_retryable_confirmation(
                interaction,
                (
                    "Discord could not acknowledge that confirmation. Nothing was "
                    "saved. Retry Confirm & Save Auto-Split."
                ),
            )
            return
        try:
            claimed = self.sessions.begin_auto_split_confirmation(
                self.session_id,
                self.revision,
            )
        except AutoSplitReviewSaveInProgressError:
            await interaction.followup.send(
                "This Auto-Split confirmation is already being saved.",
                ephemeral=True,
            )
            return
        except AutoSplitReviewNotCurrentError:
            await interaction.followup.send(
                "This Auto-Split confirmation is stale. Review the current result.",
                ephemeral=True,
            )
            return
        selection = self.selection
        counts = auto_split_disposition_counts(claimed.dispositions)
        context = replace(
            context_for_interaction(self.context, interaction),
            admission_progress=admission_feedback(interaction.followup.send),
            admission_wait_enabled=True,
        )
        try:
            await interaction.message.edit(
                content=(
                    f"Adding {counts.active} active, {counts.suspended} suspended, "
                    f"and omitting {counts.omitted} sense(s)."
                ),
                embeds=[],
                view=SelectiveAddLoadingView(),
            )
        except Exception as exc:
            log_write_failure(LOGGER, operation="auto_split_add", error=exc)
            try:
                self.sessions.cancel_auto_split_confirmation(
                    self.session_id,
                    claimed.revision,
                )
            except Exception:
                LOGGER.exception("Auto-Split confirmation claim cleanup failed")
            LOGGER.exception("Could not show Auto-Split add progress")
            await self._restore_retryable_confirmation(
                interaction,
                "Nothing was saved. Review the cards and retry Confirm & Save "
                "Auto-Split.",
            )
            return
        try:
            summary = await self.container.get(MutationExecutor).run(
                context.user_id,
                upsert_auto_split_for_request,
                self.container,
                context,
                self.preview,
                selection.selected_examples,
                claimed.dispositions,
                selection.pronunciation_selection_map,
            )
        except RemoteMutationStateConflictError:
            await self._refresh_after_card_state_drift(
                interaction,
                claimed_revision=claimed.revision,
                after_remote_conflict=True,
            )
            return
        except MutationRecoveryRequiredError:
            self._retire_terminal_confirmation(
                claimed.revision,
                operation="recovery-required",
            )
            await deliver_terminal_status(
                interaction,
                (
                    "Auto-Split stopped because this family requires recovery. "
                    "Do not retry this confirmation; ask an operator to inspect "
                    "the recorded mutation."
                ),
                operation="Auto-Split recovery-required",
            )
            return
        except PreWriteSyncBlockedError as exc:
            self._retire_terminal_confirmation(
                claimed.revision,
                operation="blocked pre-write sync",
            )
            await deliver_terminal_status(
                interaction,
                str(exc),
                operation="Auto-Split blocked pre-write sync",
            )
            return
        except PreWriteSyncRetryableError as exc:
            try:
                self.sessions.cancel_auto_split_confirmation(
                    self.session_id,
                    claimed.revision,
                )
            except Exception:
                LOGGER.exception("Auto-Split confirmation claim cleanup failed")
            await self._restore_retryable_confirmation(interaction, str(exc))
            return
        except SelectiveCardStateReviewRequiredError:
            await self._refresh_after_card_state_drift(
                interaction,
                claimed_revision=claimed.revision,
            )
            return
        except Exception as exc:
            log_write_failure(LOGGER, operation="auto_split_add", error=exc)
            try:
                self.sessions.cancel_auto_split_confirmation(
                    self.session_id,
                    claimed.revision,
                )
            except Exception:
                LOGGER.exception("Auto-Split confirmation claim cleanup failed")
            restored = SelectiveAutoSplitConfirmationView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                manual_view_factory=self.manual_view_factory,
                revision=self.revision,
                index=self.index,
            )
            await edit_discord_payload(
                interaction.message.edit,
                restored.current_payload(), display=display_for_request(self.container, self.context),
                view=restored,
            )
            await interaction.followup.send(
                f"Auto-Split add failed before commit. {write_failure_message(exc)}"
            )
            return

        session_finalized = self._retire_terminal_confirmation(
            claimed.revision,
            operation="successful add",
        )
        summary_delivered = True
        try:
            presenter = self.container.get(DiscordMessagePresenter)
            await send_add_cards_summary_with_actions(
                interaction.followup.send,
                presenter=presenter,
                summary=summary,
                container=self.container,
                context=context,
            )
        except Exception:
            summary_delivered = False
            LOGGER.exception("Auto-Split add summary delivery failed after commit")
        await deliver_terminal_status(
            interaction,
            (
                (
                    "Auto-Split cards were saved, but this add-card session "
                    "could not be finalized. Do not retry the write."
                )
                if not session_finalized
                else (
                    "Auto-Split add finished. Summary posted below."
                    if summary_delivered
                    else (
                        "Auto-Split cards were saved, but the summary could not be "
                        "posted. Do not retry the write."
                    )
                )
            ),
            operation="Auto-Split add completion",
        )
        try:
            await asyncio.to_thread(
                AutoSplitReviewCallbackGateway(
                    self.container,
                    context,
                ).record_confirmed,
                claimed.provenance,
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
                active_sense_count=counts.active,
                suspended_sense_count=counts.suspended,
                omitted_sense_count=counts.omitted,
            )
        except Exception:
            LOGGER.exception("Auto-Split confirmation telemetry failed")

    def _retire_terminal_confirmation(
        self,
        revision: int,
        *,
        operation: str,
    ) -> bool:
        """Best-effort confirmation cleanup that cannot suppress user feedback."""

        finalized = True
        try:
            self.sessions.finish_auto_split_confirmation(
                self.session_id,
                revision,
            )
        except Exception:
            finalized = False
            LOGGER.exception(
                "Could not finalize Auto-Split confirmation after %s",
                operation,
            )
        try:
            self.sessions.discard(self.session_id)
        except Exception:
            finalized = False
            LOGGER.exception(
                "Could not discard Auto-Split session after %s",
                operation,
            )
        return finalized

    async def _refresh_after_card_state_drift(
        self,
        interaction: discord.Interaction,
        *,
        claimed_revision: int,
        after_remote_conflict: bool = False,
    ) -> None:
        """Clear stale Auto-Split evidence and return to a refreshed manual view."""

        refresh_revision: int | None = None
        try:
            current, refresh_revision = (
                self.sessions.begin_refresh_after_auto_split_confirmation(
                    self.session_id,
                    claimed_revision,
                )
            )
            context = context_for_interaction(self.context, interaction)
            refreshed = await asyncio.to_thread(
                refresh_card_states_for_request,
                self.container,
                context,
                current.preview,
                bundle_pronunciations=current.bundle_pronunciation_map,
                sense_pronunciations=current.pronunciation_selection_map,
            )
            self.sessions.finish_selection_refresh(
                self.session_id,
                claimed_revision=refresh_revision,
                transition=lambda selection: selection.with_preview(refreshed),
            )
        except (
            AutoSplitReviewNotCurrentError,
            SelectiveAddSelectionNotCurrentError,
            EditSessionNotFound,
        ):
            await deliver_terminal_status(
                interaction,
                "This Auto-Split result changed; use its newest interaction.",
                operation="Auto-Split stale card-state refresh",
            )
            return
        except Exception:
            LOGGER.exception("Could not refresh Auto-Split card state after drift")
            try:
                if refresh_revision is not None:
                    self.sessions.cancel_selection_refresh(
                        self.session_id,
                        claimed_revision=refresh_revision,
                    )
                self.sessions.discard(self.session_id)
            except Exception:
                LOGGER.exception("Could not invalidate a failed Auto-Split refresh")
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted Auto-Split cards did not survive Anki sync, "
                        "and the authoritative preview could not be refreshed."
                        if after_remote_conflict
                        else (
                            "Nothing was saved, but the changed card state could "
                            "not be refreshed."
                        )
                    )
                    + " Run `/addcards` again."
                ),
                operation="Auto-Split card-state refresh failure",
            )
            return
        try:
            await interaction.message.edit(
                content=(
                    (
                        "The attempted Auto-Split cards did not survive Anki sync. "
                        "The manual preview now reflects authoritative Anki state."
                        if after_remote_conflict
                        else "Anki card state changed after review."
                    )
                    + " The stale Auto-Split result was cleared; review the "
                    "refreshed manual selection before saving."
                ),
                embeds=[],
                view=self.manual_view_factory(),
            )
        except Exception:
            LOGGER.exception(
                "Could not render refreshed Auto-Split card state for a manual save"
            )
            try:
                self.sessions.discard(self.session_id)
            except Exception:
                LOGGER.exception(
                    "Could not expire Auto-Split session after redraw failure"
                )
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted Auto-Split cards did not survive Anki sync. "
                        if after_remote_conflict
                        else "Nothing was saved. "
                    )
                    + "The authoritative card state was refreshed and the stale "
                    "Auto-Split result was cleared, but Discord could not show the "
                    "required manual save controls. This session expired; run "
                    "`/addcards` again. Nothing will be retried automatically."
                ),
                operation="Auto-Split refreshed-preview redraw failure",
            )

    async def _restore_retryable_confirmation(
        self,
        interaction: discord.Interaction,
        content: str,
    ) -> None:
        """Best-effort restore after Discord fails before the write starts."""

        try:
            payload = self.current_payload()
            await edit_discord_payload(
                interaction.message.edit,
                DiscordMessagePayload(
                    content=f"{content}\n{payload.content}",
                    embeds=payload.embeds,
                ), display=display_for_request(self.container, self.context),
                view=self,
            )
        except Exception:
            LOGGER.exception("Could not restore retryable Auto-Split confirmation")

    @discord.ui.button(label="Back", style=CardButtonStyle.SECONDARY)
    async def back(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        if self.review.saving:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        view = SelectiveAutoSplitDispositionReviewView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            manual_view_factory=self.manual_view_factory,
            index=self.index,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
        await self._repair_after_edit(
            interaction,
            view.revision,
            index=self.index,
        )

    @discord.ui.button(
        label="Discard & Choose Manually",
        style=CardButtonStyle.SECONDARY,
    )
    async def continue_manually(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self.sessions.clear_auto_split_review(self.session_id, self.revision)
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        view = self.manual_view_factory()
        await interaction.response.edit_message(
            content="Auto-Split review discarded. Select senses manually.",
            embeds=[],
            view=view,
        )
