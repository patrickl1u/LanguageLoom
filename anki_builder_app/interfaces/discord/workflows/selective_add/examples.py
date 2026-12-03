"""Discord example review controls for selective-add sessions."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

import asyncio
from dataclasses import replace
from functools import partial
import logging

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import (
    CardButtonStyle, show_card_save_review,
)

from anki_builder_app.interfaces.discord.workflows.bilingual_examples import (
    BilingualExampleView, BilingualExamples, ExampleChoice,
    beginner_fallback_guidance,
)

from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor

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
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    RemoteMutationStateConflictError,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateReviewRequiredError,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate as _SelectiveExampleCandidate,
    SelectiveSenseOption,
    SelectiveSenseSelection,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
    DiscordMessagePresenter,
    edit_discord_payload,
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
from anki_builder_app.interfaces.discord.workflows.add_card_undo import (
    send_add_cards_summary_with_actions,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    example_option_description,
    example_option_label,
    selective_manual_split_blocked_options,
    selective_write_requires_recreate,
    truncate,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.evidence import (
    manual_split_block_fields,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    COLOR_PREVIEW,
    option_description_with_override,
    preview_card_label,
    selective_llm_example_loading_payload,
    selective_split_add_loading_payload,
    selective_split_write_plan,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.pronunciation import (
    pronunciation_provenance_label,
)
from .requests import (
    context_for_interaction,
    generate_llm_examples_for_request,
    refresh_card_states_for_request,
    upsert_split_for_request,
)
from .session import (
    SelectiveAddLoadingView,
    SelectiveSessionBound,
    check_live_session_owner,
    check_session_owner,
    deliver_terminal_status,
)

MAX_EXAMPLE_SELECT_OPTIONS = 25


LOGGER = logging.getLogger(__name__)


def _selected_blocked_manual_options(
    selection: SelectiveSenseSelection,
) -> tuple[SelectiveSenseOption, ...]:
    selected_ids = set(selection.selected_option_ids)
    return tuple(
        option
        for option in selective_manual_split_blocked_options(selection.preview)
        if option.option_id in selected_ids
    )


class ExampleSelectionView(BilingualExampleView, SelectiveSessionBound, discord.ui.View):
    """Per-sense example selection view."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
    ) -> None:
        super().__init__(timeout=600)
        source_session = sessions.get(session_id)
        self._bind_selective_session(session_id, sessions)
        self.source_selection_revision = source_session.selection_revision
        self.source_review_revision = source_session.auto_split_review_revision
        self.container = container
        self.context = context
        self.add_item(
            ExampleSelectionMenu(
                session_id,
                sessions=sessions,
                container=container,
                context=context,
            )
        )
        current_option = self.preview.option_by_id(self.selection.current_option_id)
        if len(current_option.pronunciation_options) > 1:
            self.add_item(
                SensePronunciationMenu(
                    session_id,
                    sessions=sessions,
                    container=container,
                    context=context,
                )
            )
        self.previous_sense.disabled = self.selection.index <= 0
        self.next_sense.disabled = self.selection.index + 1 >= len(
            self.selection.selected_option_ids
        )
        self.generate_llm_examples.disabled = self.preview.language_pack_id != "chinese" and bool(self.current_examples())
        if self.preview.language_pack_id == "chinese":
            self.generate_llm_examples.label = "Generate AI examples"
        blocked_options = _selected_blocked_manual_options(self.selection)
        self.finalize.disabled = not self.selection.complete or bool(blocked_options)
        self.finalize.label = "Review cards"
        if blocked_options:
            self.finalize.label = "Use /edit for Blocked Sense"
        if self.uses_selection_preview:
            for child in tuple(self.children):
                if isinstance(child, ExampleSelectionMenu):
                    self.remove_item(child)
                elif isinstance(child, SensePronunciationMenu):
                    self.remove_item(child)
                    child.row = 4
                    self.add_item(child)
            self.previous_sense.label = "Previous meaning"
            self.next_sense.label = "Next meaning"
            confirmed = self.selection.selected_examples.get(self.current_option_id)
            self.bilingual = BilingualExamples(
                empty_message=("No suitable examples found. Generate examples or write your own."
                               if self.preview.example_difficulty == "beginner"
                               and self.preview.language_pack_id == "chinese"
                               else "Choose another source or add a custom example."),
                alternate_label=source_session.example_generation.alternate_label(
                    self.current_option_id, self.selection.examples_by_option.get(self.current_option_id, ())),
                switch_source=self.switch_example_source,
                generated_choices=source_session.example_generation.alternate_label(self.current_option_id, self.selection.examples_by_option.get(self.current_option_id, ())) == "Back to corpus examples",
                guidance=beginner_fallback_guidance(
                    tuple(ExampleChoice(e.option_id, e.text, e.translation, e.source_label) for e in self.current_examples()),
                    beginner=self.preview.example_difficulty == "beginner"
                    and source_session.example_generation.alternate_label(self.current_option_id, self.selection.examples_by_option.get(self.current_option_id, ())) != "Back to corpus examples"),
                level_label=f"Chinese · {self.preview.example_difficulty.title()}",
                automatic_english=self.preview.example_difficulty == "beginner",
                view=self,
                choices=tuple(
                    ExampleChoice(e.option_id, e.text, e.translation, e.source_label)
                    for e in self.current_examples()
                ),
                cache=source_session.example_translations,
                container=container,
                user_id=source_session.user_id,
                display=lambda: display_for_request(container, context),
                current=self.bilingual_current,
                confirm=self.confirm_bilingual,
                save_button=self.finalize,
                confirmed=confirmed.option_id if confirmed is not None else "",
            )
        if source_session.saving or source_session.refreshing:
            for child in self.children:
                child.disabled = True

    def bilingual_current(self) -> bool:
        current = self.sessions.get(self.session_id)
        return (
            current.selection_revision == self.source_selection_revision
            and current.auto_split_review_revision == self.source_review_revision
            and current.auto_split_review is None
            and not current.saving
            and not current.refreshing
        )

    async def confirm_bilingual(
        self, interaction: discord.Interaction, value: str
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        self.sessions.update_if_current(
            self.session_id,
            self.source_selection_revision,
            self.source_review_revision,
            lambda selection: selection.choose_example(value),
        )
        await self.redraw(interaction)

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
        if current.saving:
            await interaction.response.send_message(
                "A split-card write is already in progress.",
                ephemeral=True,
            )
            return False
        if current.refreshing:
            await interaction.response.send_message(
                "Examples or card details are loading. Please wait.",
                ephemeral=True,
            )
            return False
        if (
            current.selection_revision != self.source_selection_revision
            or current.auto_split_review_revision != self.source_review_revision
            or current.auto_split_review is not None
        ):
            await interaction.response.send_message(
                "This example view is stale. Use the newest interaction.",
                ephemeral=True,
            )
            return False
        if self.bilingual is not None:
            await self.bilingual.quiesce()
            if self.bilingual.cache.generation != self.bilingual.generation or not self.bilingual_current():
                await interaction.response.send_message("This example view is stale. Use the newest interaction.", ephemeral=True)
                return False
        return True

    @property
    def current_option_id(self) -> str:
        return self.selection.current_option_id

    def current_examples(self) -> tuple[_SelectiveExampleCandidate, ...]:
        if self.preview.language_pack_id == "chinese":
            return self.sessions.get(self.session_id).example_generation.visible(
                self.current_option_id, self.selection.examples_by_option.get(self.current_option_id, ()))
        return self.selection.current_examples(limit=MAX_EXAMPLE_SELECT_OPTIONS)

    @property
    def uses_selection_preview(self) -> bool:
        return self.preview.language_pack_id == "chinese"

    async def switch_example_source(self, interaction: discord.Interaction) -> None:
        key = self.current_option_id
        self.sessions.update_if_current(
            self.session_id, self.source_selection_revision, self.source_review_revision, lambda selection: selection)
        self.sessions.get(self.session_id).example_generation.switch(key)
        await self.redraw(interaction)

    def generated_selection(
        self, selection: SelectiveSenseSelection, generated: tuple[_SelectiveExampleCandidate, ...]
    ) -> SelectiveSenseSelection:
        if self.preview.language_pack_id != "chinese":
            return selection.with_generated_examples(generated)
        pool = self.sessions.get(self.session_id).example_generation.publish(
            selection.current_option_id,
            selection.examples_by_option.get(selection.current_option_id, ()),
            generated,
            selection.selected_examples.get(selection.current_option_id),
        )
        return selection.with_generated_examples(pool)

    def current_payload(self) -> DiscordMessagePayload:
        selection = self.selection
        option = self.preview.option_by_id(selection.current_option_id)
        examples = self.current_examples()
        description = option_description_with_override(
            self.preview,
            option,
            selection.definition_override_map.get(selection.current_option_id),
            pronunciation=selection.pronunciation_selection_map.get(
                selection.current_option_id
            ),
        )
        display = display_for_request(self.container, self.context)
        fields = [
            DiscordEmbedFieldSpec(
                name=f"{index}. {truncate(example.source_label, 40, display=display)}",
                value=truncate(
                    (f"{example.difficulty_note}\n" if example.difficulty_note else "")
                    + example.text,
                    250,
                    display=display,
                ),
                inline=False,
            )
            for index, example in enumerate(examples[:5], start=1)
        ]
        selected_options = tuple(
            self.preview.option_by_id(option_id)
            for option_id in selection.selected_option_ids
        )
        fields = [
            *manual_split_block_fields(
                self.preview, options=selected_options, display=display
            ),
            *fields,
        ]
        write_plan = selective_split_write_plan(selected_options)
        if write_plan:
            fields.insert(
                0,
                DiscordEmbedFieldSpec(
                    "Save Plan",
                    write_plan,
                    inline=False,
                ),
            )
        if not examples:
            fields.append(
                DiscordEmbedFieldSpec(
                    "No Examples",
                    "Deselect this sense, add a custom example, or generate LLM candidates.",
                )
            )
        embed = DiscordEmbedSpec(
            title=truncate(
                f"Choose Example {selection.index + 1}/"
                f"{len(selection.selected_option_ids)}: "
                f"{preview_card_label(self.preview, display=display)}",
                256,
                display=display,
            ),
            description=description,
            color=COLOR_PREVIEW,
            fields=tuple(fields),
        )
        return self.presentation_payload(DiscordMessagePayload(
            content=(
                "Preview a sentence, then select **Use this example**."
                if self.uses_selection_preview
                else "Choose one example for this sense."
            ),
            embeds=(embed,),
        ))

    async def redraw(self, interaction: discord.Interaction) -> None:
        view = ExampleSelectionView(self.session_id, sessions=self.sessions, container=self.container, context=self.context)
        await edit_discord_payload(
            interaction.response.edit_message, view.current_payload(),
            display=display_for_request(self.container, self.context), view=view,
        )

    @discord.ui.button(label="Previous", style=CardButtonStyle.SECONDARY, row=1)
    async def previous_sense(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        try:
            self.navigate_selection(
                lambda selection: selection.with_index(selection.index - 1)
            )
        except (SelectiveAddSaveInProgressError, SelectiveAddRefreshInProgressError):
            await interaction.response.send_message(
                "A split-card operation is already in progress.",
                ephemeral=True,
            )
            return
        await self.redraw(interaction)

    @discord.ui.button(label="Next", style=CardButtonStyle.SECONDARY, row=1)
    async def next_sense(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        try:
            self.navigate_selection(
                lambda selection: selection.with_index(selection.index + 1)
            )
        except (SelectiveAddSaveInProgressError, SelectiveAddRefreshInProgressError):
            await interaction.response.send_message(
                "A split-card operation is already in progress.",
                ephemeral=True,
            )
            return
        await self.redraw(interaction)

    @discord.ui.button(
        label="Skip This Sense", style=CardButtonStyle.SECONDARY, row=1
    )
    async def skip_sense(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        try:
            selection = self.update_selection(
                lambda current: current.without_current_option()
            )
        except (SelectiveAddSaveInProgressError, SelectiveAddRefreshInProgressError):
            await interaction.response.send_message(
                "A split-card operation is already in progress.",
                ephemeral=True,
            )
            return
        if not selection.selected_option_ids:
            await interaction.response.edit_message(
                content="No senses selected.", embeds=[], view=None
            )
            return
        await self.redraw(interaction)

    @discord.ui.button(
        label="Custom Example", style=CardButtonStyle.SECONDARY, row=2
    )
    async def custom_example(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await interaction.response.send_modal(
            SelectiveCustomExampleModal(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
            )
        )

    @discord.ui.button(
        label="Custom Definition", style=CardButtonStyle.SECONDARY, row=2
    )
    async def custom_definition(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        option = self.preview.option_by_id(self.current_option_id)
        override = self.selection.definition_override_map.get(self.current_option_id)
        await interaction.response.send_modal(
            SelectiveSenseDefinitionModal(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
                default_definition=override.definition
                if override
                else option.definition,
                default_source=override.source
                if override
                else DEFAULT_CUSTOM_DEFINITION_SOURCE,
            )
        )

    @discord.ui.button(
        label="Generate examples", style=CardButtonStyle.SECONDARY, row=2
    )
    async def generate_llm_examples(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        if not await self.interaction_check(interaction):
            return
        display = display_for_request(self.container, self.context)
        try:
            current, claimed_revision = self.sessions.begin_selection_refresh(
                self.session_id,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.source_review_revision,
            )
        except (SelectiveAddRefreshInProgressError, SelectiveAddSaveInProgressError):
            await interaction.response.send_message("An operation is already in progress. Please wait.", ephemeral=True)
            return
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.response.send_message("This example chooser is no longer current.", ephemeral=True)
            return
        preview = current.preview
        option_id = current.current_option_id
        option = preview.option_by_id(option_id)
        pronunciation = current.pronunciation_selection_map[option_id]
        failed = False
        generated = ()
        released_revision: int | None = None
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                selective_llm_example_loading_payload(preview, option, pronunciation, display=display),
                display=display,
                view=SelectiveAddLoadingView(),
            )
            generated = await self.container.get(ProviderExecutor).run(
                self.context.user_id, generate_llm_examples_for_request,
                self.container, self.context, preview, option_id, pronunciation,
            )
        except Exception:
            failed = True
            LOGGER.exception("Example generation failed")
        finally:
            try:
                released_revision = self.sessions.cancel_selection_refresh(self.session_id, claimed_revision=claimed_revision)
            except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
                pass
        if released_revision is None:
            await interaction.followup.send("This example chooser is no longer current. Use the current controls.", ephemeral=True)
            return
        try:
            self.sessions.update_if_current(
                self.session_id, released_revision, self.source_review_revision,
                lambda selection: self.generated_selection(selection, generated) if generated else selection,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await interaction.followup.send("This example chooser is no longer current. Use the current controls.", ephemeral=True)
            return
        await self._restore_current_message(interaction)
        if failed or not generated:
            await interaction.followup.send(
                "Examples could not be generated. Try again or write a sentence." if failed else
                "No examples were generated. Choose another source or write a sentence.",
                ephemeral=True,
            )

    async def _restore_current_message(self, interaction: discord.Interaction) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            return False
        if (
            current.auto_split_review is not None
            or current.saving
            or current.refreshing
        ):
            return False
        selection_revision = current.selection_revision
        review_revision = current.auto_split_review_revision
        if not current.selection.selected_option_ids:
            await interaction.message.edit(
                content="No senses selected.",
                embeds=[],
                view=None,
            )
            return True
        try:
            view = ExampleSelectionView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
            )
            payload = view.current_payload()
        except EditSessionNotFound:
            return False
        await edit_discord_payload(
            interaction.message.edit,
            payload, display=display_for_request(self.container, self.context),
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
            after.selection_revision == selection_revision
            and after.auto_split_review_revision == review_revision
            and after.auto_split_review is None
            and not after.saving
            and not after.refreshing
        ):
            return True
        if after.saving or after.refreshing or (
            after.auto_split_review is not None
            and after.auto_split_review.saving
        ):
            await interaction.message.edit(
                content="An add-card operation is already in progress.",
                embeds=[],
                view=SelectiveAddLoadingView(),
            )
        else:
            await interaction.message.edit(
                content=(
                    "The example selection changed while this view was "
                    "updating. Use the newest interaction."
                ),
                embeds=[],
                view=None,
            )
        return False

    @discord.ui.button(label="Review cards", style=CardButtonStyle.FORWARD, row=2)
    async def finalize(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.bilingual is not None and self.bilingual.preview is not None:
            await interaction.response.send_message("Confirm this example or go back before reviewing.", ephemeral=True)
            return
        if _selected_blocked_manual_options(self.selection):
            await self.save_selection(interaction, button)
            return
        if not self.selection.complete:
            await interaction.response.send_message("Choose an example for every card before reviewing.", ephemeral=True)
            return
        await show_card_save_review(interaction, cache=self.sessions.get(self.session_id).example_translations, selection=self.selection,
            display=display_for_request(self.container, self.context), owner=self,
            save=partial(self.save_selection, button=self.finalize), back=self.redraw,
            cancel=self.cancel.callback)

    @owned_write_callback
    async def save_selection(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        if self.bilingual is not None and self.bilingual.preview is not None:
            await interaction.response.send_message("Use this example or go back before saving.", ephemeral=True)
            return
        try:
            display = display_for_request(self.container, self.context)
        except Exception:
            await interaction.response.send_message(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            selection, claimed_revision = self.sessions.begin_manual_save(
                self.session_id,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.source_review_revision,
            )
        except SelectiveAddSaveInProgressError:
            await interaction.response.send_message(
                "A split-card write is already in progress.",
                ephemeral=True,
            )
            return
        except SelectiveAddRefreshInProgressError:
            await interaction.response.send_message(
                "Examples or card details are loading. Please wait.",
                ephemeral=True,
            )
            return
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split result is already being saved. Use the current "
                "Auto-Split interaction.",
                ephemeral=True,
            )
            return
        except SelectiveAddSelectionNotCurrentError:
            try:
                current_review = self.sessions.get(
                    self.session_id
                ).auto_split_review
            except EditSessionNotFound:
                current_review = None
            if current_review is not None:
                await interaction.response.send_message(
                    "This Auto-Split result has its own disposition confirmation. "
                    "Use the current Auto-Split review instead of this older "
                    "example view.",
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                "This example view is stale or no longer active.",
                ephemeral=True,
            )
            return
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This example view is stale or no longer active.",
                ephemeral=True,
            )
            return
        blocked_options = _selected_blocked_manual_options(selection)
        if blocked_options:
            self.sessions.cancel_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
            fields = manual_split_block_fields(
                selection.preview, options=blocked_options, display=display
            )
            detail = "\n".join(field.value for field in fields)
            await interaction.response.send_message(
                "The selected split route now targets an existing unsplit "
                "family and cannot be saved here. "
                f"{detail}",
                ephemeral=True,
            )
            return
        context = replace(
            context_for_interaction(self.context, interaction),
            admission_progress=admission_feedback(interaction.followup.send),
            admission_wait_enabled=True,
        )
        selected_options = tuple(
            selection.preview.option_by_id(option_id)
            for option_id in selection.selected_option_ids
        )
        recreate_missing_cards = selective_write_requires_recreate(
            selected_options
        )
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                selective_split_add_loading_payload(
                    selection.preview,
                    tuple(selection.selected_examples),
                    selection.pronunciation_selection_map,
                 display=display), display=display,
                view=SelectiveAddLoadingView(),
            )
        except Exception:
            self.sessions.cancel_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
            raise
        try:
            summary = await self.container.get(MutationExecutor).run(
                context.user_id,
                upsert_split_for_request,
                self.container,
                context,
                selection.preview,
                selection.selected_examples,
                selection.definition_override_map,
                selection.pronunciation_selection_map,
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
            try:
                self.sessions.finish_manual_save(
                    self.session_id,
                    claimed_revision=claimed_revision,
                )
            except Exception:
                LOGGER.exception(
                    "Could not consume split session after recovery-required write"
                )
            await deliver_terminal_status(
                interaction,
                str(exc),
                operation="split recovery-required",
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
                LOGGER, operation="split_add", error=exc,
                request_id=context.request_id,
            )
            self.sessions.cancel_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
            await self._restore_current_message(interaction)
            await interaction.followup.send(
                f"Add split cards failed: {write_failure_message(exc)}"
            )
            return

        try:
            self.sessions.finish_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except Exception:
            LOGGER.exception("Could not finalize split session after write")
            await deliver_terminal_status(
                interaction,
                (
                    "Split cards were saved, but this add-card session could "
                    "not be finalized. Do not retry the write."
                ),
                operation="split session finalization",
            )
            return
        summary_posted = True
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
            summary_posted = False
            LOGGER.exception("Split add summary delivery failed after commit")
        await deliver_terminal_status(
            interaction,
            (
                "Split add finished. Summary posted below."
                if summary_posted
                else (
                    "Split cards were saved, but the summary could not be "
                    "posted. Do not retry the write."
                )
            ),
            operation="split add completion",
        )

    async def _refresh_after_card_state_drift(
        self,
        interaction: discord.Interaction,
        *,
        claimed_revision: int,
        after_remote_conflict: bool = False,
    ) -> None:
        """Refresh split card-state drift and require a second explicit save."""

        try:
            current, refresh_revision = self.sessions.begin_refresh_after_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
        except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
            await deliver_terminal_status(
                interaction,
                "This split preview changed; use its newest interaction.",
                operation="split stale card-state refresh",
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
            LOGGER.exception("Could not refresh split card state after drift")
            try:
                self.sessions.cancel_selection_refresh(
                    self.session_id,
                    claimed_revision=refresh_revision,
                )
            except (SelectiveAddSelectionNotCurrentError, EditSessionNotFound):
                LOGGER.exception(
                    "Could not cancel failed split card-state refresh"
                )
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted split-card change did not survive Anki sync, "
                        "and the authoritative preview could not be refreshed."
                        if after_remote_conflict
                        else (
                            "Nothing was saved, but the changed card state could "
                            "not be refreshed."
                        )
                    )
                    + " Run `/addcards` again."
                ),
                operation="split card-state refresh failure",
            )
            return
        try:
            view = ExampleSelectionView(
                self.session_id,
                sessions=self.sessions,
                container=self.container,
                context=self.context,
            )
            payload = replace(
                view.current_payload(),
                content=(
                    (
                        "The attempted split-card change did not survive Anki sync. "
                        "This preview now reflects authoritative Anki state."
                        if after_remote_conflict
                        else "Anki changed after this preview."
                    )
                    + " Review the refreshed card states, then press the current "
                    "save action to continue."
                ),
            )
            await edit_discord_payload(
                interaction.message.edit,
                payload, display=display_for_request(self.container, self.context),
                view=view,
            )
        except Exception:
            LOGGER.exception(
                "Could not render refreshed split card state for a second save"
            )
            try:
                self.sessions.discard(self.session_id)
            except Exception:
                LOGGER.exception(
                    "Could not expire split selective-add session after redraw "
                    "failure"
                )
            await deliver_terminal_status(
                interaction,
                (
                    (
                        "The attempted split-card change did not survive Anki sync. "
                        if after_remote_conflict
                        else "Nothing was saved. "
                    )
                    + "The authoritative card states were refreshed, but Discord "
                    "could not show the required second-save controls. This session "
                    "expired; run `/addcards` again. Nothing will be retried "
                    "automatically."
                ),
                operation="split refreshed-preview redraw failure",
            )

    @discord.ui.button(label="Cancel", style=CardButtonStyle.DANGER, row=2)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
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
            content="Canceled.", embeds=[], view=None
        )


class SelectiveCustomExampleModal(
    SelectiveSessionBound,
    discord.ui.Modal,
):
    """Free-text example input for a selected add-card sense."""

    sentence_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example sentence",
        style=discord.TextStyle.paragraph,
        placeholder="Enter an example sentence containing the target term...",
        required=True,
        max_length=300,
    )
    source_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example source (default: custom)",
        placeholder="custom",
        required=False,
        max_length=60,
    )

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
    ) -> None:
        super().__init__(title="Custom Example")
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_live_session_owner(
            interaction,
            self.session_id,
            self.sessions,
        ):
            return
        sentence = str(self.sentence_input.value or "").strip()
        if not sentence:
            await interaction.response.send_message(
                "Example sentence is required.", ephemeral=True
            )
            return
        self.update_selection(
            lambda selection: selection.with_custom_example(
                sentence,
                str(self.source_input.value or ""),
            )
        )
        view = ExampleSelectionView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )


class ExampleSelectionMenu(discord.ui.Select):
    """Example selector for the current sense."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
    ) -> None:
        source_session = sessions.get(session_id)
        selection = source_session.selection
        self._source_selection_revision = source_session.selection_revision
        self._source_review_revision = source_session.auto_split_review_revision
        examples = selection.current_examples(limit=MAX_EXAMPLE_SELECT_OPTIONS)
        selected_example = selection.selected_examples.get(selection.current_option_id)
        self._session_id = session_id
        self._sessions = sessions
        self._container = container
        self._context = context
        display = display_for_request(container, context)
        if examples:
            options = [
                discord.SelectOption(
                    label=example_option_label(example, display=display),
                    value=example.option_id,
                    description=example_option_description(example, display=display),
                    default=(
                        selected_example is not None
                        and selected_example.option_id == example.option_id
                    ),
                )
                for example in examples
            ]
            disabled = False
        else:
            options = [
                discord.SelectOption(label="No examples available", value="none")
            ]
            disabled = True
        super().__init__(
            placeholder="Choose an example sentence...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
            disabled=disabled,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            self._sessions.update(
                self._session_id,
                lambda selection: selection.choose_example(self.values[0]),
            )
        except (SelectiveAddSaveInProgressError, SelectiveAddRefreshInProgressError):
            await interaction.response.send_message(
                "A split-card operation is already in progress.",
                ephemeral=True,
            )
            return
        view = ExampleSelectionView(
            self._session_id,
            sessions=self._sessions,
            container=self._container,
            context=self._context,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self._container, self._context),
            view=view,
        )


class SensePronunciationMenu(discord.ui.Select):
    """Choose the pronunciation used for the current split sense."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
    ) -> None:
        source_session = sessions.get(session_id)
        selection = source_session.selection
        option = selection.preview.option_by_id(selection.current_option_id)
        selected = validated_option_pronunciation(
            option,
            selection.pronunciation_selection_map.get(selection.current_option_id),
        )
        self._session_id = session_id
        self._sessions = sessions
        self._container = container
        self._context = context
        self._selection_revision = source_session.selection_revision
        self._review_revision = source_session.auto_split_review_revision
        display = display_for_request(container, context)
        options = [
            discord.SelectOption(
                label=pronunciation.value,
                value=pronunciation.value,
                description=pronunciation_provenance_label(pronunciation, display=display) or None,
                default=pronunciation.value == selected,
            )
            for pronunciation in option.pronunciation_options[
                :MAX_EXAMPLE_SELECT_OPTIONS
            ]
        ]
        super().__init__(
            placeholder=truncate(
                f"Choose {selection.preview.pronunciation_label.casefold()} "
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
        except SelectiveAddSaveInProgressError:
            await interaction.response.send_message(
                "A split-card write is already in progress.",
                ephemeral=True,
            )
            return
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
        selected = current.with_current_pronunciation(self.values[0])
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
            refreshed = await asyncio.to_thread(
                refresh_card_states_for_request,
                self._container,
                context,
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
            self._sessions.finish_selection_refresh(
                self._session_id,
                claimed_revision=claimed_revision,
                transition=lambda selection: selection.with_current_pronunciation(
                    self.values[0]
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
            view = ExampleSelectionView(
                self._session_id,
                sessions=self._sessions,
                container=self._container,
                context=self._context,
            )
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

    async def _restore_example_view(
        self,
        interaction: discord.Interaction,
    ) -> None:
        try:
            view = ExampleSelectionView(
                self._session_id,
                sessions=self._sessions,
                container=self._container,
                context=self._context,
            )
        except EditSessionNotFound:
            return
        await edit_discord_payload(
            interaction.message.edit,
            view.current_payload(), display=display_for_request(self._container, self._context),
            view=view,
        )


class SelectiveSenseDefinitionModal(
    SelectiveSessionBound,
    discord.ui.Modal,
):
    """Free-text definition override for one selected sense."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        default_definition: str = "",
        default_source: str = DEFAULT_CUSTOM_DEFINITION_SOURCE,
    ) -> None:
        super().__init__(title="Custom Definition")
        self._bind_selective_session(session_id, sessions)
        self.container = container
        self.context = context
        self.definition_input = discord.ui.TextInput(
            label="Definition",
            style=discord.TextStyle.paragraph,
            placeholder="Enter the definition to use on the card...",
            default=default_definition[:1000] or None,
            required=True,
            max_length=1000,
        )
        self.source_input = discord.ui.TextInput(
            label="Definition source (default: custom)",
            placeholder=DEFAULT_CUSTOM_DEFINITION_SOURCE,
            default=default_source[:60] if default_source else None,
            required=False,
            max_length=60,
        )
        self.add_item(self.definition_input)
        self.add_item(self.source_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_live_session_owner(
            interaction,
            self.session_id,
            self.sessions,
        ):
            return
        override = DefinitionOverride(
            definition=str(self.definition_input.value or ""),
            source=str(self.source_input.value or ""),
        )
        if not normalize_definition_override(override).has_definition:
            await interaction.response.send_message(
                "Definition cannot be empty.",
                ephemeral=False,
            )
            return
        self.update_selection(
            lambda selection: selection.with_definition_override(override)
        )
        view = ExampleSelectionView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
        )
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=display_for_request(self.container, self.context),
            view=view,
        )
