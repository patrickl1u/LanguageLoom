"""Explicit disposition review and confirmation for Auto-Split rebuilds."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

import asyncio
from dataclasses import replace
import logging

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.interfaces.discord.workflows.selective_add.session import (
    check_session_owner,
)

from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    admission_feedback,
    owned_write_callback,
)
from anki_builder_app.deck_content.models import GeneratedNoteCandidate, UpsertSummary
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    PreWriteSyncBlockedError,
    PreWriteSyncRetryableError,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewEntryPoint,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    selective_option_note_keys,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.edit_callbacks.rebuild import (
    EditRebuildGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.selective_sense import (
    SelectiveSenseCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewNotCurrentError,
    AutoSplitReviewSaveInProgressError,
    DiscordAutoSplitReview,
    EditSessionId,
    EditSessionKindError,
    EditSessionNotFound,
    RebuildSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordSend,
    DiscordMessagePayload,
    DiscordMessagePresenter,
    edit_discord_payload,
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
    retained_auto_split_option_ids,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    RebuildSessionBound,
)

from .loading import RebuildSplitLoadingView
from .navigation_port import RebuildSplitNavigator


LOGGER = logging.getLogger(__name__)


async def _repair_rebuild_auto_split_render(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    sessions: EditSessionService,
    navigator: RebuildSplitNavigator,
    rendered_revision: int | None,
    index: int,
    prefer_confirmation: bool,
) -> None:
    """Replace a stale post-transition render with the latest safe controls."""

    try:
        current = sessions.get(session_id)
    except EditSessionNotFound:
        await interaction.message.edit(
            content="This edit session is no longer active.",
            embeds=[],
            view=None,
        )
        return
    review = current.auto_split_review
    if review is None:
        await interaction.message.edit(
            content="Auto-Split review cleared. Select senses manually.",
            embeds=[],
            view=navigator.sense_selection_view(),
        )
        return
    if review.saving:
        await interaction.message.edit(
            content="Saving Auto-Split rebuild...",
            embeds=[],
            view=RebuildSplitLoadingView(),
        )
        return
    if rendered_revision is not None and review.revision == rendered_revision:
        return
    latest_index = min(max(index, 0), len(review.dispositions) - 1)
    if prefer_confirmation and not any(
        entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        for entry in review.dispositions
    ):
        latest = navigator.auto_split_confirmation_view(index=latest_index)
    else:
        latest = navigator.auto_split_disposition_review_view(index=latest_index)
    await edit_discord_payload(
        interaction.message.edit,
        latest.current_payload(), display=navigator.display(),
        view=latest,
    )


class _RebuildAutoSplitExampleLoader:
    """Load a one-sense replacement without clearing rebuild state."""

    session_id: EditSessionId
    sessions: EditSessionService
    _rebuild_sessions: RebuildSessionService
    navigator: RebuildSplitNavigator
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
        rebuild = source_session.rebuild
        if review is None or review.revision != self.revision or rebuild is None:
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
        preview = rebuild.selection.preview
        option = preview.option_by_id(entry.option_id)
        display = self.navigator.display()
        await edit_discord_payload(
            interaction.response.edit_message,
            DiscordMessagePayload(
                content=(
                    f"Finding alternative examples for Sense {option.sense_index}..."
                )
            ), display=display,
            view=RebuildSplitLoadingView(),
        )
        try:
            examples_by_option = await self.navigator.fetch_examples(
                preview,
                (entry.option_id,),
            )
        except Exception:
            LOGGER.exception("Auto-Split rebuild replacement example lookup failed")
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
                updated = self._rebuild_sessions.publish_auto_split_example_candidates(
                    self.session_id,
                    expected_selection_revision=(
                        source_session.rebuild_selection_revision
                    ),
                    expected_review_revision=review.revision,
                    option_id=entry.option_id,
                    candidates=candidates,
                )
                revision = updated.revision
            else:
                current = self.sessions.get(self.session_id)
                current_review = current.auto_split_review
                if (
                    current.rebuild_selection_revision
                    != source_session.rebuild_selection_revision
                    or current_review is None
                    or current_review.revision != review.revision
                ):
                    raise RebuildSelectionNotCurrentError(
                        "Auto-Split review changed while examples were loading"
                    )
                revision = current_review.revision
        except (
            AutoSplitReviewNotCurrentError,
            AutoSplitReviewSaveInProgressError,
            EditSessionNotFound,
            RebuildSelectionNotCurrentError,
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
            replacement = self.navigator.auto_split_example_replacement_view(
                option_id=entry.option_id,
                index=self.index,
                return_to_confirmation=return_to_confirmation,
            )
            if replacement.revision != revision:
                raise AutoSplitReviewNotCurrentError(
                    "Auto-Split replacement view did not bind the published revision"
                )
            payload = replacement.current_payload()
        except (
            AutoSplitReviewNotCurrentError,
            EditSessionNotFound,
            RebuildSelectionNotCurrentError,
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
        await _repair_rebuild_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            navigator=self.navigator,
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
        await _repair_rebuild_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            navigator=self.navigator,
            rendered_revision=None,
            index=self.index,
            prefer_confirmation=return_to_confirmation,
        )


class RebuildAutoSplitDispositionReviewView(
    _RebuildAutoSplitExampleLoader,
    RebuildSessionBound,
    discord.ui.View,
):
    """Review every matched or unmatched rebuild sense."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
        index: int | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_rebuild_session(session_id, sessions, rebuild_sessions)
        self.navigator = navigator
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
            self.rebuild_selection.selected_examples,
        )
        if available_candidates:
            self.add_item(
                AutoSplitCandidateMenu(
                    available_candidates,
                    selected_example=self.rebuild_selection.selected_examples.get(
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
                    display=navigator.display(),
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
            selected_examples=self.rebuild_selection.selected_examples,
            display=self.navigator.display(),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This edit session is no longer active.",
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
        view = RebuildAutoSplitDispositionReviewView(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self._rebuild_sessions,
            navigator=self.navigator,
            index=self.index,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=self.navigator.display(),
            view=view,
        )
        await self._repair_after_edit(interaction, view.revision)

    async def _show_save_in_progress(self, edit: DiscordSend) -> None:
        await edit(
            content="Saving Auto-Split rebuild...",
            embeds=[],
            view=RebuildSplitLoadingView(),
        )

    async def _repair_after_edit(
        self,
        interaction: discord.Interaction,
        rendered_revision: int,
    ) -> None:
        """Repair a render that lost a race with a newer session transition."""

        try:
            current = self.sessions.get(self.session_id).auto_split_review
        except EditSessionNotFound:
            await interaction.message.edit(
                content="This edit session is no longer active.",
                embeds=[],
                view=None,
            )
            return
        if current is None:
            await interaction.message.edit(
                content="Auto-Split review cleared. Select senses manually.",
                embeds=[],
                view=self.navigator.sense_selection_view(),
            )
            return
        if current.saving:
            await self._show_save_in_progress(interaction.message.edit)
            return
        if current.revision == rendered_revision:
            return
        latest = self.navigator.auto_split_disposition_review_view(
            index=min(self.index, len(current.dispositions) - 1),
        )
        await edit_discord_payload(
            interaction.message.edit,
            latest.current_payload(), display=self.navigator.display(),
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
            updated = self._rebuild_sessions.select_auto_split_review_candidate(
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
            updated = self._rebuild_sessions.set_auto_split_abstention_disposition(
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
            updated = self._rebuild_sessions.set_auto_split_abstention_disposition(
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
        retained_ids = retained_auto_split_option_ids(review)
        if auto_split_disposition_counts(review.dispositions).needs_review:
            await interaction.response.send_message(
                "Choose a candidate, Keep Suspended, or Omit meaning for "
                "every unresolved sense.",
                ephemeral=False,
            )
            return
        if not retained_ids:
            await interaction.response.send_message(
                "Keep at least one sense suspended, or continue manually.",
                ephemeral=False,
            )
            return
        if self.schedule_summary.studied and len(retained_ids) > 1:
            await interaction.response.edit_message(
                content=(
                    "Choose which retained sense keeps the existing Anki schedule."
                ),
                embeds=[],
                view=self.navigator.schedule_selection_view(),
            )
            return
        await self.navigator.load_examples(
            interaction,
            preserve_option_id=retained_ids[0],
        )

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
            self._rebuild_sessions.clear_auto_split_review(
                self.session_id,
                self.review.revision,
            )
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        await interaction.response.edit_message(
            content="Auto-Split review cleared. Select senses manually.",
            embeds=[],
            view=self.navigator.sense_selection_view(),
        )


class RebuildAutoSplitExampleReplacementView(
    RebuildSessionBound,
    discord.ui.View,
):
    """Replace exactly one active rebuild example while retaining its review."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
        option_id: str,
        index: int,
        return_to_confirmation: bool,
    ) -> None:
        super().__init__(timeout=600)
        source = sessions.get(session_id)
        self._bind_rebuild_session(session_id, sessions, rebuild_sessions)
        self.navigator = navigator
        self.option_id = option_id
        self.index = index
        self.return_to_confirmation = return_to_confirmation
        self.source_selection_revision = source.rebuild_selection_revision
        review = source.auto_split_review
        if review is None:
            raise AutoSplitReviewNotCurrentError(
                f"{session_id} Auto-Split replacement is stale"
            )
        self.revision = review.revision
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
        selected = self.rebuild_selection.selected_examples[option_id]
        candidates = replacement_auto_split_example_candidates(
            self.rebuild_selection.examples_by_option.get(option_id, ()),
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
                display=navigator.display(),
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
        selected = self.rebuild_selection.selected_examples[self.option_id]
        return auto_split_example_replacement_payload(
            self.preview,
            self.review,
            option_id=self.option_id,
            current_example=selected,
            candidates=replacement_auto_split_example_candidates(
                self.rebuild_selection.examples_by_option.get(self.option_id, ()),
                selected,
            ),
            display=self.navigator.display(),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This edit session is no longer active.",
                ephemeral=True,
            )
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        review = current.auto_split_review
        if (
            current.rebuild_selection_revision != self.source_selection_revision
            or review is None
            or review.revision != self.revision
        ):
            await interaction.response.send_message(
                "This example picker is stale. Use the latest Auto-Split review.",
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

    def _return_view(self) -> discord.ui.View:
        if self.return_to_confirmation:
            return self.navigator.auto_split_confirmation_view(index=self.index)
        return self.navigator.auto_split_disposition_review_view(index=self.index)

    async def _show_return_view(
        self,
        interaction: discord.Interaction,
        revision: int,
    ) -> None:
        view = self._return_view()
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=self.navigator.display(),
            view=view,
        )
        await _repair_rebuild_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            navigator=self.navigator,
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
            updated = self._rebuild_sessions.select_auto_split_example(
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
            return
        except (AutoSplitReviewNotCurrentError, RebuildSelectionNotCurrentError):
            await interaction.response.send_message(
                "This example picker is stale. Use the latest Auto-Split review.",
                ephemeral=True,
            )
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
            RebuildAutoSplitCustomExampleModal(
                self.session_id,
                sessions=self.sessions,
                rebuild_sessions=self._rebuild_sessions,
                navigator=self.navigator,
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


class RebuildAutoSplitCustomExampleModal(discord.ui.Modal):
    """Apply one revision-bound custom example to an active rebuild sense."""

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
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
        expected_selection_revision: int,
        expected_review_revision: int,
        option_id: str,
        index: int,
        return_to_confirmation: bool,
    ) -> None:
        current = sessions.get(session_id)
        if current.rebuild is None:
            raise EditSessionKindError(f"{session_id} has no rebuild selection")
        option = current.rebuild.selection.preview.option_by_id(option_id)
        super().__init__(title=f"Custom Example — Sense {option.sense_index}")
        self.session_id = session_id
        self.sessions = sessions
        self.rebuild_sessions = rebuild_sessions
        self.navigator = navigator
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
                "This edit session is no longer active.",
                ephemeral=True,
            )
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
            updated = self.rebuild_sessions.set_custom_auto_split_example(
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
            return
        except (AutoSplitReviewNotCurrentError, RebuildSelectionNotCurrentError):
            await interaction.response.send_message(
                "This custom-example form is stale. Use the latest Auto-Split review.",
                ephemeral=True,
            )
            return
        except ValueError:
            await interaction.response.send_message(
                "That example cannot be used for this sense. Enter a different "
                "sentence that is not already used by another card.",
                ephemeral=True,
            )
            return
        if self.return_to_confirmation:
            view = self.navigator.auto_split_confirmation_view(index=self.index)
        else:
            view = self.navigator.auto_split_disposition_review_view(index=self.index)
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=self.navigator.display(),
            view=view,
        )
        await _repair_rebuild_auto_split_render(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            navigator=self.navigator,
            rendered_revision=updated.revision,
            index=self.index,
            prefer_confirmation=self.return_to_confirmation,
        )


class RebuildAutoSplitConfirmationView(
    _RebuildAutoSplitExampleLoader,
    RebuildSessionBound,
    discord.ui.View,
):
    """Require a second, revision-bound confirmation before rebuild writes."""

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
        navigator: RebuildSplitNavigator,
        index: int = 0,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_rebuild_session(session_id, sessions, rebuild_sessions)
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.presenter = presenter
        self.view_factory = view_factory
        self.navigator = navigator
        self.rebuild_service = EditRebuildGateway(
            callback_scope.container,
            callback_scope.context,
        )
        current = sessions.get(session_id).auto_split_review
        if current is None:
            raise AutoSplitReviewNotCurrentError(
                f"{session_id} Auto-Split recommendation is stale"
            )
        self.revision = current.revision
        self.index = index
        if index < 0 or index >= len(current.dispositions):
            raise ValueError("Auto-Split confirmation preview index is out of range")
        self.previous_card.disabled = index == 0
        self.next_card.disabled = index + 1 >= len(current.dispositions)
        self.confirm.disabled = index + 1 < len(current.dispositions)
        if (
            current.dispositions[index].disposition
            is not AutoSplitSenseDisposition.ACTIVE
        ):
            self.remove_item(self.change_example)
        if current.saving:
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
            rebuild=True,
            selected_examples=self.rebuild_selection.selected_examples,
            selected_pronunciations=(
                self.rebuild_selection.pronunciation_selection_map
            ),
            display=self.callback_scope.display(),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This edit session is no longer active.",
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

    def _page_view(self, index: int) -> RebuildAutoSplitConfirmationView:
        return RebuildAutoSplitConfirmationView(
            self.session_id,
            self.edit_message,
            sessions=self.sessions,
            rebuild_sessions=self._rebuild_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
            navigator=self.navigator,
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
            view.current_payload(), display=self.callback_scope.display(),
            view=view,
        )
        await self._repair_after_edit(interaction, view.revision)

    async def _show_save_in_progress(self, edit: DiscordSend) -> None:
        await edit(
            content="Saving Auto-Split rebuild...",
            embeds=[],
            view=RebuildSplitLoadingView(),
        )

    async def _repair_after_edit(
        self,
        interaction: discord.Interaction,
        rendered_revision: int,
    ) -> None:
        try:
            current = self.sessions.get(self.session_id).auto_split_review
        except EditSessionNotFound:
            await interaction.message.edit(
                content="This edit session is no longer active.",
                embeds=[],
                view=None,
            )
            return
        if current is None:
            await interaction.message.edit(
                content="Auto-Split review cleared. Select senses manually.",
                embeds=[],
                view=self.navigator.sense_selection_view(),
            )
            return
        if current.saving:
            await self._show_save_in_progress(interaction.message.edit)
            return
        if current.revision != rendered_revision:
            await _repair_rebuild_auto_split_render(
                interaction,
                session_id=self.session_id,
                sessions=self.sessions,
                navigator=self.navigator,
                rendered_revision=rendered_revision,
                index=min(self.index, len(current.dispositions) - 1),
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
            LOGGER.exception("Could not acknowledge Auto-Split rebuild confirmation")
            await self._restore_retryable_confirmation(
                interaction,
                (
                    "Discord could not acknowledge that confirmation. Nothing was "
                    "saved. Retry Confirm & Save Auto-Split."
                ),
            )
            return
        try:
            display = self.callback_scope.display()
        except Exception:
            await interaction.followup.send(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            current = self.review
            claimed = self._rebuild_sessions.begin_auto_split_confirmation(
                self.session_id,
                current.revision,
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
        counts = auto_split_disposition_counts(claimed.dispositions)
        selection = self.rebuild_selection
        interaction_user_id = getattr(getattr(interaction, "user", None), "id", None)
        confirmation_context = replace(
            self.callback_scope.context,
            user_id=(
                int(interaction_user_id)
                if interaction_user_id is not None
                else self.callback_scope.context.user_id
            ),
            request_id=(
                str(getattr(interaction, "id", "") or "")
                or self.callback_scope.context.request_id
            ),
            operation_name="auto_split_rebuild_confirmation",
            admission_progress=admission_feedback(interaction.followup.send),
            admission_wait_enabled=True,
        )
        selective_sense = SelectiveSenseCallbackGateway(
            self.callback_scope.container,
            confirmation_context,
        )
        try:
            await interaction.message.edit(
                content=(
                    f"Rebuilding {counts.active} active, {counts.suspended} "
                    f"suspended, and omitting {counts.omitted} sense(s)."
                ),
                embeds=[],
                view=RebuildSplitLoadingView(),
            )
        except Exception as exc:
            log_write_failure(LOGGER, operation="auto_split_rebuild", error=exc)
            try:
                self._rebuild_sessions.cancel_auto_split_confirmation(
                    self.session_id,
                    claimed.revision,
                )
            except Exception:
                LOGGER.exception("Auto-Split confirmation claim cleanup failed")
            LOGGER.exception("Could not show Auto-Split rebuild progress")
            await self._restore_retryable_confirmation(
                interaction,
                "Nothing was saved. Review the cards and retry Confirm & Save "
                "Auto-Split.",
            )
            return
        try:
            summary = await self.callback_scope.container.get(
                MutationExecutor
            ).run(
                self.user_id,
                selective_sense.migrate_unsplit_auto_split_selection,
                self.state,
                self.preview,
                selection.selected_examples,
                dispositions=claimed.dispositions,
                preserve_option_id=claimed.preserve_option_id,
                user_id=self.user_id,
                guild_id=self.guild_id,
                sense_pronunciations=selection.pronunciation_selection_map,
            )
        except MutationRecoveryRequiredError:
            self._rebuild_sessions.finish_auto_split_confirmation(
                self.session_id,
                claimed.revision,
            )
            self._rebuild_sessions.clear_selection(self.session_id)
            await interaction.message.edit(
                content=(
                    "Auto-Split stopped because this rebuild requires recovery. "
                    "Do not retry this confirmation; ask an operator to inspect "
                    "the recorded mutation."
                ),
                embeds=[],
                view=None,
            )
            return
        except PreWriteSyncBlockedError as exc:
            self._rebuild_sessions.finish_auto_split_confirmation(
                self.session_id,
                claimed.revision,
            )
            self._rebuild_sessions.clear_selection(self.session_id)
            await interaction.message.edit(
                content=str(exc),
                embeds=[],
                view=None,
            )
            return
        except PreWriteSyncRetryableError as exc:
            try:
                self._rebuild_sessions.cancel_auto_split_confirmation(
                    self.session_id,
                    claimed.revision,
                )
            except Exception:
                LOGGER.exception("Auto-Split confirmation claim cleanup failed")
            await self._restore_retryable_confirmation(interaction, str(exc))
            return
        except Exception as exc:
            log_write_failure(LOGGER, operation="auto_split_rebuild", error=exc)
            try:
                self._rebuild_sessions.cancel_auto_split_confirmation(
                    self.session_id,
                    claimed.revision,
                )
            except Exception:
                LOGGER.exception("Auto-Split confirmation claim cleanup failed")
            restored = self._page_view(self.index)
            await edit_discord_payload(
                interaction.message.edit,
                restored.current_payload(), display=display,
                view=restored,
            )
            await interaction.followup.send(
                f"Auto-Split rebuild failed before commit. {write_failure_message(exc)}"
            )
            return

        try:
            self._update_preserved_state(summary, claimed.preserve_option_id)
        except Exception:
            LOGGER.exception("Auto-Split rebuild session refresh failed after commit")
        self._rebuild_sessions.finish_auto_split_confirmation(
            self.session_id,
            claimed.revision,
        )
        self._rebuild_sessions.clear_selection(self.session_id)
        try:
            protected_paths = tuple(
                asset.path
                for candidate in summary.candidates
                for asset in getattr(candidate, "media", ())
            )
            await asyncio.to_thread(
                self.rebuild_service.delete_replaced_note_audio,
                self.state,
                protected_paths=protected_paths,
            )
        except Exception:
            LOGGER.exception(
                "Replaced-note media cleanup failed after Auto-Split commit"
            )
        summary_delivered = True
        try:
            await send_mutation_payload(
                interaction.followup.send,
                self.presenter.add_cards_summary(summary), display=display,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=summary.mutation,
            )
        except Exception:
            summary_delivered = False
            LOGGER.exception("Auto-Split rebuild summary delivery failed after commit")
        try:
            await interaction.message.edit(
                content=(
                    "Auto-Split rebuild finished. Summary posted below."
                    if summary_delivered
                    else (
                        "Auto-Split rebuild finished, but the summary could not "
                        "be posted."
                    )
                ),
                embeds=[],
                view=None,
            )
        except Exception:
            LOGGER.exception(
                "Auto-Split rebuild completion message failed after commit"
            )
        try:
            await self._refresh_edit_message()
        except Exception:
            LOGGER.exception("Auto-Split edit-card refresh failed after commit")
        try:
            await asyncio.to_thread(
                self.navigator.record_auto_split_confirmed,
                claimed.provenance,
                entrypoint=AutoSplitReviewEntryPoint.REBUILD_CARD,
                active_sense_count=counts.active,
                suspended_sense_count=counts.suspended,
                omitted_sense_count=counts.omitted,
            )
        except Exception:
            LOGGER.exception("Auto-Split confirmation telemetry failed")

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
                ), display=self.callback_scope.display(),
                view=self,
            )
        except Exception:
            LOGGER.exception(
                "Could not restore retryable Auto-Split rebuild confirmation"
            )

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
        view = self.navigator.auto_split_disposition_review_view(index=self.index)
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=self.callback_scope.display(),
            view=view,
        )
        await self._repair_after_edit(interaction, view.revision)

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
            self._rebuild_sessions.clear_auto_split_review(
                self.session_id,
                self.review.revision,
            )
        except AutoSplitReviewSaveInProgressError:
            await self._show_save_in_progress(
                interaction.response.edit_message,
            )
            return
        await interaction.response.edit_message(
            content="Auto-Split review cleared. Select senses manually.",
            embeds=[],
            view=self.navigator.sense_selection_view(),
        )

    def _update_preserved_state(
        self,
        summary: UpsertSummary,
        preserve_option_id: str,
    ) -> None:
        option = self.preview.option_by_id(preserve_option_id)
        _base_key, preserve_key = selective_option_note_keys(
            option,
            validated_option_pronunciation(
                option,
                self.rebuild_selection.pronunciation_selection_map.get(
                    option.option_id
                ),
            ),
        )
        for candidate in summary.candidates:
            if (
                isinstance(candidate, GeneratedNoteCandidate)
                and candidate.note_key == preserve_key
            ):
                self.state.note_key = candidate.note_key
                self.state.fields.update(candidate.fields)
                return

    async def _refresh_edit_message(self) -> None:
        try:
            await refresh_edit_card_message(
                self.edit_message.edit,
                self.session_id,
                self.sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=self.view_factory,
            )
        except Exception:
            pass
