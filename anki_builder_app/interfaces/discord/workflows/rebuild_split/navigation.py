"""Concrete navigation composition for split-rebuild Discord stages."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Callable
from dataclasses import dataclass, replace

import discord
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor

from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitExposurePolicy,
    AutoSplitReviewEntryPoint,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
)
from anki_builder_app.interfaces.discord.edit_callbacks.auto_split_review import (
    AutoSplitReviewCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.selective_sense import (
    SelectiveSenseCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewNotCurrentError,
    AutoSplitReviewSaveInProgressError,
    EditSessionId,
    EditSessionKindError,
    EditSessionNotFound,
    RebuildSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload,
    DiscordMessagePresenter,
    DiscordSend,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
)

from .examples import (
    RebuildSplitExampleSelectionView,
    send_rebuild_split_example_selection,
)
from .auto_split_review import (
    RebuildAutoSplitConfirmationView,
    RebuildAutoSplitDispositionReviewView,
    RebuildAutoSplitExampleReplacementView,
)
from .modals import (
    RebuildCustomDefinitionModal,
    RebuildCustomExampleModal,
)
from .pronunciation import RebuildSensePronunciationMenu
from .loading import RebuildSplitLoadingView
from .presentation import rebuild_example_selection_payload
from .schedule import RebuildScheduleSelectionView
from .sense_selection import RebuildSplitSenseSelectionView


@dataclass(frozen=True, slots=True)
class DefaultRebuildSplitNavigator:
    """Bind one rebuild session's dependencies to all stage factories."""

    session_id: EditSessionId
    edit_message: discord.Message
    sessions: EditSessionService
    rebuild_sessions: RebuildSessionService
    callback_scope: DiscordEditCallbackScope
    presenter: DiscordMessagePresenter
    view_factory: EditCardViewFactory

    def display(self) -> ChineseDisplayFormatter:
        return self.callback_scope.display()

    def auto_split_decision(
        self,
        preview: SelectiveAddPreview,
    ) -> AutoSplitExposureDecision:
        exposure = self.callback_scope.container.get(AutoSplitExposurePolicy)
        return exposure.decision(
            preview,
            user_id=self.callback_scope.context.user_id,
            entrypoint=AutoSplitReviewEntryPoint.REBUILD_CARD,
        )

    async def propose_auto_split(
        self,
        preview: SelectiveAddPreview,
        *,
        progress: Callable[[object], None] | None = None,
    ) -> AutoSplitReviewResult:
        context = replace(
            self.callback_scope.context,
            operation_name="auto_split_rebuild_review",
        )
        gateway = AutoSplitReviewCallbackGateway(
            self.callback_scope.container,
            context,
        )
        return await self.callback_scope.container.get(ProviderExecutor).run(
            context.user_id,
            gateway.propose,
            preview,
            entrypoint=AutoSplitReviewEntryPoint.REBUILD_CARD,
            progress=progress,
        )

    async def fetch_examples(
        self,
        preview: SelectiveAddPreview,
        option_ids: tuple[str, ...],
    ) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
        gateway = SelectiveSenseCallbackGateway(
            self.callback_scope.container,
            self.callback_scope.context,
        )
        return await self.callback_scope.container.get(LookupExecutor).run(
            self.callback_scope.context.user_id,
            gateway.fetch_split_examples, preview, option_ids,
        )

    def record_auto_split_confirmed(
        self,
        provenance: AutoSplitReviewProvenance,
        *,
        entrypoint: AutoSplitReviewEntryPoint,
        active_sense_count: int,
        suspended_sense_count: int,
        omitted_sense_count: int,
    ) -> None:
        AutoSplitReviewCallbackGateway(
            self.callback_scope.container,
            self.callback_scope.context,
        ).record_confirmed(
            provenance,
            entrypoint=entrypoint,
            active_sense_count=active_sense_count,
            suspended_sense_count=suspended_sense_count,
            omitted_sense_count=omitted_sense_count,
        )

    def sense_selection_view(self) -> RebuildSplitSenseSelectionView:
        return RebuildSplitSenseSelectionView(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            navigator=self,
        )

    def schedule_selection_view(self) -> discord.ui.View:
        return RebuildScheduleSelectionView(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            navigator=self,
        )

    def example_selection_view(self) -> discord.ui.View:
        return RebuildSplitExampleSelectionView(
            self.session_id,
            self.edit_message,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
            navigator=self,
        )

    def auto_split_disposition_review_view(
        self,
        *,
        index: int | None = None,
    ) -> RebuildAutoSplitDispositionReviewView:
        return RebuildAutoSplitDispositionReviewView(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            navigator=self,
            index=index,
        )

    def auto_split_confirmation_view(
        self,
        *,
        index: int = 0,
    ) -> RebuildAutoSplitConfirmationView:
        return RebuildAutoSplitConfirmationView(
            self.session_id,
            self.edit_message,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
            navigator=self,
            index=index,
        )

    def auto_split_example_replacement_view(
        self,
        *,
        option_id: str,
        index: int,
        return_to_confirmation: bool,
    ) -> RebuildAutoSplitExampleReplacementView:
        return RebuildAutoSplitExampleReplacementView(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            navigator=self,
            option_id=option_id,
            index=index,
            return_to_confirmation=return_to_confirmation,
        )

    def pronunciation_menu(self) -> discord.ui.Select:
        return RebuildSensePronunciationMenu(
            self.session_id,
            rebuild_sessions=self.rebuild_sessions,
            callback_scope=self.callback_scope,
            navigator=self,
        )

    def custom_example_modal(self) -> discord.ui.Modal:
        return RebuildCustomExampleModal(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            navigator=self,
        )

    def custom_definition_modal(
        self,
        *,
        default_definition: str,
        default_source: str,
    ) -> discord.ui.Modal:
        return RebuildCustomDefinitionModal(
            self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            navigator=self,
            default_definition=default_definition,
            default_source=default_source,
        )

    async def select_schedule_owner(
        self,
        interaction: discord.Interaction,
        *,
        preserve_option_id: str,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> None:
        """Apply one exact schedule choice and recover to the latest safe stage."""

        try:
            source = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await self._restore_latest_schedule_stage(
                interaction.response.edit_message,
                notice="This rebuild session is no longer active.",
            )
            return
        if (
            source.rebuild is None
            or source.rebuild_selection_revision != expected_selection_revision
            or source.auto_split_review_revision != expected_review_revision
        ):
            await self._restore_latest_schedule_stage(
                interaction.response.edit_message,
                notice=(
                    "The rebuild changed before that schedule choice was applied. "
                    "The latest controls are shown below."
                ),
            )
            return
        review = source.auto_split_review
        if review is None:
            await self.load_examples(
                interaction,
                preserve_option_id=preserve_option_id,
            )
            return
        try:
            updated = self.rebuild_sessions.set_auto_split_preserve_option(
                self.session_id,
                expected_selection_revision=expected_selection_revision,
                expected_review_revision=expected_review_revision,
                option_id=preserve_option_id,
            )
            view = self.auto_split_confirmation_view()
            payload = view.current_payload()
        except (
            AutoSplitReviewNotCurrentError,
            AutoSplitReviewSaveInProgressError,
            EditSessionKindError,
            EditSessionNotFound,
            RebuildSelectionNotCurrentError,
            ValueError,
        ):
            await self._restore_latest_schedule_stage(
                interaction.response.edit_message,
                notice=(
                    "That schedule choice is no longer available. The latest "
                    "controls are shown below."
                ),
            )
            return
        await edit_discord_payload(
            interaction.response.edit_message,
            payload, display=self.callback_scope.display(),
            view=view,
        )
        await self._repair_schedule_confirmation(
            interaction,
            rendered_selection_revision=expected_selection_revision,
            rendered_review_revision=updated.revision,
        )

    async def _repair_schedule_confirmation(
        self,
        interaction: discord.Interaction,
        *,
        rendered_selection_revision: int,
        rendered_review_revision: int,
    ) -> None:
        """Replace an older confirmation if its schedule edit lost a race."""

        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            current = None
        if (
            current is not None
            and current.rebuild is not None
            and current.rebuild_selection_revision == rendered_selection_revision
            and current.auto_split_review_revision == rendered_review_revision
        ):
            return
        await self._restore_latest_schedule_stage(
            interaction.message.edit,
            notice=(
                "The rebuild changed while the schedule confirmation was opening. "
                "The latest controls are shown below."
            ),
        )

    async def _restore_latest_schedule_stage(
        self,
        edit: DiscordSend,
        *,
        notice: str,
    ) -> None:
        """Render the latest usable Rebuild controls after a stale schedule action."""

        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await edit(content=notice, embeds=[], view=None)
            return
        rebuild = current.rebuild
        if rebuild is None:
            await edit(
                content="This rebuild session is no longer active.",
                embeds=[],
                view=None,
            )
            return
        review = current.auto_split_review
        if review is not None and review.saving:
            await edit(
                content=f"{notice}\nSaving Auto-Split rebuild...",
                embeds=[],
                view=RebuildSplitLoadingView(),
            )
            return
        display = self.callback_scope.display()
        if review is not None:
            has_unresolved = any(
                entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
                for entry in review.dispositions
            )
            if review.preserve_option_id and not has_unresolved:
                view = self.auto_split_confirmation_view()
            else:
                view = self.auto_split_disposition_review_view()
            payload = view.current_payload()
            await edit_discord_payload(
                edit,
                DiscordMessagePayload(
                    content=f"{notice}\n{payload.content}",
                    embeds=payload.embeds,
                ), display=display,
                view=view,
            )
            return
        selection = rebuild.selection
        if selection.preserve_option_id:
            view = self.example_selection_view()
            payload = rebuild_example_selection_payload(selection, display=display)
            await edit_discord_payload(
                edit,
                DiscordMessagePayload(
                    content=f"{notice}\n{payload.content}",
                    embeds=payload.embeds,
                ), display=display,
                view=view,
            )
            return
        view = self.sense_selection_view()
        await edit(
            content=notice,
            embeds=[],
            view=view,
        )

    async def load_examples(
        self,
        interaction: discord.Interaction,
        *,
        preserve_option_id: str,
    ) -> None:
        session = self.sessions.get(self.session_id)
        review = session.auto_split_review
        if review is not None:
            self.rebuild_sessions.set_auto_split_preserve_option(
                self.session_id,
                expected_selection_revision=(
                    session.rebuild_selection_revision
                ),
                expected_review_revision=review.revision,
                option_id=preserve_option_id,
            )
            view = self.auto_split_confirmation_view()
            await edit_discord_payload(
                interaction.response.edit_message,
                view.current_payload(), display=self.callback_scope.display(),
                view=view,
            )
            return
        await send_rebuild_split_example_selection(
            interaction,
            session_id=self.session_id,
            sessions=self.sessions,
            rebuild_sessions=self.rebuild_sessions,
            preserve_option_id=preserve_option_id,
            callback_scope=self.callback_scope,
            navigator=self,
        )
