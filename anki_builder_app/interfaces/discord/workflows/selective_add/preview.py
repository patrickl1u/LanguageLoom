"""Initial preview and unsplit-add stage."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

import asyncio
import logging
import io
from functools import partial
from enum import StrEnum
from dataclasses import replace

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.concurrency.execution import MutationExecutor
from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleSelection, unsplit_example_targets

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    admission_feedback,
    owned_write_callback,
)
from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    RemoteMutationStateConflictError,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateReviewRequiredError,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SplitEligibilityCode,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewSaveInProgressError,
    EditSessionNotFound,
    EditSessionId,
    SelectiveAddRefreshInProgressError,
    SelectiveAddSaveInProgressError,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
    DiscordMessagePayload,
    DiscordSend,
    edit_discord_payload,
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.add_card_undo import (
    send_add_cards_summary_with_actions,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.evidence import (
    definition_override_for_bundle,
    preview_default_definition_override,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    selective_bundle_requires_edit,
    selective_custom_definition_bundle_indices,
    selective_unsplit_requires_recreate,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    preview_control_names, preview_control_policy,
    selective_definition_lookup_loading_payload,
    selective_preview_payload_with_pronunciations,
    selective_unsplit_add_loading_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.pronunciation import (
    ambiguous_bundle_indices,
)
from .requests import (
    fetch_unsplit_examples_for_request,
    save_reviewed_unsplit_for_request,
    context_for_interaction,
    lookup_definition_for_request,
    refresh_card_states_for_request,
    upsert_definition_lookup_for_request,
    upsert_definition_override_for_request,
    upsert_unsplit_for_request,
)
from ..example_translations import ExampleTranslations
from ..selective_add_presentation.unsplit_review import (
    REVIEW_PAGE_SIZE, clip, full_text_payload, review_payload,
)
from .unsplit_examples import UnsplitExampleSelectionView
from .session import (
    SelectiveAddLoadingView,
    SelectiveSessionBound,
    check_session_owner,
    deliver_terminal_status,
)

from .definition import (
    MAX_CUSTOM_DEFINITION_FAMILIES,
    SelectiveDefinitionFamilyView,
    SelectivePreviewDefinitionModal,
)
from .pronunciation import BundlePronunciationMenu
from .sense_selection import SenseSelectionView
from .auto_split_start import SelectiveAutoSplitStarter
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
    AutoSplitReviewEntryPoint,
)
from .sound_suggestions import InlineSoundSuggestions, needs_sound_suggestions
from .card_status import PreviewCardStatus, SelectivePreviewTasks
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveCardStatus


LOGGER = logging.getLogger(__name__)


class SelectivePreviewMode(StrEnum):
    STANDARD = "standard"
    UNSPLIT = "unsplit"
    OPTIONS = "options"


class SelectiveAddPreviewView(SelectiveSessionBound, discord.ui.View):
    """First-step view for unsplit or selective split add."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        pronunciation_page: int = 0,
        automatic_card_status: bool = True,
        mode: SelectivePreviewMode = SelectivePreviewMode.STANDARD,
        review_page: int = 0,
        review_card_index: int | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_selective_session(session_id, sessions)
        source_session = sessions.get(session_id)
        self.context = replace(
            context,
            user_id=source_session.user_id,
            guild_id=source_session.guild_id,
            profile_id=source_session.profile_id,
        )
        self.container = container
        self.mode = mode
        self.review_page = max(0, review_page)
        self.review_card_index = review_card_index
        self.full_text_button: discord.ui.Button | None = None
        controls = {
            "add_unsplit": self.add_unsplit, "choose_senses": self.choose_senses,
            "more_options": self.more_options, "lookup_definition": self.lookup_definition,
            "custom_definition": self.custom_definition, "cancel": self.cancel,
        }
        self.clear_items()
        for name in preview_control_names(mode):
            control = controls[name]
            control.row = 0
            self.add_item(control)
        if mode is not SelectivePreviewMode.STANDARD:
            back = discord.ui.Button(label="Back to card choices", style=CardButtonStyle.SECONDARY, row=0)
            back.callback = self.back_to_choices
            self.add_item(back)
        if mode is SelectivePreviewMode.UNSPLIT:
            change = discord.ui.Button(label="Change example", style=CardButtonStyle.SECONDARY, row=0)
            change.callback = self.change_review_example
            self.add_item(change)
            draft = source_session.unsplit_examples
            count = len(draft.targets) if draft is not None else 0
            self.review_page = min(self.review_page, max(0, (count - 1) // REVIEW_PAGE_SIZE))
            start = self.review_page * REVIEW_PAGE_SIZE
            end = min(start + REVIEW_PAGE_SIZE, count)
            if self.review_card_index is None or not start <= self.review_card_index < end:
                self.review_card_index = start
            if count > REVIEW_PAGE_SIZE:
                for label, offset, disabled in (
                    ("Previous cards", -1, self.review_page == 0),
                    ("Next cards", 1, end >= count),
                ):
                    navigation = discord.ui.Button(label=label, style=CardButtonStyle.SECONDARY, row=1, disabled=disabled)
                    navigation.callback = partial(self.change_review_page, offset=offset)
                    self.add_item(navigation)
            self.full_text_button = discord.ui.Button(
                label="Full text", style=CardButtonStyle.SECONDARY, row=1,
                disabled=draft is None or not draft.matches(source_session.selection.preview),
            )
            self.full_text_button.callback = self.show_review_full_text
            self.add_item(self.full_text_button)
            if count > 1 and draft is not None:
                display = display_for_request(container, self.context)
                menu = discord.ui.Select(
                    placeholder="Choose a card to inspect or change", row=2,
                    options=[discord.SelectOption(
                        label=clip(f"Card {index + 1} · {display.text(draft.targets[index].pos_label)}", 100),
                        description=clip(display.text("; ".join(draft.targets[index].definitions)), 100) or None,
                        value=str(index), default=index == self.review_card_index,
                    ) for index in range(start, end)],
                )

                async def select_card(interaction: discord.Interaction) -> None:
                    if not await self.interaction_check(interaction):
                        return
                    index = int(menu.values[0])
                    if not start <= index < end:
                        await interaction.response.send_message("Choose a card on this page.", ephemeral=True)
                        return
                    await self.replace_review(interaction, page=self.review_page, index=index)

                menu.callback = select_card
                self.add_item(menu)
        self.source_selection_revision = source_session.selection_revision
        self.source_review_revision = source_session.auto_split_review_revision
        self.presented_preview = source_session.selection.preview
        self.publication_lock = asyncio.Lock()
        self.review_english_task: asyncio.Task[None] | None = None
        self.review_english_active = True
        self.review_english_settled = False
        self.card_status = PreviewCardStatus(self, automatic=automatic_card_status)
        preview = source_session.selection.preview
        chinese = preview.language_pack_id == "chinese"
        self.auto_split_exposure = container.get(AutoSplitExposurePolicy).decision(
            preview,
            user_id=source_session.user_id,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )
        self.auto_split_primary = (
            mode is SelectivePreviewMode.STANDARD
            and self.auto_split_exposure.enabled
            and not preview.card_state_snapshot.family_conflicts
        )
        if self.auto_split_primary:
            auto_controls = tuple(self.children)
            self.clear_items()
            auto_split = discord.ui.Button(
                label="Auto-Split", style=CardButtonStyle.FORWARD, row=0,
            )
            auto_split.callback = self.start_auto_split
            self.add_item(auto_split)
            for control in auto_controls:
                self.add_item(control)
            self.add_unsplit.style = CardButtonStyle.SECONDARY
        self.pronunciation_page = max(0, pronunciation_page)
        preview_view_factory = partial(
            SelectiveAddPreviewView,
            session_id,
            sessions=sessions,
            container=container,
            context=self.context,
            pronunciation_page=self.pronunciation_page,
            mode=self.mode,
            review_page=self.review_page,
            review_card_index=self.review_card_index,
        )
        # Sound replacement is a fresh word journey, not continuation of this
        # word's pronunciation page (the replacement may have fewer bundles).
        self.preview_view_factory = partial(preview_view_factory, pronunciation_page=0)
        self.status_view_factory = preview_view_factory
        self.sound_suggestions = (
            InlineSoundSuggestions(
                session_id,
                sessions=sessions,
                container=container,
                context=self.context,
                view=self,
                preview_view_factory=self.preview_view_factory,
                publication_lock=self.publication_lock,
            )
            if needs_sound_suggestions(preview)
            else None
        )
        alternate_patch = (
            preview.split_eligibility_code
            is SplitEligibilityCode.ALTERNATE_FORM_PATCH
        )
        supports_bundle_pronunciation = (
            mode is not SelectivePreviewMode.UNSPLIT
            and not alternate_patch
            and not preview.needs_definition_lookup
            and preview.definition_lookup is None
            and preview.definition_override is None
        )
        ambiguous_bundles = (
            ambiguous_bundle_indices(preview)
            if supports_bundle_pronunciation
            else ()
        )
        page_size = 3 if chinese and len(ambiguous_bundles) > 4 else 4
        if chinese or len(ambiguous_bundles) <= 4:
            for row, bundle_index in enumerate(
                ambiguous_bundles[self.pronunciation_page * page_size:(self.pronunciation_page + 1) * page_size],
                start=1,
            ):
                self.add_item(
                    BundlePronunciationMenu(
                        session_id,
                        bundle_index,
                        row=row,
                        sessions=sessions,
                        container=container,
                        context=self.context,
                        preview_view_factory=preview_view_factory,
                    )
                )
        else:
            self.add_unsplit.disabled = True
        if chinese:
            if len(ambiguous_bundles) > page_size:
                pages = (len(ambiguous_bundles) + page_size - 1) // page_size
                for label, offset, disabled in (
                    ("Previous readings", -1, self.pronunciation_page == 0),
                    (
                        f"Next readings · {self.pronunciation_page + 1}/{pages}",
                        1,
                        self.pronunciation_page + 1 >= pages,
                    ),
                ):
                    control = discord.ui.Button(label=label, row=4, disabled=disabled)

                    async def navigate(interaction: discord.Interaction, offset: int = offset) -> None:
                        if not await self.interaction_check(interaction):
                            return
                        current = sessions.get(session_id)
                        sessions.cancel_card_state_read(
                            session_id, card_state_revision=current.card_state_revision,
                        )
                        replacement = SelectiveAddPreviewView(
                            session_id, sessions=sessions, container=container,
                            context=self.context, pronunciation_page=self.pronunciation_page + offset, mode=self.mode,
                        )
                        display = display_for_request(self.container, self.context)
                        await edit_discord_payload(
                            interaction.response.edit_message,
                            replacement.current_payload(), display=display,
                            view=replacement,
                        )
                        self.stop()
                    control.callback = navigate
                    self.add_item(control)
        draft = source_session.unsplit_examples
        policy = preview_control_policy(
            preview, mode=mode, ambiguous_count=len(ambiguous_bundles),
            draft_ready=draft is not None and draft.complete and draft.matches(preview),
            max_definition_families=MAX_CUSTOM_DEFINITION_FAMILIES,
        )
        self.add_unsplit.label = policy.unsplit_label
        self.add_unsplit.disabled = policy.unsplit_disabled
        if policy.save_action:
            self.add_unsplit.style = CardButtonStyle.SAVE
        self.lookup_definition.label = policy.lookup_label
        self.lookup_definition.disabled = policy.lookup_disabled
        self.custom_definition.disabled = policy.custom_disabled
        self.choose_senses.disabled = policy.split_disabled
        self.more_options.label = policy.options_label
        if source_session.saving or source_session.refreshing:
            for child in self.children:
                child.disabled = True
        if preview.card_state_snapshot.status is SelectiveCardStatus.UNAVAILABLE:
            # Reuse a disabled action's slot: four pronunciation rows or a
            # full-width sound menu must not compete with a sixth action.
            if sum(child.width for child in self.children if child.row == 0) >= 5:
                for child in tuple(self.children):
                    if isinstance(child, discord.ui.Button) and child.label == "Auto-Split":
                        self.remove_item(child)
                        break
            retry = discord.ui.Button(label="Retry Card Status", style=CardButtonStyle.SECONDARY, row=0)

            async def retry_status(interaction: discord.Interaction) -> None:
                if not await self.interaction_check(interaction):
                    return
                await interaction.response.defer()
                retry.disabled = True
                self.card_status = PreviewCardStatus(self, automatic=False)
                display = display_for_request(self.container, self.context)
                payload = self.current_payload()
                if self.sound_suggestions:
                    payload = self.sound_suggestions.decorate_payload(payload)
                try:
                    await edit_discord_payload(
                        interaction.message.edit,
                        payload, display=display, view=self,
                    )
                except BaseException:
                    retry.disabled = False
                    raise
                self.card_status.start()

            retry.callback = retry_status
            self.add_item(retry)

    def current_payload(self) -> DiscordMessagePayload:
        """Keep the preview's guidance aligned with its offered action."""

        display = display_for_request(self.container, self.context)
        if self.mode is SelectivePreviewMode.UNSPLIT:
            session = self.sessions.get(self.session_id)
            draft = session.unsplit_examples
            if draft is not None and draft.matches(self.preview):
                return review_payload(
                    self.preview, draft, session.example_translations, display,
                    self.selection.bundle_pronunciation_map, page=self.review_page,
                    selected_index=self.review_card_index or 0,
                    translations_settled=self.review_english_settled,
                )
        payload = selective_preview_payload_with_pronunciations(
            self.preview, self.selection.bundle_pronunciation_map,
            display=display, auto_split=self.auto_split_primary,
        )
        if self.mode is SelectivePreviewMode.UNSPLIT:
            return replace(payload, content="This review changed. Return to card choices before saving.")
        profile_label = f"{self.preview.language_pack_id.title()} · {self.preview.example_difficulty.title()}"
        guidance = ("Add or edit a definition, then return to card choices." if self.mode is SelectivePreviewMode.OPTIONS else
                    ("Keep meanings together and review a suggested example, or split them into separate cards."
                     if self.automatic_unsplit_example else
                     "Keep meanings together on a card, or split them into separate cards. You will choose examples before saving."))
        return replace(payload, content=guidance, embeds=(replace(payload.embeds[0], footer=profile_label),))

    def manual_view(self) -> SenseSelectionView:
        """Offer explicit manual routes without reinstating the nested starter."""

        standard = partial(
            SelectiveAddPreviewView, self.session_id, sessions=self.sessions,
            container=self.container, context=self.context,
        )
        return SenseSelectionView(
            self.session_id, sessions=self.sessions, container=self.container,
            context=self.context, preview_view_factory=standard,
            unsplit_view_factory=None,
        )

    async def change_review_page(self, interaction: discord.Interaction, *, offset: int) -> None:
        if not await self.interaction_check(interaction):
            return
        await self.replace_review(interaction, page=self.review_page + offset)

    async def replace_review(
        self, interaction: discord.Interaction, *, page: int, index: int | None = None,
    ) -> None:
        view = SelectiveAddPreviewView(
            self.session_id, sessions=self.sessions, container=self.container,
            context=self.context, mode=self.mode, review_page=page, review_card_index=index,
        )
        await edit_discord_payload(interaction.response.edit_message, view.current_payload(), view=view)
        self.stop()

    async def change_review_example(self, interaction: discord.Interaction) -> None:
        await self.open_unsplit_examples(interaction, card_index=self.review_card_index)

    async def show_review_full_text(self, interaction: discord.Interaction) -> None:
        if not await self.check_current(interaction):
            return
        session = self.sessions.get(self.session_id)
        draft = session.unsplit_examples
        if draft is None or not draft.matches(self.presented_preview):
            await interaction.response.send_message("This review changed. Use the current controls.", ephemeral=True)
            return
        payload, text = full_text_payload(
            self.preview, draft, self.review_card_index or 0,
            session.example_translations, display_for_request(self.container, self.context),
            translations_settled=self.review_english_settled,
        )
        if text is None:
            await send_discord_payload(interaction.response.send_message, payload, ephemeral=True)
        else:
            attachment = discord.File(io.BytesIO(text.encode("utf-8")), filename="card-example.txt")
            try:
                await send_discord_payload(interaction.response.send_message, payload, files=[attachment], ephemeral=True)
            finally:
                attachment.close()
                attachment.fp.close()

    async def back_to_choices(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        draft = self.sessions.get(self.session_id).unsplit_examples
        if self.automatic_unsplit_example and draft is not None and draft.matches(self.preview):
            self.sessions.update_unsplit(
                self.session_id, expected_revision=self.source_selection_revision,
                transition=lambda _: draft,
            )
        else:
            self.sessions.update_if_current(self.session_id, self.source_selection_revision,
                self.source_review_revision, lambda selection: selection.with_restructured_preview(selection.preview))
        view = SelectiveAddPreviewView(self.session_id, sessions=self.sessions, container=self.container, context=self.context)
        await edit_discord_payload(interaction.response.edit_message, view.current_payload(), view=view)
        self.stop()

    def example_view(self) -> UnsplitExampleSelectionView:
        standard = partial(SelectiveAddPreviewView, self.session_id, sessions=self.sessions,
                           container=self.container, context=self.context)
        return UnsplitExampleSelectionView(self.session_id, sessions=self.sessions, container=self.container,
            context=self.context, review_factory=self.example_review_view, back_factory=standard)

    def example_review_view(self) -> SelectiveAddPreviewView:
        draft = self.sessions.get(self.session_id).unsplit_examples
        index = draft.index if draft is not None else 0
        return SelectiveAddPreviewView(
            self.session_id, sessions=self.sessions, container=self.container,
            context=self.context, mode=SelectivePreviewMode.UNSPLIT,
            review_page=index // REVIEW_PAGE_SIZE, review_card_index=index,
        )

    @property
    def automatic_unsplit_example(self) -> bool:
        return (self.preview.language_pack_id == "chinese"
                and self.preview.example_difficulty == "beginner")

    def unsplit_destination(
        self, *, suggest: bool,
    ) -> SelectiveAddPreviewView | UnsplitExampleSelectionView:
        draft = self.sessions.get(self.session_id).unsplit_examples
        if suggest and draft is not None and draft.complete:
            return SelectiveAddPreviewView(
                self.session_id, sessions=self.sessions, container=self.container,
                context=self.context, mode=SelectivePreviewMode.UNSPLIT,
            )
        return self.example_view()

    async def open_unsplit_examples(
        self, interaction: discord.Interaction, *, suggest: bool = False, card_index: int | None = None,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        current = self.sessions.get(self.session_id)
        saved_draft = current.unsplit_examples
        if saved_draft is not None and saved_draft.matches(self.preview):
            if card_index is not None:
                saved_draft = replace(saved_draft, index=card_index)
            self.sessions.update_unsplit(self.session_id, expected_revision=self.source_selection_revision,
                transition=lambda _: saved_draft)
            view = self.unsplit_destination(suggest=suggest)
            await edit_discord_payload(interaction.response.edit_message, view.current_payload(), view=view)
            self.stop()
            return
        selection, revision = self.sessions.begin_selection_refresh(self.session_id,
            expected_selection_revision=self.source_selection_revision, expected_review_revision=self.source_review_revision)
        try:
            await interaction.response.edit_message(content="Finding examples for your card...", embeds=[], view=SelectiveAddLoadingView())
            groups = await self.container.get(LookupExecutor).run(self.user_id, fetch_unsplit_examples_for_request,
                self.container, self.context, selection.preview)
            draft = UnsplitExampleSelection(unsplit_example_targets(selection.preview), tuple(groups.items()))
            if suggest:
                draft = draft.with_ranked_defaults()
            self.sessions.finish_selection_refresh(self.session_id, claimed_revision=revision,
                transition=lambda selection: selection.with_restructured_preview(selection.preview))
            current = self.sessions.get(self.session_id)
            self.sessions.update_unsplit(self.session_id, expected_revision=current.selection_revision, transition=lambda _: draft)
            view = self.unsplit_destination(suggest=suggest)
            await edit_discord_payload(interaction.message.edit, view.current_payload(), view=view)
        except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
            await interaction.followup.send("This example chooser is no longer current. Use the current controls.", ephemeral=True)
            return
        except Exception:
            LOGGER.exception("Could not prepare whole-card example choices")
            try:
                current = self.sessions.get(self.session_id)
                if current.refreshing:
                    self.sessions.cancel_selection_refresh(self.session_id, claimed_revision=revision)
            except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
                await interaction.followup.send("This example chooser is no longer current. Use the current controls.", ephemeral=True)
                return
            view = SelectiveAddPreviewView(self.session_id, sessions=self.sessions, container=self.container, context=self.context)
            await edit_discord_payload(interaction.message.edit,
                replace(view.current_payload(), content="Examples could not be loaded. Try Keep as one card again."), view=view)
        self.stop()

    @discord.ui.button(label="More options", style=CardButtonStyle.SECONDARY, row=0)
    async def more_options(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        self.sessions.update_if_current(self.session_id, self.source_selection_revision,
            self.source_review_revision, lambda selection: selection)
        view = SelectiveAddPreviewView(self.session_id, sessions=self.sessions, container=self.container,
                                      context=self.context, mode=SelectivePreviewMode.OPTIONS)
        await edit_discord_payload(interaction.response.edit_message, view.current_payload(), view=view)
        self.stop()

    async def start_auto_split(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        self.stop()
        starter = SelectiveAutoSplitStarter(
            self.session_id, sessions=self.sessions, container=self.container,
            context=self.context, selection_revision=self.source_selection_revision,
            review_revision=self.source_review_revision,
            origin_view_factory=self.status_view_factory,
            manual_view_factory=self.manual_view,
        )
        await starter.start(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await self.check_current(interaction):
            return False
        data = getattr(interaction, "data", None) or {}
        if self.full_text_button is not None and data.get("custom_id") == self.full_text_button.custom_id:
            return True
        self.review_english_active = False
        if self.sound_suggestions is not None:
            await self.sound_suggestions.quiesce()
        await self.card_status.quiesce()
        return await self.check_current(interaction)

    async def check_current(self, interaction: discord.Interaction) -> bool:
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
        if current.refreshing:
            await interaction.response.send_message(
                "The target card state is already being refreshed.",
                ephemeral=True,
            )
            return False
        if current.saving:
            await interaction.response.send_message(
                "This card write is already in progress.",
                ephemeral=True,
            )
            return False
        if (
            current.selection_revision != self.source_selection_revision
            or current.auto_split_review_revision != self.source_review_revision
        ):
            await interaction.response.send_message("This preview changed. Use the current controls.", ephemeral=True)
            return False
        if self.is_finished():
            await interaction.response.send_message("Card status changed. Review the current preview controls.", ephemeral=True)
            return False
        return True

    async def load_review_english(self, edit: DiscordSend) -> None:
        try:
            session = self.sessions.get(self.session_id)
            draft = session.unsplit_examples
            if draft is None:
                return
            texts = tuple(candidate.text for _, candidate in draft.chosen)
            cache = session.example_translations
            await self.container.get(ExampleTranslations).prepare(
                cache, texts, user_id=self.user_id,
            )
            pending = {cache.pending[text] for text in texts if text in cache.pending}
            if pending:
                await asyncio.gather(*(asyncio.shield(task) for task in pending))
            self.review_english_settled = True
            async with self.publication_lock:
                current = self.sessions.get(self.session_id)
                if (not self.review_english_active or self.is_finished()
                    or current.selection_revision != self.source_selection_revision
                    or current.auto_split_review_revision != self.source_review_revision
                    or current.saving or current.refreshing):
                    return
                await edit_discord_payload(edit, self.current_payload(), view=self)
        except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
            return
        except Exception as error:
            LOGGER.warning("Review English unavailable failure_type=%s", type(error).__name__)

    def after_delivery(self, edit: DiscordSend, payload: DiscordMessagePayload) -> None:
        if (self.mode is SelectivePreviewMode.UNSPLIT and self.automatic_unsplit_example
            and self.review_english_task is None and self.review_english_active):
            self.review_english_task = self.container.get(SelectivePreviewTasks).start(
                self.load_review_english(edit)
            )
        self.card_status.after_delivery(edit)
        if self.sound_suggestions is not None:
            self.sound_suggestions.after_delivery(edit, payload)

    def stop(self) -> None:
        self.review_english_active = False
        if self.review_english_task is not None and self.review_english_task is not asyncio.current_task():
            self.review_english_task.cancel()
        self.card_status.stop()
        if self.sound_suggestions is not None:
            self.sound_suggestions.stop()
        super().stop()

    async def on_timeout(self) -> None:
        await self.card_status.quiesce()
        if self.sound_suggestions is not None:
            await self.sound_suggestions.quiesce()
        self.stop()

    @discord.ui.button(
        label="Keep as one card",
        style=CardButtonStyle.FORWARD,
    )
    @owned_write_callback
    async def add_unsplit(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        del button
        if self.mode is not SelectivePreviewMode.UNSPLIT and self.preview.split_eligibility_code is not SplitEligibilityCode.ALTERNATE_FORM_PATCH:
            await self.open_unsplit_examples(interaction, suggest=self.automatic_unsplit_example)
            return
        draft = self.sessions.get(self.session_id).unsplit_examples
        if self.mode is SelectivePreviewMode.UNSPLIT and (draft is None or not draft.complete or not draft.matches(self.presented_preview)):
            await interaction.response.send_message("Choose and confirm an example for every card before saving.", ephemeral=True)
            return
        try:
            selection, claimed_revision = self.sessions.begin_manual_save(
                self.session_id,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.source_review_revision,
            )
            # Background state may commit before its Discord edit fails. Only
            # the preview offered by these controls can approve an update.
            selection = replace(selection, preview=self.presented_preview)
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "Wait for the target card state to finish refreshing.",
                ephemeral=True,
            )
            return
        except SelectiveAddSaveInProgressError:
            await interaction.response.send_message(
                "This card write is already in progress.",
                ephemeral=True,
            )
            return
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.response.send_message(
                "This preview is stale or no longer active.",
                ephemeral=True,
            )
            return
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                selective_unsplit_add_loading_payload(selection.preview), display=display_for_request(self.container, self.context),
                view=SelectiveAddLoadingView(),
            )
        except Exception:
            self._release_manual_save(claimed_revision)
            raise
        context = replace(
            context_for_interaction(self.context, interaction),
            admission_progress=admission_feedback(interaction.followup.send),
            admission_wait_enabled=True,
        )
        recreate_missing_cards = selective_unsplit_requires_recreate(
            selection.preview
        )
        try:
            if draft is not None:
                summary = await self.container.get(MutationExecutor).run(
                    context.user_id, save_reviewed_unsplit_for_request, self.container, context,
                    selection.preview, selection.bundle_pronunciation_map, dict(draft.chosen),
                    recreate_missing_cards=recreate_missing_cards,
                )
            elif (
                selection.preview.definition_override is not None
                and selection.preview.definition_override.has_definition
            ):
                summary = await self.container.get(MutationExecutor).run(
                    context.user_id,
                    upsert_definition_override_for_request,
                    self.container,
                    context,
                    selection.preview,
                    selection.bundle_pronunciation_map,
                    recreate_missing_cards=recreate_missing_cards,
                )
            elif (
                selection.preview.definition_lookup is not None
                and selection.preview.definition_lookup.has_definition
            ):
                summary = await self.container.get(MutationExecutor).run(
                    context.user_id,
                    upsert_definition_lookup_for_request,
                    self.container,
                    context,
                    selection.preview,
                    bundle_pronunciations=(
                        selection.bundle_pronunciation_map
                    ),
                    recreate_missing_cards=recreate_missing_cards,
                )
            else:
                summary = await self.container.get(MutationExecutor).run(
                    context.user_id,
                    upsert_unsplit_for_request,
                    self.container,
                    context,
                    selection.preview,
                    selection.bundle_pronunciation_map,
                    recreate_missing_cards=recreate_missing_cards,
                )
        except RemoteMutationStateConflictError:
            await self._refresh_after_card_state_drift(
                interaction,
                claimed_revision=claimed_revision,
                after_remote_conflict=True,
            )
            return
        except MutationRecoveryRequiredError as exc:
            self._consume_manual_save(claimed_revision)
            await deliver_terminal_status(
                interaction,
                str(exc),
                operation="unsplit recovery-required",
            )
            return
        except SelectiveCardStateReviewRequiredError:
            await self._refresh_after_card_state_drift(
                interaction,
                claimed_revision=claimed_revision,
            )
            return
        except Exception as exc:
            log_write_failure(
                LOGGER, operation="unsplit_add", error=exc,
                request_id=context.request_id,
            )
            released_revision = self._release_manual_save(claimed_revision)
            if released_revision is not None:
                await self._restore_current_preview(
                    interaction,
                    expected_selection_revision=released_revision,
                )
            await interaction.followup.send(f"Add failed: {write_failure_message(exc)}")
            return

        try:
            self.sessions.finish_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except Exception:
            LOGGER.exception("Could not finalize selective-add session after write")
            await deliver_terminal_status(
                interaction,
                (
                    "Cards were saved, but this add-card session could not "
                    "be finalized. Do not retry the write."
                ),
                operation="unsplit session finalization",
            )
            return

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
            LOGGER.exception("Unsplit add summary delivery failed after commit")
        await deliver_terminal_status(
            interaction,
            (
                "Cards saved. Details and actions are below."
                if summary_delivered
                else (
                    "Cards were saved, but the result summary could not be "
                    "shown. Do not retry the write."
                )
            ),
            operation="unsplit add completion",
        )

    def _release_manual_save(self, claimed_revision: int) -> int | None:
        try:
            return self.sessions.cancel_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            return None

    def _consume_manual_save(self, claimed_revision: int) -> None:
        try:
            self.sessions.finish_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except Exception:
            LOGGER.exception(
                "Could not consume selective-add session after recovery-required write"
            )

    async def _refresh_after_card_state_drift(
        self,
        interaction: discord.Interaction,
        *,
        claimed_revision: int,
        after_remote_conflict: bool = False,
    ) -> None:
        """Refresh any stale card-state preview without writing."""

        try:
            current, refresh_revision = self.sessions.begin_refresh_after_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await deliver_terminal_status(
                interaction,
                "This preview changed; use its newest interaction.",
                operation="unsplit stale card-state refresh",
            )
            return
        if current.preview.split_eligibility_code is not SplitEligibilityCode.ELIGIBLE:
            self._release_selection_refresh(refresh_revision)
            self.sessions.discard(self.session_id)
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted alternate-form change did not survive Anki sync."
                        if after_remote_conflict
                        else "Anki changed this alternate-form card family."
                    )
                    + " This session expired; run `/addcards` again for a fresh "
                    "preview."
                ),
                operation="unsplit alternate-form card-state drift",
            )
            return
        try:
            await interaction.message.edit(
                content=(
                    "The attempted card change did not survive Anki sync. "
                    "Refreshing authoritative card state..."
                    if after_remote_conflict
                    else "Anki changed after this preview. Refreshing card state..."
                ),
                embeds=[],
                view=SelectiveAddLoadingView(),
            )
        except Exception:
            self._release_selection_refresh(refresh_revision)
            LOGGER.exception("Could not show unsplit card-state refresh progress")
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted card change did not survive Anki sync, and "
                        "Discord could not show the authoritative refresh."
                        if after_remote_conflict
                        else (
                            "Nothing was saved because Discord could not show the "
                            "card-state refresh."
                        )
                    )
                    + " Run `/addcards` again."
                ),
                operation="unsplit card-state refresh acknowledgement",
            )
            return
        context = context_for_interaction(self.context, interaction)
        try:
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
        except Exception:
            self._release_selection_refresh(refresh_revision)
            LOGGER.exception("Could not refresh unsplit card state after drift")
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted card change did not survive Anki sync, and "
                        "the authoritative preview could not be refreshed."
                        if after_remote_conflict
                        else (
                            "Nothing was saved, but the changed card state could "
                            "not be refreshed."
                        )
                    )
                    + " Run `/addcards` again."
                ),
                operation="unsplit card-state refresh failure",
            )
            return
        display = display_for_request(self.container, self.context)
        view = self.status_view_factory()
        payload = view.current_payload()
        try:
            await edit_discord_payload(
                interaction.message.edit,
                replace(
                    payload,
                    content=(
                        (
                            "The attempted card change did not survive Anki sync. "
                            "This preview now reflects authoritative Anki state."
                            if after_remote_conflict
                            else "Anki changed after this preview."
                        )
                        + " Review the refreshed card state, then press the current "
                        "save action to continue."
                    ),
                ), display=display,
                view=view,
            )
        except Exception:
            LOGGER.exception(
                "Could not render refreshed unsplit card state for a second save"
            )
            try:
                self.sessions.discard(self.session_id)
            except Exception:
                LOGGER.exception(
                    "Could not expire selective-add session after redraw failure"
                )
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted card change did not survive Anki sync. "
                        if after_remote_conflict
                        else "Nothing was saved. "
                    )
                    + "The authoritative card state was refreshed, but Discord "
                    "could not show the required second-save controls. This session "
                    "expired; run `/addcards` again. Nothing will be retried "
                    "automatically."
                ),
                operation="unsplit refreshed-preview redraw failure",
            )

    @discord.ui.button(
        label="Lookup Definition",
        style=CardButtonStyle.SECONDARY,
    )
    @owned_write_callback
    async def lookup_definition(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            display = display_for_request(self.container, self.context)
        except Exception:
            await interaction.response.send_message(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            current, claimed_revision = self.sessions.begin_selection_refresh(
                self.session_id,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.source_review_revision,
            )
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "The target card state is already being refreshed.",
                ephemeral=True,
            )
            return
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.response.send_message(
                "This preview is stale or no longer active.",
                ephemeral=True,
            )
            return
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                selective_definition_lookup_loading_payload(current.preview, display=display), display=display,
                view=SelectiveAddLoadingView(),
            )
        except Exception:
            self._release_selection_refresh(claimed_revision)
            raise
        context = context_for_interaction(self.context, interaction)
        try:
            enriched = await self.container.get(LookupExecutor).run(
                context.user_id,
                lookup_definition_for_request,
                self.container,
                context,
                current.preview,
                bundle_pronunciations=current.bundle_pronunciation_map,
            )
        except Exception as exc:
            released_revision = self._release_selection_refresh(
                claimed_revision
            )
            if released_revision is not None:
                await self._restore_current_preview(
                    interaction,
                    expected_selection_revision=released_revision,
                )
            await interaction.followup.send(
                f"Definition lookup failed: {exc}"
            )
            return
        try:
            self.sessions.finish_selection_refresh(
                self.session_id,
                claimed_revision=claimed_revision,
                transition=lambda selection: selection.with_preview(enriched),
            )
        except SelectiveAddSelectionNotCurrentError:
            await interaction.followup.send(
                "This preview changed while its definition was being looked "
                "up. The stale result was discarded."
            )
            return
        except EditSessionNotFound:
            await interaction.followup.send(
                "This add-card session is no longer active. The definition "
                "result was discarded."
            )
            return
        view = self.status_view_factory()
        await edit_discord_payload(
            interaction.message.edit, view.current_payload(), display=display, view=view,
        )

    def _release_selection_refresh(self, claimed_revision: int) -> int | None:
        try:
            return self.sessions.cancel_selection_refresh(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            return None

    def _selection_revision_is_current(
        self,
        expected_selection_revision: int,
        expected_review_revision: int,
    ) -> bool:
        try:
            current = self.sessions.get(self.session_id)
            return (
                current.selection_revision == expected_selection_revision
                and current.auto_split_review_revision
                == expected_review_revision
                and current.auto_split_review is None
            )
        except EditSessionNotFound:
            return False

    async def _restore_current_preview(
        self,
        interaction: discord.Interaction,
        *,
        expected_selection_revision: int | None = None,
    ) -> None:
        current = self.sessions.get(self.session_id)
        if (
            expected_selection_revision is not None
            and current.selection_revision != expected_selection_revision
        ):
            return
        display = display_for_request(self.container, self.context)
        view = self.status_view_factory()
        await edit_discord_payload(
            interaction.message.edit, view.current_payload(), display=display, view=view,
        )
        if expected_selection_revision is None:
            return
        try:
            after = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.message.edit(
                content="This add-card session is no longer active.",
                embeds=[],
                view=None,
            )
            return
        if after.selection_revision != expected_selection_revision:
            await interaction.message.edit(
                content="This preview changed; use its newest interaction.",
                embeds=[],
                view=None,
            )

    @discord.ui.button(
        label="Custom Definition",
        style=CardButtonStyle.SECONDARY,
    )
    async def custom_definition(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        bundle_indices = selective_custom_definition_bundle_indices(
            self.preview
        )
        preview_view_factory = partial(
            SelectiveAddPreviewView,
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            mode=self.mode,
        )
        if bundle_indices:
            if len(bundle_indices) == 1:
                bundle_index = bundle_indices[0]
                if selective_bundle_requires_edit(
                    self.preview,
                    bundle_index,
                    bundle_pronunciations=(
                        self.selection.bundle_pronunciation_map
                    ),
                ):
                    await interaction.response.send_message(
                        "This exact card family already exists. Use `/edit` "
                        "to change or restructure its definitions without "
                        "losing schedule or sense identity.",
                        ephemeral=True,
                    )
                    return
                family_default = definition_override_for_bundle(
                    self.preview,
                    bundle_index,
                )
                await interaction.response.send_modal(
                    SelectivePreviewDefinitionModal(
                        self.session_id,
                        sessions=self.sessions,
                        container=self.container,
                        context=self.context,
                        preview_view_factory=preview_view_factory,
                        default_definition=family_default.definition,
                        default_source=family_default.source,
                        default_part_of_speech=family_default.part_of_speech,
                        bundle_index=bundle_index,
                    )
                )
                return
            family_view = SelectiveDefinitionFamilyView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                preview_view_factory=preview_view_factory,
                bundle_indices=bundle_indices,
            )
            await edit_discord_payload(
                interaction.response.edit_message,
                family_view.current_payload(), display=display_for_request(self.container, self.context),
                view=family_view,
            )
            return
        global_default = preview_default_definition_override(self.preview)
        await interaction.response.send_modal(
            SelectivePreviewDefinitionModal(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                preview_view_factory=preview_view_factory,
                default_definition=(
                    global_default.definition if global_default else ""
                ),
                default_source=DEFAULT_CUSTOM_DEFINITION_SOURCE,
                default_part_of_speech=(
                    global_default.part_of_speech if global_default else ""
                ),
            )
        )

    @discord.ui.button(
        label="Split by meaning",
        style=CardButtonStyle.SECONDARY,
    )
    async def choose_senses(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self.sessions.update_if_current(
                self.session_id,
                self.source_selection_revision,
                self.source_review_revision,
                lambda current: current,
            )
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "Wait for the target card state to finish refreshing.",
                ephemeral=True,
            )
            return
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.response.send_message(
                "This preview is stale or no longer active.",
                ephemeral=True,
            )
            return
        view = self.manual_view()
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )

    @discord.ui.button(label="Cancel", style=CardButtonStyle.DANGER)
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
                "This card write is already in progress and can no longer be canceled.",
                ephemeral=True,
            )
            return
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "The target card state is still refreshing and cannot be canceled yet.",
                ephemeral=True,
            )
            return
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="Canceled.",
            embeds=[],
            view=self,
        )
