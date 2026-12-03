"""Example selection and finalization stages for split rebuild."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

import asyncio
import logging
from functools import partial

import discord
from ..anki_write import owned_interaction_write
from anki_builder_app.interfaces.discord.workflows.card_controls import (
    CardButtonStyle, show_card_save_review,
)

from anki_builder_app.interfaces.discord.workflows.bilingual_examples import (
    BilingualExampleView, BilingualExamples, ExampleChoice,
    beginner_fallback_guidance,
)
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.interfaces.discord.workflows.selective_add.session import (
    check_session_owner,
)

from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
)
from anki_builder_app.deck_content.models import (
    GeneratedNoteCandidate,
    UpsertSummary,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.note_state import (
    NoteEditState,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    selective_option_note_keys,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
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
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    AutoSplitReviewSaveInProgressError,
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
    DiscordMessagePresenter,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    strip_html,
    template_field_value,
    truncate_discord_option,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    RebuildSessionBound,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_example_lookup_loading_payload,
    selective_llm_example_loading_payload,
)

from .loading import RebuildSplitLoadingView
from .navigation_port import (
    RebuildSplitNavigator,
    rebuild_split_sense_selection_content,
)
from .presentation import rebuild_example_selection_payload


@owned_interaction_write
async def send_rebuild_split_example_selection(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    sessions: EditSessionService,
    rebuild_sessions: RebuildSessionService,
    preserve_option_id: str,
    callback_scope: DiscordEditCallbackScope,
    navigator: RebuildSplitNavigator,
) -> None:
    """Load examples and enter the per-sense selection stage."""

    current_session = sessions.get(session_id)
    state = current_session.state
    rebuild = current_session.rebuild
    if rebuild is None:
        await interaction.response.send_message(
            "This rebuild session is no longer active.",
            ephemeral=True,
        )
        return
    selection = rebuild.selection
    preview = selection.preview
    selected_option_ids = selection.selected_option_ids
    selective_sense = SelectiveSenseCallbackGateway(
        callback_scope.container,
        callback_scope.context,
    )
    query = EditNoteQueryGateway(
        callback_scope.container,
        callback_scope.context,
    )
    try:
        _, claim = rebuild_sessions.begin_selection_refresh(
            session_id,
            expected_selection_revision=current_session.rebuild_selection_revision,
            expected_review_revision=current_session.auto_split_review_revision,
        )
    except EditSessionKindError:
        await interaction.response.send_message("This selection is busy or changed. Please wait and use the current controls.", ephemeral=True)
        return
    display = callback_scope.display()
    try:
        await edit_discord_payload(
            interaction.response.edit_message,
            selective_example_lookup_loading_payload(preview, selected_option_ids, display=display),
            display=display, view=RebuildSplitLoadingView(),
        )
        examples = await callback_scope.container.get(LookupExecutor).run(
            callback_scope.context.user_id, selective_sense.fetch_split_examples,
            preview, selected_option_ids,
        )
        examples = with_current_example_for_preserved_sense(
            examples, state, query.card_template_for_state(state), preserve_option_id,
        )
        selection = rebuild_sessions.finish_selection_refresh(
            session_id, claimed_revision=claim,
            transition=lambda current: current.begin_examples(examples, preserve_option_id=preserve_option_id),
        )
    except Exception:
        try:
            rebuild_sessions.cancel_selection_refresh(session_id, claimed_revision=claim)
        except (EditSessionKindError, EditSessionNotFound):
            await interaction.followup.send("This selection changed or expired. Use the current controls.", ephemeral=True)
            return
        view = navigator.sense_selection_view()
        await interaction.message.edit(
            content=rebuild_split_sense_selection_content(view, "Examples could not be loaded. Please try Continue again."),
            embeds=[], view=view,
        )
        return
    view = navigator.example_selection_view()
    await edit_discord_payload(
        interaction.message.edit, rebuild_example_selection_payload(selection, display=display),
        display=display, view=view,
    )


def _rebuild_source_is_current(
    sessions: EditSessionService,
    session_id: EditSessionId,
    *,
    expected_selection_revision: int,
    expected_review_revision: int,
) -> bool:
    try:
        current = sessions.get(session_id)
    except EditSessionNotFound:
        return False
    return (
        current.rebuild is not None
        and current.rebuild_selection_revision == expected_selection_revision
        and current.auto_split_review_revision == expected_review_revision
        and current.auto_split_review is None
    )


def with_current_example_for_preserved_sense(
    examples_by_option: dict[
        str,
        tuple[SelectiveExampleCandidate, ...],
    ],
    state: NoteEditState,
    template: CardTemplate,
    preserve_option_id: str,
) -> dict[str, tuple[SelectiveExampleCandidate, ...]]:
    """Prepend the current note example for the schedule-preserved sense."""

    current = current_example_candidate(
        state,
        template,
        preserve_option_id,
    )
    if current is None:
        return examples_by_option
    existing = tuple(examples_by_option.get(preserve_option_id, ()))
    if any(example.text == current.text for example in existing):
        return examples_by_option
    return {
        **examples_by_option,
        preserve_option_id: (current, *existing),
    }


def current_example_candidate(
    state: NoteEditState,
    template: CardTemplate,
    option_id: str,
) -> SelectiveExampleCandidate | None:
    """Build a selectable candidate from the note's current example."""

    example_text = strip_html(
        template_field_value(
            template,
            state.fields,
            template.example_field,
        )
    )
    if not example_text:
        return None
    example_source = template_field_value(
        template,
        state.fields,
        template.example_source_field,
    )
    example_flag = template_field_value(
        template,
        state.fields,
        template.example_flag_field,
    )
    return SelectiveExampleCandidate(
        option_id=f"{option_id}:current",
        text=example_text,
        translation="",
        source_label=example_source or "Current card",
        source_filter="current",
        example_source=example_source or "current-card",
        example_flag=example_flag,
    )


class RebuildSplitExampleSelectionView(
    BilingualExampleView,
    RebuildSessionBound,
    discord.ui.View,
):
    """Per-sense example selection for split-rebuild migration."""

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
    ) -> None:
        super().__init__(timeout=600)
        source_session = sessions.get(session_id)
        self._bind_rebuild_session(
            session_id,
            sessions,
            rebuild_sessions,
        )
        self.source_selection_revision = source_session.rebuild_selection_revision
        self.source_review_revision = source_session.auto_split_review_revision
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.selective_sense = SelectiveSenseCallbackGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.rebuild_service = EditRebuildGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory
        self.navigator = navigator
        self.add_item(
            RebuildExampleSelectionMenu(
                session_id,
                rebuild_sessions=rebuild_sessions,
                navigator=navigator,
            )
        )
        current_option = self.preview.option_by_id(
            self.rebuild_selection.current_option_id
        )
        if len(current_option.pronunciation_options) > 1:
            self.add_item(navigator.pronunciation_menu())
        self.previous_sense.disabled = self.rebuild_selection.index <= 0
        self.next_sense.disabled = self.rebuild_selection.index + 1 >= len(
            self.rebuild_selection.selected_option_ids
        )
        self.generate_llm_examples.disabled = self.preview.language_pack_id != "chinese" and bool(self.current_examples())
        if self.preview.language_pack_id == "chinese":
            self.generate_llm_examples.label = "Generate AI examples"
        self.finalize.disabled = not self.rebuild_selection.complete
        if self.preview.language_pack_id == "chinese":
            for child in tuple(self.children):
                if isinstance(child, RebuildExampleSelectionMenu):
                    self.remove_item(child)
                elif isinstance(child, discord.ui.Select):
                    self.remove_item(child)
                    child.row = 4
                    self.add_item(child)
            self.previous_sense.label = "Previous meaning"
            self.next_sense.label = "Next meaning"
            confirmed = self.rebuild_selection.selected_examples.get(self.current_option_id)
            self.bilingual = BilingualExamples(
                alternate_label=source_session.example_generation.alternate_label(
                    self.current_option_id, self.rebuild_selection.examples_by_option.get(self.current_option_id, ())),
                switch_source=self.switch_example_source,
                generated_choices=source_session.example_generation.alternate_label(self.current_option_id, self.rebuild_selection.examples_by_option.get(self.current_option_id, ())) == "Back to corpus examples",
                guidance=beginner_fallback_guidance(
                    tuple(ExampleChoice(e.option_id, e.text, e.translation, e.source_label) for e in self.current_examples()),
                    beginner=self.preview.example_difficulty == "beginner"
                    and source_session.example_generation.alternate_label(self.current_option_id, self.rebuild_selection.examples_by_option.get(self.current_option_id, ())) != "Back to corpus examples"),
                level_label=f"Chinese · {self.preview.example_difficulty.title()}",
                automatic_english=self.preview.example_difficulty == "beginner",
                view=self,
                choices=tuple(
                    ExampleChoice(e.option_id, e.text, e.translation, e.source_label)
                    for e in self.current_examples()
                ),
                cache=source_session.example_translations,
                container=callback_scope.container,
                user_id=source_session.user_id,
                display=callback_scope.display,
                current=self.bilingual_current,
                confirm=self.confirm_bilingual,
                save_button=self.finalize,
                confirmed=confirmed.option_id if confirmed is not None else "",
            )
        if source_session.rebuild_saving or source_session.rebuild_refreshing:
            for child in self.children:
                child.disabled = True

    def bilingual_current(self) -> bool:
        current = self.sessions.get(self.session_id)
        return (
            current.rebuild is not None
            and current.rebuild_selection_revision == self.source_selection_revision
            and current.auto_split_review_revision == self.source_review_revision
            and current.auto_split_review is None
            and not current.rebuild_saving
            and not current.rebuild_refreshing
        )

    async def confirm_bilingual(
        self, interaction: discord.Interaction, value: str
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        self._rebuild_sessions.update_selection_if_current(
            self.session_id,
            self.source_selection_revision,
            self.source_review_revision,
            lambda selection: selection.choose_example(value),
        )
        await self.redraw(interaction)

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        try:
            current = self.sessions.get(self.session_id)
        except EditSessionNotFound:
            await interaction.response.send_message(
                "This rebuild session is no longer active.",
                ephemeral=True,
            )
            return False
        if not await check_session_owner(
            interaction, current.user_id, current.guild_id,
        ):
            return False
        if current.rebuild_saving:
            await interaction.response.send_message(
                "A split-rebuild write is already in progress.",
                ephemeral=True,
            )
            return False
        if current.rebuild_refreshing:
            await interaction.response.send_message(
                "The rebuild card state is still refreshing.",
                ephemeral=True,
            )
            return False
        if (
            current.rebuild is None
            or current.rebuild_selection_revision != self.source_selection_revision
            or current.auto_split_review_revision != self.source_review_revision
            or current.auto_split_review is not None
        ):
            await interaction.response.send_message(
                "This rebuild example view is stale. Use the newest interaction.",
                ephemeral=True,
            )
            return False
        if self.bilingual is not None:
            await self.bilingual.quiesce()
            if self.bilingual.cache.generation != self.bilingual.generation or not self.bilingual_current():
                await interaction.response.send_message("This rebuild example view is stale. Use the newest interaction.", ephemeral=True)
                return False
        return True

    @property
    def current_option_id(self) -> str:
        return self.rebuild_selection.current_option_id

    def current_examples(
        self,
    ) -> tuple[SelectiveExampleCandidate, ...]:
        if self.preview.language_pack_id == "chinese":
            return self.sessions.get(self.session_id).example_generation.visible(
                self.current_option_id, self.rebuild_selection.examples_by_option.get(self.current_option_id, ()))
        return self.rebuild_selection.current_examples(limit=25)

    async def switch_example_source(self, interaction: discord.Interaction) -> None:
        key = self.current_option_id
        self._rebuild_sessions.update_selection_if_current(
            self.session_id, self.source_selection_revision, self.source_review_revision, lambda selection: selection)
        self.sessions.get(self.session_id).example_generation.switch(key)
        await self.redraw(interaction)

    def generated_selection(
        self, selection: SelectiveSenseSelection, generated: tuple[SelectiveExampleCandidate, ...]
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
        return self.presentation_payload(rebuild_example_selection_payload(self.rebuild_selection, display=self.callback_scope.display()))

    async def redraw(
        self,
        interaction: discord.Interaction,
    ) -> None:
        view = self.navigator.example_selection_view()
        await edit_discord_payload(
            interaction.response.edit_message,
            view.current_payload(), display=self.callback_scope.display(), view=view,
        )

    @discord.ui.button(
        label="Previous",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def previous_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self.navigate_rebuild_selection(
                lambda selection: selection.with_index(selection.index - 1)
            )
        except (RebuildSaveInProgressError, RebuildRefreshInProgressError):
            await interaction.response.send_message(
                "A split-rebuild operation is already in progress.",
                ephemeral=True,
            )
            return
        await self.redraw(interaction)

    @discord.ui.button(
        label="Next",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def next_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self.navigate_rebuild_selection(
                lambda selection: selection.with_index(selection.index + 1)
            )
        except (RebuildSaveInProgressError, RebuildRefreshInProgressError):
            await interaction.response.send_message(
                "A split-rebuild operation is already in progress.",
                ephemeral=True,
            )
            return
        await self.redraw(interaction)

    @discord.ui.button(
        label="Skip This Sense",
        style=CardButtonStyle.SECONDARY,
        row=1,
    )
    async def skip_sense(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        if self.current_option_id == self.rebuild_selection.preserve_option_id:
            await interaction.response.send_message(
                "Cannot skip the sense keeping the existing schedule.",
                ephemeral=False,
            )
            return
        try:
            selection = self.update_rebuild_selection(
                lambda current: current.without_current_option()
            )
        except (RebuildSaveInProgressError, RebuildRefreshInProgressError):
            await interaction.response.send_message(
                "A split-rebuild operation is already in progress.",
                ephemeral=True,
            )
            return
        if not selection.selected_option_ids:
            await interaction.response.edit_message(
                content="No senses selected.",
                embeds=[],
                view=None,
            )
            return
        await self.redraw(interaction)

    @discord.ui.button(
        label="Custom Example",
        style=CardButtonStyle.SECONDARY,
        row=2,
    )
    async def custom_example(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await interaction.response.send_modal(self.navigator.custom_example_modal())

    @discord.ui.button(
        label="Custom Definition",
        style=CardButtonStyle.SECONDARY,
        row=2,
    )
    async def custom_definition(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        option = self.preview.option_by_id(self.current_option_id)
        override = self.rebuild_selection.definition_override_map.get(
            self.current_option_id
        )
        await interaction.response.send_modal(
            self.navigator.custom_definition_modal(
                default_definition=(
                    override.definition if override else option.definition
                ),
                default_source=(
                    override.source if override else DEFAULT_CUSTOM_DEFINITION_SOURCE
                ),
            )
        )

    @discord.ui.button(
        label="Generate examples",
        style=CardButtonStyle.SECONDARY,
        row=2,
    )
    async def generate_llm_examples(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        if not await self.interaction_check(interaction):
            return
        display = self.callback_scope.display()
        try:
            current, claimed_revision = self._rebuild_sessions.begin_selection_refresh(
                self.session_id,
                expected_selection_revision=self.source_selection_revision,
                expected_review_revision=self.source_review_revision,
            )
        except (RebuildRefreshInProgressError, RebuildSaveInProgressError):
            await interaction.response.send_message("An operation is already in progress. Please wait.", ephemeral=True)
            return
        except (RebuildSelectionNotCurrentError, EditSessionNotFound):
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
                view=RebuildSplitLoadingView(),
            )
            generated = await self.callback_scope.container.get(ProviderExecutor).run(
                self.user_id, self.selective_sense.generate_split_llm_examples,
                preview, option_id, pronunciation=pronunciation,
            )
        except Exception:
            failed = True
            logging.getLogger(__name__).exception("Example generation failed")
        finally:
            try:
                released_revision = self._rebuild_sessions.cancel_selection_refresh(self.session_id, claimed_revision=claimed_revision)
            except (RebuildSelectionNotCurrentError, EditSessionNotFound):
                pass
        if released_revision is None:
            await interaction.followup.send("This example chooser is no longer current. Use the current controls.", ephemeral=True)
            return
        try:
            self._rebuild_sessions.update_selection_if_current(
                self.session_id, released_revision, self.source_review_revision,
                lambda selection: self.generated_selection(selection, generated) if generated else selection,
            )
        except (RebuildSelectionNotCurrentError, EditSessionNotFound):
            await interaction.followup.send("This example chooser is no longer current. Use the current controls.", ephemeral=True)
            return
        await self._restore_current_message(interaction)
        if failed or not generated:
            await interaction.followup.send(
                "Examples could not be generated. Try again or write a sentence." if failed else
                "No examples were generated. Choose another source or write a sentence.",
                ephemeral=True,
            )

    async def _restore_current_message(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        try:
            current = self.sessions.get(self.session_id)
            if (
                current.rebuild is None
                or current.auto_split_review is not None
                or current.rebuild_saving
                or current.rebuild_refreshing
            ):
                return False
            selection_revision = current.rebuild_selection_revision
            review_revision = current.auto_split_review_revision
            view = self.navigator.example_selection_view()
            payload = view.current_payload()
        except (EditSessionKindError, EditSessionNotFound):
            return False
        await edit_discord_payload(
            interaction.message.edit,
            payload, display=self.callback_scope.display(),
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
            and after.rebuild_selection_revision == selection_revision
            and after.auto_split_review_revision == review_revision
            and after.auto_split_review is None
            and not after.rebuild_saving
            and not after.rebuild_refreshing
        ):
            return True
        if after.rebuild_saving or after.rebuild_refreshing or (
            after.auto_split_review is not None
            and after.auto_split_review.saving
        ):
            await interaction.message.edit(
                content="A rebuild operation is already in progress.",
                embeds=[],
                view=RebuildSplitLoadingView(),
            )
        else:
            await interaction.message.edit(
                content=(
                    "The rebuild example selection changed while this view "
                    "was updating. Use the newest interaction."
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
        if not self.rebuild_selection.complete:
            await interaction.response.send_message("Choose an example for every card before reviewing.", ephemeral=True)
            return
        await show_card_save_review(interaction, cache=self.sessions.get(self.session_id).example_translations, selection=self.rebuild_selection,
            display=self.callback_scope.display(), owner=self,
            save=partial(self.save_selection, button=self.finalize), back=self._back_to_examples,
            cancel=self.cancel.callback)

    async def _back_to_examples(self, interaction: discord.Interaction) -> None:
        view = self.navigator.example_selection_view()
        await edit_discord_payload(interaction.response.edit_message,
            rebuild_example_selection_payload(self.rebuild_selection, display=self.callback_scope.display()), view=view)

    async def save_selection(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        if self.bilingual is not None and self.bilingual.preview is not None:
            await interaction.response.send_message("Use this example or go back before saving.", ephemeral=True)
            return
        try:
            display = self.callback_scope.display()
        except Exception:
            await interaction.response.send_message(
                "Could not load profile settings. Please try again.", ephemeral=True
            )
            return
        try:
            claimed_rebuild, claimed_revision = (
                self._rebuild_sessions.begin_manual_save(
                    self.session_id,
                    expected_selection_revision=self.source_selection_revision,
                    expected_review_revision=self.source_review_revision,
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
                "The rebuild card state is still refreshing.",
                ephemeral=True,
            )
            return
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split rebuild is already being saved. Use the current "
                "Auto-Split interaction.",
                ephemeral=True,
            )
            return
        except RebuildSelectionNotCurrentError:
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
                "This rebuild example view is stale or no longer active.",
                ephemeral=True,
            )
            return
        except (EditSessionKindError, EditSessionNotFound):
            await interaction.response.send_message(
                "This rebuild example view is stale or no longer active.",
                ephemeral=True,
            )
            return
        selection = claimed_rebuild.selection
        preview = selection.preview
        state = self.state
        user_id = self.user_id
        guild_id = self.guild_id
        try:
            await edit_discord_payload(
                interaction.response.edit_message,
                DiscordMessagePayload(
                    content=(
                        f"Splitting "
                        f"{len(selection.selected_examples)} "
                        "selected sense(s)."
                    )
                ), display=display,
                view=RebuildSplitLoadingView(),
            )
        except Exception:
            self._rebuild_sessions.cancel_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
            raise
        try:
            summary = await self.callback_scope.container.get(
                MutationExecutor
            ).run(
                user_id,
                self.selective_sense.migrate_unsplit_rebuild_selection,
                state,
                preview,
                selection.selected_examples,
                preserve_option_id=selection.preserve_option_id,
                user_id=user_id,
                guild_id=guild_id,
                definition_overrides=selection.definition_override_map,
                sense_pronunciations=selection.pronunciation_selection_map,
            )
        except MutationRecoveryRequiredError as exc:
            self._rebuild_sessions.finish_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
            await interaction.message.edit(
                content=str(exc),
                embeds=[],
                view=None,
            )
            return
        except Exception as exc:
            self._rebuild_sessions.cancel_manual_save(
                self.session_id,
                claimed_revision=claimed_revision,
            )
            await self._restore_current_message(interaction)
            await interaction.followup.send(f"Split rebuild failed: {exc}")
            return

        postcommit_failures: list[str] = []
        try:
            self._update_preserved_state(
                summary,
                preview=preview,
                selection=selection,
                state=state,
            )
        except Exception:
            postcommit_failures.append("local edit-state refresh")
        self._rebuild_sessions.finish_manual_save(
            self.session_id,
            claimed_revision=claimed_revision,
        )

        protected_paths = tuple(
            asset.path
            for candidate in summary.candidates
            for asset in getattr(candidate, "media", ())
        )
        try:
            await asyncio.to_thread(
                self.rebuild_service.delete_replaced_note_audio,
                state,
                protected_paths=protected_paths,
            )
        except Exception:
            postcommit_failures.append("old audio cleanup")
        try:
            await send_mutation_payload(
                interaction.followup.send,
                self.presenter.add_cards_summary(summary), display=display,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=summary.mutation,
            )
        except Exception:
            postcommit_failures.append("summary delivery")
        terminal_content = "Split rebuild finished. Summary posted below."
        if postcommit_failures:
            terminal_content = (
                "Split rebuild finished. Cards were saved, but "
                + " and ".join(postcommit_failures)
                + " failed. Do not retry the write."
            )
        try:
            await interaction.message.edit(
                content=terminal_content,
                embeds=[],
                view=None,
            )
        except Exception:
            pass
        await self._refresh_edit_message()

    @discord.ui.button(
        label="Cancel",
        style=CardButtonStyle.DANGER,
        row=2,
    )
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        try:
            self._rebuild_sessions.clear_selection(self.session_id)
        except RebuildSaveInProgressError:
            await interaction.response.send_message(
                "A split-rebuild write is already in progress and can no "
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
        except AutoSplitReviewSaveInProgressError:
            await interaction.response.send_message(
                "This Auto-Split rebuild is already being saved and can no "
                "longer be canceled.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            content="Canceled.",
            embeds=[],
            view=None,
        )

    def _update_preserved_state(
        self,
        summary: UpsertSummary,
        *,
        preview: SelectiveAddPreview,
        selection: SelectiveSenseSelection,
        state: NoteEditState,
    ) -> None:
        option = preview.option_by_id(selection.preserve_option_id)
        _base_key, preserve_key = selective_option_note_keys(
            option,
            validated_option_pronunciation(
                option,
                selection.pronunciation_selection_map.get(option.option_id),
            ),
        )
        for candidate in summary.candidates:
            if (
                isinstance(candidate, GeneratedNoteCandidate)
                and candidate.note_key == preserve_key
            ):
                state.note_key = candidate.note_key
                state.fields.update(candidate.fields)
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


class RebuildExampleSelectionMenu(discord.ui.Select):
    """Example selector owned by the split-rebuild adapter."""

    def __init__(
        self,
        session_id: EditSessionId,
        *,
        rebuild_sessions: RebuildSessionService,
        navigator: RebuildSplitNavigator,
    ) -> None:
        selection = rebuild_sessions.get_selection(session_id).selection
        examples = selection.current_examples(limit=25)
        selected = selection.selected_examples.get(selection.current_option_id)
        self._session_id = session_id
        self._rebuild_sessions = rebuild_sessions
        self._navigator = navigator
        if examples:
            options = [
                discord.SelectOption(
                    label=truncate_discord_option(example.text, display=navigator.display()),
                    value=example.option_id,
                    description=(f"Source: {example.source_label or 'unknown'}")[:100],
                    default=(
                        selected is not None and selected.option_id == example.option_id
                    ),
                )
                for example in examples
            ]
            disabled = False
        else:
            options = [
                discord.SelectOption(
                    label="No examples available",
                    value="none",
                )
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
            self._rebuild_sessions.update_selection(
                self._session_id,
                lambda selection: selection.choose_example(self.values[0]),
            )
        except (RebuildSaveInProgressError, RebuildRefreshInProgressError):
            await interaction.response.send_message(
                "A split-rebuild operation is already in progress.",
                ephemeral=True,
            )
            return
        view = self._navigator.example_selection_view()
        display = self._navigator.display()
        await edit_discord_payload(
            interaction.response.edit_message,
            rebuild_example_selection_payload(
                self._rebuild_sessions.get_selection(self._session_id).selection
            , display=display), display=display,
            view=view,
        )
